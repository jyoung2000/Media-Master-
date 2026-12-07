"""Sources API: order, switches, credentials at rest, Test through the scheduler. Offline."""

import sqlite3

import httpx
import pytest
import respx

from sources_util import BASES, replay

SECRET = "tmdb-secret-value-9f8e7d6c5b4a"


@pytest.fixture(autouse=True)
def _no_env_key(monkeypatch):
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    monkeypatch.delenv("MEDIAMASTER_TMDB_API_KEY", raising=False)


def test_requires_auth(client):
    assert client.get("/api/v1/sources").status_code == 401
    assert client.post("/api/v1/sources/tvmaze/test").status_code == 401


def test_defaults_follow_spec(client, admin):
    v = client.get("/api/v1/sources").json()
    cats = {c: [(r["id"], r["enabled"]) for r in rows] for c, rows in v["categories"].items()}
    assert cats["movie"] == [("tmdb", True), ("omdb", False), ("imdb", False),
                             ("moviemeter", False), ("trakt", False)]
    assert cats["tv"][:2] == [("tmdb", True), ("tvmaze", True)]
    assert cats["anime"][:3] == [("local", True), ("kitsu", True), ("tmdb", True)]
    assert all(not e for _, e in cats["anime"][3:])
    tv = v["categories"]["tv"]
    assert tv[0]["note"] == "Used first · Needs a key, add it below"
    assert tv[1]["note"] == "Backup · No key needed"
    assert v["categories"]["movie"][1]["note"].startswith("Switched off")
    assert [k["id"] for k in v["keys"]] == ["tmdb", "tvdb", "omdb", "anidb", "trakt", "moviemeter"]
    assert {c["id"] for c in v["credits"]} >= {"tmdb", "tvmaze", "kitsu"}


def test_reorder_and_switch(client, admin):
    body = {"sources": [{"id": "tvmaze", "enabled": True}, {"id": "tmdb", "enabled": False},
                        {"id": "tvdb", "enabled": False}, {"id": "imdb", "enabled": False},
                        {"id": "trakt", "enabled": False}]}
    v = client.put("/api/v1/sources/tv", json=body).json()
    tv = v["categories"]["tv"]
    assert [(r["id"], r["role"]) for r in tv] == [("tvmaze", "primary"), ("tmdb", "off"),
                                                  ("tvdb", "off"), ("imdb", "off"), ("trakt", "off")]
    # persisted
    assert client.get("/api/v1/sources").json()["categories"]["tv"][0]["id"] == "tvmaze"
    bad = client.put("/api/v1/sources/tv", json={"sources": [{"id": "tvmaze", "enabled": True}]})
    assert bad.status_code == 422
    assert client.put("/api/v1/sources/music", json=body).status_code == 404


def test_switching_off_every_source_is_refused(client, admin):
    before = [(r["id"], r["enabled"]) for r in client.get("/api/v1/sources").json()["categories"]["movie"]]
    body = {"sources": [{"id": sid, "enabled": False} for sid, _ in before]}
    bad = client.put("/api/v1/sources/movie", json=body)
    assert bad.status_code == 422
    assert "at least one" in bad.json()["detail"].lower()
    after = [(r["id"], r["enabled"]) for r in client.get("/api/v1/sources").json()["categories"]["movie"]]
    assert after == before  # nothing was saved


def test_anime_on_local_alone_is_allowed(client, admin):
    body = {"sources": [{"id": "local", "enabled": True}, {"id": "kitsu", "enabled": False},
                        {"id": "tmdb", "enabled": False}, {"id": "anilist", "enabled": False},
                        {"id": "anidb", "enabled": False}, {"id": "jikan", "enabled": False},
                        {"id": "tvdb", "enabled": False}, {"id": "anime_scraper", "enabled": False}]}
    assert client.put("/api/v1/sources/anime", json=body).status_code == 200


def test_credentials_encrypted_and_never_echoed(client, admin, config_dir):
    r = client.put("/api/v1/sources/tmdb/credentials", json={"fields": {"api_key": SECRET}})
    assert r.status_code == 200 and SECRET not in r.text
    key = next(k for k in r.json()["keys"] if k["id"] == "tmdb")
    assert key["entered"] and not key["from_environment"]
    assert SECRET not in client.get("/api/v1/sources").text
    raw = sqlite3.connect(config_dir / "mediamaster.db").execute(
        "select data from source_credential where source_id='tmdb'").fetchone()[0]
    assert SECRET not in raw
    assert (config_dir / "secret.key").stat().st_mode & 0o077 == 0
    # an empty value clears it
    r = client.put("/api/v1/sources/tmdb/credentials", json={"fields": {"api_key": ""}})
    assert not next(k for k in r.json()["keys"] if k["id"] == "tmdb")["entered"]


