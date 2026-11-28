"""AniDB HTTP API client on synthetic XML fixtures, replayed with respx. Offline."""

import asyncio
import gzip

import pytest
import respx

from mediamaster.sources.anidb import (
    TITLES_DUMP_URL,
    AniDBProvider,
    NoTitleSearch,
    parse_titles_dump,
    parse_xml,
)
from mediamaster.sources.base import (
    BadKey,
    DailyCapReached,
    Kind,
    NoKey,
    NotFound,
    NotReachable,
    SourcePaused,
)
from mediamaster.sources.scheduler import DAY
from sources_util import FakeClock, make_scheduler, replay

CONFIG = {"host": "api.anidb.net", "port": 9001, "client": "mediamastertest", "clientver": "1"}


def provider(tmp_path, config=CONFIG):
    clock = FakeClock()
    s = make_scheduler(tmp_path / "db.sqlite", clock)
    return s, clock, AniDBProvider(s, lambda: dict(config))


def test_details_episodes_ids_one_lookup(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "anidb", "anime_23")

        async def go():
            return await p.details("23"), await p.episodes("23"), await p.external_ids("23")

        d, eps, ids = asyncio.run(go())
    assert route.call_count == 1  # one lookup serves all three, then the cache
    params = route.calls.last.request.url.params
    assert (params["client"], params["clientver"], params["protover"], params["request"],
            params["aid"]) == ("mediamastertest", "1", "1", "anime", "23")
    assert (d.title, d.year, d.status, d.episode_count, d.kind) == ("Cowboy Bebop", 1998,
                                                                     "ended", 26, Kind.SERIES)
    assert d.original_title == "カウボーイビバップ" and "CB" in d.alt_titles
    assert d.runtime_minutes == 25
    assert ids == {"anidb": "23", "mal": "1", "imdb": "tt0213338", "tmdb": "30991"}
    assert [(e.season, e.episode) for e in eps] == [(1, 1), (1, 2), (1, 26), (0, 1)]
    assert eps[0].title == "Asteroid Blues" and eps[0].air_date == "1998-10-24"
    assert eps[3].title == "Session XX: Mish-Mash Blues" and eps[3].absolute is None


def test_search_is_offline(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(NoTitleSearch, match="title list"):
            asyncio.run(p.search("Cowboy Bebop", None, Kind.SERIES))


def test_no_client_name(tmp_path):
    s, _, p = provider(tmp_path, config={**CONFIG, "client": ""})
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(NoKey):
            asyncio.run(p.details("23"))


def test_banned_pauses_24h_not_cached_not_retried(tmp_path):
    s, clock, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "anidb", "error_banned")

        async def go():
            with pytest.raises(SourcePaused) as first:
                await p.details("30")
            q = s.queue_now("anidb")
            assert q.paused_until == pytest.approx(clock.now() + DAY)
            # Asked again: refused by the paused queue, never sent.
            with pytest.raises(SourcePaused):
                await s.get_json("anidb", "http://api.anidb.net:9001/httpapi",
                                 params={"aid": "30"}, wait_if_paused=False, parse="text")
            return first.value

        err = asyncio.run(go())
    assert "banned" in err.message and route.call_count == 1
    con = __import__("sqlite3").connect(tmp_path / "db.sqlite")
    rows = list(con.execute("select expires_at from provider_cache"))
    assert all(r[0] <= clock.now() for r in rows)  # an error body is never served again


def test_client_error_is_bad_key_and_pauses_1h(tmp_path):
    s, clock, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "anidb", "error_client")

        async def go():
            with pytest.raises(BadKey, match="client name"):
                await p.details("24")
            return s.queue_now("anidb").paused_until

        until = asyncio.run(go())
    assert until == pytest.approx(clock.now() + 3600) and route.call_count == 1


def test_not_found_is_cached_without_pause(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "anidb", "not_found")

        async def go():
            for _ in range(2):
                with pytest.raises(NotFound):
                    await p.details("99999999")
            return s.queue_now("anidb").paused_until

        assert asyncio.run(go()) is None
    assert route.call_count == 1


def test_titles_dump_once_per_24h(tmp_path):
    s, clock, p = provider(tmp_path)
    raw = gzip.compress("# created: Sat Nov 28 2026\n23|1|x-jat|Cowboy Bebop\n"
                        "23|4|en|Cowboy Bebop\n23|4|ja|カウボーイビバップ\n".encode())
    with respx.mock(assert_all_mocked=True) as m:
        route = m.get(TITLES_DUMP_URL).respond(200, content=raw)

        async def go():
            r = await p.fetch_titles_dump(tmp_path / "titles.dat.gz")
            with pytest.raises(DailyCapReached):
                await p.fetch_titles_dump(tmp_path / "again.dat.gz")
            clock.t += DAY - 1
            with pytest.raises(DailyCapReached):
                await p.fetch_titles_dump(tmp_path / "again.dat.gz")
            return r

        r = asyncio.run(go())
    assert r["status"] == 200 and route.call_count == 1
    assert list(parse_titles_dump(tmp_path / "titles.dat.gz")) == [
        (23, "1", "x-jat", "Cowboy Bebop"), (23, "4", "en", "Cowboy Bebop"),
        (23, "4", "ja", "カウボーイビバップ")]


def test_titles_dump_failure_is_not_retried(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = m.get(TITLES_DUMP_URL).respond(503)

        async def go():
            with pytest.raises(NotReachable):
                await p.fetch_titles_dump(tmp_path / "t.gz")
            with pytest.raises(DailyCapReached):
                await p.fetch_titles_dump(tmp_path / "t.gz")

        asyncio.run(go())
    assert route.call_count == 1


def test_xml_with_doctype_is_refused():
    bomb = '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "y">]><anime id="1">&x;</anime>'
    with pytest.raises(NotReachable):
        parse_xml(bomb)
