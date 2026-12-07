"""MovieMeter's official movie API. The operator supplies their registered key."""
from __future__ import annotations

import re
from collections.abc import Callable

from mediamaster.sources.base import Candidate, Details, EpisodeRef, Kind, NoKey, NotFound, NotReachable
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.scheduler import BACKGROUND, INTERACTIVE, TTL_ENDED, TTL_SEARCH, Scheduler


class MovieMeterProvider:
    id = "moviemeter"
    categories = SOURCES[id].categories
    scheme = SOURCES[id].scheme
    requires = SOURCES[id].requires
    attribution = SOURCES[id].attribution

    def __init__(self, scheduler: Scheduler, key: Callable[[], str | None],
                 base_url: str, lane: int = BACKGROUND) -> None:
        self.scheduler, self.key, self.base, self.lane = scheduler, key, base_url.rstrip("/"), lane

    async def _get(self, ident: str, title: str | None = None, *, test: bool = False):
        key = self.key()
        if not key:
            raise NoKey(self.id, "Add your MovieMeter API key in Settings first.")
        params = {"api_key": key}
        if title is not None:
            params["q"] = title
        return await self.scheduler.get_json(
            self.id, f"{self.base}/film/{ident}", params=params,
            ttl=TTL_SEARCH if title is not None else TTL_ENDED,
            lane=INTERACTIVE if test else self.lane, wait_if_paused=not test and self.lane != INTERACTIVE,
            use_cache=not test, store=not test,
        )

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        if kind != Kind.MOVIE or not title.strip():
            return []
        try:
            rows = await self._get("", title)
        except NotFound:
            return []
        if not isinstance(rows, list):
            raise NotReachable(self.id, "MovieMeter returned unexpected search data.")
        out = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("title"), str):
                continue
            ident = str(row.get("id", ""))
            release = _integer(row.get("year"))
            if re.fullmatch(r"[1-9][0-9]*", ident) and (year is None or release in (None, year)):
                out.append(Candidate(self.id, ident, kind, row["title"], release, alt_titles=_aliases(row)))
            if len(out) >= 20:
                break
        return out

    async def details(self, ext_id: str) -> Details:
        if not re.fullmatch(r"(?:[1-9][0-9]*|tt[0-9]+)", ext_id):
            raise NotFound(self.id, "That MovieMeter ID is not valid.")
        row = await self._get(ext_id)
        if not isinstance(row, dict) or not isinstance(row.get("title"), str):
            raise NotReachable(self.id, "MovieMeter returned unexpected movie data.")
        imdb = row.get("imdb")
        real_id = str(row.get("id", ext_id))
        return Details(self.id, real_id, Kind.MOVIE, row["title"], _integer(row.get("year")),
                       alt_titles=_aliases(row), runtime_minutes=_integer(row.get("duration")),
                       external_ids={"imdb": imdb} if isinstance(imdb, str) and re.fullmatch(r"tt[0-9]+", imdb) else {})

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        return (await self.details(ext_id)).external_ids

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        return []

    async def test(self) -> None:
        row = await self._get("5208", test=True)
        if not isinstance(row, dict) or not isinstance(row.get("title"), str):
            raise NotReachable(self.id, "MovieMeter returned unexpected movie data.")


def _aliases(row: dict) -> list[str]:
    alt = row.get("alternative_title")
    return [alt] if isinstance(alt, str) and alt and alt != row.get("title") else []


def _integer(value) -> int | None:
    return int(value) if type(value) is int or (isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value)) else None
