"""OMDb client on synthetic fixtures, replayed with respx. Offline.

The fixtures are hand-written (see tests/fixtures/README.md): OMDb's field names and error
strings are not stated on its documentation pages, so these tests pin the client's
behaviour, not OMDb's real answers.
"""

import asyncio
import logging
import sqlite3

import httpx
import pytest
import respx

from mediamaster.sources.base import BadKey, DailyCapReached, Kind, NoKey, NotFound, SourceError
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.omdb import OmdbProvider, parse_info, parse_runtime, parse_year
from mediamaster.sources.scheduler import TTL_ENDED, TTL_SEARCH, _utc_day
from mediamaster.sources.secrets import RedactingFilter
from sources_util import BASES, FakeClock, load, make_scheduler, replay

BASES.setdefault("omdb", "https://www.omdbapi.com")
URL = BASES["omdb"] + "/"
KEY = "omdbtestkey-5e6f7a8b"


def provider(tmp_path, key=KEY):
    clock = FakeClock()
    s = make_scheduler(tmp_path / "db.sqlite", clock)
    return s, clock, OmdbProvider(s, lambda: key, BASES["omdb"] + "/")


def run(coro):
    return asyncio.run(coro)


# --- parsing ---------------------------------------------------------------------------------


def test_year_and_runtime_parse():
    assert parse_year("2010") == (2010, None)
    assert parse_year("2010–2013") == (2010, 2013)  # en dash, as OMDb writes series spans
    assert parse_year("2010-2013") == (2010, 2013)
    assert parse_year("2019–") == (2019, None)
    assert parse_year("N/A") == (None, None) and parse_year(None) == (None, None)
    assert parse_runtime("148 min") == 148
    assert parse_runtime("N/A") is None and parse_runtime("") is None


def test_na_is_missing():
    i = parse_info({"Title": "X", "Year": "N/A", "Runtime": "N/A", "Rated": "N/A",
                    "Plot": "N/A", "Language": "N/A", "Country": "N/A", "Genre": "N/A",
                    "imdbRating": "N/A", "imdbID": "tt0000001", "Type": "movie",
                    "Ratings": [{"Source": "Metacritic", "Value": "N/A"}]})
    assert i["year"] is None and i["runtime_minutes"] is None and i["rated"] is None
    assert i["plot"] is None and i["languages"] == [] and i["countries"] == []
    assert i["genres"] == [] and i["imdb_rating"] is None and i["ratings"] == []


# --- requests --------------------------------------------------------------------------------


def test_search_parse_and_key_sent_as_apikey(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "search_inception")
        res = run(p.search("Inception", None, Kind.MOVIE))
    params = route.calls.last.request.url.params
    assert params["apikey"] == KEY and params["s"] == "Inception" and params["type"] == "movie"
    assert "y" not in params
    assert [(c.ext_id, c.title, c.year) for c in res] == [
        ("imdb/tt1375666", "Inception", 2010),
        ("imdb/tt5295894", "Inception: The Cobol Job", 2010),
        ("imdb/tt6793710", "The Crack: Inception", 2019),
        ("imdb/tt9999901", "Inception Mini Series", 2010),  # "2010–2011" -> 2010
        ("imdb/tt9999902", "Inception (no year)", None),  # "N/A" -> None
    ]
    assert all(c.source == "omdb" and c.kind == Kind.MOVIE for c in res)
    assert load("omdb", "search_inception")["body"]["totalResults"] == "5"


def test_search_sends_year_and_series_is_empty(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = m.get(URL, params={"s": "Inception", "y": "2010"}).respond(
            200, json={"Search": [], "totalResults": "0", "Response": "True"})
        assert run(p.search("Inception", 2010, Kind.MOVIE)) == []
        assert run(p.search("Inception", None, Kind.SERIES)) == []
    assert route.call_count == 1 and route.calls.last.request.url.params["type"] == "movie"


def test_search_not_found_is_empty_and_cached(tmp_path):
    s, _, p = provider(tmp_path)

    async def twice():
        return [await p.search("Qwxzzy Nothing", None, Kind.MOVIE) for _ in range(2)]

    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "search_not_found")
        assert run(twice()) == [[], []]
    assert route.call_count == 1  # "not found" is cached (24 hours)


