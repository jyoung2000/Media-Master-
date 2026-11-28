"""TMDB client on recorded (synthetic) fixtures, replayed with respx. Offline."""

import asyncio

import pytest
import respx

from mediamaster.sources.base import BadKey, Kind, NoKey, NotFound
from mediamaster.sources.tmdb import TmdbProvider
from sources_util import BASES, make_scheduler, replay

KEY = "0123456789abcdef0123456789abcdef"


def provider(tmp_path, key=KEY):
    s = make_scheduler(tmp_path / "db.sqlite")
    return s, TmdbProvider(s, lambda: key, BASES["tmdb"])


def run(coro):
    return asyncio.run(coro)


def test_search_movie(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "tmdb", "search_movie_the_matrix")
        res = run(p.search("The Matrix", 1999, Kind.MOVIE))
    assert res[0].ext_id == "movie/603" and res[0].title == "The Matrix" and res[0].year == 1999
    assert route.calls.last.request.url.params["api_key"] == KEY


def test_movie_details_external_ids(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tmdb", "movie_603")
        d = run(p.details("movie/603"))
    assert d.kind == Kind.MOVIE and d.runtime_minutes == 136 and d.status == "ended"
    assert d.external_ids == {"tmdb": "603", "imdb": "tt0133093", "wikidata": "Q83495"}
    assert "Matrix" in d.alt_titles


def test_search_tv(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tmdb", "search_tv_breaking_bad")
        res = run(p.search("Breaking Bad", None, Kind.SERIES))
    assert [(c.ext_id, c.year) for c in res] == [("tv/1396", 2008)]


def test_tv_episodes_seasons_appended(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        details = replay(m, "tmdb", "tv_1396")
        seasons = replay(m, "tmdb", "tv_1396_seasons")
        d = run(p.details("tv/1396"))
        eps = run(p.episodes("tv/1396"))
    assert d.status == "ended" and d.external_ids["tvdb"] == "81189"
    assert len(eps) == 11 and (eps[1].season, eps[1].episode, eps[1].title) == (1, 1, "Pilot")
    assert eps[0].season == 0
    # details once (second use is a cache hit), all seasons in one appended call
    assert details.call_count == 1 and seasons.call_count == 1


def test_bearer_token_auth(tmp_path):
    s, p = provider(tmp_path, key="eyJhbGciOiJIUzI1NiJ9.fake.token")
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "tmdb", "configuration")
        run(p.test())
    req = route.calls.last.request
    assert req.headers["authorization"].startswith("Bearer eyJ")
    assert "api_key" not in req.url.params


def test_invalid_key_is_bad_key(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tmdb", "invalid_key")
        with pytest.raises(BadKey):
            run(p.test())


def test_no_key_makes_no_call(tmp_path):
    s, p = provider(tmp_path, key=None)
    with respx.mock(assert_all_mocked=True) as m:
        with pytest.raises(NoKey):
            run(p.search("x", None, Kind.MOVIE))
        assert m.calls.call_count == 0


def test_not_found_is_cached(tmp_path):
    s, p = provider(tmp_path)

    async def twice():
        for _ in range(2):
            with pytest.raises(NotFound):
                await p.details("tv/999999999")

    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "tmdb", "tv_not_found")
        run(twice())
    assert route.call_count == 1
