"""Identify a series group against the category's ordered sources (SPEC §4.4, §4.8).

Pure decision logic over providers; no database access. Providers make every network call
through the source scheduler (SPEC §5.7). The caller (organize.pipeline) groups files,
applies remembered rules and memoized decisions, and persists the result.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from mediamaster.organize.normalize import key_title, normalize_title, similarity, token_set_ratio
from mediamaster.pipeline.parse import ParsedName
from mediamaster.sources.base import Candidate, Details, EpisodeRef, Kind, SourceError

log = logging.getLogger(__name__)

AUTO_SCORE = 85
AUTO_MARGIN = 10
GRAY_LOW = 70
GROUP_FAIL_RATIO = 0.05
_COUNTRY_ALIASES = {"UK": {"GB", "UK"}, "GB": {"GB", "UK"}}


@dataclass
class FileClaim:
    file_id: int
    parsed: ParsedName
    duration_min: float | None = None


@dataclass
class GroupInput:
    category: str  # movie | tv
    title: str | None
    year: int | None
    files: list[FileClaim]
    country: str | None = None
    external_ids: dict[str, str] = field(default_factory=dict)
    alt_title: str | None = None  # "Title - Subtitle" names: guessit's alternative title
    part: int | None = None  # a part number shared by every file ("Part II" may be the title)
    folder_title: str | None = None  # the show folder's own title, when it differs from the files'


@dataclass
class Placement:
    file_id: int
    season: int | None = None
    episodes: list[int] = field(default_factory=list)
    episode_title: str | None = None
    ok: bool = True
    reason: str | None = None
    note: str | None = None
    duplicate_of: int | None = None  # another file of the group claims the same item


@dataclass
class Decision:
    status: str  # matched | needs_review
    details: Details | None = None
    episodes: list[EpisodeRef] = field(default_factory=list)
    score: int = 0
    method: str = "search"
    reason: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    placements: dict[int, Placement] = field(default_factory=dict)
    calls_note: list[str] = field(default_factory=list)


# --- scoring --------------------------------------------------------------------------


def year_points(file_year: int | None, cand_year: int | None) -> int:
    if file_year is None or cand_year is None:
        return 10
    d = abs(file_year - cand_year)
    return 20 if d == 0 else 15 if d == 1 else 0


def pre_score(g: GroupInput, c: Candidate | Details) -> tuple[int, float]:
    titles = [c.title, c.original_title, *c.alt_titles]
    sim = similarity(g.title, titles)
    pts = 60 * sim + year_points(g.year, c.year) + 10
    if g.country and c.countries:
        want = _COUNTRY_ALIASES.get(g.country.upper(), {g.country.upper()})
        if not want & {x.upper() for x in c.countries}:
            pts -= 25
    return round(pts), sim


def title_variants(g: GroupInput) -> list[str]:
    """More specific readings of the name, most specific first: "Title - Subtitle", a "Part N"
    or a country word that belongs to the title ("The Last of Us")."""
    if not g.title:
        return []
    out = []
    if g.alt_title:
        out.append(f"{g.title} {g.alt_title}")
    if g.part:
        out.append(f"{g.title} part {g.part}")
    if g.country:
        out.append(f"{g.title} {g.country}")
    return out


_ENTITY = re.compile(r"&(amp|apos|quot|#39);?", re.IGNORECASE)
_ENTITY_TO = {"amp": "&", "apos": "'", "quot": '"', "#39": "'"}
# Words a collection adds to a show's name; only these are dropped (dropping any last word matched
# "Battlestar Galactica" as "Battlestar").
_FILLER_WORDS = {"classics", "classic", "collection", "complete", "remastered", "uncut", "plex", "hd",
                 "dvd", "bluray", "anthology", "originals", "redux"}


def fallback_titles(g: GroupInput) -> list[str]:
    """Other readings to try when no source knows the name, or no answer is sure: the name with web
    entities decoded ("Law &Amp; Order" from a scraped page), the show folder's own title (files
    named "Adventure Time with Finn and Jake" in "Adventure Time"), and the name without its last
    filler word ("VeggieTales Classics" -> "VeggieTales"). Only a matched answer whose episode list holds
    the files is kept, so a looser name cannot sort files into the wrong show."""
    if not g.title:
        return []
    out: list[str] = []

    def add(t: str | None) -> None:
        t = (t or "").strip(" -.")
        if t and key_title(t) != key_title(g.title) and key_title(t) not in {key_title(x) for x in out}:
            out.append(t)

    decoded = _ENTITY.sub(lambda m: _ENTITY_TO[m.group(1).lower()], g.title)
    add(decoded)
    if g.category == "movie" or not any(f.parsed.episodes or f.parsed.absolute_episode for f in g.files):
        return out  # a film has no episode list to check a looser name against
    add(g.folder_title)
    words = decoded.split()
    if len(words) >= 2 and words[-1].lower() in _FILLER_WORDS:
        add(" ".join(words[:-1]))  # "VeggieTales Classics", "Bleach ... Plex"
    return out


def pick_variant(g: GroupInput, cands: list[Candidate]) -> GroupInput:
    """Use a specific reading when some candidate is called exactly that."""
    from dataclasses import replace

    for v in title_variants(g):
        if any(similarity(v, [c.title, c.original_title, *c.alt_titles]) >= 0.95 for c in cands):
            return replace(g, title=v, alt_title=None,
                           part=None if v.endswith(f"part {g.part}") else g.part,
                           country=None if g.country and v.endswith(g.country) else g.country)
    return g


def runtime_points(g: GroupInput, runtime: int | None) -> int:
    durs = [f.duration_min for f in g.files if f.duration_min]
    if not durs or not runtime:
        return 5
    d = sorted(durs)[len(durs) // 2]
    return 10 if abs(d - runtime) <= 0.1 * runtime else 0


# --- episode placement (SPEC §4.8 cases) ----------------------------------------------


def _whole_show_season_one(g: GroupInput, regular: list[EpisodeRef]) -> bool:
    """The files number the whole show under Season 1 (Bleach S01E001 - S01E366): their highest
    season-1 number is past seasons 1 and 2 of the source together and still inside the show. A
    season 1 that only runs a little long (a season-6 folder named "Season 1" with 25 episodes) does
    not count, so it is never read as episode 25 of the show; it stays a question."""
    tops = [n for f in g.files if f.parsed.season == 1 for n in (f.parsed.episodes or [])]
    if not tops or not any(e.season == 1 for e in regular):
        return False  # no season 1 in the source (seasons named by year): not guessed
    first_two = sum(1 for e in regular if e.season in (1, 2))
    return first_two < max(tops) <= len(regular)


def _absolute_in_season(season: int, nums: list[int], regular: list[EpisodeRef]) -> bool:
    """Every number, counted from the start of the show, falls in the season the name gives."""
    return bool(nums) and season > 1 and all(0 < n <= len(regular) and regular[n - 1].season == season for n in nums)


def _place_absolute(pl: Placement, nums: list[int], regular: list[EpisodeRef]) -> None:
    idx = [n - 1 for n in nums]
    if all(0 <= i < len(regular) for i in idx):
        first = regular[idx[0]]
        if all(regular[i].season == first.season for i in idx):
            pl.season = first.season
            pl.episodes = [regular[i].episode for i in idx]
            pl.episode_title = first.title
            pl.note = (f"Episode {nums[0]} counted from the start of the show is season "
                       f"{first.season} episode {first.episode}.")
        else:
            pl.ok, pl.reason = False, "These episodes span two seasons."
    else:
        pl.ok, pl.reason = False, f"Episode {nums[0]} is beyond the source's episode list."


def place_files(g: GroupInput, episodes: list[EpisodeRef]) -> dict[int, Placement]:
    by_num = {(e.season, e.episode): e for e in episodes if e.episode is not None}
    regular = sorted((e for e in episodes if (e.season or 0) > 0 and e.episode is not None),
                     key=lambda e: (e.season, e.episode))
    whole_show = _whole_show_season_one(g, regular)
    by_date: dict[str, list[EpisodeRef]] = {}
    for e in episodes:
        if e.air_date:
            by_date.setdefault(e.air_date, []).append(e)
    out: dict[int, Placement] = {}
    for f in g.files:
        p = f.parsed
        pl = Placement(f.file_id)
        if p.air_date:
            hits = by_date.get(p.air_date, [])
            if len(hits) == 1:
                pl.season, pl.episodes, pl.episode_title = hits[0].season, [hits[0].episode], hits[0].title
            else:
                pl.ok, pl.reason = False, (f"No single episode aired on {p.air_date}.")
        elif p.episodes and p.season is not None:
            missing = [n for n in p.episodes if (p.season, n) not in by_num]
            if p.season == 1 and whole_show:
                _place_absolute(pl, list(p.episodes), regular)  # S01E310 = episode 310 of the show
            elif missing and _absolute_in_season(p.season, list(p.episodes), regular):
                # "Code Lyoko S02E27": numbered from the start of the show, and episode 27 of the show
                # is in season 2, as the name says.
                _place_absolute(pl, list(p.episodes), regular)
            elif missing:
                pl.ok = False
                pl.reason = (f"Season {p.season} episode {missing[0]} is not in the source's "
                             "episode list.")
            else:
                pl.season, pl.episodes = p.season, list(p.episodes)
                pl.episode_title = by_num[(p.season, p.episodes[0])].title
        elif p.absolute_episode is not None or (p.episodes and p.season is None):
            _place_absolute(pl, list(p.episodes or [p.absolute_episode]), regular)
        elif p.episode_title or (p.title and not p.episodes):
            text = p.episode_title
            scored = sorted(((token_set_ratio(normalize_title(text), normalize_title(e.title)), e)
                             for e in episodes if e.title and text), key=lambda t: -t[0])
            if scored and scored[0][0] >= 0.9 and (len(scored) == 1 or scored[1][0] < 0.8):
                e = scored[0][1]
                pl.season, pl.episodes, pl.episode_title = e.season, [e.episode], e.title
            else:
                pl.ok, pl.reason = False, "The file name has no episode number."
        else:
            pl.ok, pl.reason = False, "The file name has no episode number."
        out[f.file_id] = pl
    # Group consensus: two files on one episode → the later one is a second copy.
    seen: dict[tuple, int] = {}
    for f in g.files:
        pl = out[f.file_id]
        if not pl.ok:
            continue
        for n in pl.episodes:
            k = (pl.season, n)
            if k in seen:
                pl.duplicate_of = seen[k]
                break
        else:
            for n in pl.episodes:
                seen[(pl.season, n)] = f.file_id
    return out


def place_movie(g: GroupInput) -> dict[int, Placement]:
    out: dict[int, Placement] = {}
    seen: dict[tuple, int] = {}
    for f in g.files:
        pl = Placement(f.file_id)
        k = (f.parsed.part, (f.parsed.edition or "").lower())
        if k in seen:
            pl.duplicate_of = seen[k]
        else:
            seen[k] = f.file_id
        out[f.file_id] = pl
    return out


def _linked(a: Details, b: Details) -> bool:
    for k in ("imdb", "tvdb", "tmdb"):
        va, vb = a.external_ids.get(k), b.external_ids.get(k)
        if va and vb and va == vb:
            return True
    return False


def _cand_dict(c: Candidate | Details, score: int) -> dict[str, Any]:
    return {"source": c.source, "ext_id": c.ext_id, "title": c.title, "year": c.year,
            "kind": str(c.kind), "score": score}


EXACT_TITLE_EDGE = 10  # taken from candidates that only contain the title when one is it exactly
SAME_NAME_FIT = 0.9  # the same-named series that holds this share of the files wins ...
SAME_NAME_OTHERS = 0.6  # ... when no other one holds more than this share
SAME_NAME_CLEAR = 0.5  # or holds at least half of the files and three times as many as any other,
SAME_NAME_CLEAR_FILES = 10  # for a group this big (one episode alone says too little: Battlestar Galactica)
OWN_NUMBERS_MIN_FIT = 0.4  # a sure show whose list holds this share keeps the files' own numbers


def _linked_ids(d: Details, c: Candidate | Details) -> bool:
    """Two sources' records share an outside ID (IMDb, TVDB)."""
    a = getattr(d, "external_ids", None) or {}
    b = getattr(c, "external_ids", None) or {}
    return any(a.get(k) and a.get(k) == b.get(k) for k in ("imdb", "tvdb", "tmdb"))