def test_details_and_external_ids(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "title_tt1285016")

        async def go():
            return (await p.details("imdb/tt1285016"), await p.info("imdb/tt1285016"),
                    await p.external_ids("imdb/tt1285016"), await p.episodes("imdb/tt1285016"))

        d, info, ids, eps = run(go())
    assert route.call_count == 1  # info() is a cache hit; ids and episodes need no call
    params = route.calls.last.request.url.params
    assert params["i"] == "tt1285016" and params["plot"] == "short" and params["apikey"] == KEY
    assert (d.source, d.ext_id, d.kind, d.title, d.year) == (
        "omdb", "imdb/tt1285016", Kind.MOVIE, "The Social Network", 2010)
    assert d.runtime_minutes == 120 and d.status == "ended" and d.certification == "PG-13"
    assert d.external_ids == {"imdb": "tt1285016"} and ids == {"imdb": "tt1285016"}
    assert eps == []
    assert info["genres"] == ["Biography", "Drama"] and info["languages"] == ["English", "French"]
    assert info["countries"] == ["United States"] and info["imdb_rating"] == 7.8
    assert info["ratings"][1] == {"source": "Rotten Tomatoes", "value": "96%"}
    assert len(info["ratings"]) == 3 and info["plot"].startswith("As Harvard student")


def test_bad_ext_id_makes_no_call(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        for bad in ("tt1285016", "movie/603", "imdb/1285016", "imdb/tt12"):
            with pytest.raises(ValueError):
                run(p.details(bad))
        assert m.calls.call_count == 0


def test_details_not_found(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        m.get(URL).respond(200, json={"Response": "False", "Error": "Incorrect IMDb ID."})
        with pytest.raises(NotFound):
            run(p.details("imdb/tt0000001"))


def test_no_key_makes_no_call(tmp_path):
    s, _, p = provider(tmp_path, key=None)
    with respx.mock(assert_all_mocked=True) as m:
        with pytest.raises(NoKey) as e:
            run(p.search("Inception", None, Kind.MOVIE))
        assert m.calls.call_count == 0
    assert e.value.message == "OMDb needs a key. Add it under API keys."


def test_invalid_key_is_bad_key_and_not_cached(tmp_path):
    s, _, p = provider(tmp_path)

    async def twice():
        for _ in range(2):
            with pytest.raises(BadKey) as e:
                await p.details("imdb/tt1285016")
        return e.value

    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "invalid_key")
        err = run(twice())
    assert err.message == "OMDb did not accept the key."
    assert route.call_count == 2  # an error body is never served from the cache


def test_invalid_key_as_http_401_is_bad_key(tmp_path):
    """Some reports say OMDb sends key errors with HTTP 401; the scheduler maps that."""
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        m.get(URL).respond(401, json={"Response": "False", "Error": "Invalid API key!"})
        with pytest.raises(BadKey):
            run(p.test())


def test_limit_reached_is_daily_cap_and_stops_calls(tmp_path):
    s, _, p = provider(tmp_path)

    async def go():
        with pytest.raises(DailyCapReached) as e:
            await p.details("imdb/tt1285016")
        with pytest.raises(DailyCapReached):  # stopped before the network
            await p.search("Inception", None, Kind.MOVIE)
        await s.close()
        return e.value

    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "limit_reached")
        err = run(go())
        assert m.calls.call_count == 1 and route.call_count == 1
    assert "daily request limit" in err.message
    # Persisted: a restart does not resume calls the same day.
    s2 = make_scheduler(tmp_path / "db.sqlite", s.clock)
    p2 = OmdbProvider(s2, lambda: KEY, BASES["omdb"])
    with respx.mock(assert_all_mocked=True) as m:
        with pytest.raises(DailyCapReached):
            run(p2.details("imdb/tt1285016"))
        assert m.calls.call_count == 0