def test_key_from_environment(client, admin, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", SECRET)
    from mediamaster.config import get_settings

    get_settings.cache_clear()
    v = client.get("/api/v1/sources").json()
    key = next(k for k in v["keys"] if k["id"] == "tmdb")
    assert key["entered"] and key["from_environment"] and SECRET not in str(v)


def test_anidb_settings(client, admin):
    r = client.put("/api/v1/sources/anidb/credentials",
                   json={"fields": {"client": "mymediamaster", "clientver": "2",
                                    "host": "api.anidb.net", "port": 9001}})
    assert r.status_code == 200
    a = next(k for k in r.json()["keys"] if k["id"] == "anidb")
    assert a["entered"] and a["extra"] == {"client": "mymediamaster", "clientver": "2",
                                          "host": "api.anidb.net", "port": 9001}
    bad = client.put("/api/v1/sources/anidb/credentials", json={"fields": {"port": 70000}})
    assert bad.status_code == 422
    assert client.put("/api/v1/sources/tvmaze/credentials",
                      json={"fields": {"api_key": "x"}}).status_code == 422


def test_test_button_no_key(client, admin):
    with respx.mock(assert_all_mocked=True) as m:
        r = client.post("/api/v1/sources/tmdb/test").json()
        assert m.calls.call_count == 0
    assert r == {"ok": False, "result": "no_key",
                 "message": "TMDB needs a key. Add it under API keys."}


def test_test_button_not_reachable(client, admin):
    with respx.mock(assert_all_mocked=True) as m:
        m.get(BASES["tvmaze"] + "/shows/1").mock(side_effect=httpx.ConnectError("refused"))
        r = client.post("/api/v1/sources/tvmaze/test").json()
    assert r["ok"] is False and r["result"] == "not_reachable"
    assert "not reachable" in r["message"]


def test_test_button_ok_goes_through_scheduler(client, admin):
    client.put("/api/v1/sources/tmdb/credentials", json={"fields": {"api_key": SECRET}})
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "tmdb", "configuration")
        r = client.post("/api/v1/sources/tmdb/test").json()
    assert r["ok"] is True and route.call_count == 1
    budget = {b["id"]: b for b in client.get("/api/v1/sources/budget").json()}
    assert budget["tmdb"]["calls_in_window"] == 1
    assert budget["tmdb"]["ceiling"] == "20 per second"
    assert budget["anidb"]["daily_cap"] == 200
    # Audit I4: one plain-words line per source for Settings › Sources (SPEC §5.7 "Visibility").
    assert budget["tmdb"]["status"].startswith("At most 20 per second · 1 of 20 calls in the last second")
    assert budget["anidb"]["status"].endswith("0 of 200 calls today")
    assert budget["local"]["status"].startswith("Works from the downloaded lists")


def test_test_button_bad_key(client, admin):
    client.put("/api/v1/sources/tmdb/credentials", json={"fields": {"api_key": SECRET}})
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tmdb", "invalid_key")
        r = client.post("/api/v1/sources/tmdb/test").json()
    assert r["result"] == "bad_key" and r["message"] == "TMDB did not accept the key."


def test_test_button_unbuilt_sources(client, admin):
    # OMDb is built now: without a key Test says so in plain words and makes no call.
    with respx.mock(assert_all_mocked=True) as m:
        r = client.post("/api/v1/sources/omdb/test").json()
        assert m.calls.call_count == 0
    assert r == {"ok": False, "result": "no_key",
                 "message": "OMDb needs a key. Add it under API keys."}
    # The local dataset is built; before its first download Test says so in plain words.
    r = client.post("/api/v1/sources/local/test").json()
    assert r["ok"] is False and r["result"] == "not_ready" and "not been downloaded" in r["message"]
    st = client.get("/api/v1/sources/local/datasets").json()
    assert st["ready"] is False and st["entries"] == 0
    for sid in ("anidb", "tvdb"):
        r = client.post(f"/api/v1/sources/{sid}/test").json()
        assert r["result"] == "no_key", sid
    assert client.post("/api/v1/sources/nope/test").status_code == 404


def test_omdb_enabled_without_key_is_harmless(client, admin):
    """Like TVDB, a key-only source may be switched on before its key is entered: the row
    says it needs a key, and identification skips it (NoKey) without any request."""
    v = client.get("/api/v1/sources").json()
    omdb = next(r for r in v["categories"]["movie"] if r["id"] == "omdb")
    assert omdb["built"] and not omdb["enabled"] and omdb["needs_key"]
    body = {"sources": [{"id": r["id"], "enabled": r["enabled"] or r["id"] == "omdb"}
                        for r in v["categories"]["movie"]]}
    v = client.put("/api/v1/sources/movie", json=body).json()
    omdb = next(r for r in v["categories"]["movie"] if r["id"] == "omdb")
    assert omdb["note"] == "Backup · Needs a key, add it below"
    assert any(c["id"] == "omdb" and "CC BY-NC 4.0" in c["text"] for c in v["credits"])
    key = next(k for k in v["keys"] if k["id"] == "omdb")
    assert not key["entered"] and "omdbapi.com" in key["help"]


