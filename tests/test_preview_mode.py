"""Phase 8, Part A: preview mode covers every action that changes files.

While preview mode is on, each action answers with the exact operations it would run and
changes nothing: no file on disk, no journal row, no change row, no DB state. Applying with
the preview's token runs exactly those operations; a stale token gets 409."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from dup_util import fake_probe, make_group, setup_library, write
from history_util import counts, db_state, plan_for, planned, say_so, season_pair, snapshot
from organize_util import load_anime, make_client, setup_admin

A = b"A" * 5000
B = b"B" * 3000


@pytest.fixture
def world_client(config_dir, monkeypatch):
    c, world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        load_anime(c)
        yield c


def _unchanged(tmp_path: Path, before_fs: dict, before_db: list, before_n: dict) -> None:
    assert snapshot(tmp_path) == before_fs, "a file or folder changed in preview mode"
    assert db_state() == before_db, "DB state changed in preview mode"
    assert counts() == before_n, "a journal / change / audit row was written in preview mode"


def _freeze(tmp_path: Path):
    return snapshot(tmp_path), db_state(), counts()


def _file_ops(ops: list[dict]) -> list[tuple]:
    return [(o["op"], o["src"], o["dst"]) for o in ops if o["will"] == "ok"]


# --- sort this file / sort all ------------------------------------------------------------


def test_sort_this_file_previews_and_changes_nothing(world_client, tmp_path):
    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    p = plan_for(plans, "Godzilla.1954.1080p.mkv")
    frozen = _freeze(tmp_path)
    r = c.post("/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["preview"] is True and body["preview_token"]
    assert ("move", p["src"], p["dst"]) in _file_ops(body["ops"])
    for o in body["ops"]:
        assert set(o) >= {"op", "src", "dst", "size", "will", "reason"}
    _unchanged(tmp_path, *frozen)


def test_sort_all_previews_and_changes_nothing(world_client, tmp_path):
    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    frozen = _freeze(tmp_path)
    r = c.post("/api/v1/plans/apply", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["preview"] is True
    moved = {(o["src"], o["dst"]) for o in body["ops"] if o["op"] == "move"}
    assert {(p["src"], p["dst"]) for p in plans} <= moved
    assert body["count"] == sum(1 for o in body["ops"] if o["will"] == "ok")
    _unchanged(tmp_path, *frozen)


def test_apply_with_token_runs_exactly_the_previewed_ops(world_client, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.models import JournalOp

    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    ids = [p["file_id"] for p in season_pair(plans)] + [plan_for(plans, "Godzilla.1954.1080p.mkv")["file_id"]]
    prev = c.post("/api/v1/plans/apply", json={"file_ids": ids}).json()
    r = c.post(f"/api/v1/plans/apply?preview=false&preview_token={prev['preview_token']}",
               json={"file_ids": ids})
    assert r.status_code == 200, r.text
    assert r.json()["applied"] == 3
    with new_session() as db:
        ran = [(j.op, j.src, j.dst) for j in db.query(JournalOp).order_by(JournalOp.id)
               if j.op not in ("mkdir", "rmdir", "nfo", "setting") and j.status == "done"]
    assert sorted(ran) == sorted(_file_ops(prev["ops"]))
    # Applying from the dialog does not turn preview mode off.
    assert c.get("/api/v1/settings").json()["dry_run"] is True


def test_stale_token_gets_409_and_changes_nothing(world_client, tmp_path):
    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    prev = c.post("/api/v1/plans/apply", json={}).json()
    # Something changes: one file is sorted on its own in between.
    one = plan_for(plans, "Godzilla.1954.1080p.mkv")
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": [one["file_id"]]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text
    frozen = _freeze(tmp_path)
    r = c.post(f"/api/v1/plans/apply?preview=false&preview_token={prev['preview_token']}", json={})
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Something changed since the preview; preview again"
    _unchanged(tmp_path, *frozen)


def test_preview_false_without_a_token_is_refused_in_preview_mode(world_client, tmp_path):
    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    frozen = _freeze(tmp_path)
    r = c.post("/api/v1/plans/apply?preview=false", json={})
    assert r.status_code == 409, r.text
    _unchanged(tmp_path, *frozen)


def test_preview_mode_off_sorts_at_once(world_client, tmp_path):
    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    c.patch("/api/v1/settings", json={"dry_run": False})
    p = plan_for(plans, "Godzilla.1954.1080p.mkv")
    r = c.post("/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text
    assert Path(p["dst"]).exists()


def test_preview_true_previews_even_when_preview_mode_is_off(world_client, tmp_path):
    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    c.patch("/api/v1/settings", json={"dry_run": False})
    frozen = _freeze(tmp_path)
    r = c.post("/api/v1/plans/apply?preview=true", json={})
    assert r.status_code == 200 and r.json()["preview"] is True
    _unchanged(tmp_path, *frozen)


# --- undo, revert --------------------------------------------------------------------------


def test_undo_and_revert_preview_and_change_nothing(world_client, tmp_path):
    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    p = plan_for(plans, "Godzilla.1954.1080p.mkv")
    assert say_so(c, "/api/v1/plans/apply", json={"file_ids": [p["file_id"]]}).json()["applied"] == 1
    change = c.get("/api/v1/history").json()["items"][0]
    frozen = _freeze(tmp_path)
    for path in (f"/api/v1/files/{p['file_id']}/undo", f"/api/v1/history/{change['id']}/revert"):
        r = c.post(path)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["preview"] is True, path
        assert [(o["op"], o["src"], o["dst"]) for o in body["ops"]] == [("putback", p["dst"], p["src"])]
        _unchanged(tmp_path, *frozen)
    # ...then the explicit say-so puts it back.
    r = say_so(c, f"/api/v1/history/{change['id']}/revert")
    assert r.status_code == 200, r.text
    assert Path(p["src"]).exists() and not Path(p["dst"]).exists()


# --- duplicates: approve / restore / cleanup ----------------------------------------------


@pytest.fixture
def dup_lib(client, tmp_path, monkeypatch):
    import mediamaster.duplicates.executor as ex

    monkeypatch.setattr(ex, "_default_probe", fake_probe)
    return setup_library(client, tmp_path, dry_run=True)


def _dup_pair(lib):
    keep = write(lib["movies"] / "Film (2001)" / "Film (2001).mkv", A)
    dup = write(lib["movies"] / "Film (2001) copy" / "Film (2001).mkv", B)
    side = write(lib["movies"] / "Film (2001) copy" / "Film (2001).nfo", b"<movie/>")
    return keep, dup, side


def test_duplicate_deletion_previews_and_changes_nothing(client, dup_lib, tmp_path):
    from mediamaster.db import new_session

    keep, dup, side = _dup_pair(dup_lib)
    with new_session() as db:
        gid = make_group(db, [keep, dup], keep)
    frozen = _freeze(tmp_path)
    r = client.post("/api/v1/duplicates/execute", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["preview"] is True and body["preview_token"]
    ops = {(o["op"], o["src"]) for o in body["ops"]}
    assert ("quarantine", str(dup)) in ops and ("quarantine", str(side)) in ops
    q = next(o for o in body["ops"] if o["src"] == str(dup))
    assert ".mediamaster-trash" in q["dst"] and q["size"] == len(B)
    _unchanged(tmp_path, *frozen)
    # Apply with the token: exactly these ops run, and the group is carried out.
    r = client.post(f"/api/v1/duplicates/execute?preview=false&preview_token={body['preview_token']}", json={})
    assert r.status_code == 200, r.text
    assert r.json()["executed"] == 1
    assert not dup.exists() and Path(q["dst"]).read_bytes() == B
    with new_session() as db:
        from mediamaster.models import JournalOp

        ran = {(j.op, j.src, j.dst) for j in db.query(JournalOp) if j.op == "quarantine"}
    assert ran == {(o["op"], o["src"], o["dst"]) for o in body["ops"] if o["op"] == "quarantine"}
    assert gid


def test_restore_and_cleanup_preview_and_change_nothing(client, dup_lib, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.history import purge_quarantine

    keep, dup, side = _dup_pair(dup_lib)
    with new_session() as db:
        make_group(db, [keep, dup], keep)
    assert say_so(client, "/api/v1/duplicates/execute", json={}).json()["executed"] == 1
    change = client.get("/api/v1/history").json()["items"][0]
    assert change["kind"] == "duplicates" and change["revertible"] is True
    frozen = _freeze(tmp_path)
    r = client.post(f"/api/v1/history/{change['id']}/revert")
    assert r.status_code == 200 and r.json()["preview"] is True, r.text
    assert {o["op"] for o in r.json()["ops"]} == {"restore"}
    _unchanged(tmp_path, *frozen)
    # Cleanup in preview mode: with the change outside the window and past the day limit,
    # the preview lists the permanent deletions, and nothing goes.
    client.patch("/api/v1/settings", json={"history_keep": 1})
    with new_session() as db:
        from mediamaster.models import ChangeSet

        db.add(ChangeSet(batch="newer-change", kind="sort", trigger="user", title="Sorted 1 file",
                         counts="{}", status="done"))
        db.commit()
    frozen = _freeze(tmp_path)
    with new_session() as db:
        from mediamaster.models import utcnow

        res = purge_quarantine(db, preview=True, now=utcnow() + timedelta(days=31))
    assert res["preview"] is True
    assert {o["op"] for o in res["ops"]} == {"delete"} and len(res["ops"]) == 2
    _unchanged(tmp_path, *frozen)
    r = client.post("/api/v1/quarantine/cleanup")
    assert r.status_code == 200 and r.json()["preview"] is True, r.text
    _unchanged(tmp_path, *frozen)


def test_watcher_never_sorts_in_preview_mode(world_client, tmp_path):
    from organize_util import run

    c = world_client
    staging, lib, plans = planned(c, tmp_path)
    frozen = _freeze(tmp_path)
    run(c)
    _unchanged(tmp_path, *frozen)