def _exact_title(g: GroupInput, c: Candidate | Details) -> bool:
    want = key_title(g.title or "")
    titles = (c.title, c.original_title, *(getattr(c, "alt_titles", None) or []))
    return bool(want) and any(key_title(t) == want for t in titles if t)


# --- the resolver ---------------------------------------------------------------------


@dataclass
class _Answer:
    details: Details | None
    episodes: list[EpisodeRef]
    score: int
    margin: int
    placements: dict[int, Placement]
    candidates: list[dict[str, Any]]
    reason: str | None = None
    ambiguous: bool = False


class Identifier:
    def __init__(self, providers: list[Any], *, checkers: list[Any] | None = None, auto_score: int = AUTO_SCORE,
                 auto_margin: int = AUTO_MARGIN) -> None:
        self.providers = providers  # ordered, enabled, support the category
        # Sources switched off in the order (but able to answer) that only check how a show's seasons
        # and episodes are numbered; they never pick the show.
        self.checkers = list(checkers or [])
        self._partial: tuple[int, Decision, Any] | None = None
        self.auto_score = auto_score
        self.auto_margin = auto_margin

    def _kind(self, g: GroupInput) -> Kind:
        return Kind.MOVIE if g.category == "movie" else Kind.SERIES

    async def from_details(self, g: GroupInput, provider: Any, ext_id: str,
                           method: str, score: int = 100) -> Decision:
        """Resolve straight to a known identity (explicit ID, rule, user choice)."""
        embedded = getattr(provider, "series_metadata", None) if self._kind(g) == Kind.SERIES else None
        if embedded:
            details, eps = await embedded(ext_id)
        else:
            details = await provider.details(ext_id)
        if details.kind != self._kind(g):
            what = "a movie" if details.kind == Kind.MOVIE else "a series"
            return Decision("needs_review", reason=f"The ID points to {what}, but the files "
                            f"look like {'a movie' if g.category == 'movie' else 'episodes'}.",
                            method=method)
        if not embedded:
            eps = await provider.episodes(ext_id) if details.kind == Kind.SERIES else []
        return self._finish(g, details, eps, score, method)

    def _finish(self, g: GroupInput, details: Details, eps: list[EpisodeRef], score: int,
                method: str, candidates: list[dict] | None = None) -> Decision:
        placements = place_files(g, eps) if details.kind == Kind.SERIES else place_movie(g)
        dec = Decision("matched", details, eps, score, method, candidates=candidates or [],
                       placements=placements)
        failed = [p for p in placements.values() if not p.ok]
        if failed and len(failed) > GROUP_FAIL_RATIO * len(placements):
            dec.status = "needs_review"
            dec.reason = (failed[0].reason if len(placements) == 1 else
                          f"{len(failed)} of {len(placements)} files do not fit "
                          f"{details.title}: {failed[0].reason}")
        return dec

    async def _explicit(self, g: GroupInput) -> Decision | None:
        ids = g.external_ids
        if not ids:
            return None
        kind = self._kind(g)
        prefix = "movie" if kind == Kind.MOVIE else "tv"
        for prov in self.providers:
            try:
                if prov.id == "tmdb":
                    if ids.get("tmdb"):
                        return await self.from_details(g, prov, f"{prefix}/{ids['tmdb']}", "id")
                    for src in ("imdb", "tvdb"):
                        if ids.get(src) and hasattr(prov, "find"):
                            found = await prov.find(src, ids[src], kind)
                            if len(found) == 1:
                                return await self.from_details(g, prov, found[0], "id")
                elif prov.id == "tvmaze" and ids.get("tvmaze"):
                    return await self.from_details(g, prov, ids["tvmaze"], "id")
                elif prov.id == "imdb" and ids.get("imdb"):
                    return await self.from_details(g, prov, ids["imdb"], "id")
                elif prov.id == "moviemeter" and kind == Kind.MOVIE and ids.get("imdb"):
                    return await self.from_details(g, prov, ids["imdb"], "id")
            except SourceError as exc:
                log.info("explicit id lookup on %s failed: %s", prov.id, exc.message)
        return None

    async def _answer(self, g: GroupInput, prov: Any) -> _Answer | None:
        kind = self._kind(g)
        cands = await prov.search(g.title or "", g.year, kind)
        if not cands and g.year:
            cands = await prov.search(g.title or "", None, kind)
        cands = [c for c in cands if c.kind == kind]
        if not cands:
            return None
        g = pick_variant(g, cands)
        scored = sorted(((pre_score(g, c), c) for c in cands), key=lambda t: -t[0][0])
        top_details: Details | None = None
        eps: list[EpisodeRef] = []
        best: tuple[int, Details, list[EpisodeRef], dict] | None = None
        # Look closer at the two best candidates (details add alternate titles, runtime and
        # the episode list); the rest keep their search score.
        finals: list[tuple[int, Candidate | Details]] = []
        for i, ((ps, _sim), c) in enumerate(scored):
            if i < 2 and ps >= 50:
                embedded = getattr(prov, "series_metadata", None) if kind == Kind.SERIES else None
                if embedded:
                    d, e = await embedded(c.ext_id)
                else:
                    d = await prov.details(c.ext_id)
                ps2, _ = pre_score(g, d)
                ps2 = max(ps, ps2)
                if kind == Kind.SERIES:
                    if not embedded:
                        e = await prov.episodes(c.ext_id)
                    pl = place_files(g, e)
                    ok = sum(1 for p in pl.values() if p.ok)
                    fit = round(10 * ok / max(1, len(pl)))
                else:
                    e, pl = [], place_movie(g)
                    fit = runtime_points(g, d.runtime_minutes)
                total = min(100, ps2 + fit)
                finals.append((total, d))
                if best is None or total > best[0]:
                    best = (total, d, e, pl)
            else:
                finals.append((ps + 10, c))  # optimistic fit for unchecked candidates
        # An exact title beats one that only contains it: "The Hunger Games" over "RiffTrax: The
        # Hunger Games" (both scored 95 and the file went to Needs you as a tie).
        exact = {c.ext_id for _t, c in finals if _exact_title(g, c)}
        if exact and len(exact) < len({c.ext_id for _t, c in finals}):
            finals = [(t if c.ext_id in exact else t - EXACT_TITLE_EDGE, c) for t, c in finals]
            if best is not None and best[1].ext_id not in exact:
                best = (best[0] - EXACT_TITLE_EDGE, *best[1:])
                for t, c in sorted(finals, key=lambda x: -x[0]):
                    if c.ext_id in exact and isinstance(c, Details) and t > best[0]:
                        e = await prov.episodes(c.ext_id) if kind == Kind.SERIES else []
                        best = (t, c, e, place_files(g, e) if kind == Kind.SERIES else place_movie(g))
                        break
        finals.sort(key=lambda t: -t[0])
        if best is None:
            return _Answer(None, [], finals[0][0] - 10, 0, {}, [_cand_dict(c, s) for s, c in finals[:5]],
                           reason="No candidate is close enough.")
        score, top_details, eps, placements = best
        runner = next((s for s, c in finals if c.ext_id != top_details.ext_id), 0)
        cand_list = [_cand_dict(c, s) for s, c in finals[:5]]
        ans = _Answer(top_details, eps, score, score - runner, placements, cand_list)
        # Remakes: no year in the name and more than one title with this exact name.
        if g.year is None:
            same = [c for (_ps, sim), c in scored if sim >= 0.95]
            if g.country:
                same = [c for c in same if not c.countries or
                        _COUNTRY_ALIASES.get(g.country.upper(), {g.country.upper()})
                        & {x.upper() for x in c.countries}]
            if len({(c.ext_id) for c in same}) > 1:
                won = (await self._fit_decides(g, prov, same, cand_list)
                       if kind == Kind.SERIES else None)
                if won is not None:
                    return won
                ans.ambiguous = True
                ans.reason = (f"More than one title is called {top_details.title}, and the "
                              "file name has no year.")
        return ans

    async def _fit_decides(self, g: GroupInput, prov: Any, same: list,
                           cand_list: list[dict]) -> _Answer | None:
        """Series of the same name and no year in the file name: the one whose episode list holds
        the files is the answer when the others clearly do not (Scandal 2012 has a season 7, the
        other Scandal does not). One file, or lists that fit alike, stays a question."""
        if len(g.files) < 2:
            return None
        fits = []
        for c in list({c.ext_id: c for c in same}.values())[:4]:
            d = await prov.details(c.ext_id)
            e = await prov.episodes(c.ext_id)
            pl = place_files(g, e)
            fits.append((sum(1 for p in pl.values() if p.ok) / max(1, len(pl)), d, e, pl))
        fits.sort(key=lambda t: -t[0])
        ok, d, e, pl = fits[0]
        clear = (len(g.files) >= SAME_NAME_CLEAR_FILES and ok >= SAME_NAME_CLEAR
                 and all(f[0] * 3 <= ok for f in fits[1:]))
        if not clear and (ok < SAME_NAME_FIT or any(f[0] > SAME_NAME_OTHERS for f in fits[1:])):
            return None
        score = min(100, pre_score(g, d)[0] + round(10 * ok))
        for p in pl.values():
            if p.ok and not p.note:
                p.note = (f"Several shows are called {d.title}; only the {d.year or 'one'} show "
                          "has these episodes.")
        return _Answer(d, e, score, self.auto_margin, pl, cand_list)

    async def _seasons_checked(self, g: GroupInput, prov: Any, ans: _Answer, dec: Decision) -> Decision:
        """The show is right; when this source's seasons do not hold the files, check the other
        sources before calling the numbers wrong."""
        if dec.status == "matched" or ans.details is None or ans.details.kind != Kind.SERIES:
            return dec
        others = [p for p in self.providers if p is not prov] + self.checkers
        self._partial = None
        better = await self._better_fit(g, others, ans, dec)
        if better is not None:
            return better
        checked = [prov_name(prov)] + [c[len("checked "):] for c in dec.calls_note if c.startswith("checked ")]
        near = self._partial
        own = _own_numbers(g, ans, near[1] if near else dec, ", ".join(dict.fromkeys(checked)),
                           prov_name(near[2]) if near else None)
        if own is not None:
            return own
        if checked[1:]:
            dec.reason = f"{dec.reason or ''} Checked {', '.join(dict.fromkeys(checked))}: none numbers the seasons this way."
        return dec

    async def _better_fit(self, g: GroupInput, rest: list, ans: _Answer, dec: Decision,
                          need_all: bool = False) -> Decision | None:
        """The show is certain but its episode list does not hold these files' seasons and episodes:
        ask every other source for the same show (by its IMDb or TVDB id where the source has one,
        else the same title and year) and use the one whose list holds the most files. A source is
        only believed when it holds more than the first did and passes the group check. Check the sources until one reports the seasons the file names give, before
        calling the numbers wrong."""
        fits = sum(1 for p in dec.placements.values() if p.ok)
        want = key_title(ans.details.title)
        ids = dict(getattr(ans.details, "external_ids", None) or {})
        best: tuple[int, Decision, Any] | None = None
        asked: list[str] = []
        for prov in rest:
            if prov is None or getattr(prov, "id", None) == ans.details.source:
                continue
            ext = None
            if getattr(prov, "id", "") == "imdb" and ids.get("imdb"):
                ext = ids["imdb"]
            elif getattr(prov, "id", "") == "tvdb" and ids.get("tvdb"):
                ext = ids["tvdb"]
            elif getattr(prov, "id", "") == "tmdb" and ids.get("tmdb"):
                ext = f"tv/{ids['tmdb']}"
            try:
                if ext is None:
                    cands = await prov.search(ans.details.title, ans.details.year, Kind.SERIES)
                    for c in cands[:3]:
                        same = key_title(c.title) == want or _linked_ids(ans.details, c)
                        if same and not (ans.details.year and c.year and abs(ans.details.year - c.year) > 1):
                            ext = c.ext_id
                            break
                if ext is None:
                    continue
                d = await prov.details(ext)
                eps = await prov.episodes(ext)
            except SourceError:
                continue
            asked.append(prov_name(prov))
            alt = self._finish(g, d, eps, ans.score, "episode_fit", ans.candidates)
            n = sum(1 for p in alt.placements.values() if p.ok)
            if alt.placements and n > fits and (self._partial is None or n > self._partial[0]):
                self._partial = (n, alt, prov)  # the closest list, for the files it does hold
            if need_all and n < len(alt.placements):
                continue
            if alt.status == "matched" and n > fits and (best is None or n > best[0]):
                best = (n, alt, prov)
                if n == len(alt.placements):
                    break  # every file fits: no source can do better
        dec.calls_note = [*dec.calls_note, *(f"checked {a}" for a in asked)]
        if best is None:
            return None
        _n, alt, prov = best
        for p in alt.placements.values():
            if p.ok and not p.note:
                p.note = f"{prov_name(prov)} numbers the seasons and episodes the way these files do."
        if prov in self.checkers:
            # A switched-off source told how the show is numbered: the show stays the one the
            # switched-on source found (title, year), the seasons are the checker's.
            alt.details.title, alt.details.year = ans.details.title, ans.details.year or alt.details.year
        return alt

    async def resolve(self, g: GroupInput) -> Decision:
        dec = await self._resolve(g)
        if dec.status == "matched" or dec.method == "rule":
            return dec
        from dataclasses import replace

        for title in fallback_titles(g):
            alt = await self._resolve(replace(g, title=title, alt_title=None, folder_title=None))
            if alt.status == "matched":
                for p in alt.placements.values():
                    if p.ok and not p.note:
                        p.note = f'Found as "{title}".'
                return alt
        return dec

    async def _resolve(self, g: GroupInput) -> Decision:
        if not g.title and not g.external_ids:
            return Decision("needs_review", reason="The name has no usable title.")
        explicit = await self._explicit(g)
        if explicit is not None:
            return explicit
        errors: list[str] = []
        first: tuple[Any, _Answer] | None = None
        for idx, prov in enumerate(self.providers):
            try:
                ans = await self._answer(g, prov)
            except SourceError as exc:
                errors.append(exc.message)
                continue
            if ans is None or ans.details is None:
                if first is None and ans is not None:
                    first = (prov, ans)
                continue
            if ans.ambiguous:
                return Decision("needs_review", ans.details, ans.episodes, ans.score,
                                reason=ans.reason, candidates=ans.candidates)
            if first is not None and first[1].details is not None:
                # This is the second opinion for a gray-zone answer.
                p_ans = first[1]
                if _linked(p_ans.details, ans.details):
                    dec = self._finish(g, p_ans.details, p_ans.episodes, p_ans.score,
                                       "second_opinion", p_ans.candidates)
                    return await self._seasons_checked(g, first[0], p_ans, dec)
                won = _fit_settles(g, (first[0], p_ans), (prov, ans))
                if won is not None:
                    # The two sources name different shows, and only one show's seasons hold the
                    # files ("Lego Ninjago S14": not the one-season 2025 show).
                    w_prov, w_ans = won
                    dec = self._finish(g, w_ans.details, w_ans.episodes, w_ans.score, "episode_fit",
                                       w_ans.candidates)
                    return await self._seasons_checked(g, w_prov, w_ans, dec)
                return Decision("needs_review", p_ans.details, p_ans.episodes, p_ans.score,
                                reason=f"{prov_name(first[0])} and {prov_name(prov)} disagree "
                                       "about this title.", candidates=p_ans.candidates)
            if ans.score >= self.auto_score and ans.margin >= self.auto_margin:
                dec = self._finish(g, ans.details, ans.episodes, ans.score, "search", ans.candidates)
                return await self._seasons_checked(g, prov, ans, dec)
            if ans.score >= self.auto_score:
                return Decision("needs_review", ans.details, ans.episodes, ans.score,
                                reason="Two titles fit almost equally well.",
                                candidates=ans.candidates)
            if ans.score >= GRAY_LOW and idx + 1 < len(self.providers):
                first = (prov, ans)  # ask the next source for a second opinion
                continue
            if first is None:
                first = (prov, ans)
        if (first is not None and first[1].details is not None and first[1].score >= GRAY_LOW
                and first[1].details.kind == Kind.SERIES and self.checkers):
            # Gray zone and no second source switched on: a checked source whose list for the same
            # title and year holds every file is the second opinion.
            a = first[1]
            dec = self._finish(g, a.details, a.episodes, a.score, "second_opinion", a.candidates)
            fit = await self._better_fit(g, self.checkers, a, dec, need_all=True)
            if fit is not None:
                return fit
        if first is not None and first[1].details is not None:
            a = first[1]
            reason = ("Not sure enough about this match." if a.score >= GRAY_LOW
                      else "No title matched well enough.")
            return Decision("needs_review", a.details, a.episodes, a.score, reason=reason,
                            candidates=a.candidates)
        if errors and first is None:
            if len(errors) < len(self.providers):
                # Some source answered and knows nothing; saying only "TMDB needs a key" hid that
                # IMDb had been asked.
                return Decision("needs_review", reason="No source knows this title. Not asked: "
                                + errors[0])
            return Decision("needs_review", reason="No source could be asked: " + errors[0])
        cands = first[1].candidates if first else []
        return Decision("needs_review", reason="No source knows this title.", candidates=cands)


