"""Jikan (MyAnimeList) client on synthetic fixtures, replayed with respx. Offline."""

import asyncio

import pytest
import respx

from mediamaster.sources.base import Kind, NotFound
from mediamaster.sources.jikan import JikanProvider
from sources_util import BASES, make_scheduler, replay


def provider(tmp_path):
    s = make_scheduler(tmp_path / "db.sqlite")
    return s, JikanProvider(s, BASES["jikan"])


def test_search(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "jikan", "search_cowboy_bebop")
        res = asyncio.run(p.search("Cowboy Bebop", 1998, Kind.SERIES))
    assert (res[0].ext_id, res[0].title, res[0].year, res[0].kind) == ("1", "Cowboy Bebop", 1998,
                                                                       Kind.SERIES)
    assert res[1].kind == Kind.MOVIE and res[1].year == 2001
    assert "Cowboy Bebop: Tengoku no Tobira" in res[1].alt_titles


def test_details_and_external_ids(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "jikan", "anime_1_full")

        async def go():
            return await p.details("1"), await p.external_ids("1")

        d, ids = asyncio.run(go())
    assert d.status == "ended" and d.episode_count == 26 and d.runtime_minutes == 24
    assert d.original_title == "カウボーイビバップ" and d.year == 1998
    assert ids == {"mal": "1", "anidb": "23"} == d.external_ids
    assert route.call_count == 1


def test_episodes_paged_until_has_next_page_false(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "jikan", "anime_1_full")
        p1 = replay(m, "jikan", "anime_1_episodes_1")
        p2 = replay(m, "jikan", "anime_1_episodes_2")
        eps = asyncio.run(p.episodes("1"))
    assert [e.episode for e in eps] == [1, 2, 3, 25, 26]
    assert eps[0].title == "Asteroid Blues" and eps[0].air_date == "1998-10-24"
    assert p1.call_count == 1 and p2.call_count == 1


def test_episodes_stop_on_empty_page(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "jikan", "anime_1_full")
        route = m.get(BASES["jikan"] + "/anime/1/episodes").respond(
            200, json={"data": [], "pagination": {"has_next_page": True}})
        assert asyncio.run(p.episodes("1")) == []
    assert route.call_count == 1


def test_not_found(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "jikan", "not_found")
        with pytest.raises(NotFound):
            asyncio.run(p.details("99999999"))
