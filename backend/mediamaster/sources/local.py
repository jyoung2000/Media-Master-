"""Local anime dataset as a provider (SPEC §5.3 "Local dataset"): zero network calls.

Used by review searches and "choose" in the UI. Identification of anime groups goes
through mediamaster.anime.resolve, which also does the season mapping.
ext_id: "anidb/<id>", else "anilist/<id>", "mal/<id>", "kitsu/<id>".
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from sqlalchemy.orm import Session

from mediamaster.anime.mapping import AnimeDB, Entry
from mediamaster.organize.normalize import similarity
from mediamaster.sources.base import (
    Attribution,
    Candidate,
    Category,
    Details,
    EpisodeRef,
    Kind,
    NotFound,
    NumberingScheme,
)
from mediamaster.sources.catalogue import SOURCES


def _kind(e: Entry) -> Kind:
    return Kind.MOVIE if e.type == "MOVIE" else Kind.SERIES


class LocalAnimeProvider:
    id = "local"
    categories = {Category.ANIME}
    scheme = NumberingScheme.ENTRIES
    requires: list = []
    attribution: Attribution = SOURCES["local"].attribution  # type: ignore[assignment]

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self.sf = session_factory

    def _search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        with self.sf() as db:
            adb = AnimeDB(db)
            out = []
            for e, _main in adb.lookup(title):
                if not e.has_ids:
                    continue
                alts = adb.titles(e.id)[:20]
                out.append(Candidate(self.id, e.ext_id, _kind(e), e.title, e.year, None, alts))
        out.sort(key=lambda c: (c.kind != kind, -(similarity(title, [c.title]) * 100),
                                abs((c.year or 0) - (year or c.year or 0))))
        return out[:10]

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]:
        return await asyncio.to_thread(self._search, title, year, kind)

    def _entry(self, ext_id: str) -> tuple[Entry, list[str]]:
        with self.sf() as db:
            adb = AnimeDB(db)
            e = adb.by_ext_id(ext_id)
            if e is None:
                raise NotFound(self.id, "The local anime dataset has no entry for this.")
            return e, adb.titles(e.id)[:20]

    async def details(self, ext_id: str) -> Details:
        e, alts = await asyncio.to_thread(self._entry, ext_id)
        return Details(self.id, ext_id, _kind(e), e.title, e.year, None, alts,
                       status="ended" if e.status == "FINISHED" else "airing",
                       episode_count=e.episodes, external_ids=e.ids())

    async def episodes(self, ext_id: str) -> list[EpisodeRef]:
        """Numbered episodes only: the dataset has no episode titles (SPEC §5.3)."""
        e, _ = await asyncio.to_thread(self._entry, ext_id)
        return [EpisodeRef(1, n, n, None, None) for n in range(1, (e.episodes or 0) + 1)]

    async def external_ids(self, ext_id: str) -> dict[str, str]:
        e, _ = await asyncio.to_thread(self._entry, ext_id)
        return e.ids()

    async def test(self) -> None:  # registry.run_test answers for "local" without this
        return None
