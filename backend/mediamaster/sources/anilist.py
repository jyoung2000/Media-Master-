"""AniList client (GraphQL, https://docs.anilist.co/). No key for public data.

ext_id is the AniList media id. Every request is a POST of {"query", "variables"} through
the scheduler. AniList has no episode titles, so `episodes()` returns numbered entries
only (SPEC §5.7: "episode titles are not taken from it"). `details_many()` fetches up to
50 series per request (the documented maximum `perPage` of a root Page query).
"""

from __future__ import annotations

from mediamaster.sources.base import (
    Attribution,
    Candidate,
    Category,
    Details,
    EpisodeRef,
    Kind,
    NotFound,
    NumberingScheme,
    SourceError,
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

BATCH = 50  # docs.anilist.co Query Reference: root Page perPage maximum is 50

_FIELDS = """
  id idMal format status episodes duration countryOfOrigin popularity synonyms
  title { romaji english native }
  startDate { year }
"""

SEARCH_QUERY = ("query ($search: String) { Page(page: 1, perPage: 10) { "
                "media(search: $search, type: ANIME) {" + _FIELDS + "} } }")
MEDIA_QUERY = "query ($id: Int) { Media(id: $id, type: ANIME) {" + _FIELDS + "} }"
MANY_QUERY = ("query ($ids: [Int]) { Page(page: 1, perPage: 50) { "
              "media(id_in: $ids, type: ANIME) {" + _FIELDS + "} } }")
TEST_QUERY = "query { Media(id: 1, type: ANIME) { id } }"

_ENDED = {"FINISHED", "CANCELLED"}


def _ended(m: dict | None) -> bool:
    return (m or {}).get("status") in _ENDED


def _media_ttl(body) -> float:
    m = (((body or {}).get("data") or {}).get("Media")) or {}
    return TTL_ENDED if _ended(m) else TTL_AIRING


def _many_ttl(body) -> float:
    rows = ((((body or {}).get("data") or {}).get("Page") or {}).get("media")) or []
    return TTL_ENDED if rows and all(_ended(m) for m in rows) else TTL_AIRING


def _titles(m: dict) -> tuple[str, str | None, list[str]]:
    t = m.get("title") or {}
    main = t.get("english") or t.get("romaji") or t.get("native") or ""
    original = t.get("native")
    alts: list[str] = []
    for v in [t.get("romaji"), t.get("english"), t.get("native"), *(m.get("synonyms") or [])]:
        if v and v != main and v not in alts:
            alts.append(v)
    return main, original, alts


def _kind(m: dict) -> Kind:
    return Kind.MOVIE if m.get("format") == "MOVIE" else Kind.SERIES


def _ids(m: dict) -> dict[str, str]:
    out = {"anilist": str(m.get("id"))}
    if m.get("idMal"):
        out["mal"] = str(m["idMal"])
    return out


class AniListProvider:
    id = "anilist"
    categories = {Category.ANIME}
    scheme = NumberingScheme.ENTRIES
    requires: list = []
    attribution: Attribution = SOURCES["anilist"].attribution  # type: ignore[assignment]

    def __init__(self, scheduler: Scheduler, base_url: str, lane: int = BACKGROUND) -> None:
        self.s = scheduler
        self.base = base_url.rstrip("/")
        self.lane = lane

    async def _query(self, query: str, variables: dict, **kw) -> dict:
        body = await self.s.get_json(self.id, self.base + "/", method="POST",
                                     json_body={"query": query, "variables": variables},
                                     headers={"Content-Type": "application/json"},
                                     lane=kw.pop("lane", self.lane), **kw)
        if (body or {}).get("errors") and not (body or {}).get("data"):
            msg = ((body["errors"][0] or {}).get("message") or "an error").rstrip(".")
            raise SourceError(self.id, f"AniList answered with {msg}.")
        return body or {}

    @staticmethod
    def _check(ext_id: str) -> int:
        if not ext_id.isdigit():
            raise ValueError(f"not an AniList id: {ext_id!r}")
        return int(ext_id)

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        body = await self._query(SEARCH_QUERY, {"search": title}, ttl=TTL_SEARCH)
        out = []
        for m in ((body.get("data") or {}).get("Page") or {}).get("media") or []:
            main, original, alts = _titles(m)
            out.append(Candidate(self.id, str(m.get("id")), _kind(m), main,
                                 (m.get("startDate") or {}).get("year"), original, alts,
                                 popularity=m.get("popularity"),
                                 countries=[m["countryOfOrigin"]] if m.get("countryOfOrigin")
                                 else []))
        return out

    async def _media(self, ext_id: str) -> dict:
        body = await self._query(MEDIA_QUERY, {"id": self._check(ext_id)}, ttl=_media_ttl)
        m = (body.get("data") or {}).get("Media")
        if not m:
            raise NotFound(self.id, "AniList has no entry for this.")
        return m

    def _details(self, m: dict) -> Details:
        main, original, alts = _titles(m)
        return Details(self.id, str(m.get("id")), _kind(m), main,
                       (m.get("startDate") or {}).get("year"), original, alts,
                       status="ended" if _ended(m) else "airing",
                       runtime_minutes=m.get("duration"),
                       countries=[m["countryOfOrigin"]] if m.get("countryOfOrigin") else [],
                       episode_count=m.get("episodes"), external_ids=_ids(m))

    async def details(self, ext_id: str) -> Details:
        return self._details(await self._media(ext_id))

    async def details_many(self, ids: list[str]) -> dict[str, Details]:
        """Up to 50 series per request (SPEC §5.7 "1 per 50 series"). Missing ids are left
        out of the result."""
        nums = sorted({self._check(i) for i in ids})
        out: dict[str, Details] = {}
        for i in range(0, len(nums), BATCH):
            chunk = nums[i:i + BATCH]
            body = await self._query(MANY_QUERY, {"ids": chunk}, ttl=_many_ttl)
            for m in ((body.get("data") or {}).get("Page") or {}).get("media") or []:
                out[str(m.get("id"))] = self._details(m)
        return out

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        m = await self._media(ext_id)
        n = m.get("episodes") or 0
        return [EpisodeRef(1, i, i, None, None) for i in range(1, n + 1)]

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return _ids(await self._media(ext_id))

    async def test(self) -> None:
        await self._query(TEST_QUERY, {}, lane=INTERACTIVE, use_cache=False,
                          wait_if_paused=False, ttl=TTL_AIRING)
