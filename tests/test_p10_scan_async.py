"""Phase 10 part 5, check step 3: `POST /items/scan` is a job like every /items/* action (plan §8.5).
It answers at once with `{job}` and 202; `?wait=true` keeps the old answer (the finished job)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from p10_fixtures import make_file

from mediamaster.db import new_session
from mediamaster.models import WatchRule


@pytest.fixture
def held_scan(monkeypatch):
    """A scan that does nothing until the test lets it finish, so the job is still running when the
    route answers."""
    import mediamaster.pipeline.scan as scan_mod

    gate = threading.Event()

    def fake_scan_rule(session_factory, rid, ctx=None, confirm_empty=False):  # the real signature (R6-I4)
        gate.wait(10)
        return {}

    monkeypatch.setattr(scan_mod, "scan_rule", fake_scan_rule)
    yield gate
    gate.set()


def _watch(root: Path) -> None:
    with new_session() as s:
        s.add(WatchRule(path=str(root), include_extensions=json.dumps([".mkv"]), ignore_patterns="[]"))
        s.commit()


def test_scan_answers_at_once_with_the_job(client, admin, tmp_path, held_scan):
    root = tmp_path / "Watch"
    make_file(root / "a.mkv", 100, 1)
    _watch(root)
    t0 = time.monotonic()
    r = client.post("/api/v1/items/scan", json={"selection": {"folder": str(root)}})
    assert r.status_code == 202, r.text
    assert time.monotonic() - t0 < 5, "the route waited for the scan"
    body = r.json()
    assert body["job_id"] == body["job"]["id"]
    assert body["job"].get("status") not in ("done", "failed", "stopped"), body
    held_scan.set()


def test_scan_wait_true_returns_the_finished_job(client, admin, tmp_path, held_scan):
    root = tmp_path / "Watch"
    make_file(root / "a.mkv", 100, 2)
    _watch(root)
    held_scan.set()
    r = client.post("/api/v1/items/scan?wait=true", json={"selection": {"folder": str(root)}})
    assert r.status_code == 200, r.text
    assert r.json()["job"].get("status") in ("done", "failed"), r.json()