def test_omdb_test_button_with_key(client, admin):
    from sources_util import BASES as B

    B.setdefault("omdb", "https://www.omdbapi.com")
    secret = "omdb-secret-value-1a2b3c"
    client.put("/api/v1/sources/omdb/credentials", json={"fields": {"api_key": secret}})
    with respx.mock(assert_all_mocked=True) as m:
        route = replay(m, "omdb", "title_tt1285016")
        r = client.post("/api/v1/sources/omdb/test").json()
    assert r == {"ok": True, "result": "ok", "message": "OMDb answered and accepted the key."}
    assert route.calls.last.request.url.params["apikey"] == secret
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "omdb", "invalid_key")
        r = client.post("/api/v1/sources/omdb/test").json()
    assert r["result"] == "bad_key" and secret not in str(r)
    budget = {b["id"]: b for b in client.get("/api/v1/sources/budget").json()}
    assert budget["omdb"]["daily_cap"] == 500 and budget["omdb"]["daily_used"] == 2


def test_test_button_keyless_anime_sources(client, admin):
    with respx.mock(assert_all_mocked=True) as m:
        al = m.post(BASES["anilist"] + "/").respond(200, json={"data": {"Media": {"id": 1}}})
        jk = m.get(BASES["jikan"] + "/anime/1").respond(200, json={"data": {"mal_id": 1}})
        r1 = client.post("/api/v1/sources/anilist/test").json()
        r2 = client.post("/api/v1/sources/jikan/test").json()
    assert r1["ok"] and r2["ok"] and al.call_count == 1 and jk.call_count == 1


def test_budget_words_slowed_paused_and_offline():
    """Audit I4: the Sources card line names a slowed rate, a pause and a broken source."""
    import time

    from mediamaster.sources.scheduler import budget_words

    now = time.time()
    b = dict(rate="10 per second", ceiling="20 per second", rate_percent=50, calls_in_window=3,
             window_seconds=60.0, window_ceiling=20, cache_hit_rate=0.875, daily_cap=None,
             daily_used=0, paused_until=now + 120, pause_reason="asked to wait",
             degraded_until=now + 600)
    w = budget_words(b, True)
    assert w.startswith("Slowed to 10 per second after being asked to slow down (most 20 per second)")
    assert "3 of 20 calls in the last minute" in w and "88% answered from the cache" in w
    assert "paused until " in w and "(asked to wait)" in w and "not answering" in w
    assert "today" not in w
    assert budget_words(b, False).startswith("Works from the downloaded lists")


def test_no_limiter_state_read_on_the_event_loop(client, admin, monkeypatch):
    """Found in pass 5b: the first /sources/budget created each queue with a blocking DB read
    on the event loop. With Settings' nine requests in flight that stalled the loop on the
    connection pool for 30 s and answered 500. Queues are now preloaded at startup in a
    thread, and a missing queue reads its state in a thread."""
    import asyncio

    sched = client.app.state.scheduler
    assert set(sched._queues) == set(sched.sources)  # preloaded at startup
    real = sched.store.load_state

    def guarded(source):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return real(source)
        raise AssertionError(f"limiter state of {source} read on the event loop")

    monkeypatch.setattr(sched.store, "load_state", guarded)
    sched._queues.pop("tvmaze")  # a queue made later goes through the worker thread too
    r = client.get("/api/v1/sources/budget")
    assert r.status_code == 200, r.text
    assert {b["id"] for b in r.json()} == set(sched.sources)


def test_settings_burst_of_requests_never_stalls(client, admin):
    """Many requests at once (Settings fires nine; several tabs or a script more) must all
    answer: the connection pool is larger than the threadpool, so a request waiting for its
    session's teardown can never be starved by threads waiting for a connection."""
    import concurrent.futures
    import time

    paths = ["/sources", "/sources/budget", "/about", "/settings", "/libraries", "/templates",
             "/match-rules", "/journal?limit=25&offset=0", "/mapping/status"] * 9
    t0 = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(len(paths)) as ex:
        codes = list(ex.map(lambda p: client.get("/api/v1" + p).status_code, paths))
    assert codes == [200] * len(paths), codes
    assert time.monotonic() - t0 < 25
