"""Opt-in live smoke tests, one per source (SPEC §14). Skipped unless MEDIAMASTER_LIVE=1.

Run: MEDIAMASTER_LIVE=1 [TMDB_API_KEY=...] [TVDB_API_KEY=... TVDB_PIN=...]
[ANIDB_CLIENT=... ANIDB_CLIENTVER=...] [OMDB_API_KEY=...] uv run pytest tests/test_live_sources.py -v
They go through the real scheduler (real clock, mediamaster rates) and make a handful of
requests each. They also confirm the response shapes the synthetic fixtures assume.
"""

import asyncio
import os

import pytest

from mediamaster.sources.anidb import AniDBProvider
from mediamaster.sources.anilist import AniListProvider
from mediamaster.config import Settings
from mediamaster.sources.base import Kind
from mediamaster.sources.jikan import JikanProvider
from mediamaster.sources.kitsu import KitsuProvider
from mediamaster.sources.omdb import OmdbProvider
from mediamaster.sources.scheduler import Scheduler
from mediamaster.sources.tmdb import TmdbProvider
from mediamaster.sources.tvdb import TvdbProvider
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


def test_live_anime_preview(tmp_path):
    from mediamaster.sources.anime_scraper import AnimeScraperProvider

    s = sched(tmp_path)
    p = AnimeScraperProvider(s, BASES["tvmaze"])

    async def go():
        try:
            hits = await p.search("Cowboy Bebop", 1998, Kind.SERIES)
            assert any(c.ext_id == "1121" for c in hits)
            return await p.scrape("1121")
        finally:
            await s.close()

    result = asyncio.run(go())
    assert result["series"]["title"] == "Cowboy Bebop"
    assert result["series"]["episode_count"] == len(result["episodes"]) == 26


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


def test_live_anilist(tmp_path):
    s = sched(tmp_path)
    p = AniListProvider(s, BASES["anilist"])

    async def go():
        try:
            res = await p.search("Cowboy Bebop", 1998, Kind.SERIES)
            return res, await p.details("1"), await p.details_many(["1", "5", "6"])
        finally:
            await s.close()

    res, d, many = asyncio.run(go())
    assert any(c.ext_id == "1" for c in res) and d.external_ids.get("mal") == "1"
    assert d.episode_count == 26 and set(many) == {"1", "5", "6"}


def test_live_jikan(tmp_path):
    s = sched(tmp_path)
    p = JikanProvider(s, BASES["jikan"])

    async def go():
        try:
            res = await p.search("Cowboy Bebop", 1998, Kind.SERIES)
            return res, await p.details("1"), await p.episodes("1")
        finally:
            await s.close()

    res, d, eps = asyncio.run(go())
    assert any(c.ext_id == "1" for c in res) and d.external_ids.get("anidb") == "23"
    assert len(eps) == 26


def test_live_anidb(tmp_path):
    client = os.environ.get("ANIDB_CLIENT")
    if not client:
        pytest.skip("ANIDB_CLIENT not set (a registered AniDB HTTP client name)")
    cfg = {"host": "api.anidb.net", "port": 9001, "client": client,
           "clientver": os.environ.get("ANIDB_CLIENTVER", "1")}
    s = sched(tmp_path)
    p = AniDBProvider(s, lambda: cfg)

    async def go():
        try:  # one lookup only: AniDB bans repeated requests
            return await p.details("23"), await p.episodes("23")
        finally:
            await s.close()

    d, eps = asyncio.run(go())
    assert d.title and d.external_ids.get("mal") == "1" and len(eps) >= 26


def test_live_tvdb(tmp_path):
    key = os.environ.get("TVDB_API_KEY")
    if not key:
        pytest.skip("TVDB_API_KEY not set")
    creds = {"api_key": key, "pin": os.environ.get("TVDB_PIN", "")}
    s = sched(tmp_path)
    p = TvdbProvider(s, lambda: creds, BASES["tvdb"])

    async def go():
        try:
            res = await p.search("Cowboy Bebop", 1998, Kind.SERIES)
            return res, await p.details("76885"), await p.episodes("76885")
        finally:
            await s.close()

    res, d, eps = asyncio.run(go())
    assert any(c.ext_id == "76885" for c in res) and d.external_ids.get("imdb") == "tt0213338"
    assert len([e for e in eps if e.season == 1]) == 26


def test_live_omdb(tmp_path):
    key = os.environ.get("OMDB_API_KEY")
    if not key:
        pytest.skip("OMDB_API_KEY not set")
    s = sched(tmp_path)
    p = OmdbProvider(s, lambda: key, Settings.model_fields["omdb_base_url"].default)

    async def go():
        try:  # two requests of the key's daily allowance
            d = await p.details("imdb/tt1285016")
            info = await p.info("imdb/tt1285016")  # cache hit
            res = await p.search("Inception", 2010, Kind.MOVIE)
            return d, info, res
        finally:
            await s.close()

    d, info, res = asyncio.run(go())
    assert d.title == "The Social Network" and d.year == 2010 and d.runtime_minutes
    assert d.external_ids == {"imdb": "tt1285016"} and info["ratings"]
    assert any(c.ext_id == "imdb/tt1375666" for c in res)
