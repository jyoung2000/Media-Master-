"""Identify anime groups offline and lay them out as Series → Season (SPEC §4.8, §4.9, §5.5).

Order of evidence for a group of anime files:

1. a remembered choice (match rule) or an explicit ID in the name (`[anidb-69]`, AniList,
   MyAnimeList, Kitsu);
2. the local title index: every title and synonym of the dataset, exact on the
   normalized key. Entries with no AniDB / AniList / MyAnimeList / Kitsu ID are ignored
   (they cannot be linked to anything);
3. when the dataset does not know the title, the caller asks the next enabled online
   source and hands the answer back through `from_online()`.

Then each file is placed: an absolute number past the entry's episode count walks the
sequel entries of the same series (viewing order from the mapping); a season in the name
("S2 - 05") is read through the mapping (SEASONS → ENTRIES); each (entry, episode) is
translated ENTRIES → SEASONS. Anything that does not map cleanly is `Unmappable` and goes
to Needs you; nothing is guessed. All of this costs zero network calls. Series names and
episode titles are optional extras fetched once from an enabled online source, cached by
the scheduler, and skipped silently when no source can be asked.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from mediamaster.anime.datasets import index_key
from mediamaster.anime.mapping import (
    SERIES_TYPES,
    AnimeDB,
    Entry,
    EntryEpisode,
    Mapped,
    MapRow,
    Unmappable,
    entry_to_season,
    season_to_entry,
    series_chain,
    target_for,
)
from mediamaster.organize.identify import (
    AUTO_SCORE,
    GROUP_FAIL_RATIO,
    Decision,
    GroupInput,
    Placement,
)
from mediamaster.sources.base import Details, Kind, SourceError

log = logging.getLogger(__name__)

ENTRY_SOURCES = ("kitsu", "anilist", "jikan", "anidb", "local")
_SITE_OF = {"kitsu": "kitsu", "anilist": "anilist", "jikan": "mal", "anidb": "anidb"}
KEEP_ENTRY_HINT = " You can keep it as its own series folder instead."


@dataclass
class _Slot:
    """Where one file landed: the entry episode and the series episode."""

    entry: Entry
    episode: int
    mapped: Mapped | None = None


@dataclass
class _Plan:
    decision: Decision
    slots: dict[int, list[_Slot]] = field(default_factory=dict)
    out_target: str | None = None
    series_id: int | None = None
    entries: dict[int, Entry] = field(default_factory=dict)


def _cand(e: Entry, score: int) -> dict[str, Any]:
    return {"source": "local", "ext_id": e.ext_id, "title": e.title, "year": e.year,
            "kind": "movie" if e.type == "MOVIE" else "series", "score": score,
            "type": e.type, "episodes": e.episodes}


def _nums(p) -> list[int]:
    if p.episodes:
        return [int(n) for n in p.episodes]
    if p.absolute_episode is not None:
        return [int(p.absolute_episode)]
    return []


def _has_seasons(row: MapRow | None, target: str) -> bool:
    """The mapping gives real seasons at `target`: a season number, or season ranges / episode pairs."""
    if row is None or not row.series.get(target):
        return False
    if row.season.get(target) not in (None, "a"):
        return True
    return any(m.get(f"{target}_season") is not None for m in row.mappings)


def _series_key(row: MapRow | None, e: Entry) -> tuple:
    if row is not None:
        for t in ("tvdb", "tmdb"):
            if row.series.get(t):
                return (t, row.series[t])
    return ("entry", e.id)


class AnimeResolver:
    def __init__(self, session_factory: Callable[[], Session], *, layout: str = "seasons",
                 prefer: str = "tmdb", online: list | None = None,
                 episode_titles: bool = False, auto_score: int = AUTO_SCORE) -> None:
        self.sf = session_factory
        self.layout = layout
        self.prefer = prefer
        self.online = online or []
        self.episode_titles = episode_titles
        self.auto_score = auto_score

    # --- entry points ------------------------------------------------------------------

    async def resolve(self, g: GroupInput, *, forced: str | None = None,
                      layout: str | None = None) -> Decision | None:
        """A decision, or None when the dataset does not know this title (ask online)."""
        plan = await asyncio.to_thread(self._offline, g, forced, layout or self.layout)
        if plan is None:
            return None
        await self._extras(plan)
        return plan.decision

    async def from_online(self, g: GroupInput, dec: Decision, *,
                          layout: str | None = None) -> Decision:
        """An online answer from an ENTRIES source → the offline layout (SEASONS)."""
        if dec.details is None or dec.details.source not in ENTRY_SOURCES:
            return dec
        ids = dict(dec.details.external_ids)
        site = _SITE_OF.get(dec.details.source)
        if site:
            ids.setdefault(site, dec.details.ext_id)

        def _find() -> tuple[bool, Entry | None]:
            with self.sf() as db:
                adb = AnimeDB(db)
                if not adb.ready():
                    return False, None
                for s in ("anidb", "anilist", "mal", "kitsu"):
                    if ids.get(s):
                        e = adb.by_ext(s, ids[s])
                        if e is not None:
                            return True, e
            return True, None

        ready, ent = await asyncio.to_thread(_find)
        lay = layout or self.layout
        if not ready:
            return dec  # no dataset yet: the online answer is used as it is
        if ent is None:
            if lay == "entries":
                return dec
            return Decision("needs_review", dec.details, [], dec.score, dec.method,
                            reason=f"{dec.details.title} has no offline season mapping, so its "
                                   "season cannot be worked out." + KEEP_ENTRY_HINT,
                            candidates=dec.candidates)
        plan = await asyncio.to_thread(self._offline, g, ent.ext_id, lay, dec.method, dec.score)
        if plan is None:
            return dec
        await self._extras(plan)
        if dec.status != "matched" and plan.decision.status == "matched":
            # The online answer itself was not sure enough: keep it a question.
            plan.decision.status, plan.decision.reason = "needs_review", dec.reason
        return plan.decision

    # --- offline core (runs in a worker thread) ----------------------------------------

    def _offline(self, g: GroupInput, forced: str | None, layout: str,
                 method: str | None = None, score: int | None = None) -> _Plan | None:
        with self.sf() as db:
            adb = AnimeDB(db)
            if not adb.ready():
                return None
            ent: Entry | None = None
            cands: list[dict] = []
            if forced:
                ent = adb.by_ext_id(forced)
                method = method or "rule"
                score = score or 100
            else:
                for site in ("anidb", "anilist", "mal", "kitsu"):
                    v = g.external_ids.get(site)
                    if v:
                        ent = adb.by_ext(site, v)
                        if ent is not None:
                            method, score = "id", 100
                            break
            if ent is None:
                if forced:
                    return _Plan(Decision("needs_review", reason="That anime is not in the "
                                          "offline dataset.", method="rule"))
                if not g.title:
                    return None
                picked = self._pick(adb, g)
                if picked is None:
                    return None
                ent, score, reason, cands = picked
                method = "dataset"
                if ent is None:
                    return _Plan(Decision("needs_review", score=score, method=method,
                                          reason=reason, candidates=cands))
            return self._place(adb, g, ent, layout, method or "dataset", score or 100, cands)

    def _pick(self, adb: AnimeDB, g: GroupInput):
        """Choose the entry for the group's title, or explain why not. None = unknown."""
        hits: list[tuple[Entry, bool]] = []
        for q in self._queries(g):
            hits = [(e, m) for e, m in adb.lookup(q) if e.has_ids]
            if hits:
                break
        if not hits:
            return None
        title = g.title or ""
        movie = not any(_nums(f.parsed) for f in g.files)
        if movie:
            pool = [(e, m) for e, m in hits if e.type == "MOVIE"]
        else:
            pool = [(e, m) for e, m in hits if e.type != "MOVIE"]
            tv = [(e, m) for e, m in pool if e.type in SERIES_TYPES]
            pool = tv or pool
        cands = [_cand(e, 100 if m else 92) for e, m in hits][:5]
        if not pool:
            return None, 60, (f"The offline dataset knows {title} only as "
                              f"{'a series' if movie else 'a movie'}, but the files look like "
                              f"{'a movie' if movie else 'episodes'}."), cands
        if g.year:
            near = [(e, m) for e, m in pool if e.year and abs(e.year - g.year) <= 1]
            if not near:
                return None, 60, (f"The offline dataset has {title}, but not from "
                                  f"{g.year}."), cands
            pool = near
        if not movie:
            top = max((max(_nums(f.parsed), default=0) for f in g.files if f.parsed.season
                       in (None, 1)), default=0)
            fit = [(e, m) for e, m in pool if not e.episodes or top <= e.episodes
                   or self._chain_reaches(adb, e, top)]
            if fit:
                pool = fit
        groups: dict[tuple, list[tuple[Entry, bool]]] = {}
        for e, m in pool:
            groups.setdefault(_series_key(adb.map_row(e.anidb), e), []).append((e, m))
        if len(groups) > 1:
            years = sorted({e.year for e, _ in pool if e.year})
            yrs = ", ".join(str(y) for y in years)
            return None, 75, (f"More than one anime is called {title}"
                              + (f" ({yrs})" if yrs else "")
                              + ("; the file name has no year." if not g.year else ".")), cands
        members = next(iter(groups.values()))
        mains = [x for x in members if x[1]] or members
        if len(mains) > 1:
            # One series, several entries share the title: the earliest in viewing order.
            mains.sort(key=lambda x: (x[0].year or 9999, x[0].id))
        ent, is_main = mains[0]
        return ent, 100 if is_main else 92, None, cands

    @staticmethod
    def _queries(g: GroupInput) -> list[str]:
        """Readings of the name, most specific first: "Title - Subtitle", "Title Part N",
        the title, and "[Show] 2nd Season - 06" where the bracket is the show, not a group."""
        title = g.title or ""
        out = []
        if g.alt_title and not index_key(title).endswith(index_key(g.alt_title)):
            out.append(f"{title} {g.alt_title}")
        if g.part:
            out.append(f"{title} part {g.part}")
        out.append(title)
        for f in g.files[:1]:
            tag = f.parsed.release_group
            if f.parsed.leading_group_tag and tag:
                out.append(f"{tag} {title}")
        return out

    def _chain_reaches(self, adb: AnimeDB, e: Entry, episode: int) -> bool:
        row = adb.map_row(e.anidb)
        t = target_for(row, "tvdb")
        if row is None or t is None:
            return False
        chain = series_chain(adb, row, t)
        if not chain:
            return False
        ids = [c.id for c, _ in chain]
        if e.id not in ids:
            return False
        total = sum(c.episodes or 0 for c, _ in chain[ids.index(e.id):])
        return episode <= total

    def _walk(self, adb: AnimeDB, base: Entry, n: int) -> tuple[Entry, int] | Unmappable:
        """Absolute number n counted from the start of `base` → (entry, episode)."""
        if not base.episodes or n <= base.episodes:
            return base, n
        row = adb.map_row(base.anidb)
        t = target_for(row, "tvdb")
        chain = series_chain(adb, row, t) if row is not None and t else None
        if not chain or base.id not in [c.id for c, _ in chain]:
            return Unmappable(f"Episode {n} is past the {base.episodes} episodes of "
                              f"{base.title}, and no clean sequel order is known.")
        rest = n
        for c, _r in chain[[c.id for c, _ in chain].index(base.id):]:
            if rest <= (c.episodes or 0):
                return c, rest
            rest -= c.episodes or 0
        return Unmappable(f"Episode {n} is past every entry the offline dataset knows for "
                          f"{base.title}.")

    def _season_claim(self, adb: AnimeDB, base: Entry, season: int,
                      n: int) -> tuple[Entry, int] | Unmappable:
        """"S2 - 05": season 2 of the base's series, read in TVDB numbering first (fansub
        seasons follow it), else TMDB."""
        row = adb.map_row(base.anidb)
        if row is None:
            return Unmappable("The name gives a season, but this anime has no season mapping.")
        for t in ("tvdb", "tmdb"):
            if row.series.get(t) and row.season.get(t) == str(season):
                return base, n  # the matched entry already is that season
        t = target_for(row, "tvdb")
        if t is None:
            return Unmappable("The name gives a season, but this anime has no season mapping.")
        hit = season_to_entry(adb, t, row.series[t], season, n)
        if isinstance(hit, Unmappable):
            return hit
        ent = adb.by_ext("anidb", hit.anidb)
        if ent is None:
            return Unmappable(f"Season {season} maps to an entry the dataset does not have.")
        return ent, hit.episode

    def _place(self, adb: AnimeDB, g: GroupInput, base: Entry, layout: str, method: str,
               score: int, cands: list[dict]) -> _Plan:
        base_row = adb.map_row(base.anidb)
        cands = cands or [_cand(base, score)]
        if base.type == "MOVIE" or not any(_nums(f.parsed) for f in g.files):
            return self._place_movie(adb, g, base, base_row, method, score, cands)
        out_target = target_for(base_row, self.prefer) if layout == "seasons" else None
        if out_target and not _has_seasons(base_row, out_target):
            # The preferred source numbers this show straight through with no season ranges (TMDB for
            # Naruto, Hunter x Hunter 2011): lay it out by the other source when that one has real
            # seasons, instead of sending hundreds of files to Needs you.
            other = next((t for t in ("tmdb", "tvdb") if t != out_target and base_row.series.get(t)
                          and _has_seasons(base_row, t)), None)
            out_target = other or out_target
        series_id = base_row.series[out_target] if out_target and base_row else None
        plan = _Plan(Decision("matched", score=score, method=method, candidates=cands),
                     out_target=out_target, series_id=series_id)
        placements: dict[int, Placement] = {}
        for f in g.files:
            p = f.parsed
            pl = Placement(f.file_id)
            slots: list[_Slot] = []
            nums = _nums(p)
            own = False  # the file keeps its own season and episode numbers
            if not nums:
                pl.ok, pl.reason = False, "The file name has no episode number."
            for n in nums:
                if p.season not in (None, 1) and p.season != 0:
                    got = self._season_claim(adb, base, p.season, n)
                    if isinstance(got, Unmappable) and layout == "seasons" and out_target and series_id:
                        # "Naruto Shippuuden S11E21", "Fairy Tail S02E49": already in the series' own
                        # seasons, which the offline mapping does not cover. Keep its numbers instead
                        # of asking.
                        own = True
                        break
                elif p.season == 0:
                    got = Unmappable("Specials need an explicit episode mapping.")
                else:
                    got = self._walk(adb, base, n)
                if isinstance(got, Unmappable):
                    pl.ok, pl.reason = False, got.reason
                    break
                ent, ep = got
                if ent.episodes and ep > ent.episodes:
                    pl.ok, pl.reason = False, (f"{ent.title} has {ent.episodes} episodes; "
                                               f"this file says {ep}.")
                    break
                slots.append(_Slot(ent, ep))
            if own:
                pl.season, pl.episodes = p.season, list(nums)
                pl.note = (f"Kept the file's own numbers (season {p.season} episode {nums[0]}): the "
                           "offline mapping does not cover that season.")
                slots = []
            elif pl.ok and layout == "seasons":
                for s in slots:
                    if out_target is None:
                        pl.ok, pl.reason = False, (f"{s.entry.title} has no season mapping in "
                                                   "the offline dataset." + KEEP_ENTRY_HINT)
                        break
                    m = entry_to_season(adb.map_row(s.entry.anidb), s.episode, out_target,
                                        straight_through=(p.season or 1) == 1)
                    if isinstance(m, Unmappable):
                        pl.ok, pl.reason = False, m.reason + KEEP_ENTRY_HINT
                        break
                    if m.series_id != series_id:
                        pl.ok, pl.reason = False, (f"{s.entry.title} belongs to another series "
                                                   "in the mapping.")
                        break
                    s.mapped = m
                if pl.ok:
                    seasons = {s.mapped.season for s in slots}
                    if len(seasons) != 1:
                        pl.ok, pl.reason = False, "These episodes span two seasons."
                    else:
                        pl.season = seasons.pop()
                        pl.episodes = [e for s in slots for e in s.mapped.episodes]
                        first = slots[0]
                        if (first.entry.id != base.id or first.episode != nums[0]
                                or pl.season != (p.season or 1) or pl.episodes[0] != nums[0]):
                            pl.note = (f"{first.entry.title} episode {first.episode} is season "
                                       f"{pl.season} episode {pl.episodes[0]} (offline mapping).")
            elif pl.ok:  # one folder per entry
                if any(s.entry.id != base.id for s in slots):
                    pl.ok, pl.reason = False, (f"This file belongs to {slots[0].entry.title}, "
                                               "a different entry; sort it with that entry.")
                else:
                    pl.season, pl.episodes = 1, [s.episode for s in slots]
            if pl.ok:
                plan.slots[f.file_id] = slots
                for s in slots:
                    plan.entries[s.entry.id] = s.entry
            placements[f.file_id] = pl
        _consensus(g, placements)
        dec = plan.decision
        dec.placements = placements
        dec.details = (self._series_details(adb, base, base_row, out_target, series_id)
                       if layout == "seasons" and out_target else self._entry_details(adb, base))
        failed = [p for p in placements.values() if not p.ok]
        if layout == "seasons" and out_target is None:
            dec.status = "needs_review"
            dec.reason = (f"{base.title} has no season mapping in the offline dataset, so it is "
                          "not guessed." + KEEP_ENTRY_HINT)
        elif failed and len(failed) > GROUP_FAIL_RATIO * len(placements):
            dec.status = "needs_review"
            dec.reason = (failed[0].reason if len(placements) == 1 else
                          f"{len(failed)} of {len(placements)} files do not fit "
                          f"{dec.details.title}: {failed[0].reason}")
        elif score < self.auto_score:
            dec.status, dec.reason = "needs_review", "Not sure enough about this match."
        return plan

    def _place_movie(self, adb, g, base, base_row, method, score, cands) -> _Plan:
        placements: dict[int, Placement] = {}
        seen: dict[tuple, int] = {}
        for f in g.files:
            pl = Placement(f.file_id)
            k = (f.parsed.part, (f.parsed.edition or "").lower())
            if k in seen:
                pl.duplicate_of = seen[k]
            else:
                seen[k] = f.file_id
            placements[f.file_id] = pl
        dec = Decision("matched", self._entry_details(adb, base, movie=True), [], score, method,
                       candidates=cands, placements=placements)
        if base.type != "MOVIE":
            dec.status = "needs_review"
            dec.reason = (f"{base.title} is a series in the offline dataset, but the file name "
                          "has no episode number.")
        return _Plan(dec)

    # --- identities --------------------------------------------------------------------

    def _entry_details(self, adb: AnimeDB, e: Entry, movie: bool = False) -> Details:
        row = adb.map_row(e.anidb)
        ids = e.ids()
        if row is not None:
            if row.series.get("tvdb"):
                ids["tvdb"] = str(row.series["tvdb"])
            if row.series.get("tmdb"):
                ids["tmdb_tv"] = str(row.series["tmdb"])
            if row.tmdb_movie:
                ids["tmdb_movie"] = row.tmdb_movie.split(",")[0]
        kind = Kind.MOVIE if movie or e.type == "MOVIE" else Kind.SERIES
        return Details("local", e.ext_id, kind, e.title, e.year, None, adb.titles(e.id)[:20],
                       status="ended" if e.status == "FINISHED" else "airing",
                       episode_count=e.episodes, external_ids=ids)

    def _series_details(self, adb: AnimeDB, base: Entry, row: MapRow, target: str,
                        series_id: int) -> Details:
        first = base
        for r in adb.series_rows(target, series_id):
            if r.season.get(target) in ("1", "a") and not r.offset.get(target):
                e = adb.by_ext("anidb", r.anidb)
                if e is not None and e.type in SERIES_TYPES and (
                        first is base or (e.year or 9999) < (first.year or 9999)):
                    first = e
        ext = f"tmdb/tv/{series_id}" if target == "tmdb" else f"tvdb/{series_id}"
        ids = {target: str(series_id)}
        other = "tvdb" if target == "tmdb" else "tmdb"
        if row.series.get(other):
            ids[other] = str(row.series[other])
        if first.anidb:
            ids["anidb"] = str(first.anidb)
        return Details("local", ext, Kind.SERIES, first.title, first.year, None,
                       adb.titles(first.id)[:20], status="unknown", external_ids=ids)

    # --- optional online extras (names, episode titles) --------------------------------

    async def _extras(self, plan: _Plan) -> None:
        dec = plan.decision
        # SPEC §5.7 rule 10: with episode titles off, anime needs no network at all (the
        # series folder keeps the dataset's title).
        if dec.details is None or not self.online or not self.episode_titles:
            return
        if plan.out_target and plan.series_id:
            prov = next((p for p in self.online if p.id == plan.out_target), None)
            if prov is not None:
                ext = f"tv/{plan.series_id}" if plan.out_target == "tmdb" else str(plan.series_id)
                try:
                    d = await prov.details(ext)
                    if d.title:
                        dec.details.title, dec.details.year = d.title, d.year or dec.details.year
                        dec.details.alt_titles = [*dec.details.alt_titles, *(d.alt_titles or [])]
                    if self.episode_titles:
                        eps = await prov.episodes(ext)
                        titles = {(e.season, e.episode): e.title for e in eps if e.title}
                        for pl in dec.placements.values():
                            if pl.ok and pl.episodes:
                                pl.episode_title = titles.get((pl.season, pl.episodes[0]))
                        return
                except (SourceError, ValueError) as exc:
                    log.info("anime extras from %s skipped: %s", prov.id,
                             getattr(exc, "message", exc))
        if not self.episode_titles or not plan.slots:
            return
        for prov in self.online:
            site = _SITE_OF.get(prov.id)
            if site is None:
                continue
            titles: dict[tuple[int, int], str] = {}
            try:
                for ent in plan.entries.values():
                    sid = getattr(ent, site)
                    if sid is None:
                        continue
                    for e in await prov.episodes(str(sid)):
                        n = e.episode if e.episode is not None else e.absolute
                        if n is not None and e.title and (e.season in (None, 1) or site != "kitsu"):
                            titles.setdefault((ent.id, n), e.title)
            except (SourceError, ValueError) as exc:
                log.info("episode titles from %s skipped: %s", prov.id,
                         getattr(exc, "message", exc))
                continue
            for fid, slots in plan.slots.items():
                pl = dec.placements.get(fid)
                if pl is not None and pl.ok and slots:
                    pl.episode_title = titles.get((slots[0].entry.id, slots[0].episode))
            return


def _consensus(g: GroupInput, placements: dict[int, Placement]) -> None:
    """Two files on one episode: the later one is a second copy (SPEC §4.8)."""
    seen: dict[tuple, int] = {}
    for f in g.files:
        pl = placements[f.file_id]
        if not pl.ok:
            continue
        keys = [(pl.season, n) for n in pl.episodes]
        dup = next((seen[k] for k in keys if k in seen), None)
        if dup is not None:
            pl.duplicate_of = dup
        else:
            for k in keys:
                seen[k] = f.file_id


def title_index_check(session_factory: Callable[[], Session]) -> Callable[[str], bool]:
    """A cached `title in anime index` check for classification (SPEC §4.3)."""
    cache: dict[str, bool] = {}

    def check(title: str) -> bool:
        k = index_key(title)
        if k not in cache:
            if len(cache) > 20000:
                cache.clear()
            with session_factory() as db:
                cache[k] = AnimeDB(db).has_title(title)
        return cache[k]

    return check


__all__ = ["AnimeResolver", "EntryEpisode", "title_index_check"]
