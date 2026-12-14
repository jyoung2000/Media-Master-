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
    NotFound,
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


def _ttl(body: dict) -> float:
    if (not isinstance(body, dict) or not isinstance(body.get("_embedded"), dict)
            or not isinstance(body["_embedded"].get("episodes"), list)):
        return 0
    return TTL_ENDED if body.get("status") == "Ended" else TTL_AIRING


def _country(show: dict) -> list[str]:
    for key in ("network", "webChannel"):
        channel = show.get(key)
        country = channel.get("country") if isinstance(channel, dict) else None
        code = country.get("code") if isinstance(country, dict) else None
        if isinstance(code, str) and len(code) == 2 and code.isalpha():
            return [code.upper()]
    return []


def _year(show: dict) -> int | None:
    date = show.get("premiered")
    return year_of(date) if isinstance(date, str) and date.isascii() else None


def _positive(value) -> bool:
    return type(value) is int and value > 0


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
        # Anime uses the same upstream, queue, pause and cached JSON as TV.
        lane = kw.pop("lane", self.lane)
        kw.setdefault("wait_if_paused", lane != INTERACTIVE)
        return await self.s.get_json("tvmaze", self.base + path, params=params, lane=lane, **kw)

    def _accept(self, show: dict, year: int | None) -> bool:
        return True

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        title = " ".join(title.split())
        if kind == Kind.MOVIE or not title:
            return []
        body = await self._get("/search/shows", {"q": title},
                               ttl=lambda data: TTL_SEARCH if isinstance(data, list) else 0)
        if not isinstance(body, list):
            raise NotReachable(self.id, "TVmaze returned invalid search data.")
        out, seen = [], set()
        for r in body[:100]:
            show = r.get("show") if isinstance(r, dict) else None
            if not isinstance(show, dict):
                continue
            ident, name = show.get("id"), show.get("name")
            if (not _positive(ident) or ident > 2**31 - 1 or ident in seen
                    or not isinstance(name, str) or not name.strip() or not self._accept(show, year)):
                continue
            seen.add(ident)
            score = r.get("score")
            out.append(Candidate(self.id, str(ident), Kind.SERIES, name.strip(), _year(show),
                                 popularity=score if type(score) in (int, float) and 0 <= score <= 1 else None,
                                 countries=_country(show)))
        if year is not None:
            out.sort(key=lambda c: c.year != year)
        return out[:10]

    async def _show(self, ext_id: str) -> dict:
        if not (ext_id.isascii() and ext_id.isdigit() and len(ext_id) <= 10 and 0 < int(ext_id) <= 2**31 - 1):
            raise NotFound(self.id, "That TVmaze ID is not valid.")
        body = await self._get(f"/shows/{ext_id}", {"embed": "episodes"}, ttl=_ttl)
        if (not isinstance(body, dict) or not _positive(body.get("id")) or body["id"] != int(ext_id)
                or not isinstance(body.get("name"), str) or not body["name"].strip()):
            raise NotReachable(self.id, "TVmaze returned an invalid series entry.")
        embedded = body.get("_embedded")
        rows = embedded.get("episodes") if isinstance(embedded, dict) else None
        if not isinstance(rows, list) or len(rows) > 20000:
            raise NotReachable(self.id, "TVmaze returned an invalid episode list.")
        return body

    def _episodes(self, body: dict) -> list[EpisodeRef]:
        out, seen = [], set()
        for ep in body["_embedded"]["episodes"]:
            if not isinstance(ep, dict):
                raise NotReachable(self.id, "TVmaze returned an invalid episode.")
            season, number = ep.get("season"), ep.get("number")
            if number is None or (type(season) is int and season == 0):
                continue
            if (not _positive(season) or not _positive(number) or (season, number) in seen
                    or any(ep.get(k) is not None and not isinstance(ep[k], str) for k in ("name", "airdate"))):
                raise NotReachable(self.id, "TVmaze returned ambiguous episode data.")
            seen.add((season, number))
            runtime = ep.get("runtime")
            out.append(EpisodeRef(season, number, None, ep.get("name"), ep.get("airdate") or None,
                                  runtime if _positive(runtime) else None))
        out.sort(key=lambda e: (e.season, e.episode))
        return out

    async def series_metadata(self, ext_id: str) -> tuple[Details, list[EpisodeRef]]:
        """Build a consistent pair from one embedded response, even when its cache entry expires."""
        b = await self._show(ext_id)
        eps = self._episodes(b)
        runtime = b.get("runtime") or b.get("averageRuntime")
        details = Details(self.id, ext_id, Kind.SERIES, b["name"].strip(), _year(b),
                          status="ended" if b.get("status") == "Ended" else "airing",
                          runtime_minutes=runtime if _positive(runtime) else None, countries=_country(b),
                          episode_count=len(eps), season_count=len({e.season for e in eps}) or None,
                          external_ids=_ids(b))
        return details, eps

    async def details(self, ext_id: str) -> Details:
        return (await self.series_metadata(ext_id))[0]

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        return self._episodes(await self._show(ext_id))

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return _ids(await self._show(ext_id))

    async def test(self) -> None:
        await self._get("/shows/1", lane=INTERACTIVE, use_cache=False, wait_if_paused=False,
                        ttl=TTL_AIRING)


def _ids(show: dict) -> dict[str, str]:
    out = {"tvmaze": str(show.get("id"))}
    ext = show.get("externals") or {}
    if not isinstance(ext, dict):
        return out
    for src, dst in (("thetvdb", "tvdb"), ("imdb", "imdb"), ("tvrage", "tvrage")):
        if type(ext.get(src)) in (int, str) and ext[src]:
            out[dst] = str(ext[src])
    return out