def _own_numbers(g: GroupInput, ans: _Answer, dec: Decision, source: str,
                 closest: str | None = None) -> Decision | None:
    """The show is certain but the sources number its episodes another way (Bleach, Rugrats and Code
    Lyoko named the TVDB way, with TMDB and TVmaze switched on): keep each file's own season and
    episode numbers instead of sending the whole show to Needs you. Needs every
    file to carry a season and an episode, and the list to hold at least half of them (the same show).
    `dec` is the closest source's answer: a file its list holds goes where that list puts it (with the
    episode title); only the others keep their own numbers, with no title (it could be the wrong one)."""
    pls = dec.placements or {}
    if not pls or any(f.parsed.season is None or not f.parsed.episodes for f in g.files):
        return None
    if sum(1 for p in pls.values() if p.ok) < OWN_NUMBERS_MIN_FIT * len(pls):
        return None
    note = (f"Kept the file's own season and episode numbers: no source checked ({source}) numbers this "
            "show the way the files do, so no episode title was added.")
    out: dict[int, Placement] = {}
    seen: dict[tuple, int] = {}
    for f in g.files:
        have = pls.get(f.file_id)
        if closest and have is not None and have.ok and not have.duplicate_of:
            pl = have
            pl.note = pl.note or f"Episode from {closest}, the source that numbers this show closest to the files."
        else:
            pl = Placement(f.file_id, f.parsed.season, list(f.parsed.episodes), note=note)
        for n in pl.episodes:
            if (pl.season, n) in seen:
                pl.duplicate_of = seen[(pl.season, n)]
                break
        else:
            for n in pl.episodes:
                seen[(pl.season, n)] = f.file_id
        out[f.file_id] = pl
    return Decision("matched", ans.details, ans.episodes, ans.score, "own_numbers",
                    candidates=ans.candidates, placements=out)


