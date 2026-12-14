"""MyAnimeList through Jikan v4 (https://docs.api.jikan.moe/). Unofficial; no key.

ext_id is the MyAnimeList anime id. Details come from `/anime/{id}/full` (which carries
the `external` links used for cross-IDs), episodes from `/anime/{id}/episodes?page=N`
until `pagination.has_next_page` is false. Jikan scrapes MyAnimeList, so outages and
`429` are normal; the scheduler pauses and backs off.
"""

from __future__ import annotations

import re

from mediamaster.sources.base import (
    Attribution,
    Candidate,
    Category,
    Details,
    EpisodeRef,
    Kind,
    NumberingScheme,
    NotReachable,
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

MAX_PAGES = 100  # 100 episodes per page: 10,000 episodes, far beyond any series
_LINKS = (
    ("anidb", re.compile(r"anidb\.net/(?:anime/|perl-bin/animedb\.pl\?.*\baid=)(\d+)")),
    ("anilist", re.compile(r"anilist\.co/anime/(\d+)")),
    ("kitsu", re.compile(r"kitsu\.(?:io|app)/anime/(\d+)")),
    ("tvdb", re.compile(r"thetvdb\.com/.*\bid=(\d+)")),
    ("imdb", re.compile(r"imdb\.com/title/(tt\d+)")),
)


def _ended(d: dict | None) -> bool:
    return (d or {}).get("status") == "Finished Airing"


def _full_ttl(body) -> float:
    return TTL_ENDED if _ended((body or {}).get("data")) else TTL_AIRING


def _minutes(text: str | None) -> int | None:
    if not text:
        return None
    h = re.search(r"(\d+)\s*hr", text)
    m = re.search(r"(\d+)\s*min", text)
    if not h and not m:
        return None
    return (int(h.group(1)) * 60 if h else 0) + (int(m.group(1)) if m else 0)


def _year(d: dict) -> int | None:
    if d.get("year"):
        return int(d["year"])
    aired = d.get("aired") or {}
    y = ((aired.get("prop") or {}).get("from") or {}).get("year")
    return int(y) if y else year_of(aired.get("from"))


def _titles(d: dict) -> tuple[str, str | None, list[str]]:
    main = d.get("title_english") or d.get("title") or ""
    original = d.get("title_japanese")
    alts: list[str] = []
    cands = [d.get("title"), d.get("title_english"), d.get("title_japanese")]
    cands += [t.get("title") for t in d.get("titles") or []]
    cands += list(d.get("title_synonyms") or [])
    for v in cands:
        if v and v != main and v not in alts:
            alts.append(v)
    return main, original, alts


def _kind(d: dict) -> Kind:
    return Kind.MOVIE if d.get("type") == "Movie" else Kind.SERIES


def _ids(ext_id: str, d: dict) -> dict[str, str]:
    out = {"mal": ext_id}
    for link in d.get("external") or []:
        url = link.get("url") or ""
        for key, rx in _LINKS:
            m = rx.search(url)
            if m and key not in out:
                out[key] = m.group(1)
    return out


class JikanProvider:
    id = "jikan"
    categories = {Category.ANIME}
    scheme = NumberingScheme.ENTRIES
    requires: list = []
    attribution: Attribution = SOURCES["jikan"].attribution  # type: ignore[assignment]

    def __init__(self, scheduler: Scheduler, base_url: str, lane: int = BACKGROUND) -> None:
        self.s = scheduler
        self.base = base_url.rstrip("/")
        self.lane = lane

    async def _get(self, path: str, params: dict | None = None, **kw):
        lane = kw.pop("lane", self.lane)
        kw.setdefault("wait_if_paused", lane != INTERACTIVE)
        body = await self.s.get_json(self.id, f"{self.base}{path}", params=params, lane=lane, **kw)
        if not isinstance(body, dict) or "data" not in body:
            raise NotReachable(self.id, "Jikan returned an invalid response.")
        return body

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        body = await self._get("/anime", {"q": title, "limit": 10}, ttl=TTL_SEARCH)
        out = []
        if not isinstance(body["data"], list):
            raise NotReachable(self.id, "Jikan returned invalid search results.")
        for d in body["data"]:
            if not isinstance(d, dict) or type(d.get("mal_id")) is not int or d["mal_id"] <= 0:
                continue
            main, original, alts = _titles(d)
            if not isinstance(main, str) or not main.strip():
                continue
            out.append(Candidate(self.id, str(d["mal_id"]), _kind(d), main, _year(d),
                                 original, alts, popularity=d.get("members")))
        return out

    async def _full(self, ext_id: str) -> dict:
        if not ext_id.isdigit():
            raise ValueError(f"not a MyAnimeList id: {ext_id!r}")
        body = await self._get(f"/anime/{ext_id}/full", ttl=_full_ttl)
        data = body["data"]
        if not isinstance(data, dict) or str(data.get("mal_id")) != ext_id:
            raise NotReachable(self.id, "Jikan returned a different or invalid entry.")
        return data

    async def details(self, ext_id: str) -> Details:
        d = await self._full(ext_id)
        main, original, alts = _titles(d)
        return Details(self.id, ext_id, _kind(d), main, _year(d), original, alts,
                       status="ended" if _ended(d) else "airing",
                       runtime_minutes=_minutes(d.get("duration")),
                       episode_count=d.get("episodes"), external_ids=_ids(ext_id, d))

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        d = await self._full(ext_id)
        ttl = TTL_ENDED if _ended(d) else TTL_AIRING
        out: list[EpisodeRef] = []
        seen = set()
        for page in range(1, MAX_PAGES + 1):
            body = await self._get(f"/anime/{ext_id}/episodes", {"page": page}, ttl=ttl)
            rows = body["data"]
            if not isinstance(rows, list) or not isinstance(body.get("pagination", {}), dict):
                raise NotReachable(self.id, "Jikan returned an invalid episode page.")
            for e in rows:
                n = e.get("mal_id") if isinstance(e, dict) else None
                if type(n) is not int or n < 1 or n in seen:
                    raise NotReachable(self.id, "Jikan returned ambiguous episode numbers.")
                seen.add(n)
                aired = e.get("aired")
                if aired is not None and not isinstance(aired, str):
                    raise NotReachable(self.id, "Jikan returned an invalid air date.")
                out.append(EpisodeRef(1, n, n, e.get("title") or e.get("title_romanji"),
                                      aired[:10] if aired else None))
            # Stop on the documented end marker; never loop past an empty page.
            if not rows or not ((body or {}).get("pagination") or {}).get("has_next_page"):
                break
        else:
            raise NotReachable(self.id, "Jikan returned too many pages to verify the episode list.")
        return out

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return _ids(ext_id, await self._full(ext_id))

    async def test(self) -> None:
        await self._get("/anime/1", lane=INTERACTIVE, use_cache=False, wait_if_paused=False,
                        ttl=TTL_AIRING)
