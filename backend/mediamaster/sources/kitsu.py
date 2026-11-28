"""Kitsu client (JSON:API, https://hummingbird-me.github.io/api-docs/). No key for reads.

ext_id is the Kitsu anime id. Episodes are paged 20 at a time, sorted by number.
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

PAGE = 20
_HEADERS = {"Accept": "application/vnd.api+json"}
_SITES = {
    "myanimelist/anime": "mal",
    "anidb": "anidb",
    "anilist/anime": "anilist",
    "thetvdb/series": "tvdb",
    "thetvdb": "tvdb",
    "themoviedb/tv": "tmdb_tv",
    "themoviedb/movie": "tmdb_movie",
}


def _ended(attrs: dict) -> bool:
    return (attrs or {}).get("status") == "finished"


def _titles(attrs: dict) -> tuple[str, str | None, list[str]]:
    titles = attrs.get("titles") or {}
    main = attrs.get("canonicalTitle") or titles.get("en") or titles.get("en_jp") or ""
    original = titles.get("ja_jp")
    alts = [t for t in titles.values() if t and t != main]
    alts += [t for t in attrs.get("abbreviatedTitles") or [] if t and t not in alts]
    return main, original, alts


class KitsuProvider:
    id = "kitsu"
    categories = {Category.ANIME}
    scheme = NumberingScheme.ENTRIES
    requires: list = []
    attribution: Attribution = SOURCES["kitsu"].attribution  # type: ignore[assignment]

    def __init__(self, scheduler: Scheduler, base_url: str, lane: int = BACKGROUND) -> None:
        self.s = scheduler
        self.base = base_url.rstrip("/")
        self.lane = lane

    async def _get(self, path: str, params: dict | None = None, **kw):
        return await self.s.get_json(self.id, f"{self.base}{path}", params=params,
                                     headers=_HEADERS, lane=kw.pop("lane", self.lane), **kw)

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        body = await self._get("/anime", {"filter[text]": title, "page[limit]": 10},
                               ttl=TTL_SEARCH)
        out = []
        for d in (body or {}).get("data") or []:
            a = d.get("attributes") or {}
            main, original, alts = _titles(a)
            k = Kind.MOVIE if a.get("subtype") == "movie" else Kind.SERIES
            out.append(Candidate(self.id, str(d.get("id")), k, main, year_of(a.get("startDate")),
                                 original, alts, popularity=a.get("userCount")))
        return out

    async def _anime(self, ext_id: str) -> dict:
        if not ext_id.isdigit():
            raise ValueError(f"not a Kitsu id: {ext_id!r}")
        return await self._get(f"/anime/{ext_id}", {"include": "mappings"},
                               ttl=lambda b: TTL_ENDED if _ended(
                                   ((b or {}).get("data") or {}).get("attributes")) else TTL_AIRING)

    async def details(self, ext_id: str) -> Details:
        body = await self._anime(ext_id)
        a = (body.get("data") or {}).get("attributes") or {}
        main, original, alts = _titles(a)
        return Details(self.id, ext_id, Kind.MOVIE if a.get("subtype") == "movie" else Kind.SERIES,
                       main, year_of(a.get("startDate")), original, alts,
                       status="ended" if _ended(a) else "airing",
                       runtime_minutes=a.get("episodeLength"),
                       episode_count=a.get("episodeCount"),
                       external_ids=_ids(ext_id, body))

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        body = await self._anime(ext_id)
        ttl = TTL_ENDED if _ended((body.get("data") or {}).get("attributes")) else TTL_AIRING
        out: list[EpisodeRef] = []
        offset = 0
        while True:
            page = await self._get(f"/anime/{ext_id}/episodes",
                                   {"page[limit]": PAGE, "page[offset]": offset, "sort": "number"},
                                   ttl=ttl)
            rows = (page or {}).get("data") or []
            for d in rows:
                a = d.get("attributes") or {}
                title = a.get("canonicalTitle") or (a.get("titles") or {}).get("en_us")
                out.append(EpisodeRef(a.get("seasonNumber"), a.get("relativeNumber"),
                                      a.get("number"), title, a.get("airdate"), a.get("length")))
            offset += PAGE
            total = ((page or {}).get("meta") or {}).get("count")
            has_next = bool(((page or {}).get("links") or {}).get("next"))
            # Stop on the documented end markers; never loop past an empty page.
            if not rows or not has_next or (total is not None and offset >= total):
                break
        return out

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return _ids(ext_id, await self._anime(ext_id))

    async def test(self) -> None:
        await self._get("/anime/1", lane=INTERACTIVE, use_cache=False, wait_if_paused=False,
                        ttl=TTL_AIRING)


def _ids(ext_id: str, body: dict) -> dict[str, str]:
    out = {"kitsu": ext_id}
    for inc in body.get("included") or []:
        if inc.get("type") != "mappings":
            continue
        a = inc.get("attributes") or {}
        key = _SITES.get(a.get("externalSite") or "")
        if key and a.get("externalId") and key not in out:
            out[key] = str(a["externalId"])
    return out
