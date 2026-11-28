"""TVDB v4 client (https://thetvdb.github.io/v4-api/). Needs the user's own project key.

ext_id is the TVDB series id. `POST /login` with {"apikey", "pin"?} returns `data.token`
(documented as valid for one month), sent as `Authorization: Bearer`. The token is kept
in memory only, never cached or stored. A data call refused with 401 drops the token and
logs in again, once. Episodes come from `/series/{id}/episodes/default?page=N` (pages
start at 0) until `links.next` is empty.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable

from mediamaster.sources.base import (
    Attribution,
    BadKey,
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

MAX_PAGES = 200
_REMOTE = {"IMDB": "imdb", "TheMovieDB.com": "tmdb", "TheMovieDB": "tmdb"}


def _ended(d: dict | None) -> bool:
    return ((d or {}).get("status") or {}).get("name") == "Ended"


def _series_ttl(body) -> float:
    return TTL_ENDED if _ended((body or {}).get("data")) else TTL_AIRING


def _ids(ext_id: str, d: dict) -> dict[str, str]:
    out = {"tvdb": ext_id}
    for r in d.get("remoteIds") or []:
        key = _REMOTE.get(r.get("sourceName") or "")
        if key and r.get("id") and key not in out:
            out[key] = str(r["id"])
    return out


class TvdbProvider:
    id = "tvdb"
    categories = {Category.TV, Category.ANIME}
    scheme = NumberingScheme.SEASONS
    requires = list(SOURCES["tvdb"].requires)
    attribution: Attribution = SOURCES["tvdb"].attribution  # type: ignore[assignment]

    # Bearer tokens by sha256(key|pin). Memory only: a restart logs in again.
    _tokens: dict[str, str] = {}

    def __init__(self, scheduler: Scheduler, creds: Callable[[], dict], base_url: str,
                 lane: int = BACKGROUND) -> None:
        """`creds` returns {"api_key", "pin"?} from `get_credentials(db, "tvdb")`."""
        self.s = scheduler
        self._creds = creds
        self.base = base_url.rstrip("/")
        self.lane = lane

    def _key(self) -> tuple[str, dict]:
        c = self._creds() or {}
        key = c.get("api_key")
        if not key:
            raise NoKey(self.id, "TVDB needs a key. Add it under API keys.")
        body = {"apikey": key}
        if c.get("pin"):
            body["pin"] = c["pin"]
        return hashlib.sha256(f"{key}|{c.get('pin') or ''}".encode()).hexdigest(), body

    async def _token(self, lane: int, refresh: bool = False) -> str:
        slot, body = self._key()
        if refresh:
            self._tokens.pop(slot, None)
        tok = self._tokens.get(slot)
        if tok:
            return tok
        res = await self.s.get_json(self.id, f"{self.base}/login", method="POST",
                                    json_body=body, store=False, use_cache=False, lane=lane,
                                    wait_if_paused=lane != INTERACTIVE)
        tok = ((res or {}).get("data") or {}).get("token")
        if not tok:
            raise BadKey(self.id, "TVDB did not accept the key.")
        self._tokens[slot] = tok
        return tok

    async def _get(self, path: str, params: dict | None = None, **kw):
        lane = kw.pop("lane", self.lane)
        for attempt in (0, 1):
            tok = await self._token(lane, refresh=attempt == 1)
            try:
                return await self.s.get_json(self.id, f"{self.base}{path}", params=params,
                                             headers={"Authorization": f"Bearer {tok}"},
                                             lane=lane, **kw)
            except BadKey:
                if attempt == 1:
                    raise
        raise AssertionError("unreachable")  # pragma: no cover

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        if kind == Kind.MOVIE:
            return []
        params: dict = {"query": title, "type": "series"}
        if year:
            params["year"] = year
        body = await self._get("/search", params, ttl=TTL_SEARCH)
        out = []
        for r in ((body or {}).get("data") or [])[:10]:
            tid = r.get("tvdb_id") or str(r.get("id") or "").removeprefix("series-")
            trans = r.get("translations") or {}
            main = trans.get("eng") or r.get("name") or ""
            alts = [a for a in [r.get("name"), *(r.get("aliases") or [])] if a and a != main]
            y = r.get("year")
            out.append(Candidate(self.id, str(tid), Kind.SERIES, main,
                                 int(y) if str(y or "").isdigit() else
                                 year_of(r.get("first_air_time")),
                                 r.get("name") if r.get("name") != main else None, alts))
        return out

    async def _series(self, ext_id: str) -> dict:
        if not ext_id.isdigit():
            raise ValueError(f"not a TVDB id: {ext_id!r}")
        body = await self._get(f"/series/{ext_id}/extended", ttl=_series_ttl)
        return (body or {}).get("data") or {}

    async def details(self, ext_id: str) -> Details:
        d = await self._series(ext_id)
        alts = [a.get("name") for a in d.get("aliases") or [] if a.get("name")]
        seasons = {s.get("number") for s in d.get("seasons") or []
                   if ((s.get("type") or {}).get("type") in (None, "official"))
                   and (s.get("number") or 0) > 0}
        return Details(self.id, ext_id, Kind.SERIES, d.get("name") or "",
                       year_of(d.get("firstAired")) or (int(d["year"]) if str(
                           d.get("year") or "").isdigit() else None),
                       None, alts, status="ended" if _ended(d) else "airing",
                       runtime_minutes=d.get("averageRuntime"),
                       season_count=len(seasons) or None,
                       external_ids=_ids(ext_id, d))

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        d = await self._series(ext_id)
        ttl = TTL_ENDED if _ended(d) else TTL_AIRING
        out: list[EpisodeRef] = []
        for page in range(MAX_PAGES):
            body = await self._get(f"/series/{ext_id}/episodes/default", {"page": page},
                                   ttl=ttl)
            rows = (((body or {}).get("data") or {}).get("episodes")) or []
            for e in rows:
                out.append(EpisodeRef(e.get("seasonNumber"), e.get("number"),
                                      e.get("absoluteNumber") or None, e.get("name"),
                                      e.get("aired"), e.get("runtime")))
            # Stop on the documented end marker; never loop past an empty page.
            if not rows or not ((body or {}).get("links") or {}).get("next"):
                break
        return out

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return _ids(ext_id, await self._series(ext_id))

    async def test(self) -> None:
        """A fresh login: proves the key (and PIN) are accepted."""
        await self._token(INTERACTIVE, refresh=True)
