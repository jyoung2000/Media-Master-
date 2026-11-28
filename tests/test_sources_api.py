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
    assert cats["movie"] == [("tmdb", True), ("omdb", False)]
    assert cats["tv"][:2] == [("tmdb", True), ("tvmaze", True)]
    assert cats["anime"][:3] == [("local", True), ("kitsu", True), ("tmdb", True)]
    assert all(not e for _, e in cats["anime"][3:])
    tv = v["categories"]["tv"]
    assert tv[0]["note"] == "Used first · Needs a key, add it below"
    assert tv[1]["note"] == "Backup · No key needed"
    assert v["categories"]["movie"][1]["note"].startswith("Switched off")
    assert [k["id"] for k in v["keys"]] == ["tmdb", "tvdb", "omdb", "anidb"]
    assert {c["id"] for c in v["credits"]} >= {"tmdb", "tvmaze", "kitsu"}


def test_reorder_and_switch(client, admin):
    body = {"sources": [{"id": "tvmaze", "enabled": True}, {"id": "tmdb", "enabled": False},
                        {"id": "tvdb", "enabled": False}]}
    v = client.put("/api/v1/sources/tv", json=body).json()
    tv = v["categories"]["tv"]
    assert [(r["id"], r["role"]) for r in tv] == [("tvmaze", "primary"), ("tmdb", "off"),
                                                  ("tvdb", "off")]
    # persisted
    assert client.get("/api/v1/sources").json()["categories"]["tv"][0]["id"] == "tvmaze"
    bad = client.put("/api/v1/sources/tv", json={"sources": [{"id": "tvmaze", "enabled": True}]})
    assert bad.status_code == 422
    assert client.put("/api/v1/sources/music", json=body).status_code == 404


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


def test_test_button_bad_key(client, admin):
    client.put("/api/v1/sources/tmdb/credentials", json={"fields": {"api_key": SECRET}})
    with respx.mock(assert_all_mocked=True) as m:
        replay(m, "tmdb", "invalid_key")
        r = client.post("/api/v1/sources/tmdb/test").json()
    assert r["result"] == "bad_key" and r["message"] == "TMDB did not accept the key."


def test_test_button_unbuilt_sources(client, admin):
    r = client.post("/api/v1/sources/omdb/test").json()
    assert r["ok"] is False and r["result"] == "not_built"
    # The local dataset is built; before its first download Test says so in plain words.
    r = client.post("/api/v1/sources/local/test").json()
    assert r["ok"] is False and r["result"] == "not_ready" and "not been downloaded" in r["message"]
    st = client.get("/api/v1/sources/local/datasets").json()
    assert st["ready"] is False and st["entries"] == 0
    for sid in ("anidb", "tvdb"):
        r = client.post(f"/api/v1/sources/{sid}/test").json()
        assert r["result"] == "no_key", sid
    assert client.post("/api/v1/sources/nope/test").status_code == 404


def test_test_button_keyless_anime_sources(client, admin):
    with respx.mock(assert_all_mocked=True) as m:
        al = m.post(BASES["anilist"] + "/").respond(200, json={"data": {"Media": {"id": 1}}})
        jk = m.get(BASES["jikan"] + "/anime/1").respond(200, json={"data": {"mal_id": 1}})
        r1 = client.post("/api/v1/sources/anilist/test").json()
        r2 = client.post("/api/v1/sources/jikan/test").json()
    assert r1["ok"] and r2["ok"] and al.call_count == 1 and jk.call_count == 1
