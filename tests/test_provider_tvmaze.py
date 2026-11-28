"""TVmaze client on recorded (synthetic) fixtures, replayed with respx. Offline."""

import asyncio

import pytest
import respx

from mediamaster.sources.base import Kind, SourcePaused
from mediamaster.sources.tvmaze import TvmazeProvider
from sources_util import BASES, make_scheduler, replay


def provider(tmp_path):
    s = make_scheduler(tmp_path / "db.sqlite")
    return s, TvmazeProvider(s, BASES["tvmaze"])


def test_search(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tvmaze", "search_shows_breaking_bad")
        res = asyncio.run(p.search("Breaking Bad", None, Kind.SERIES))
    assert res[0].ext_id == "169" and res[0].year == 2008 and len(res) == 2


def test_movie_search_is_empty_without_a_call(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        assert asyncio.run(p.search("Heat", 1995, Kind.MOVIE)) == []
        assert m.calls.call_count == 0


def test_show_and_episodes_one_call(tmp_path):
    s, p = provider(tmp_path)

    async def go():
        return await p.details("169"), await p.episodes("169"), await p.external_ids("169")

    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "tvmaze", "show_169_embed_episodes")
        d, eps, ids = asyncio.run(go())
    assert d.status == "ended" and d.season_count == 5 and d.episode_count == 10
    assert (eps[0].season, eps[0].episode, eps[0].title) == (1, 1, "Pilot")
    assert ids == {"tvmaze": "169", "tvdb": "81189", "imdb": "tt0903747", "tvrage": "18164"}
    assert route.call_count == 1  # §5.7: show with episodes embedded, then cache


def test_429_pauses(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tvmaze", "rate_limited")
        with pytest.raises(SourcePaused):
            asyncio.run(p.search("Breaking Bad", None, Kind.SERIES))


def test_connectivity_check(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "tvmaze", "show_1")
        asyncio.run(p.test())
    assert route.call_count == 1
    assert route.calls.last.request.headers["user-agent"].startswith("mediamaster/")
