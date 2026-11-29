"""OMDb client (https://www.omdbapi.com/). Movies only. All calls go through the scheduler.

ext_id is "imdb/<tt id>", e.g. "imdb/tt1285016": OMDb's own key is the IMDb id, and the
prefix keeps it apart from the bare numeric ids other sources use. The key is sent as the
`apikey` query parameter (the scheduler leaves it out of cache keys and redacts it in logs).

OMDb answers most errors with HTTP 200 and `{"Response": "False", "Error": "..."}`, and is
remembered to send some of them with HTTP 401 ("Invalid API key!", "Request limit reached!");
both shapes give the same outcome. Such a body is never cached, except "not found" (cached
like any not-found answer, 24 hours).
The field names and error strings are from memory, not from the documentation pages; see
docs/providers.md ("OMDb").
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from mediamaster.sources.base import (
    Attribution,
    BadKey,
    Candidate,
    Category,
    DailyCapReached,
    Details,
    EpisodeRef,
    Kind,
    NoKey,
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
    TTL_NOT_FOUND,
    TTL_SEARCH,
    Scheduler,
    _utc_day,
)

_IMDB_ID = re.compile(r"^tt\d{7,10}$")
_YEAR = re.compile(r"^\s*(\d{4})\s*(?:[–—-]\s*(\d{4})?)?")
_MINUTES = re.compile(r"^\s*(\d+)\s*min", re.IGNORECASE)


# --- parsing helpers (pure; unit-tested) -------------------------------------------------


def clean(value: Any) -> Any:
    """OMDb writes "N/A" for a missing value; treat it (and empty text) as missing."""
    if isinstance(value, str):
        v = value.strip()
        return None if not v or v.upper() == "N/A" else v
    return value


def parse_year(value: Any) -> tuple[int | None, int | None]:
    """"2010" -> (2010, None); "2010–2013" -> (2010, 2013); "2010–" -> (2010, None)."""
    v = clean(value)
    m = _YEAR.match(v) if isinstance(v, str) else None
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2)) if m.group(2) else None


def parse_runtime(value: Any) -> int | None:
    v = clean(value)
    m = _MINUTES.match(v) if isinstance(v, str) else None
    return int(m.group(1)) if m else None


def parse_list(value: Any) -> list[str]:
    v = clean(value)
    if not isinstance(v, str):
        return []
    return [p for p in (clean(x) for x in v.split(",")) if p]


def parse_float(value: Any) -> float | None:
    v = clean(value)
    try:
        return float(str(v).replace(",", "")) if v is not None else None
    except ValueError:
        return None


def _released(value: Any) -> datetime | None:
    v = clean(value)
    if not isinstance(v, str):
        return None
    try:
        return datetime.strptime(v, "%d %b %Y").replace(tzinfo=UTC)
    except ValueError:
        return None


def is_error(body: Any) -> bool:
    return isinstance(body, dict) and str(body.get("Response", "")).lower() == "false"


def _is_not_found(message: str) -> bool:
    low = message.lower()
    return ("not found" in low or "incorrect imdb id" in low or "error getting data" in low
            or "too many results" in low)


def _ttl(body: Any, ok_ttl: float) -> float:
    if is_error(body):
        return TTL_NOT_FOUND if _is_not_found(str(body.get("Error") or "")) else 0.0
    return ok_ttl


def _search_ttl(body: Any) -> float:
    return _ttl(body, TTL_SEARCH)


def _details_ttl(body: Any) -> float:
    if is_error(body):
        return _ttl(body, 0.0)
    rel = _released((body or {}).get("Released"))
    released = rel is not None and rel <= datetime.now(UTC)
    return TTL_ENDED if released else TTL_AIRING


def parse_info(body: dict) -> dict[str, Any]:
    """Every field mediamaster reads from an OMDb title answer, "N/A" as None."""
    year, year_end = parse_year(body.get("Year"))
    ratings = []
    for r in body.get("Ratings") or []:
        if isinstance(r, dict) and clean(r.get("Source")) and clean(r.get("Value")):
            ratings.append({"source": clean(r["Source"]), "value": clean(r["Value"])})
    return {
        "title": clean(body.get("Title")) or "",
        "year": year,
        "year_end": year_end,
        "imdb_id": clean(body.get("imdbID")),
        "type": clean(body.get("Type")),
        "runtime_minutes": parse_runtime(body.get("Runtime")),
        "plot": clean(body.get("Plot")),
        "languages": parse_list(body.get("Language")),
        "countries": parse_list(body.get("Country")),
        "genres": parse_list(body.get("Genre")),
        "rated": clean(body.get("Rated")),
        "released": clean(body.get("Released")),
        "ratings": ratings,
        "imdb_rating": parse_float(body.get("imdbRating")),
    }


# --- the provider ---------------------------------------------------------------------------


class OmdbProvider:
    id = "omdb"
    categories = {Category.MOVIE}
    scheme = NumberingScheme.NONE
    requires = list(SOURCES["omdb"].requires)
    attribution: Attribution = SOURCES["omdb"].attribution  # type: ignore[assignment]

    def __init__(self, scheduler: Scheduler, key: Callable[[], str | None], base_url: str,
                 lane: int = BACKGROUND) -> None:
        self.s = scheduler
        self._key = key
        self.url = base_url.rstrip("/") + "/"
        self.lane = lane

    async def _get(self, params: dict, **kw) -> dict:
        key = self._key()
        if not key:
            raise NoKey(self.id, "OMDb needs a key. Add it under API keys.")
        try:
            body = await self.s.get_json(self.id, self.url, params={**params, "apikey": key},
                                         lane=kw.pop("lane", self.lane), **kw)
        except BadKey as exc:
            # OMDb is remembered to send its in-body errors with HTTP 401 too (from memory,
            # not live-verified): "Request limit reached!" is the daily limit, not a bad key.
            try:
                refused = json.loads(exc.body or "")
            except ValueError:
                refused = None
            if is_error(refused):
                self._fail(refused)
            raise
        if not isinstance(body, dict):
            raise SourceError(self.id, "OMDb sent something that is not valid data.")
        return body

    def _fail(self, body: dict) -> None:
        """Turn an in-body error into the error class the other clients use."""
        msg = str(body.get("Error") or "").strip()
        low = msg.lower()
        if _is_not_found(msg):
            raise NotFound(self.id, "OMDb has no entry for this.")
        if "limit" in low:
            # OMDb's own daily limit is used up. Mark the scheduler's daily cap as used for
            # today (UTC), so later calls stop at once and hit no network until midnight UTC.
            q = self.s.queue_now(self.id)
            now = self.s.clock.now()
            cap = q.sdef.daily_cap
            if cap is not None:
                q.cap_day, q.cap_count = _utc_day(now), max(q.cap_count, cap)
                self.s._persist(self.id, cap_day=q.cap_day, cap_count=q.cap_count)
            raise DailyCapReached(self.id, "OMDb says the daily request limit for this key is "
                                           "used up; mediamaster stops asking it until "
                                           "midnight UTC.")
        if "api key" in low or "apikey" in low or "unauthori" in low:
            raise BadKey(self.id, "OMDb did not accept the key.")
        raise SourceError(self.id, f"OMDb answered with an error ({msg or 'unknown'}).")

    @staticmethod
    def _imdb(ext_id: str) -> str:
        prefix, _, value = ext_id.partition("/")
        if prefix != "imdb" or not _IMDB_ID.match(value):
            raise ValueError(f"not an OMDb id: {ext_id!r}")
        return value

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        if kind != Kind.MOVIE:
            return []
        params: dict = {"s": title, "type": "movie"}
        if year:
            params["y"] = year
        body = await self._get(params, ttl=_search_ttl)
        if is_error(body):
            try:
                self._fail(body)
            except NotFound:
                return []
        out = []
        for r in body.get("Search") or []:
            imdb = clean(r.get("imdbID"))
            if not imdb or not _IMDB_ID.match(imdb):
                continue
            if clean(r.get("Type")) not in (None, "movie"):
                continue
            out.append(Candidate(self.id, f"imdb/{imdb}", Kind.MOVIE, clean(r.get("Title")) or "",
                                 parse_year(r.get("Year"))[0]))
        return out[:10]

    async def _title(self, ext_id: str, **kw) -> dict:
        body = await self._get({"i": self._imdb(ext_id), "plot": "short"},
                               ttl=kw.pop("ttl", _details_ttl), **kw)
        if is_error(body):
            self._fail(body)
        return body

    async def info(self, ext_id: str) -> dict[str, Any]:
        """All parsed fields (plot, genres, ratings …) for callers that want more than
        `Details`. Same request as `details`, so the second one is a cache hit."""
        return parse_info(await self._title(ext_id))

    async def details(self, ext_id: str) -> Details:
        body = await self._title(ext_id)
        i = parse_info(body)
        rel = _released(body.get("Released"))
        released = rel is not None and rel <= datetime.fromtimestamp(self.s.clock.now(), UTC)
        kind = Kind.SERIES if i["type"] == "series" else Kind.MOVIE
        return Details(self.id, ext_id, kind, i["title"], i["year"],
                       status="ended" if released else "unknown",
                       runtime_minutes=i["runtime_minutes"],
                       external_ids={"imdb": i["imdb_id"] or self._imdb(ext_id)},
                       certification=i["rated"])

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        return []  # movies only

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return {"imdb": self._imdb(ext_id)}

    async def test(self) -> None:
        body = await self._get({"i": "tt1285016", "plot": "short"}, lane=INTERACTIVE,
                               use_cache=False, wait_if_paused=False, ttl=_details_ttl)
        if is_error(body):
            try:
                self._fail(body)
            except NotFound:
                pass  # the key was accepted; the title just is not there
