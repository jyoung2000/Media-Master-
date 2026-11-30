"""Phase 10, Part 3: independent review, reproduction tests (docs/audits/2026-11-30-phase10-part3-review.md).

Each test is xfail(strict=True): it fails today because of the finding named in its reason, and the fix
pass removes the mark when it fixes the finding. `pytest tests/test_p10_review_part3.py --runxfail` shows
the failures. Generated files under tmp_path only (Linux)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import select

from p10_fixtures import make_file

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr import rename as RN
from mediamaster.filemgr.locks import is_locked, set_file_lock, set_folder_lock
from mediamaster.history import Change
from mediamaster.models import JournalOp, LibraryRoot, Lock, MediaFile, new_uid, utcnow


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "review3.db")
    yield new_session
    dispose_db()


@pytest.fixture
def lib(tmp_path, db):
    root = tmp_path / "lib" / "Movies"
    root.mkdir(parents=True)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(root)))
        s.commit()
    return root


def _mf(s, path: Path, role: str = "video", parent: MediaFile | None = None) -> MediaFile:
    st = os.lstat(path)
    m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role=role,
                  parent_id=parent.id if parent else None, dev=st.st_dev, inode=st.st_ino,
                  size=st.st_size, mtime=st.st_mtime, state="planned",
                  first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
    s.add(m)
    s.commit()
    return m


def _rename_folder(s, folder: Path, name: str) -> None:
    plan = RN.plan_folder(s, str(folder), name)
    ch = Change(s, "f-" + new_uid()[:8], "rename", "user", "t")
    RN.apply_folder(ch, folder, folder.parent / plan.new_name)


# --- P3-I1: a folder rename rewrites rows and locks of other folders (LIKE without ESCAPE, case-blind) ----


@pytest.mark.xfail(strict=True, reason="P3-I1")
def test_folder_rename_leaves_rows_and_locks_of_a_like_named_folder(db, lib):
    """`move_rows` (filemgr/rename.py:127,131) matches with `startswith`, i.e. LIKE 'prefix%' with no
    ESCAPE: `_` is a wildcard and SQLite's LIKE ignores case. Renaming `a_b` moves the row and the lock
    of `aXb/y.mkv` too, so that file loses its lock on disk while the lock row points at a path that
    does not exist."""
    mine = make_file(lib / "a_b" / "x.mkv", 1000, 1)
    other = make_file(lib / "aXb" / "y.mkv", 1000, 2)
    with db() as s:
        _mf(s, mine)
        oid = _mf(s, other).id
        set_file_lock(s, str(other), True)
        s.commit()
        _rename_folder(s, lib / "a_b", "c")
    assert other.is_file()  # the disk is right ...
    with db() as s:
        assert s.get(MediaFile, oid).path == str(other)  # ... the row is not
        assert is_locked(str(other), s) is not None, "aXb/y.mkv lost its lock to the rename of a_b"


@pytest.mark.xfail(strict=True, reason="P3-I1")
def test_folder_rename_next_to_a_case_twin_keeps_the_app_startable(db, lib):
    """On Linux `Show` and `show` are two folders. Renaming `Show` also matches `show/` (case-blind
    LIKE); both rows become `Series/a.mkv`, the unique index on media_file.path refuses the flush after
    the folder has been renamed on disk, the movedir row stays pending, and startup recovery replays the
    same rewrite (history._follow -> move_rows) and raises again: the app cannot start."""
    from mediamaster import history

    a = make_file(lib / "Show" / "a.mkv", 1000, 3)
    b = make_file(lib / "show" / "a.mkv", 1000, 4)
    with db() as s:
        _mf(s, a)
        bid = _mf(s, b).id
    with db() as s:
        try:
            _rename_folder(s, lib / "Show", "Series")
        except Exception:  # noqa: BLE001 - the rename's own failure is part of the finding
            s.rollback()
    with db() as s:
        history.recover_interrupted(s)  # must not raise
        assert s.get(MediaFile, bid).path == str(b)
        assert s.scalars(select(JournalOp).where(JournalOp.status == "pending")).all() == []


# --- P3-I2: a folder rename inside a locked folder is not refused -------------------------------------------


@pytest.mark.xfail(strict=True, reason="P3-I2")
def test_folder_rename_inside_a_locked_folder_refused(db, lib):
    """plan_folder (filemgr/rename.py:209) asks `locks_under(src)` only: locks at or below the folder.
    A folder lock on a parent covers everything under it (plan §8.1), so renaming a subfolder of a
    locked folder must be refused; today it runs."""
    f = make_file(lib / "Collection" / "Part 1" / "p1.mkv", 1000, 5)
    with db() as s:
        _mf(s, f)
        set_folder_lock(s, str(lib / "Collection"), True)
        s.commit()
        assert is_locked(str(lib / "Collection" / "Part 1"), s) is not None
        with pytest.raises(RN.RenameError):
            RN.plan_folder(s, str(lib / "Collection" / "Part 1"), "Part One")


# --- P3-I3: a file rename does not check the real path against the configured folders ---------------------


@pytest.mark.xfail(strict=True, reason="P3-I3")
def test_rename_refuses_a_file_whose_real_path_left_the_folders(client, admin, tmp_path):
    """SPEC §13 / prompt rule: resolve real paths and check they are inside the configured folders before
    every write. plan_one (filemgr/rename.py:85-116) has no such check (the delete has one,
    delete.py:64). The library's `Show` folder is replaced by a symlink to a folder outside every root
    after the scan; the rename then renames the file outside."""
    root = tmp_path / "Lib"
    f = make_file(root / "Show" / "a.mkv", 1000, 6)
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(root), organize_in_place=True, deletions_allowed=False))
        s.commit()
        mid = _mf(s, f).id
    outside = tmp_path / "outside" / "Show"
    make_file(outside / "a.mkv", 1000, 7)
    (root / "Show" / "a.mkv").unlink()
    (root / "Show").rmdir()
    os.symlink(outside, root / "Show")
    r = client.post("/api/v1/items/rename", json={"id": mid, "name": "b.mkv", "preview": True})
    if r.status_code == 200 and "preview_token" in r.json():
        client.post("/api/v1/items/rename", json={"id": mid, "name": "b.mkv", "preview": False,
                                                  "preview_token": r.json()["preview_token"]})
    assert (outside / "a.mkv").is_file() and not (outside / "b.mkv").exists(), \
        "a file outside the configured folders was renamed"


# --- P3-I4: case-only rename recovery never moves the file back to its original name ------------------------


@pytest.mark.xfail(strict=True, reason="P3-I4")
def test_case_only_recovery_moves_back_when_the_new_name_is_taken(db, lib, monkeypatch):
    """Prompt §F: when the second step cannot finish because its target is now taken, recovery moves the
    hidden file back to the original name and marks both rows failed with the words.
    history._finish_case_rename (history.py:840-862) returns False when the target exists, and the row is
    then settled `failed` (BOTH) with the user's file left at `.clip.mkv.mm-rename`: a hidden name, out of
    every Files view."""
    from mediamaster import history
    from mediamaster.organize import apply as A

    f = make_file(lib / "Film" / "clip.mkv", 100, 8)
    with db() as s:
        mid = _mf(s, f).id

    class Killed(BaseException):
        pass

    real = A.rename_noreplace
    calls = {"n": 0}

    def dies_on_second(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise Killed()
        return real(src, dst)

    monkeypatch.setattr(A, "rename_noreplace", dies_on_second)
    with db() as s:
        ch = Change(s, "k-" + new_uid()[:8], "rename", "user", "t")
        with pytest.raises(Killed):
            RN.apply_pair(ch, mid, f, f.with_name("Clip.mkv"), 100)
    monkeypatch.setattr(A, "rename_noreplace", real)
    hidden = lib / "Film" / ".clip.mkv.mm-rename"
    assert hidden.exists()
    make_file(lib / "Film" / "Clip.mkv", 50, 9)  # another file takes the new name before the restart
    with db() as s:
        history.recover_interrupted(s)
    assert f.is_file() and not hidden.exists(), "the file was left at its hidden name"


# --- P3-I5: compress and optimize on a selection ignore `preview` in the body; optimize ignores the selection


def _capture_queue(monkeypatch):
    from mediamaster.api import compress_routes

    seen: dict = {}

    def fake_queue_jobs(body, _auth, _db, preview=None, preview_token=None, wait=False):
        seen.update(kind=body.kind, ids=list(body.candidate_ids or []), preview=preview, token=preview_token)
        return {"captured": True}

    monkeypatch.setattr(compress_routes, "queue_jobs", fake_queue_jobs)
    return seen


@pytest.mark.xfail(strict=True, reason="P3-I5")
def test_optimize_acts_on_the_selection_and_honours_body_preview(client, admin, tmp_path, monkeypatch):
    """api/filemgr_actions.py:398-413: images have no media_file row, so the selection never matches a
    picture and the route falls back to every image candidate in the library; and `preview` /
    `preview_token` are read from the query string, so the body's `preview: true` (what every other
    /items action reads) is dropped. With preview mode off this queues the optimisation of every picture
    when the client asked for a preview of one video's folder. (queue_jobs is captured, so this test
    checks only what the route passes to Phase 9.)"""
    from mediamaster.models import CompressCandidate
    from mediamaster.settings_store import set_setting

    root = tmp_path / "Lib"
    v = make_file(root / "Film" / "Film.mkv", 1000, 10)
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(root), organize_in_place=True, deletions_allowed=False))
        s.commit()
        vid = _mf(s, v).id
        for i in range(3):
            p = make_file(root / "Other" / f"poster{i}.jpg", 500, 20 + i)
            s.add(CompressCandidate(kind="image", path=str(p), size=500, mtime=os.stat(p).st_mtime,
                                     verdict="shrink", state="new"))
        s.commit()
        set_setting(s, "dry_run", False)
        s.commit()
    seen = _capture_queue(monkeypatch)
    r = client.post("/api/v1/items/optimize", json={"selection": {"ids": [vid]}, "preview": True})
    assert r.status_code in (200, 400, 409), r.text
    assert seen.get("ids", []) == [], f"optimize queued pictures outside the selection: {seen}"
    if seen:
        assert seen["preview"] is True


@pytest.mark.xfail(strict=True, reason="P3-I5")
def test_compress_honours_preview_in_the_body(client, admin, tmp_path, monkeypatch):
    """POST /items/compress {selection, preview: true}: the body's preview must reach Phase 9's
    queue_jobs (filemgr_actions.py:381-395 reads it from the query string only)."""
    from mediamaster.models import CompressCandidate
    from mediamaster.settings_store import set_setting

    root = tmp_path / "Lib"
    v = make_file(root / "Film" / "Film.mkv", 1000, 11)
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(root), organize_in_place=True, deletions_allowed=False))
        s.commit()
        vid = _mf(s, v).id
        s.add(CompressCandidate(kind="video", path=str(v), size=1000, mtime=os.stat(v).st_mtime,
                                 verdict="shrink", state="new"))
        set_setting(s, "dry_run", False)
        s.commit()
    seen = _capture_queue(monkeypatch)
    client.post("/api/v1/items/compress", json={"selection": {"ids": [vid]}, "preview": True})
    assert seen.get("preview") is True, f"the body's preview did not reach the queue: {seen}"


# --- P3-I6: "Look for duplicates" on a selection is neither scoped nor a job ------------------------------


@pytest.mark.xfail(strict=True, reason="P3-I6")
def test_duplicates_action_is_a_job_on_the_selection(client, admin, tmp_path):
    """Prompt §L: `POST /items/duplicates` looks for duplicates in the selection, as a `duplicates_scan`
    job. filemgr_actions.py:323-330 imports `run_scan` from `duplicates/scan.py`, which has no such
    function (it has `scan(db, file_ids=...)`), so every call fails with ImportError (HTTP 500); and the
    code would scan the whole library inside the request without reading the selection. No Part 3 test
    calls this route."""
    root = tmp_path / "Lib"
    v = make_file(root / "Film" / "Film.mkv", 1000, 12)
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(root), organize_in_place=True, deletions_allowed=False))
        s.commit()
        vid = _mf(s, v).id
    try:
        r = client.post("/api/v1/items/duplicates", json={"selection": {"ids": [vid]}})
    except ImportError as exc:
        pytest.fail(f"POST /items/duplicates raised {exc!r}")
    assert r.status_code == 200, r.text
    assert r.json().get("job_id") is not None, f"not a job: {r.json()}"


# --- P3-M1: rename journal rows carry no mtime ----------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="P3-M1")
def test_rename_rows_record_the_files_mtime(db, lib):
    """Plan §5.2 / prompt §B: every journal row this part writes records uid, dev, inode, size, mtime and
    fingerprint. apply_pair passes mtime=None (filemgr/rename.py:150,151,174), and Change.journal takes
    mtime only from its caller."""
    f = make_file(lib / "Film" / "old.mkv", 2000, 13)
    mtime = os.stat(f).st_mtime
    with db() as s:
        m = _mf(s, f)
        plan = RN.plan_one(s, m, "new.mkv")
        ch = Change(s, "r-" + new_uid()[:8], "rename", "user", "t")
        RN.apply_pair(ch, m.id, *plan.pairs[0][:2], plan.pairs[0][2])
        j = s.scalar(select(JournalOp).where(JournalOp.batch == ch.batch, JournalOp.op == "move"))
        assert j.uid == m.uid and j.fingerprint and j.size == 2000
        assert j.mtime is not None and abs(j.mtime - mtime) < 1e-3


# --- P3-M3 (P2-I1 variation): a sort may move a file onto a path a compress item claims --------------------


@pytest.mark.xfail(strict=True, reason="P3-M3")
def test_sort_into_a_path_claimed_by_a_compress_item_is_refused(config_dir, tmp_path):
    """Plan §3.4: a compress item claims its path, out_path and part_path, and every writer refuses a
    claimed path. The P2-I1 fix checks the sort's sources only; a sort whose target is a compress item's
    claimed out_path still runs. (rename_noreplace means nothing is overwritten: the compress swap
    would then fail instead.)"""
    from mediamaster.activity.runner import runner
    from mediamaster.models import PlanRow, WatchRule
    from mediamaster.organize.apply import PlannedSort, start_sort_job

    init_db(tmp_path / "claims.db")
    try:
        new, libdir = tmp_path / "new", tmp_path / "lib" / "Movies"
        libdir.mkdir(parents=True)
        with new_session() as s:
            s.add(LibraryRoot(category="movie", path=str(libdir), organize_in_place=True, deletions_allowed=False))
            s.add(WatchRule(path=str(new), include_extensions="[]", ignore_patterns="[]"))
            s.commit()
            f = make_file(new / "m0.mkv", 1000, seed=30)
            m = _mf(s, f)
            m.category = "movie"
            dst = libdir / "M0 (2000)" / "M0 (2000).mkv"
            s.add(PlanRow(media_file_id=m.id, action="move", src=str(f), dst=str(dst), status="planned"))
            s.commit()
        other = make_file(libdir / "x.avi", 500, seed=31)
        comp = runner.open_external("compress_video", "Compressing 1 video", [(None, str(other), 500)],
                                    claims=[str(other), str(dst)])
        try:
            assert runner.claimed_by(str(dst)) == "Compressing 1 video"
            with new_session() as s:
                planned = [PlannedSort(p, s.get(MediaFile, p.media_file_id), None, None)
                           for p in s.query(PlanRow).order_by(PlanRow.id).all()]
                job = start_sort_job(s, planned)
            runner.wait(job["id"], timeout=20)
        finally:
            runner.close_external(comp["id"], "stopped")
        assert not dst.exists(), "the sort moved a file onto a path a compress item claims"
    finally:
        runner.shutdown(timeout=10)
        dispose_db()


# --- P3-M4 (P2-M6 variation): finished_recent is the last 20 by id, not the last 20 finished ----------------


@pytest.mark.xfail(strict=True, reason="P3-M4")
def test_long_job_that_finishes_last_is_in_finished_recent(config_dir, tmp_path):
    """activity/runner.py:1173 orders finished jobs by `Job.id desc`: a long scan started first and
    finished last is missing from `finished_recent` once 20 later-started jobs have finished."""
    import threading

    from mediamaster.activity.runner import runner

    init_db(tmp_path / "recent.db")
    try:
        gate = threading.Event()
        long_job = runner.start("scan", "Scanning a big folder", items=None,
                                run=lambda ctx: gate.wait(10) and {}, reader_key="wr:77")
        for _ in range(22):
            runner.wait(runner.start("nfo", "Writing 0 NFO files", items=[], lock_keys=["lr:9"],
                                     run=lambda ctx: {})["id"], timeout=10)
        gate.set()
        runner.wait(long_job["id"], timeout=10)
        ids = [j["id"] for j in runner.snapshot()["finished_recent"]]
        assert long_job["id"] in ids, ids
    finally:
        runner.shutdown(timeout=10)
        dispose_db()


# --- P3-M2 (deterministic form): a Stop the user asked for, pending when the app closes, stays a stop -------

def test_stop_pending_at_shutdown_stays_stopped(tmp_path):
    """Part 2's cross-check (P2-I4 variation): a writer the user is stopping (status `stopping`) when the app
    closes was paused like the others, so its Stop was lost at the restart. The shutdown's own stop is not
    the user's: a writer without a user Stop still ends paused."""
    import threading

    from mediamaster.activity.runner import runner
    from mediamaster.db import dispose_db, init_db

    init_db(tmp_path / "shut.db")
    gate = threading.Event()
    try:
        def body(ctx):
            for item in ctx.items():
                gate.wait(5)
                ctx.checkpoint()
                ctx.done(item)
            return {}

        items = [(None, str(make_file(tmp_path / "a" / f"f{i}.bin", 10, seed=i)), 10) for i in range(3)]
        job = runner.start("sort", "Stop pending", items=items, lock_keys=["lr:77"], run=body)
        end = __import__("time").monotonic() + 5
        while runner.job(job["id"])["status"] not in ("running", "counting") and __import__("time").monotonic() < end:
            __import__("time").sleep(0.02)
        runner.stop(job["id"])
        assert runner.job(job["id"])["status"] == "stopping"
        gate.set()
        runner.shutdown(timeout=10)
        assert runner.job(job["id"])["status"] == "stopped"
    finally:
        gate.set()
        runner.shutdown(timeout=10)
        dispose_db()
