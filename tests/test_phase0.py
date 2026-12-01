import asyncio
import sqlite3

from mediamaster.events import EventBus


def test_health(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_database_wal_and_tables(client, config_dir):
    con = sqlite3.connect(config_dir / "mediamaster.db")
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"setting", "user", "session", "alembic_version"} <= tables
        assert con.execute("SELECT value FROM setting WHERE key='dry_run'").fetchone()[0] == "true"
    finally:
        con.close()


def test_setup_once(client):
    # A new install already has the default admin / admin account (user request 2026-11-30), so
    # nothing needs setting up; the wizard replaces that default once, and never again.
    assert client.get("/api/v1/setup").json() == {"needs_setup": False, "default_credentials": True}
    r = client.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 201
    assert r.json()["api_key"]
    assert "httponly" in r.headers["set-cookie"].lower()
    assert client.get("/api/v1/setup").json() == {"needs_setup": False,
                                                  "default_credentials": False}
    again = client.post("/api/v1/setup", json={"username": "evil", "password": "correct horse"})
    assert again.status_code == 409


def test_setup_rejects_short_password(client):
    r = client.post("/api/v1/setup", json={"username": "admin", "password": "short"})
    assert r.status_code == 422


def test_password_is_argon2(client, admin, config_dir):
    con = sqlite3.connect(config_dir / "mediamaster.db")
    try:
        h = con.execute("SELECT password_hash FROM user").fetchone()[0]
    finally:
        con.close()
    assert h.startswith("$argon2id$")


def test_login_logout_cookie(client, admin):
    client.cookies.clear()
    assert client.get("/api/v1/auth/me").status_code == 401
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 204
    cookie = r.headers["set-cookie"].lower()
    assert "mm_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert client.get("/api/v1/auth/me").json() == {"username": "admin", "via": "cookie"}
    token = client.cookies.get("mm_session")
    assert client.post("/api/v1/auth/logout").status_code == 204
    # The old token is revoked server-side, not only cleared in the browser.
    client.cookies.set("mm_session", token)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_wrong_password_and_throttle(client, admin):
    client.cookies.clear()
    for _ in range(5):
        r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "nope"})
        assert r.status_code == 401
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0


def test_unknown_user_is_401(client, admin):
    client.cookies.clear()
    r = client.post("/api/v1/auth/login", json={"username": "ghost", "password": "x"})
    assert r.status_code == 401


def test_api_key(client, admin):
    client.cookies.clear()
    key = admin["api_key"]
    r = client.get("/api/v1/auth/me", headers={"X-Api-Key": key})
    assert r.json() == {"username": "admin", "via": "api_key"}
    assert client.get("/api/v1/summary", headers={"X-Api-Key": "wrong"}).status_code == 401
    new = client.post("/api/v1/auth/api-key", headers={"X-Api-Key": key}).json()["api_key"]
    assert client.get("/api/v1/auth/me", headers={"X-Api-Key": key}).status_code == 401
    assert client.get("/api/v1/auth/me", headers={"X-Api-Key": new}).status_code == 200


def test_protected_endpoints_require_auth(client, admin):
    client.cookies.clear()
    for path in ("/api/v1/summary", "/api/v1/settings", "/api/v1/events", "/api/v1/auth/me"):
        assert client.get(path).status_code == 401, path


def test_summary_stub(client, admin):
    # Phase 3 fills the counts and adds duplicates, left and per-folder counts.
    s = client.get("/api/v1/summary").json()
    assert {k: s[k] for k in ("total", "sorted", "waiting", "ready", "needs_you", "problems",
                              "skipped", "duplicates", "left")} == {
        "total": 0, "sorted": 0, "waiting": 0, "ready": 0,
        "needs_you": 0, "problems": 0, "skipped": 0, "duplicates": 0, "left": 0,
    }
    assert s["folders"] == []


def test_dry_run_defaults_on_and_toggles(client, admin):
    assert client.get("/api/v1/settings").json()["dry_run"] is True
    assert client.patch("/api/v1/settings", json={"dry_run": False}).json()["dry_run"] is False
    assert client.get("/api/v1/settings").json()["dry_run"] is False


def test_unknown_api_path_is_404_json(client):
    r = client.get("/api/v1/does-not-exist")
    assert r.status_code == 404
    assert r.json()["detail"] == "Not found"


def test_spa_fallback(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from mediamaster.app import create_app
    from mediamaster.config import get_settings

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<div id=root></div>")
    (dist / "assets" / "a.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("no")
    monkeypatch.setenv("MEDIAMASTER_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("MEDIAMASTER_FRONTEND_DIR", str(dist))
    get_settings.cache_clear()
    with TestClient(create_app()) as c:
        assert "root" in c.get("/").text
        assert "root" in c.get("/settings/folders").text
        assert c.get("/assets/a.js").text == "console.log(1)"
        assert "no" != c.get("/../secret.txt").text
        assert c.get("/api/v1/nope").status_code == 404
    get_settings.cache_clear()


def test_event_stream_heartbeat_and_publish():
    async def run():
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        gen = bus.stream(heartbeat_seconds=0.05)
        assert (await anext(gen)).startswith("retry:")
        assert (await anext(gen)).startswith("event: heartbeat\n")
        assert bus.subscriber_count == 1
        bus.publish("summary", {"total": 1})
        # Phase 10: every event also carries seq and epoch (plan §3.7)
        frame = await anext(gen)
        assert frame.startswith('event: summary\ndata: {"total":1,"seq":') and frame.endswith("}\n\n"), frame
        assert (await anext(gen)).startswith("event: heartbeat\n")  # after the timeout
        await gen.aclose()
        assert bus.subscriber_count == 0

    asyncio.run(run())


def test_event_publish_from_thread():
    async def run():
        bus = EventBus()
        bus.bind_loop(asyncio.get_running_loop())
        gen = bus.stream(heartbeat_seconds=5)
        await anext(gen)
        await anext(gen)
        await asyncio.to_thread(bus.publish, "settings", {"dry_run": True})
        assert (await anext(gen)).startswith("event: settings\n")
        await gen.aclose()

    asyncio.run(run())