FIT_SETTLES_MIN = 0.9  # the winner's seasons hold at least this share of the files
FIT_SETTLES_MAX_OTHER = 0.5  # and the other's at most this share
FIT_SETTLES_TITLE_SLACK = 5  # and its title scored no more than this below the other's


def _fit_settles(g: GroupInput, a: tuple[Any, _Answer], b: tuple[Any, _Answer]) -> tuple[Any, _Answer] | None:
    """Two sources name different series: the one whose episode list holds the files wins, when the
    other's clearly does not and its title is about as good. The title guard keeps a broader show from
    winning only because it has more episodes (TMDB's "Bleach" season 1 has 366 episodes and would hold
    every "Bleach Thousand-Year Blood War S01Exx" file, as the wrong episodes)."""
    n = len(g.files)
    if n < 2:
        return None

    def held(x: _Answer) -> int:
        return sum(1 for p in (x.placements or {}).values() if p.ok)

    for win, lose in ((a, b), (b, a)):
        w, l_ = win[1], lose[1]
        if w.details is None or w.details.kind != Kind.SERIES:
            continue
        if (held(w) >= FIT_SETTLES_MIN * n and held(l_) <= FIT_SETTLES_MAX_OTHER * n
                and w.score >= GRAY_LOW - FIT_SETTLES_TITLE_SLACK and w.score >= l_.score - FIT_SETTLES_TITLE_SLACK):
            return win
    return None


def prov_name(prov: Any) -> str:
    from mediamaster.sources.catalogue import SOURCES

    sdef = SOURCES.get(getattr(prov, "id", ""))
    return sdef.name if sdef else str(getattr(prov, "id", "a source"))


def memo_key(category: str, title: str | None, year: int | None) -> str:
    return f"{category}|{key_title(title)}|{year or ''}"