def test_other_error_is_plain_source_error(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        m.get(URL).respond(200, json={"Response": "False", "Error": "Something odd."})
        with pytest.raises(SourceError) as e:
            run(p.details("imdb/tt1285016"))
    assert type(e.value) is SourceError and "Something odd." in e.value.message


def test_test_accepts_key(tmp_path):
    s, _, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "title_tt1285016")
        run(p.test())
        run(p.test())
    assert route.call_count == 2  # Test never answers from the cache


# --- scheduler: limiter, cache, cap, redaction --------------------------------------------


def test_calls_go_through_omdb_limiter(tmp_path):
    s, clock, p = provider(tmp_path)
    times = []

    def answer(request):
        times.append(clock.now())
        return httpx.Response(200, json={"Search": [], "totalResults": "0", "Response": "True"})

    async def go():
        await asyncio.gather(*(p.search(f"Title {i}", None, Kind.MOVIE) for i in range(4)))
        return await s.budget()

    with respx.mock(assert_all_mocked=True) as m:
        m.get(URL).mock(side_effect=answer)
        budget = run(go())
    assert len(times) == 4
    assert all(b - a >= 1.0 for a, b in zip(times, times[1:]))  # 1 per second
    omdb = next(b for b in budget if b["id"] == "omdb")
    assert omdb["daily_cap"] == 500 and omdb["daily_used"] == 4
    assert omdb["ceiling"] == "1 per second"


def test_cached_second_call_makes_no_request(tmp_path):
    s, clock, p = provider(tmp_path)
    with respx.mock(assert_all_mocked=True) as m:
        search = replay(m, "omdb", "search_inception")
        title = replay(m, "omdb", "title_tt1285016")

        async def go():
            for _ in range(2):
                await p.search("Inception", None, Kind.MOVIE)
                await p.details("imdb/tt1285016")
            clock.t += TTL_SEARCH - 60  # still fresh a week later
            await p.search("Inception", None, Kind.MOVIE)
            clock.t += TTL_ENDED - TTL_SEARCH  # a released title stays cached for 90 days
            await p.details("imdb/tt1285016")

        run(go())
    assert search.call_count == 1 and title.call_count == 1


def test_daily_cap_500_enforced_by_scheduler(tmp_path):
    assert SOURCES["omdb"].daily_cap == 500 and SOURCES["omdb"].built
    s, clock, p = provider(tmp_path)
    q = s.queue_now("omdb")
    q.cap_day, q.cap_count = _utc_day(clock.now()), 498  # as if 498 calls were made today

    async def go():
        await p.search("A", None, Kind.MOVIE)
        await p.search("B", None, Kind.MOVIE)  # call 500
        with pytest.raises(DailyCapReached):
            await p.search("C", None, Kind.MOVIE)
        await p.search("A", None, Kind.MOVIE)  # cached answers are still served
        clock.t += 86400  # next UTC day: the count starts again
        await p.search("C", None, Kind.MOVIE)

    with respx.mock(assert_all_mocked=True) as m:
        route = m.get(URL).respond(200, json={"Search": [], "Response": "True"})
        run(go())
    assert route.call_count == 3


def test_key_never_logged_or_stored(tmp_path, caplog):
    s, clock, p = provider(tmp_path)
    caplog.set_level(logging.DEBUG)

    async def go():
        await p.search("Inception", None, Kind.MOVIE)
        with pytest.raises(SourceError):
            await p.details("imdb/tt1285016")
        await s.close()

    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "omdb", "search_inception")
        m.get(URL, params={"i": "tt1285016"}).mock(side_effect=httpx.ConnectError("refused"))
        run(go())
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("mediamaster")]
    assert any("omdb request failed" in t for t in ours) and not any(KEY in t for t in ours)
    # httpx logs the full request URL itself; the app's log handler filter scrubs it.
    f = RedactingFilter()
    for r in caplog.records:
        f.filter(r)
        assert KEY not in r.getMessage()
    con = sqlite3.connect(tmp_path / "db.sqlite")
    rows = con.execute("select * from provider_cache").fetchall()
    assert rows and KEY not in repr(rows)
