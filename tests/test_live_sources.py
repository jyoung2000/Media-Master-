"""Opt-in live smoke tests, one per source (SPEC §14). Skipped unless MEDIAMASTER_LIVE=1.

Run: MEDIAMASTER_LIVE=1 [TMDB_API_KEY=...] uv run pytest tests/test_live_sources.py -v
They go through the real scheduler (real clock, mediamaster rates) and make a handful of
requests each. They also confirm the response shapes the synthetic fixtures assume.
"""

import asyncio
import os

import pytest

from mediamaster.sources.base import Kind
from mediamaster.sources.kitsu import KitsuProvider
from mediamaster.sources.scheduler import Scheduler
from mediamaster.sources.tmdb import TmdbProvider
from mediamaster.sources.tvmaze import TvmazeProvider
from sources_util import BASES, session_factory

pytestmark = pytest.mark.skipif(os.environ.get("MEDIAMASTER_LIVE") != "1",
                                reason="live smoke tests need MEDIAMASTER_LIVE=1")


def sched(tmp_path):
    return Scheduler(session_factory(tmp_path / "live.sqlite"))


def test_live_tmdb(tmp_path):
    key = os.environ.get("TMDB_API_KEY")
    if not key:
        pytest.skip("TMDB_API_KEY not set")
    s = sched(tmp_path)
    p = TmdbProvider(s, lambda: key, BASES["tmdb"])

    async def go():
        try:
            res = await p.search("The Matrix", 1999, Kind.MOVIE)
            d = await p.details(res[0].ext_id)
            tv = await p.search("Breaking Bad", None, Kind.SERIES)
            eps = await p.episodes(tv[0].ext_id)
            return res, d, eps
        finally:
            await s.close()

    res, d, eps = asyncio.run(go())
    assert res[0].ext_id == "movie/603" and d.external_ids.get("imdb") == "tt0133093"
    assert len(eps) >= 62


def test_live_tvmaze(tmp_path):
    s = sched(tmp_path)
    p = TvmazeProvider(s, BASES["tvmaze"])

    async def go():
        try:
            res = await p.search("Breaking Bad", None, Kind.SERIES)
            return res, await p.episodes(res[0].ext_id), await p.external_ids(res[0].ext_id)
        finally:
            await s.close()

    res, eps, ids = asyncio.run(go())
    assert res[0].ext_id == "169" and len(eps) >= 62 and ids.get("tvdb") == "81189"


def test_live_kitsu(tmp_path):
    s = sched(tmp_path)
    p = KitsuProvider(s, BASES["kitsu"])

    async def go():
        try:
            res = await p.search("Cowboy Bebop", 1998, Kind.SERIES)
            return res, await p.details("1"), await p.episodes("1")
        finally:
            await s.close()

    res, d, eps = asyncio.run(go())
    assert any(c.ext_id == "1" for c in res) and d.external_ids.get("mal") == "1"
    assert len(eps) == 26
