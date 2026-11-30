"""Phase 8 review fixes: each test reproduces one finding of the independent review.

1. A crash between a journaled step and its status update is reconciled at startup.
2. The nightly prune never removes a change that can still be reverted or whose quarantine
   files still exist, and prunes whole changes only.
3. The old Undo endpoints obey History's rules (window, kind, backfilled, overlap, preview).
4. A file whose put-back fails partway is rolled back: fully put back or untouched.
5. Migration 0009 maps each trashed file to the path the old trash really used (.1, .1.2).
6. The quarantine cleanup removes a file only while it is still the app's copy.

Every file is generated under pytest's tmp_path."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from dup_util import fake_probe, make_group, setup_library, write
from history_util import changes, plan_for, planned
from organize_util import load_anime, make_client, setup_admin

A = b"A" * 5000
B = b"B" * 3000


class Crash(BaseException):
    """The process dies here (BaseException: no except clause in the app catches it)."""


@pytest.fixture
def world_client(config_dir, monkeypatch):
    c, world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        load_anime(c)
        yield c


@pytest.fixture
def dup_lib(client, tmp_path, monkeypatch):
    import mediamaster.duplicates.executor as ex
    monkeypatch.setattr(ex, "_default_probe", fake_probe)
    return setup_library(client, tmp_path, dry_run=False)


def _dup(lib):
    from mediamaster.db import new_session
    keep = write(lib["movies"] / "Film (2001)" / "Film (2001).mkv", A)
    dup = write(lib["movies"] / "Film (2001) copy" / "Film (2001).mkv", B)
    with new_session() as db:
        gid = make_group(db, [keep, dup], keep)
    return keep, dup, gid


def _sorted(c, tmp_path, name="Godzilla.1954.1080p.mkv"):
    staging, lib, plans = planned(c, tmp_path)
    assert c.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200
    p = plan_for(plans, name)
    r = c.post("/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text
    return p, plans


def _rows(batch=None):
    from mediamaster.db import new_session
    from mediamaster.models import JournalOp
    with new_session() as db:
        q = select(JournalOp).order_by(JournalOp.id)
        if batch:
            q = q.where(JournalOp.batch == batch)
        return list(db.scalars(q))


def _crash_quarantine(c, tmp_path, monkeypatch):
    """Duplicates run that dies right after the quarantine rename."""
    import mediamaster.duplicates.executor as ex
    from mediamaster.db import new_session

    monkeypatch.setattr(ex, "_default_probe", fake_probe)
    lib = setup_library(c, tmp_path, dry_run=False)
    keep, dup, gid = _dup(lib)
    real = ex._dispose

    def crashing(*a, **k):
        real(*a, **k)
        raise Crash()

    monkeypatch.setattr(ex, "_dispose", crashing)
    with new_session() as db:
        with pytest.raises(Crash):
            ex.execute_approved(db, None, dry_run=False)
    monkeypatch.setattr(ex, "_dispose", real)
    assert not dup.exists()
    q = next(j for j in _rows() if j.op == "quarantine")
    assert q.status == "pending" and Path(q.dst).read_bytes() == B
    return lib, keep, dup, q


def _restart():
    from mediamaster.app import create_app
    c = TestClient(create_app())
    return c


def _login(c):
    r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "correct horse"})
    assert r.status_code in (200, 204), r.text


# --- 1. crash recovery ------------------------------------------------------------------------


def test_crash_after_quarantine_rename_is_recovered_at_startup(config_dir, tmp_path, monkeypatch):
    from mediamaster.app import create_app
    with TestClient(create_app()) as c:
        lib, keep, dup, q = _crash_quarantine(c, tmp_path, monkeypatch)
    with _restart() as c:  # the app starts again
        _login(c)
        row = next(j for j in _rows() if j.id == q.id)
        assert row.status == "done"
        item = changes(c)[0]
        assert item["kind"] == "duplicates" and item["status"] in ("done", "partial"), item
        assert item["revertible"] is True and item["counts"]["quarantined"] == 1
        summ = c.get("/api/v1/quarantine/summary").json()
        assert summ["files"] == 1 and summ["bytes"] == len(B)
        r = c.post(f"/api/v1/history/{item['id']}/revert")
        assert r.status_code == 200, r.text
        assert r.json()["restored"] == 1
        assert dup.read_bytes() == B and not Path(q.dst).exists()


def test_recovered_quarantine_file_follows_normal_retention(config_dir, tmp_path, monkeypatch):
    from mediamaster.app import create_app
    from mediamaster.db import new_session
    from mediamaster.history import purge_quarantine
    from mediamaster.models import ChangeSet, utcnow

    with TestClient(create_app()) as c:
        lib, keep, dup, q = _crash_quarantine(c, tmp_path, monkeypatch)
    with _restart() as c:
        _login(c)
        c.patch("/api/v1/settings", json={"history_keep": 1})
        with new_session() as db:
            db.add(ChangeSet(batch="newer", kind="sort", trigger="user", title="Sorted 1 file",
                             counts="{}", status="done", created_at=utcnow(), finished_at=utcnow()))
            db.commit()
            res = purge_quarantine(db, preview=False, now=utcnow() + timedelta(days=45))
        assert res["deleted"] == 1 and not Path(q.dst).exists()


def test_crash_with_ambiguous_disk_state_marks_the_row_failed_and_touches_nothing(
        config_dir, tmp_path, monkeypatch):
    from mediamaster.app import create_app
    with TestClient(create_app()) as c:
        lib, keep, dup, q = _crash_quarantine(c, tmp_path, monkeypatch)
    dup.write_bytes(b"another file")  # now there is a file at both places
    with _restart() as c:
        _login(c)
        row = next(j for j in _rows() if j.id == q.id)
        assert row.status == "failed" and row.error and "both" in row.error, row.error
        assert dup.read_bytes() == b"another file" and Path(q.dst).read_bytes() == B
        item = changes(c)[0]
        assert item["status"] != "running"


def test_crash_mid_revert_step_is_recovered(world_client, tmp_path, monkeypatch):
    import mediamaster.organize.apply as ap
    from mediamaster.db import new_session
    from mediamaster.history import recover_interrupted

    c = world_client
    p, _ = _sorted(c, tmp_path)
    sort = changes(c)[0]
    real = ap._undo_step

    def crashing(j, src, dst, allowed):
        real(j, src, dst, allowed)
        raise Crash()

    monkeypatch.setattr(ap, "_undo_step", crashing)
    with new_session() as db:
        from mediamaster.models import JournalOp
        ops = list(db.scalars(select(JournalOp).where(JournalOp.batch == sort["batch"],
                                                      JournalOp.status == "done")))
        with pytest.raises(Crash):
            ap.revert_ops(db, ops, kind="revert")
    monkeypatch.setattr(ap, "_undo_step", real)
    assert Path(p["src"]).exists() and not Path(p["dst"]).exists()
    stuck = [j for j in _rows() if j.status in ("undoing", "pending")]
    assert stuck
    with new_session() as db:
        out = recover_interrupted(db)
    assert out["changes"] >= 1
    rows = _rows()
    assert not [j for j in rows if j.status in ("undoing", "pending")]
    orig = next(j for j in rows if j.batch == sort["batch"] and j.op == "move" and j.src == p["src"])
    assert orig.status == "undone"
    items = changes(c)
    assert all(i["status"] != "running" for i in items)
    rv = next(i for i in items if i["kind"] == "revert")
    assert rv["status"] in ("done", "partial") and rv["counts"]["put_back"] >= 1


# --- 2. nightly prune ------------------------------------------------------------------------------


def test_prune_keeps_a_change_inside_the_revert_window(world_client, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.maintenance import prune
    from mediamaster.models import ChangeSet, JournalOp, utcnow

    c = world_client
    p, _ = _sorted(c, tmp_path)
    item = changes(c)[0]
    old = utcnow() - timedelta(days=200)
    with new_session() as db:
        db.execute(update(JournalOp).values(created_at=old))
        db.execute(update(ChangeSet).values(created_at=old))
        db.commit()
    n_rows = len(_rows())
    with new_session() as db:
        res = prune(db)
    assert res["journal"] == 0 and res["changes"] == 0
    assert len(_rows()) == n_rows and changes(c)[0]["id"] == item["id"]
    r = c.post(f"/api/v1/history/{item['id']}/revert")
    assert r.status_code == 200, r.text
    assert Path(p["src"]).exists() and not Path(p["dst"]).exists()


def test_prune_keeps_a_change_whose_quarantine_files_exist(client, dup_lib):
    from mediamaster.db import new_session
    from mediamaster.maintenance import prune
    from mediamaster.models import ChangeSet, JournalOp, utcnow

    keep, dup, gid = _dup(dup_lib)
    assert client.post("/api/v1/duplicates/execute", json={}).json()["executed"] == 1
    client.patch("/api/v1/settings", json={"history_keep": 1})
    old = utcnow() - timedelta(days=200)
    with new_session() as db:
        db.execute(update(JournalOp).values(created_at=old))
        db.execute(update(ChangeSet).values(created_at=old))
        db.add(ChangeSet(batch="newer", kind="sort", trigger="user", title="Sorted 1 file",
                         counts="{}", status="done", created_at=utcnow(), finished_at=utcnow()))
        db.commit()
    dup_change = next(i for i in changes(client) if i["kind"] == "duplicates")
    assert dup_change["revertible"] is False  # outside the window now
    before = [j.id for j in _rows(dup_change["batch"])]
    with new_session() as db:
        prune(db)
    assert [j.id for j in _rows(dup_change["batch"])] == before  # whole change kept
    assert any(i["id"] == dup_change["id"] for i in changes(client))


def test_prune_removes_old_finished_changes_whole(world_client, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.maintenance import prune
    from mediamaster.models import ChangeSet, JournalOp, utcnow

    c = world_client
    p, _ = _sorted(c, tmp_path)
    sort = changes(c)[0]
    c.patch("/api/v1/settings", json={"history_keep": 1})
    old = utcnow() - timedelta(days=200)
    with new_session() as db:
        db.execute(update(JournalOp).values(created_at=old))
        db.execute(update(ChangeSet).values(created_at=old))
        db.add(ChangeSet(batch="newer", kind="sort", trigger="user", title="Sorted 1 file",
                         counts="{}", status="done", created_at=utcnow(), finished_at=utcnow()))
        db.commit()
    with new_session() as db:
        res = prune(db)
    assert res["changes"] == 1 and res["journal"] > 0
    assert _rows(sort["batch"]) == []
    assert all(i["id"] != sort["id"] for i in changes(c))


# --- 3. old Undo endpoints follow History's rules ---------------------------------------------


def test_journal_undo_of_a_revert_change_is_refused(world_client, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.models import JournalOp

    c = world_client
    p, _ = _sorted(c, tmp_path)
    ch = changes(c)[0]
    assert c.post(f"/api/v1/history/{ch['id']}/revert").status_code == 200
    rv = changes(c)[0]
    assert rv["kind"] == "revert"
    with new_session() as db:
        op_id = db.scalar(select(JournalOp.id).where(JournalOp.batch == rv["batch"], JournalOp.op == "move"))
    n = len(changes(c))
    r = c.post(f"/api/v1/journal/{op_id}/undo?whole_batch=true")
    assert r.status_code == 409, r.text
    assert "can't be reverted" in r.json()["detail"]
    r = c.post(f"/api/v1/journal/{op_id}/undo")
    assert r.status_code == 409, r.text
    assert Path(p["src"]).exists() and not Path(p["dst"]).exists() and len(changes(c)) == n


def test_old_undo_endpoints_refuse_too_old_backfilled_and_overlapping(world_client, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.models import ChangeSet, JournalOp, utcnow

    c = world_client
    p, plans = _sorted(c, tmp_path)
    first = changes(c)[0]
    with new_session() as db:
        op_id = db.scalar(select(JournalOp.id).where(JournalOp.batch == first["batch"],
                                                     JournalOp.op == "move"))
    # Overlap: a newer change touched the same file.
    with new_session() as db:
        db.add(ChangeSet(batch="newer-touch", kind="sort", trigger="user", title="Moved it on",
                         counts="{}", status="done", created_at=utcnow(), finished_at=utcnow()))
        db.add(JournalOp(batch="newer-touch", op="move", src=p["dst"], dst=p["dst"] + ".x",
                         status="done", created_at=utcnow()))
        db.commit()
    # Phase 10 part 4 (plan §5.5): the overlap refusal is replaced. The undo follows the file by
    # its chain and is not refused for the newer change; a preview shows it and changes nothing.
    for url in (f"/api/v1/files/{p['file_id']}/undo?preview=true", f"/api/v1/journal/{op_id}/undo?preview=true",
                f"/api/v1/journal/{op_id}/undo?whole_batch=true&preview=true"):
        r = c.post(url)
        assert r.status_code == 200 and r.json()["preview"] is True, (url, r.text)
    assert Path(p["dst"]).exists()
    with new_session() as db:
        db.execute(sa.delete(JournalOp).where(JournalOp.batch == "newer-touch"))
        db.execute(sa.delete(ChangeSet).where(ChangeSet.batch == "newer-touch"))
        db.commit()
    # Too old: outside the window.
    c.patch("/api/v1/settings", json={"history_keep": 1})
    with new_session() as db:
        db.add(ChangeSet(batch="newer", kind="sort", trigger="user", title="Sorted 1 file",
                         counts="{}", status="done", created_at=utcnow(), finished_at=utcnow()))
        db.commit()
    for url in (f"/api/v1/files/{p['file_id']}/undo", f"/api/v1/journal/{op_id}/undo?whole_batch=true"):
        r = c.post(url)
        assert r.status_code == 409 and "too old" in r.json()["detail"], (url, r.text)
    c.patch("/api/v1/settings", json={"history_keep": 10})
    # Backfilled.
    with new_session() as db:
        db.execute(update(ChangeSet).where(ChangeSet.id == first["id"]).values(backfilled=True))
        db.commit()
    r = c.post(f"/api/v1/files/{p['file_id']}/undo")
    assert r.status_code == 409 and "before history existed" in r.json()["detail"], r.text
    assert Path(p["dst"]).exists() and not Path(p["src"]).exists()


def test_old_undo_endpoint_previews_in_preview_mode_and_needs_the_token(world_client, tmp_path):
    from mediamaster.db import new_session
    from mediamaster.models import JournalOp

    c = world_client
    p, _ = _sorted(c, tmp_path)
    first = changes(c)[0]
    with new_session() as db:
        op_id = db.scalar(select(JournalOp.id).where(JournalOp.batch == first["batch"],
                                                     JournalOp.op == "move"))
    c.patch("/api/v1/settings", json={"dry_run": True})
    r = c.post(f"/api/v1/journal/{op_id}/undo?whole_batch=true")
    assert r.status_code == 200 and r.json()["preview"] is True
    assert Path(p["dst"]).exists() and len(changes(c)) == 1
    r2 = c.post(f"/api/v1/journal/{op_id}/undo?whole_batch=true&preview=false")
    assert r2.status_code == 409 and Path(p["dst"]).exists()
    tok = r.json()["preview_token"]
    r3 = c.post(f"/api/v1/journal/{op_id}/undo?whole_batch=true&preview=false&preview_token={tok}")
    assert r3.status_code == 200 and r3.json()["undone_files"] == 1, r3.text
    assert Path(p["src"]).exists() and not Path(p["dst"]).exists()


# --- 4. a file is fully put back or untouched -------------------------------------------------


def _inception(c, tmp_path):
    staging, lib, plans = planned(c, tmp_path)
    assert c.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200
    p = next(p for p in plans if "Inception" in p["src"] and p["src"].endswith(".mkv"))
    r = c.post("/api/v1/plans/apply", json={"file_ids": [p["file_id"]]})
    assert r.status_code == 200 and r.json()["applied"] == 1, r.text
    srt_src = Path(p["src"]).with_name("Inception (2010).en.srt")
    srt_dst = Path(p["dst"]).with_name(Path(p["dst"]).stem + ".en.srt")
    assert srt_dst.exists() and not srt_src.exists()
    return p, srt_src, srt_dst


def test_failed_step_rolls_back_the_files_other_steps(world_client, tmp_path, monkeypatch):
    import mediamaster.organize.apply as ap
    c = world_client
    p, srt_src, srt_dst = _inception(c, tmp_path)
    ch = changes(c)[0]
    real = ap._undo_step

    def racing(j, src, dst, allowed):
        if j.op == "move" and str(src) == p["src"]:
            src.write_bytes(b"appeared meanwhile")
        return real(j, src, dst, allowed)

    monkeypatch.setattr(ap, "_undo_step", racing)
    r = c.post(f"/api/v1/history/{ch['id']}/revert")
    body = r.json()
    assert srt_dst.exists() and not srt_src.exists(), "the subtitle was not rolled back"
    assert Path(p["dst"]).exists()
    assert r.status_code == 200 and body["put_back"] == 0 and body["status"] == "failed", body
    rv = changes(c)[0]
    assert rv["counts"]["put_back"] == 0 and rv["status"] == "failed", rv
    sort = next(i for i in changes(c) if i["id"] == ch["id"])
    assert sort["reverted_at"] is None and sort["revertible"] is True
    assert all(j.status == "done" for j in _rows(ch["batch"]) if j.op == "move")


def test_undo_file_reports_partial_instead_of_409_when_something_moved(world_client, tmp_path,
                                                                        monkeypatch):
    import mediamaster.organize.apply as ap
    c = world_client
    p, srt_src, srt_dst = _inception(c, tmp_path)
    real = ap._undo_step

    def racing(j, src, dst, allowed):
        if j.op == "move" and str(src) == p["src"]:
            src.write_bytes(b"appeared meanwhile")
            srt_dst.write_bytes(b"and here too")  # the rollback of the subtitle can't run either
        return real(j, src, dst, allowed)

    monkeypatch.setattr(ap, "_undo_step", racing)
    r = c.post(f"/api/v1/files/{p['file_id']}/undo")
    assert r.status_code == 200, r.text
    body = r.json()
    assert srt_src.exists() and srt_dst.read_bytes() == b"and here too"
    assert body["put_back"] == 1 and body["status"] == "partial" and body["refused"], body


# --- 5. migration backfill and the old trash's collision names ---------------------------------


def test_backfill_maps_collision_suffixes_and_records_unmatched_as_delete(tmp_path):
    from test_migration_0009 import _alembic

    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "mm.db")
    _alembic(eng, "0008")
    data = tmp_path / "data"
    movies = data / "Movies"
    movies.mkdir(parents=True)
    day = "2026-11-20"
    x = data / ".mediamaster-trash" / day / "Movies" / "F copy" / "F.en.srt"
    x1 = x.with_name("F.en.1.srt")
    x12 = x.with_name("F.en.1.2.srt")
    x.parent.mkdir(parents=True)
    x.write_bytes(b"first")
    x1.write_bytes(b"second!")
    x12.write_bytes(b"third!!!!")
    p = f"{movies}/F copy/F.en.srt"
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO library_root (category, path, organize_in_place, deletions_allowed, "
                          "created_at) VALUES ('movie', :p, 1, 1, '2026-11-01 00:00:00')"), {"p": str(movies)})
        for gid, at, size in ((3, f"{day} 10:00:00", 5), (4, f"{day} 12:00:00", 7),
                              (5, f"{day} 13:00:00", 9), (6, f"{day} 14:00:00", 11)):
            c.execute(sa.text("INSERT INTO deletion_audit (at, path, size, hash, group_id, keeper_path, mode, "
                              "kind, freed) VALUES (:at, :p, :s, '', :g, '/k', 'trashed', 'sidecar', 0)"),
                      dict(at=at, p=p, g=gid, s=size))
    _alembic(eng, "head")
    with eng.connect() as c:
        rows = c.execute(sa.text("SELECT op, dst, size FROM journal_op WHERE op IN ('quarantine','delete') "
                                 "ORDER BY id")).all()
    eng.dispose()
    assert [(r[0], r[1]) for r in rows] == [("quarantine", str(x)), ("quarantine", str(x1)),
                                            ("quarantine", str(x12)), ("delete", "")], rows


# --- 6. the cleanup removes only the app's own copy ----------------------------------------------


def test_cleanup_skips_a_different_file_at_the_quarantine_path(client, dup_lib, monkeypatch):
    import mediamaster.duplicates.executor as ex
    from mediamaster.db import new_session
    from mediamaster.history import purge_quarantine
    from mediamaster.models import ChangeSet, utcnow

    keep, dup, gid = _dup(dup_lib)
    assert client.post("/api/v1/duplicates/execute", json={}).json()["executed"] == 1
    q = next(j for j in _rows() if j.op == "quarantine")
    qp = Path(q.dst)
    st = os.stat(qp)
    qp.write_bytes(b"Z" * len(B))  # same size, same mtime, other bytes: only the hash tells
    os.utime(qp, ns=(st.st_atime_ns, st.st_mtime_ns))
    client.patch("/api/v1/settings", json={"history_keep": 1})
    removed = []
    real = ex._remove_file
    monkeypatch.setattr(ex, "_remove_file", lambda p: (removed.append(str(p)), real(p)))
    with new_session() as db:
        db.add(ChangeSet(batch="newer", kind="sort", trigger="user", title="Sorted 1 file",
                         counts="{}", status="done", created_at=utcnow(), finished_at=utcnow()))
        db.commit()
        prev = purge_quarantine(db, preview=True, now=utcnow() + timedelta(days=45))
        assert prev["ops"][0]["will"] == "refused"
        res = purge_quarantine(db, preview=False, now=utcnow() + timedelta(days=45))
    assert res["deleted"] == 0 and removed == [] and qp.read_bytes() == b"Z" * len(B)
    cleanup = changes(client)[0]
    assert cleanup["kind"] == "cleanup" and cleanup["counts"]["refused"] == 1
    d = next(j for j in _rows(cleanup["batch"]) if j.op == "delete")
    assert d.status == "refused" and "left in place" in d.error
    # A file of another size is skipped too, and the next cleanup does not try again.
    with new_session() as db:
        res = purge_quarantine(db, preview=False, now=utcnow() + timedelta(days=46))
    assert res["deleted"] == 0 and qp.exists() and removed == []
    assert client.get("/api/v1/quarantine/summary").json()["files"] == 0


def test_purge_quarantined_refuses_a_changed_file_directly(client, dup_lib):
    import mediamaster.duplicates.executor as ex

    keep, dup, gid = _dup(dup_lib)
    assert client.post("/api/v1/duplicates/execute", json={}).json()["executed"] == 1
    q = next(j for j in _rows() if j.op == "quarantine")
    Path(q.dst).write_bytes(b"something else")
    with pytest.raises(ex.RemovalRefused):
        ex.purge_quarantined(q.dst, q.size, q.mtime, q.hash)
    assert Path(q.dst).read_bytes() == b"something else"


def test_undo_after_a_newer_move_follows_the_file_live(world_client, tmp_path):
    """Review of the Phase 8/9 rewrites (plan §5.5, §10.2): the overlap rule is replaced by following
    the file. The earlier test checks only the preview; this one runs the undo live after a newer
    move really happened on disk, and checks where the file ends up (its original place)."""
    from mediamaster.db import new_session
    from mediamaster.models import ChangeSet, JournalOp, utcnow

    c = world_client
    p, plans = _sorted(c, tmp_path)
    first = changes(c)[0]
    with new_session() as db:
        op_id = db.scalar(select(JournalOp.id).where(JournalOp.batch == first["batch"],
                                                     JournalOp.op == "move"))
    newer = p["dst"] + ".x"
    os.rename(p["dst"], newer)  # a newer change really moved the file, and it is journaled so
    with new_session() as db:
        uid = db.get(JournalOp, op_id).uid  # the file's chain follows its uid (plan §5.3)
        db.add(ChangeSet(batch="newer-real", kind="sort", trigger="user", title="Moved it on",
                         counts="{}", status="done", created_at=utcnow(), finished_at=utcnow()))
        db.add(JournalOp(batch="newer-real", op="move", src=p["dst"], dst=newer, status="done", uid=uid,
                         created_at=utcnow(), size=os.path.getsize(newer), mtime=os.path.getmtime(newer)))
        db.commit()
    r = c.post(f"/api/v1/journal/{op_id}/undo")
    assert r.status_code in (200, 202), (r.status_code, r.text)
    if r.status_code == 202:
        import time

        for _ in range(100):
            if Path(p["src"]).exists():
                break
            time.sleep(0.1)
    assert Path(p["src"]).exists(), "the undo did not bring the file back to its original place"
    assert not Path(newer).exists() and not Path(p["dst"]).exists()
