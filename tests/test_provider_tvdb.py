"""TVDB v4 client on synthetic fixtures, replayed with respx. Offline. No key was
available at build time; every response is hand-written."""

import asyncio
import json

import pytest
import respx

from mediamaster.sources.base import BadKey, Kind, NoKey, NotFound
from mediamaster.sources.tvdb import TvdbProvider
from sources_util import BASES, make_scheduler, replay

CREDS = {"api_key": "tvdb-test-key-0001", "pin": "1234"}


@pytest.fixture(autouse=True)
def _fresh_tokens():
    TvdbProvider._tokens.clear()
    yield
    TvdbProvider._tokens.clear()


def provider(tmp_path, creds=CREDS):
    s = make_scheduler(tmp_path / "db.sqlite")
    return s, TvdbProvider(s, lambda: dict(creds), BASES["tvdb"])


def test_login_once_then_bearer(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        login = replay(m, "tvdb", "login")
        search = replay(m, "tvdb", "search_cowboy_bebop")
        ext = replay(m, "tvdb", "series_76885_extended")

        async def go():
            return await p.search("Cowboy Bebop", None, Kind.SERIES), await p.details("76885")

        res, d = asyncio.run(go())
    assert login.call_count == 1
    assert json.loads(login.calls.last.request.content) == {"apikey": "tvdb-test-key-0001",
                                                            "pin": "1234"}
    for route in (search, ext):
        assert route.calls.last.request.headers["authorization"] == \
            "Bearer synthetic-token-not-a-real-jwt"
    assert (res[0].ext_id, res[0].title, res[0].year) == ("76885", "Cowboy Bebop", 1998)
    assert res[1].ext_id == "359003"
    assert d.status == "ended" and d.season_count == 1 and d.runtime_minutes == 25
    assert d.external_ids == {"tvdb": "76885", "imdb": "tt0213338", "tmdb": "30991"}


def test_login_not_cached(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tvdb", "login")
        replay(m, "tvdb", "series_76885_extended")
        asyncio.run(p.details("76885"))
    con = __import__("sqlite3").connect(tmp_path / "db.sqlite")
    urls = [r[0] for r in con.execute("select url from provider_cache")]
    assert urls and not any("/login" in u for u in urls)
    assert not any("synthetic-token" in (r[0] or "")
                   for r in con.execute("select body from provider_cache"))


def test_episodes_follow_links_next(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tvdb", "login")
        replay(m, "tvdb", "series_76885_extended")
        p0 = replay(m, "tvdb", "series_76885_episodes_0")
        p1 = replay(m, "tvdb", "series_76885_episodes_1")
        eps = asyncio.run(p.episodes("76885"))
    assert [(e.season, e.episode) for e in eps] == [(0, 1), (1, 1), (1, 2), (1, 26)]
    assert eps[1].title == "Asteroid Blues" and eps[3].absolute == 26 and eps[0].absolute is None
    assert eps[1].runtime_minutes == 25 and eps[1].air_date == "1998-10-24"
    assert p0.call_count == 1 and p1.call_count == 1


def test_relogin_once_on_401(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        login = replay(m, "tvdb", "login")
        ext = m.get(BASES["tvdb"] + "/series/76885/extended").respond(401, json={})
        with pytest.raises(BadKey):
            asyncio.run(p.details("76885"))
    assert login.call_count == 2 and ext.call_count == 2


def test_no_key(tmp_path):
    s, p = provider(tmp_path, creds={})
    with respx.mock(assert_all_mocked=True):
        with pytest.raises(NoKey):
            asyncio.run(p.search("Cowboy Bebop", None, Kind.SERIES))


def test_not_found(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tvdb", "login")
        replay(m, "tvdb", "not_found")
        with pytest.raises(NotFound):
            asyncio.run(p.details("99999999"))
