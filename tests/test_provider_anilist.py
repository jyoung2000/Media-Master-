"""AniList client on synthetic GraphQL fixtures, replayed with respx. Offline."""

import asyncio
import json

import pytest
import respx

from mediamaster.sources.anilist import AniListProvider
from mediamaster.sources.base import Kind, NotFound
from sources_util import BASES, make_scheduler, replay


def provider(tmp_path):
    s = make_scheduler(tmp_path / "db.sqlite")
    return s, AniListProvider(s, BASES["anilist"])


def test_search_posts_graphql(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "anilist", "search_cowboy_bebop")
        res = asyncio.run(p.search("Cowboy Bebop", 1998, Kind.SERIES))
    assert (res[0].ext_id, res[0].title, res[0].year, res[0].kind) == ("1", "Cowboy Bebop", 1998,
                                                                       Kind.SERIES)
    assert res[1].kind == Kind.MOVIE and "Cowboy Bebop: Tengoku no Tobira" in res[1].alt_titles
    req = route.calls.last.request
    assert req.method == "POST"
    sent = json.loads(req.content)
    assert "media(search: $search, type: ANIME)" in sent["query"]
    assert sent["variables"] == {"search": "Cowboy Bebop"}


def test_details_episodes_ids_one_request(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "anilist", "media_1")

        async def go():
            return await p.details("1"), await p.episodes("1"), await p.external_ids("1")

        d, eps, ids = asyncio.run(go())
    assert d.status == "ended" and d.episode_count == 26 and d.original_title == "カウボーイビバップ"
    assert d.runtime_minutes == 24 and d.countries == ["JP"]
    assert ids == {"anilist": "1", "mal": "1"} == d.external_ids
    assert len(eps) == 26 and eps[0].episode == 1 and eps[25].absolute == 26
    assert all(e.title is None for e in eps)  # AniList has no episode titles
    assert route.call_count == 1  # cached after the first call


def test_details_many_one_request_for_up_to_50(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "anilist", "media_many")
        out = asyncio.run(p.details_many(["6", "1", "5", "1"]))
    assert route.call_count == 1
    assert set(out) == {"1", "5", "6"} and out["5"].kind == Kind.MOVIE
    assert "id_in: $ids" in json.loads(route.calls.last.request.content)["query"]


def test_details_many_batches_by_50(tmp_path):
    s, p = provider(tmp_path)
    ids = [str(i) for i in range(1, 121)]
    with respx.mock(assert_all_mocked=True) as m:
        route = m.post(BASES["anilist"] + "/").respond(
            200, json={"data": {"Page": {"media": []}}})
        asyncio.run(p.details_many(ids))
    sizes = [len(json.loads(c.request.content)["variables"]["ids"]) for c in route.calls]
    assert sizes == [50, 50, 20]


def test_not_found(tmp_path):
    s, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "anilist", "not_found")
        with pytest.raises(NotFound):
            asyncio.run(p.details("99999999"))
