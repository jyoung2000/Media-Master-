"""Kitsu client on recorded (synthetic) fixtures, replayed with respx. Offline."""

import asyncio

import pytest
import respx

from mediamaster.sources.base import Kind, NotFound
from mediamaster.sources.kitsu import KitsuProvider
from sources_util import BASES, make_scheduler, replay


def provider(tmp_path):
    s = make_scheduler(tmp_path / "db.sqlite")
    return s, KitsuProvider(s, BASES["kitsu"])


def test_search(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "kitsu", "search_cowboy_bebop")
        res = asyncio.run(p.search("Cowboy Bebop", 1998, Kind.SERIES))
    assert (res[0].ext_id, res[0].title, res[0].year, res[0].kind) == ("1", "Cowboy Bebop", 1998,
                                                                       Kind.SERIES)
    assert res[1].kind == Kind.MOVIE and "Cowboy Bebop: The Movie" in res[1].alt_titles
    assert route.calls.last.request.headers["accept"] == "application/vnd.api+json"


def test_details_and_mappings(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "kitsu", "anime_1_mappings")
        d = asyncio.run(p.details("1"))
    assert d.status == "ended" and d.episode_count == 26 and d.original_title == "カウボーイビバップ"
    assert d.external_ids == {"kitsu": "1", "mal": "1", "anilist": "1", "anidb": "23",
                              "tvdb": "76885"}


def test_episodes_paged(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "kitsu", "anime_1_mappings")
        p0 = replay(m, "kitsu", "anime_1_episodes_0")
        p1 = replay(m, "kitsu", "anime_1_episodes_20")
        eps = asyncio.run(p.episodes("1"))
    assert len(eps) == 26 and eps[0].title == "Asteroid Blues" and eps[25].absolute == 26
    assert p0.call_count == 1 and p1.call_count == 1


def test_not_found(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "kitsu", "not_found")
        with pytest.raises(NotFound):
            asyncio.run(p.details("99999999"))
