"""TMDB v3 client (https://developer.themoviedb.org/docs). All calls go through the scheduler.

ext_id is "movie/<id>" or "tv/<id>". Auth: a v3 API key is sent as `api_key`; a v4 read
access token (a JWT, starts with "eyJ") is sent as `Authorization: Bearer`.
"""

from __future__ import annotations

from collections.abc import Callable

from mediamaster.sources.base import (
    Attribution,
    Candidate,
    Category,
    Details,
    EpisodeRef,
    Kind,
    NoKey,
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

APPEND_MAX = 20  # TMDB: append_to_response takes at most 20 items


def _tv_ttl(body: dict) -> float:
    return TTL_ENDED if (body or {}).get("status") in ("Ended", "Canceled") else TTL_AIRING


def _movie_ttl(body: dict) -> float:
    return TTL_ENDED if (body or {}).get("status") == "Released" else TTL_AIRING


class TmdbProvider:
    id = "tmdb"
    categories = {Category.MOVIE, Category.TV, Category.ANIME}
    scheme = NumberingScheme.SEASONS
    requires = list(SOURCES["tmdb"].requires)
    attribution: Attribution = SOURCES["tmdb"].attribution  # type: ignore[assignment]

    def __init__(self, scheduler: Scheduler, key: Callable[[], str | None], base_url: str,
                 lane: int = BACKGROUND) -> None:
        self.s = scheduler
        self._key = key
        self.base = base_url.rstrip("/")
        self.lane = lane

    def _auth(self) -> tuple[dict, dict]:
        key = self._key()
        if not key:
            raise NoKey(self.id, "TMDB needs a key. Add it under API keys.")
        if key.startswith("eyJ"):
            return {}, {"Authorization": f"Bearer {key}"}
        return {"api_key": key}, {}

    async def _get(self, path: str, params: dict | None = None, **kw):
        auth_params, headers = self._auth()
        return await self.s.get_json(self.id, f"{self.base}{path}",
                                     params={**(params or {}), **auth_params},
                                     headers=headers, lane=kw.pop("lane", self.lane), **kw)

    @staticmethod
    def _split(ext_id: str) -> tuple[str, str]:
        kind, _, num = ext_id.partition("/")
        if kind not in ("movie", "tv") or not num.isdigit():
            raise ValueError(f"not a TMDB id: {ext_id!r}")
        return kind, num

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        if kind == Kind.MOVIE:
            params: dict = {"query": title, "include_adult": "false"}
            if year:
                params["year"] = year
            body = await self._get("/search/movie", params, ttl=TTL_SEARCH)
            return [Candidate(self.id, f"movie/{r['id']}", Kind.MOVIE, r.get("title") or "",
                              year_of(r.get("release_date")), r.get("original_title"),
                              popularity=r.get("popularity"))
                    for r in (body or {}).get("results", [])[:10]]
        params = {"query": title, "include_adult": "false"}
        if year:
            params["first_air_date_year"] = year
        body = await self._get("/search/tv", params, ttl=TTL_SEARCH)
        return [Candidate(self.id, f"tv/{r['id']}", Kind.SERIES, r.get("name") or "",
                          year_of(r.get("first_air_date")), r.get("original_name"),
                          popularity=r.get("popularity"),
                          countries=list(r.get("origin_country") or []))
                for r in (body or {}).get("results", [])[:10]]

    async def _details_raw(self, ext_id: str) -> dict:
        kind, num = self._split(ext_id)
        # Ratings ride on the same call (§5.7 rule 9: fewest calls) for the kids-rated
        # routing predicate (§6.3).
        extra = "release_dates" if kind == "movie" else "content_ratings"
        return await self._get(f"/{kind}/{num}",
                               {"append_to_response": f"external_ids,alternative_titles,{extra}"},
                               ttl=_tv_ttl if kind == "tv" else _movie_ttl)

    async def details(self, ext_id: str) -> Details:
        kind, _ = self._split(ext_id)
        b = await self._details_raw(ext_id)
        alts = (b.get("alternative_titles") or {})
        alt_list = alts.get("titles") or alts.get("results") or []
        if kind == "movie":
            return Details(self.id, ext_id, Kind.MOVIE, b.get("title") or "",
                           year_of(b.get("release_date")), b.get("original_title"),
                           [a.get("title") for a in alt_list if a.get("title")],
                           status="ended" if b.get("status") == "Released" else "unknown",
                           runtime_minutes=b.get("runtime"),
                           external_ids=_ids(b, b.get("external_ids") or {}),
                           certification=_us_movie_rating(b),
                           collection=(b.get("belongs_to_collection") or {}).get("name"))
        status = b.get("status")
        return Details(self.id, ext_id, Kind.SERIES, b.get("name") or "",
                       year_of(b.get("first_air_date")), b.get("original_name"),
                       [a.get("title") for a in alt_list if a.get("title")],
                       status="ended" if status in ("Ended", "Canceled") else "airing",
                       runtime_minutes=(b.get("episode_run_time") or [None])[0],
                       countries=list(b.get("origin_country") or []),
                       episode_count=b.get("number_of_episodes"),
                       season_count=b.get("number_of_seasons"),
                       external_ids=_ids(b, b.get("external_ids") or {}),
                       certification=_us_tv_rating(b))

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        kind, num = self._split(ext_id)
        if kind != "tv":
            return []
        b = await self._details_raw(ext_id)
        ttl = _tv_ttl(b)
        seasons = sorted(s["season_number"] for s in b.get("seasons") or []
                         if s.get("season_number") is not None)
        out: list[EpisodeRef] = []
        # Fewest calls (§5.7 rule 9): seasons appended to the details call, 20 per request.
        for i in range(0, len(seasons), APPEND_MAX):
            chunk = seasons[i:i + APPEND_MAX]
            page = await self._get(f"/tv/{num}",
                                   {"append_to_response": ",".join(f"season/{n}" for n in chunk)},
                                   ttl=ttl)
            for n in chunk:
                for e in (page.get(f"season/{n}") or {}).get("episodes") or []:
                    out.append(EpisodeRef(e.get("season_number", n), e.get("episode_number"),
                                          None, e.get("name"), e.get("air_date"),
                                          e.get("runtime")))
        return out

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return (await self.details(ext_id)).external_ids

    async def find(self, source: str, value: str, kind: Kind) -> list[str]:
        """TMDB ids for an IMDb or TVDB id in a file name (SPEC §4.8 evidence 1)."""
        ext_source = {"imdb": "imdb_id", "tvdb": "tvdb_id"}.get(source)
        if ext_source is None:
            return []
        body = await self._get(f"/find/{value}", {"external_source": ext_source}, ttl=TTL_ENDED)
        key = "movie_results" if kind == Kind.MOVIE else "tv_results"
        prefix = "movie" if kind == Kind.MOVIE else "tv"
        return [f"{prefix}/{r['id']}" for r in (body or {}).get(key, []) if r.get("id")]

    async def test(self) -> None:
        await self._get("/configuration", lane=INTERACTIVE, use_cache=False,
                        wait_if_paused=False, ttl=TTL_AIRING)


def _ids(body: dict, ext: dict) -> dict[str, str]:
    out = {"tmdb": str(body.get("id"))}
    for src, dst in (("imdb_id", "imdb"), ("tvdb_id", "tvdb"), ("wikidata_id", "wikidata")):
        v = ext.get(src) or body.get(src)
        if v:
            out[dst] = str(v)
    return out


def _us_movie_rating(body: dict) -> str | None:
    for country in (body.get("release_dates") or {}).get("results") or []:
        if country.get("iso_3166_1") == "US":
            for rel in country.get("release_dates") or []:
                if rel.get("certification"):
                    return str(rel["certification"])
    return None


def _us_tv_rating(body: dict) -> str | None:
    for r in (body.get("content_ratings") or {}).get("results") or []:
        if r.get("iso_3166_1") == "US" and r.get("rating"):
            return str(r["rating"])
    return None
