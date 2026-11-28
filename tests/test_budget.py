"""Budget tests (SPEC §14): the scale fixture against a fake source that counts and
timestamps requests. One test per §5.7 rule; names start with `test_rule<N>_`.
Virtual time (FakeClock), so the whole file runs in seconds.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import re
from collections import Counter
from pathlib import Path

import httpx
import pytest

from mediamaster.sources.base import DailyCapReached, Kind, NotReachable, SourcePaused
from mediamaster.sources.catalogue import SOURCES, SourceDef
from mediamaster.sources.kitsu import KitsuProvider
from mediamaster.sources.scheduler import (
    BACKGROUND,
    INTERACTIVE,
    TTL_AIRING,
    TTL_ENDED,
    TTL_NOT_FOUND,
    TTL_SEARCH,
)
from mediamaster.sources.secrets import RedactingFilter, register_secret
from mediamaster.sources.tmdb import TmdbProvider
from mediamaster.sources.tvmaze import TvmazeProvider
from sources_util import FakeClock, make_scheduler

ROOT = Path(__file__).resolve().parents[1]
TMDB = "https://tmdb.test/3"
KEY = "budget-test-key-0123456789"

# Published limits (docs/providers.md), as (requests, seconds). Rule 1 compares with these.
PUBLISHED = {
    "tmdb": (40, 1.0),  # staff guidance "about 40 per second per IP"
    "tvmaze": (20, 10.0),
    "anilist": (30, 60.0),  # degraded cap; normal 90 / min
    "jikan": (3, 1.0),
    "anidb": (1, 2.0),
}


class FakeSource:
    """A fake TMDB-shaped server: counts, timestamps and tracks concurrency."""

    def __init__(self, clock: FakeClock, huge_seasons: int = 20, huge_eps: int = 50) -> None:
        self.clock = clock
        self.calls: list[tuple[float, str]] = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.huge = (huge_seasons, huge_eps)
        self.script: list[httpx.Response] = []  # forced responses, consumed first

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((self.clock.now(), str(request.url)))
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            for _ in range(3):
                await asyncio.sleep(0)  # let other requests overlap
            if self.script:
                return self.script.pop(0)
            return self._route(request)
        finally:
            self.in_flight -= 1

    def _route(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/3")
        q = request.url.params
        if path == "/search/tv":
            name = q["query"]
            sid = 1 if name == "Huge Show" else 1000 + int(re.sub(r"\D", "", name) or 0)
            return httpx.Response(200, json={"results": [
                {"id": sid, "name": name, "first_air_date": "2000-01-01"}]})
        m = re.fullmatch(r"/tv/(\d+)", path)
        if m:
            sid = int(m.group(1))
            seasons, eps = self.huge if sid == 1 else (1, 1)
            append = q.get("append_to_response", "")
            body: dict = {"id": sid, "name": f"Show {sid}", "status": "Ended",
                          "seasons": [{"season_number": n} for n in range(1, seasons + 1)]}
            for part in append.split(","):
                if part.startswith("season/"):
                    n = int(part.split("/")[1])
                    body[part] = {"episodes": [{"season_number": n, "episode_number": e,
                                                "name": f"E{e}"} for e in range(1, eps + 1)]}
            return httpx.Response(200, json=body)
        if "nothing" in path:
            return httpx.Response(404, json={"status_code": 34})
        return httpx.Response(200, json={"ok": True})

    def times(self) -> list[float]:
        return [t for t, _ in self.calls]


def max_in_window(times: list[float], period: float) -> int:
    times = sorted(times)
    best, j = 0, 0
    for i, t in enumerate(times):
        while times[j] <= t - period:
            j += 1
        best = max(best, i - j + 1)
    return best


def setup(tmp_path, clock=None, **fake_kw):
    clock = clock or FakeClock()
    fake = FakeSource(clock, **fake_kw)
    s = make_scheduler(tmp_path / "db.sqlite", clock, transport=httpx.MockTransport(fake.handler))
    return clock, fake, s, TmdbProvider(s, lambda: KEY, TMDB)


def scale_titles() -> list[str]:
    """Series title of every file in the scale fixture (tools/make_fixtures.py --scale)."""
    spec = importlib.util.spec_from_file_location("mf", ROOT / "tools" / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = []
    for rel in mod.scale_paths():
        folder = rel.split("/")[-3]  # "Series 001 (2000)" / "Huge Show (2001)"
        out.append(re.sub(r"\s*\(\d{4}\)$", "", folder))
    return out


async def scan(provider: TmdbProvider, titles: list[str]) -> None:
    """What identify (Phase 3) will do per file: search, details, episodes."""

    async def one(title: str) -> None:
        cands = await provider.search(title, None, Kind.SERIES)
        await provider.details(cands[0].ext_id)
        await provider.episodes(cands[0].ext_id)

    await asyncio.gather(*(one(t) for t in titles))


@pytest.fixture(scope="module")
def scale_run(tmp_path_factory):
    """Scan the scale fixture twice (an hour apart) against the fake source."""
    clock, fake, s, p = setup(tmp_path_factory.mktemp("scale"))
    titles = scale_titles()

    async def go():
        await scan(p, titles)
        first = list(fake.calls)
        clock.t += 3600
        await scan(p, titles)
        return first

    first = asyncio.run(go())
    return titles, first, fake.calls


# --- rule 1 -------------------------------------------------------------------------------


def test_rule1_catalogue_at_most_half_published():
    for sid, (n, p) in PUBLISHED.items():
        published_rate = n / p
        for wn, wp in SOURCES[sid].limits:
            assert wn / wp <= published_rate / 2 + 1e-9, sid


def test_rule1_rate_never_above_ceiling_on_scale_fixture(scale_run):
    titles, first, _ = scale_run
    assert len(titles) == 1500 and len(set(titles)) == 501
    times = [t for t, _ in first]
    n, period = SOURCES["tmdb"].limits[0]
    assert max_in_window(times, period) <= n
    # 500 small series: search + details + 1 season call; Huge Show: search + details + 1.
    assert len(first) == 501 * 3
    # §5.7 library-scale check: about 1,500 calls in about 75 s of request time.
    elapsed = times[-1] - times[0]
    assert 70 <= elapsed <= 80, elapsed


def test_rule1_one_search_per_series(scale_run):
    _, first, _ = scale_run
    searches = Counter(u for _, u in first if "/search/tv" in u)
    assert len(searches) == 501 and set(searches.values()) == {1}


# --- rule 2 -------------------------------------------------------------------------------


def test_rule2_concurrency_cap_and_interactive_lane_first(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    order: list[str] = []

    async def go():
        async def req(name, lane):
            await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": name}, lane=lane)
            order.append(name)

        bg = [asyncio.create_task(req(f"bg{i}", BACKGROUND)) for i in range(10)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        fg = asyncio.create_task(req("interactive", INTERACTIVE))
        await asyncio.gather(*bg, fg)

    asyncio.run(go())
    assert fake.max_in_flight <= SOURCES["tmdb"].concurrency
    assert order.index("interactive") <= 3  # ahead of the background backlog


def test_rule2_one_queue_per_source(tmp_path):
    clock, fake, s, p = setup(tmp_path)

    async def go():
        a = await s.queue("tmdb")
        b = await s.queue("tvmaze")
        return a is not b and a is await s.queue("tmdb")

    assert asyncio.run(go())


# --- rule 3 -------------------------------------------------------------------------------


def test_rule3_quota_headers_keep_a_reserve(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    reset_at = clock.now() + 30
    fake.script.append(httpx.Response(
        200, json={"results": []},
        headers={"X-RateLimit-Limit": "20", "X-RateLimit-Remaining": "2",
                 "X-RateLimit-Reset": str(int(reset_at))}))

    async def go():
        await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": "a"})
        await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": "b"})

    asyncio.run(go())
    t = fake.times()
    assert t[1] >= int(reset_at)


# --- rule 4 -------------------------------------------------------------------------------


def test_rule4_429_pauses_halves_and_parks(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    fake.script.append(httpx.Response(429, headers={"Retry-After": "120"}))
    t0 = clock.now()

    async def go():
        with pytest.raises(SourcePaused):
            await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": "a"})
        q = await s.queue("tmdb")
        assert q.factor == 0.5
        # Interactive callers are told at once, with no request sent.
        with pytest.raises(SourcePaused):
            await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": "b"},
                             lane=INTERACTIVE, wait_if_paused=False)
        # Background work is parked until the pause ends, then sent once.
        await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": "b"})

    asyncio.run(go())
    assert len(fake.calls) == 2
    assert fake.times()[1] >= t0 + 120


def test_rule4_rate_recovers_10_percent_per_clean_minute(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    fake.script.append(httpx.Response(429, headers={"Retry-After": "10"}))

    async def go():
        with pytest.raises(SourcePaused):
            await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": "a"})
        q = await s.queue("tmdb")
        base = SOURCES["tmdb"].spacing
        assert q.spacing(clock.now()) == pytest.approx(base * 2)
        clock.t += 10 + 60  # pause over, one clean minute
        assert q.current_factor(clock.now()) == pytest.approx(0.55)
        clock.t += 60 * 10
        assert q.current_factor(clock.now()) == 1.0

    asyncio.run(go())


def test_rule4_rate_after_429_stays_halved(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    fake.script.append(httpx.Response(429, headers={"Retry-After": "1"}))

    async def go():
        with pytest.raises(SourcePaused):
            await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": "x"})
        await asyncio.gather(*(s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": str(i)})
                               for i in range(100)))

    asyncio.run(go())
    assert max_in_window(fake.times()[1:], 1.0) <= 10


# --- rule 5 -------------------------------------------------------------------------------


def test_rule5_limiter_state_survives_restart(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    fake.script.append(httpx.Response(429, headers={"Retry-After": "600"}))

    async def first():
        with pytest.raises(SourcePaused):
            await s.get_json("tmdb", f"{TMDB}/search/tv", params={"query": "a"})
        await s.close()

    asyncio.run(first())
    s2 = make_scheduler(tmp_path / "db.sqlite", clock)

    async def second():
        q = await s2.queue("tmdb")
        return q.factor, q.paused_until

    factor, paused = asyncio.run(second())
    assert factor == 0.5 and paused >= clock.now() + 590


def test_rule5_restart_cannot_burst(tmp_path):
    clock = FakeClock()
    fake = FakeSource(clock)
    s = make_scheduler(tmp_path / "db.sqlite", clock, transport=httpx.MockTransport(fake.handler))

    async def burst(sched, prefix):
        await asyncio.gather(*(sched.get_json("tvmaze", f"https://tv.test/{prefix}{i}")
                               for i in range(10)), return_exceptions=True)
        await sched.close()

    asyncio.run(burst(s, "a"))
    s2 = make_scheduler(tmp_path / "db.sqlite", clock, transport=httpx.MockTransport(fake.handler))
    asyncio.run(burst(s2, "b"))
    n, period = SOURCES["tvmaze"].limits[0]
    assert max_in_window(fake.times(), period) <= n


# --- rule 6 -------------------------------------------------------------------------------


def test_rule6_anidb_daily_cap(tmp_path):
    clock = FakeClock()
    fake = FakeSource(clock)
    s = make_scheduler(tmp_path / "db.sqlite", clock, transport=httpx.MockTransport(fake.handler))

    async def go():
        for i in range(200):
            await s.get_json("anidb", "https://anidb.test/httpapi", params={"aid": i})
        with pytest.raises(DailyCapReached):
            await s.get_json("anidb", "https://anidb.test/httpapi", params={"aid": 999})
        await s.close()

    asyncio.run(go())
    assert len(fake.calls) == 200
    assert max_in_window(fake.times(), 4.0) <= 1
    # The count is in the database: a restart does not reset it.
    s2 = make_scheduler(tmp_path / "db.sqlite", clock, transport=httpx.MockTransport(fake.handler))
    with pytest.raises(DailyCapReached):
        asyncio.run(s2.get_json("anidb", "https://anidb.test/httpapi", params={"aid": 1000}))
    assert len(fake.calls) == 200


def test_rule6_anidb_titles_dump_once_per_day(tmp_path):
    clock = FakeClock()
    s = make_scheduler(tmp_path / "db.sqlite", clock)
    asyncio.run(s.claim_titles_dump())
    s2 = make_scheduler(tmp_path / "db.sqlite", clock)  # restart in between
    with pytest.raises(DailyCapReached):
        asyncio.run(s2.claim_titles_dump())
    clock.t += 86400 + 1
    s3 = make_scheduler(tmp_path / "db.sqlite", clock)
    asyncio.run(s3.claim_titles_dump())


# --- rule 7 -------------------------------------------------------------------------------


def test_rule7_zero_calls_on_second_scan(scale_run):
    _, first, all_calls = scale_run
    assert len(first) > 0 and len(all_calls) == len(first)


def test_rule7_ttls(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    from mediamaster.models import ProviderCache

    async def go():
        await p.search("Huge Show", None, Kind.SERIES)
        await p.details("tv/1")
        fake.script.append(httpx.Response(200, json={"id": 2, "status": "Returning Series"}))
        await p.details("tv/2")
        with pytest.raises(Exception):
            await s.get_json("tmdb", f"{TMDB}/nothing-here")

    asyncio.run(go())
    with s.store._sf() as db:
        ttl = {r.url.split("?")[0].removeprefix(TMDB): r.expires_at - r.fetched_at
               for r in db.query(ProviderCache)}
    assert ttl["/search/tv"] == TTL_SEARCH
    assert ttl["/tv/1"] == TTL_ENDED
    assert ttl["/tv/2"] == TTL_AIRING
    assert ttl["/nothing-here"] == TTL_NOT_FOUND


def test_rule7_conditional_request(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    fake.script.append(httpx.Response(200, json={"v": 1}, headers={"ETag": '"abc"'}))
    fake.script.append(httpx.Response(304))
    seen: list[str | None] = []
    orig = fake.handler

    async def spy(request):
        seen.append(request.headers.get("if-none-match"))
        return await orig(request)

    s._transport = httpx.MockTransport(spy)

    async def go():
        a = await s.get_json("tmdb", f"{TMDB}/thing", ttl=60)
        clock.t += 61
        b = await s.get_json("tmdb", f"{TMDB}/thing", ttl=60)
        return a, b

    assert asyncio.run(go()) == ({"v": 1}, {"v": 1})
    assert seen == [None, '"abc"']


# --- rule 8 -------------------------------------------------------------------------------


def test_rule8_identical_requests_coalesce(tmp_path):
    clock, fake, s, p = setup(tmp_path)

    async def go():
        return await asyncio.gather(*(p.search("Same Title", None, Kind.SERIES)
                                      for _ in range(25)))

    res = asyncio.run(go())
    assert len(fake.calls) == 1 and all(r[0].title == "Same Title" for r in res)


# --- rule 9 -------------------------------------------------------------------------------


def test_rule9_tmdb_1000_episodes_in_few_calls(tmp_path):
    clock, fake, s, p = setup(tmp_path)

    async def go():
        c = await p.search("Huge Show", None, Kind.SERIES)
        await p.details(c[0].ext_id)
        return await p.episodes(c[0].ext_id)

    eps = asyncio.run(go())
    assert len(eps) == 1000 and len(fake.calls) <= 4  # §5.7 table: "about 3"


def test_rule9_tvmaze_series_in_two_calls(tmp_path):
    clock = FakeClock()
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.path == "/search/shows":
            return httpx.Response(200, json=[{"score": 1, "show": {"id": 5, "name": "Huge"}}])
        eps = [{"season": s, "number": e, "name": "x"} for s in range(1, 21) for e in range(1, 51)]
        return httpx.Response(200, json={"id": 5, "name": "Huge", "status": "Ended",
                                         "_embedded": {"episodes": eps}})

    s = make_scheduler(tmp_path / "db.sqlite", clock, transport=httpx.MockTransport(handler))
    p = TvmazeProvider(s, "https://tvmaze.test")

    async def go():
        c = await p.search("Huge", None, Kind.SERIES)
        await p.details(c[0].ext_id)
        return await p.episodes(c[0].ext_id)

    assert len(asyncio.run(go())) == 1000 and len(calls) == 2


def test_rule9_kitsu_episodes_paged_51_calls(tmp_path):
    clock = FakeClock()
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.path.endswith("/episodes"):
            off = int(request.url.params["page[offset]"])
            rows = [{"attributes": {"number": n}} for n in range(off + 1, min(off + 20, 1000) + 1)]
            links = {"next": "more"} if off + 20 < 1000 else {}
            return httpx.Response(200, json={"data": rows, "meta": {"count": 1000},
                                             "links": links})
        return httpx.Response(200, json={"data": {"id": "7", "attributes": {
            "canonicalTitle": "Huge", "status": "finished"}}})

    s = make_scheduler(tmp_path / "db.sqlite", clock, transport=httpx.MockTransport(handler))
    p = KitsuProvider(s, "https://kitsu.test/api/edge")
    eps = asyncio.run(p.episodes("7"))
    assert len(eps) == 1000 and len(calls) == 51


# --- rule "every request passes through it" and wrapper duties ----------------------------


def test_only_the_scheduler_touches_the_network():
    offenders = []
    for path in (ROOT / "backend" / "mediamaster").rglob("*.py"):
        text = path.read_text()
        if re.search(r"^\s*(import httpx|from httpx|import requests|import urllib\.request|"
                     r"from urllib\.request|import aiohttp|import socket)", text, re.M):
            # post.py talks only to the user's own media servers and webhook (SPEC §4.7), never
            # to a metadata source; Phase 6 allows it here (see session-notes Deviations).
            if path.name not in ("scheduler.py", "post.py"):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_circuit_breaker_after_repeated_failures(tmp_path):
    clock = FakeClock()
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503)

    s = make_scheduler(tmp_path / "db.sqlite", clock, transport=httpx.MockTransport(handler))

    async def go():
        for i in range(5):
            with pytest.raises(NotReachable):
                await s.get_json("kitsu", f"https://kitsu.test/{i}")
        with pytest.raises(NotReachable, match="leaving it alone"):
            await s.get_json("kitsu", "https://kitsu.test/next")

    asyncio.run(go())
    assert len(calls) == 5


def test_keys_are_redacted_in_logs(tmp_path, caplog):
    register_secret(KEY)
    handler = logging.StreamHandler()
    rf = RedactingFilter()
    rec = logging.LogRecord("mediamaster.sources", logging.INFO, __file__, 1,
                            "GET https://x/3/search?api_key=%s&query=a and key %s",
                            (KEY, KEY), None)
    rf.filter(rec)
    assert KEY not in rec.getMessage() and "api_key=***" in rec.getMessage()
    handler.close()


def test_user_agent_identifies_mediamaster(tmp_path):
    clock, fake, s, p = setup(tmp_path)
    agents = []
    orig = fake.handler

    async def spy(request):
        agents.append(request.headers["user-agent"])
        return await orig(request)

    s._transport = httpx.MockTransport(spy)
    asyncio.run(p.search("A", None, Kind.SERIES))
    assert agents[0].startswith("mediamaster/")


def test_fake_source_def_shape():
    assert isinstance(SOURCES["anidb"], SourceDef) and SOURCES["anidb"].concurrency == 1
