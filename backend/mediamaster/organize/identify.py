"""Identify a series group against the category's ordered sources (SPEC §4.4, §4.8).

Pure decision logic over providers; no database access. Providers make every network call
through the source scheduler (SPEC §5.7). The caller (organize.pipeline) groups files,
applies remembered rules and memoized decisions, and persists the result.
"""

from __future__ import annotations

import logging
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


def place_files(g: GroupInput, episodes: list[EpisodeRef]) -> dict[int, Placement]:
    by_num = {(e.season, e.episode): e for e in episodes if e.episode is not None}
    regular = sorted((e for e in episodes if (e.season or 0) > 0 and e.episode is not None),
                     key=lambda e: (e.season, e.episode))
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
            if missing:
                pl.ok = False
                pl.reason = (f"Season {p.season} episode {missing[0]} is not in the source's "
                             "episode list.")
            else:
                pl.season, pl.episodes = p.season, list(p.episodes)
                pl.episode_title = by_num[(p.season, p.episodes[0])].title
        elif p.absolute_episode is not None or (p.episodes and p.season is None):
            nums = p.episodes or [p.absolute_episode]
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
    def __init__(self, providers: list[Any], *, auto_score: int = AUTO_SCORE,
                 auto_margin: int = AUTO_MARGIN) -> None:
        self.providers = providers  # ordered, enabled, support the category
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
                ans.ambiguous = True
                ans.reason = (f"More than one title is called {top_details.title}, and the "
                              "file name has no year.")
        return ans

    async def resolve(self, g: GroupInput) -> Decision:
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
                    return self._finish(g, p_ans.details, p_ans.episodes, p_ans.score,
                                        "second_opinion", p_ans.candidates)
                return Decision("needs_review", p_ans.details, p_ans.episodes, p_ans.score,
                                reason=f"{prov_name(first[0])} and {prov_name(prov)} disagree "
                                       "about this title.", candidates=p_ans.candidates)
            if ans.score >= self.auto_score and ans.margin >= self.auto_margin:
                return self._finish(g, ans.details, ans.episodes, ans.score, "search",
                                    ans.candidates)
            if ans.score >= self.auto_score:
                return Decision("needs_review", ans.details, ans.episodes, ans.score,
                                reason="Two titles fit almost equally well.",
                                candidates=ans.candidates)
            if ans.score >= GRAY_LOW and idx + 1 < len(self.providers):
                first = (prov, ans)  # ask the next source for a second opinion
                continue
            if first is None:
                first = (prov, ans)
        if first is not None and first[1].details is not None:
            a = first[1]
            reason = ("Not sure enough about this match." if a.score >= GRAY_LOW
                      else "No title matched well enough.")
            return Decision("needs_review", a.details, a.episodes, a.score, reason=reason,
                            candidates=a.candidates)
        if errors and first is None:
            return Decision("needs_review", reason="No source could be asked: " + errors[0])
        cands = first[1].candidates if first else []
        return Decision("needs_review", reason="No source knows this title.", candidates=cands)


def prov_name(prov: Any) -> str:
    from mediamaster.sources.catalogue import SOURCES

    sdef = SOURCES.get(getattr(prov, "id", ""))
    return sdef.name if sdef else str(getattr(prov, "id", "a source"))


def memo_key(category: str, title: str | None, year: int | None) -> str:
    return f"{category}|{key_title(title)}|{year or ''}"
