"""Scraper efficiency, malformed upstream data and failover on generated fixtures."""

import asyncio
import sqlite3
from contextlib import closing

import httpx
import pytest
import respx

from mediamaster.db import new_session
from mediamaster.organize.identify import FileClaim, GroupInput, Identifier
from mediamaster.organize.pipeline import resolve_anime_group
from mediamaster.pipeline.parse import parse_path
from mediamaster.sources.anime_scraper import AnimeScraperProvider
from mediamaster.sources.base import Kind, NotReachable, SourcePaused
from mediamaster.sources.imdb import ImdbProvider
from mediamaster.sources.jikan import JikanProvider
from mediamaster.sources.scheduler import INTERACTIVE
from mediamaster.sources.tvmaze import TvmazeProvider
from sources_util import BASES, make_scheduler
from test_anime_scraper import show
from test_keyless_scrapers import install_movie


def test_single_embedded_read_and_consistent_counts(tmp_path, monkeypatch):
    scheduler = make_scheduler(tmp_path / "cache.db")
    provider = AnimeScraperProvider(scheduler, BASES["tvmaze"])
    calls = []
    data = show()
    data["_embedded"]["episodes"].append({"season": 0, "number": None})

    async def fetch(*args, **kwargs):
        calls.append(args)
        return data

    monkeypatch.setattr(scheduler, "get_json", fetch)
    result = asyncio.run(provider.scrape("1121"))
    assert len(calls) == 1
    assert result["series"]["episode_count"] == len(result["episodes"]) == 2
    assert result["seasons"][0]["last_air_date"] == "1998-10-31"
    data["_embedded"]["episodes"].append({"season": 1, "number": 1})
    with pytest.raises(NotReachable):
        asyncio.run(provider.scrape("1121"))


def test_tv_and_anime_share_cache_and_observe_pause(tmp_path):
    scheduler = make_scheduler(tmp_path / "cache.db")
    tv = TvmazeProvider(scheduler, BASES["tvmaze"], INTERACTIVE)
    anime = AnimeScraperProvider(scheduler, BASES["tvmaze"], INTERACTIVE)
    entry = show()
    entry["network"] = {"country": {"code": "JP"}}

    async def check():
        try:
            a = await tv.search("Cowboy   Bebop", 1998, Kind.SERIES)
            b = await anime.search(" Cowboy Bebop ", 1998, Kind.SERIES)
            assert len(a) == len(b) == 1 and a[0].countries == ["JP"]
            assert a[0].ext_id == b[0].ext_id == "1121"
            for p, title in [(tv, "Second"), (anime, "Third")]:
                with pytest.raises(SourcePaused):
                    await p.search(title, None, Kind.SERIES)
            assert await tv.search("Cowboy Bebop", 1998, Kind.SERIES) == a
        finally:
            await scheduler.close()

    with respx.mock(assert_all_mocked=True) as net:
        route = net.get(BASES["tvmaze"] + "/search/shows").mock(side_effect=[
            httpx.Response(200, json=[None, {"show": {}}, {"show": entry}, {"show": entry}]),
            httpx.Response(429, headers={"Retry-After": "60"}),
        ])
        asyncio.run(check())
        assert route.call_count == 2


def test_timed_out_source_falls_back_and_failed_primary_is_not_repeated(client, tmp_path):
    scheduler = make_scheduler(tmp_path / "cache.db")
    anime = AnimeScraperProvider(scheduler, BASES["tvmaze"])
    jikan = JikanProvider(scheduler, BASES["jikan"])
    group = GroupInput("anime", "Cowboy Bebop", 1998,
                       [FileClaim(1, parse_path("Cowboy Bebop S01E01.mkv", []))])

    async def run():
        try:
            first = await resolve_anime_group(new_session, [anime], group)
            assert first.status == "needs_review"
            return await Identifier([jikan, anime]).resolve(group)
        finally:
            await scheduler.close()

    with respx.mock(assert_all_mocked=True) as net:
        search = net.get(BASES["tvmaze"] + "/search/shows").mock(side_effect=[
            httpx.ConnectTimeout("offline"), httpx.Response(200, json=[{"show": show()}]),
        ])
        net.get(BASES["jikan"] + "/anime").mock(side_effect=httpx.ConnectTimeout("offline"))
        net.get(BASES["tvmaze"] + "/shows/1121").respond(200, json=show())
        result = asyncio.run(run())
        assert result.status == "matched" and result.details.source == "anime_scraper"
        assert search.call_count == 2


def test_jikan_does_not_map_a_repeated_page_twice(tmp_path):
    scheduler = make_scheduler(tmp_path / "cache.db")
    provider = JikanProvider(scheduler, BASES["jikan"])

    async def run():
        try:
            await provider.episodes("1")
        finally:
            await scheduler.close()

    with respx.mock(assert_all_mocked=True) as net:
        net.get(BASES["jikan"] + "/anime/1/full").respond(200, json={"data": {"mal_id": 1}})
        route = net.get(BASES["jikan"] + "/anime/1/episodes").respond(
            200, json={"data": [{"mal_id": 1}], "pagination": {"has_next_page": True}})
        with pytest.raises(NotReachable):
            asyncio.run(run())
        assert route.call_count == 2


def test_movie_exact_title_precedes_ordered_word_prefix_and_excludes_partial_words(tmp_path):
    index = install_movie(tmp_path)
    with closing(sqlite3.connect(index)) as db:
        for i, (title, year) in enumerate([("The", 1993), ("The", 2001), ("Then", 1997), ("The One", 2001)]):
            db.execute("INSERT INTO titles VALUES (?,?,?,?,?,?)", (str(i), "movie", title, None, year, 90))
            db.execute("INSERT INTO names VALUES (?,?,?)", (title.lower(), str(i), "movie"))
        db.commit()
    provider = ImdbProvider(index)
    hits = asyncio.run(provider.search("THE", None, Kind.MOVIE))
    assert [c.ext_id for c in hits] == ["1", "0", "3", "tt0111161"]
    hits = asyncio.run(provider.search("the", 2001, Kind.MOVIE))
    assert [c.ext_id for c in hits] == ["1", "3"]
