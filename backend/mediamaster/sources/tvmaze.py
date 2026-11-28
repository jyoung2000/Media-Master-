"""TVmaze client (https://www.tvmaze.com/api). No key. Data CC BY-SA 4.0.

ext_id is the TVmaze show id. Episodes come embedded in the show request (one call).
"""

from __future__ import annotations

from mediamaster.sources.base import (
    Attribution,
    Candidate,
    Category,
    Details,
    EpisodeRef,
    Kind,
    NumberingScheme,
    year_of,
)
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.scheduler import (
    BACKGROUND,
    INTERACTIVE,
    TTL_AIRING,
    TTL_ENDED,
    TTL_SEARCH,
    Scheduler,
)


def _ttl(body: dict) -> float:
    return TTL_ENDED if (body or {}).get("status") == "Ended" else TTL_AIRING


class TvmazeProvider:
    id = "tvmaze"
    categories = {Category.TV}
    scheme = NumberingScheme.SEASONS
    requires: list = []
    attribution: Attribution = SOURCES["tvmaze"].attribution  # type: ignore[assignment]

    def __init__(self, scheduler: Scheduler, base_url: str, lane: int = BACKGROUND) -> None:
        self.s = scheduler
        self.base = base_url.rstrip("/")
        self.lane = lane

    async def _get(self, path: str, params: dict | None = None, **kw):
        return await self.s.get_json(self.id, f"{self.base}{path}", params=params,
                                     lane=kw.pop("lane", self.lane), **kw)

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        if kind == Kind.MOVIE:
            return []
        body = await self._get("/search/shows", {"q": title}, ttl=TTL_SEARCH)
        out = []
        for r in body or []:
            show = r.get("show") or {}
            out.append(Candidate(self.id, str(show.get("id")), Kind.SERIES,
                                 show.get("name") or "", year_of(show.get("premiered")),
                                 popularity=r.get("score")))
        return out[:10]

    async def _show(self, ext_id: str) -> dict:
        if not ext_id.isdigit():
            raise ValueError(f"not a TVmaze id: {ext_id!r}")
        return await self._get(f"/shows/{ext_id}", {"embed": "episodes"}, ttl=_ttl)

    async def details(self, ext_id: str) -> Details:
        b = await self._show(ext_id)
        eps = (b.get("_embedded") or {}).get("episodes") or []
        return Details(self.id, ext_id, Kind.SERIES, b.get("name") or "",
                       year_of(b.get("premiered")),
                       status="ended" if b.get("status") == "Ended" else "airing",
                       runtime_minutes=b.get("runtime") or b.get("averageRuntime"),
                       episode_count=len(eps),
                       season_count=len({e.get("season") for e in eps}) or None,
                       external_ids=_ids(b))

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        b = await self._show(ext_id)
        return [EpisodeRef(e.get("season"), e.get("number"), None, e.get("name"),
                           e.get("airdate") or None, e.get("runtime"))
                for e in (b.get("_embedded") or {}).get("episodes") or []]

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return _ids(await self._show(ext_id))

    async def test(self) -> None:
        await self._get("/shows/1", lane=INTERACTIVE, use_cache=False, wait_if_paused=False,
                        ttl=TTL_AIRING)


def _ids(show: dict) -> dict[str, str]:
    out = {"tvmaze": str(show.get("id"))}
    ext = show.get("externals") or {}
    for src, dst in (("thetvdb", "tvdb"), ("imdb", "imdb"), ("tvrage", "tvrage")):
        if ext.get(src):
            out[dst] = str(ext[src])
    return out
