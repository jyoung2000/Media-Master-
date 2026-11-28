"""Audit B1 / I5: the folder and watch-rule endpoints with watching ON (the default).

Every other test turns the rescan timers off (conftest). These run the app the
way it ships: ``MEDIAMASTER_WATCH_ENABLED`` true, so saving folders and editing
watch rules must restart real timers from the sync endpoints' worker threads.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def watch_client(config_dir, monkeypatch):
    from mediamaster.app import create_app
    from mediamaster.config import get_settings

    monkeypatch.setenv("MEDIAMASTER_WATCH_ENABLED", "true")
    get_settings.cache_clear()
    with TestClient(create_app()) as c:
        r = c.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
        assert r.status_code == 201, r.text
        yield c


def _wait_for(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def _folders(tmp_path):
    out = {}
    for key in ("movie", "tv", "anime", "new"):
        d = tmp_path / "data" / key
        d.mkdir(parents=True)
        out[key] = str(d)
    return out


def test_watch_on_save_folders_and_edit_rules(watch_client, tmp_path):
    c = watch_client
    svc = c.app.state.watch_service
    assert svc._timers is True

    r = c.put("/api/v1/libraries", json=_folders(tmp_path))
    assert r.status_code == 200, r.text
    body = r.json()
    rule_ids = [lib["scan_rule_id"] for lib in body["libraries"] if lib.get("scan_rule_id")]
    rule_ids.append(body["new_rule_id"])
    assert len(rule_ids) == 4, body
    # Each saved folder has a live rescan timer.
    assert _wait_for(lambda: all(rid in svc._tasks and not svc._tasks[rid].done() for rid in rule_ids)), (
        rule_ids, list(svc._tasks))

    extra = tmp_path / "data" / "downloads"
    extra.mkdir()
    r = c.post("/api/v1/watch-rules", json={"path": str(extra)})
    assert r.status_code == 201, r.text
    wid = r.json()["id"]
    assert _wait_for(lambda: wid in svc._tasks and not svc._tasks[wid].done())

    r = c.patch(f"/api/v1/watch-rules/{wid}", json={"enabled": False})
    assert r.status_code == 200, r.text
    assert _wait_for(lambda: wid not in svc._tasks)

    r = c.patch(f"/api/v1/watch-rules/{wid}", json={"enabled": True, "rescan_minutes": 30})
    assert r.status_code == 200, r.text
    assert _wait_for(lambda: wid in svc._tasks and not svc._tasks[wid].done())

    r = c.delete(f"/api/v1/watch-rules/{wid}")
    assert r.status_code == 204, r.text
    assert _wait_for(lambda: wid not in svc._tasks)

    # Organize in place off and on again for one library.
    lib = body["libraries"][0]
    r = c.patch(f"/api/v1/libraries/{lib['id']}", json={"organize_in_place": True})
    assert r.status_code == 200, r.text

    # Saving the same folders a second time (the wizard and the Settings card both do this).
    r = c.put("/api/v1/libraries", json=_folders(tmp_path / "again"))
    assert r.status_code == 200, r.text


def test_watch_on_scan_buttons(watch_client, tmp_path):
    c = watch_client
    r = c.put("/api/v1/libraries", json=_folders(tmp_path))
    assert r.status_code == 200, r.text
    new_rule = r.json()["new_rule_id"]
    r = c.post(f"/api/v1/watch-rules/{new_rule}/scan")
    assert r.status_code in (202, 409), r.text
