"""Owner report 2026-12-07: "media master takes so long to sort". A sort preview of a 9,226-file library took
42 s on TOWER: every path asked the lock table through a session of its own (twice), and every path was
resolved three times. And a scan whose finish hit `database is locked` never let go of its folder, so later
jobs on that folder waited behind it for ever. These tests pin the fixes."""

from __future__ import annotations

import os

import pytest
from sqlalchemy.exc import OperationalError

from p10_fixtures import make_file, settle_job_runner

from mediamaster.activity.runner import JobRunner, _with_retry, runner
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr.locks import LockSnapshot, is_locked, set_file_lock, set_folder_lock


@pytest.fixture
def lock_db(tmp_path):
    settle_job_runner()
    init_db(tmp_path / "locks.db")
    yield tmp_path
    settle_job_runner()
    dispose_db()


def test_the_lock_snapshot_answers_like_is_locked(lock_db):
    root = lock_db / "lib"
    locked_file = make_file(root / "A" / "locked.mkv", 2048, seed=1)
    in_folder = make_file(root / "B" / "inside.mkv", 2048, seed=2)
    free = make_file(root / "C" / "free.mkv", 2048, seed=3)
    moved = make_file(root / "D" / "moved.mkv", 2048, seed=4)
    with new_session() as db:
        set_file_lock(db, str(locked_file), True)
        set_folder_lock(db, str(root / "B"), True)
        set_file_lock(db, str(moved), True)
        db.commit()
    by_hand = root / "E" / "renamed.mkv"  # a locked file moved by hand: found by its inode (rule L1 b)
    by_hand.parent.mkdir(parents=True)
    os.rename(moved, by_hand)
    paths = [locked_file, in_folder, free, by_hand, root / "B", root / "nowhere.mkv", root / "B" / "new" / "x.mkv"]
    with new_session() as db:
        snap = LockSnapshot(db)
        for p in paths:
            assert snap.check(str(p)) == is_locked(str(p), db), p
    assert snap.check(str(free)) is None and snap.check(str(in_folder)).kind == "folder"
    assert snap.check(str(by_hand)).path == str(moved)


def test_no_locks_means_no_lookups(lock_db):
    with new_session() as db:
        snap = LockSnapshot(db)
    assert not snap and snap.check("/anything/at/all.mkv") is None


def test_a_busy_database_is_retried_then_given_up():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise OperationalError("UPDATE job_item", {}, Exception("database is locked"))
        return 7

    assert _with_retry(flaky) == 7 and len(calls) == 3
    with pytest.raises(OperationalError):
        _with_retry(lambda: (_ for _ in ()).throw(OperationalError("x", {}, Exception("no such table"))))


def test_a_job_whose_finish_cannot_be_written_still_frees_its_folder(lock_db, monkeypatch):
    """The scan on TOWER kept `/data/TV` for ever after `database is locked` in its finish; the next
    job on the same folder must still run."""
    def always_locked(*_a, **_k):
        raise OperationalError("UPDATE job_item", {}, Exception("database is locked"))

    monkeypatch.setattr(JobRunner, "_close_items", staticmethod(always_locked))
    first = runner.start("sort", "first", "you", lock_keys=["lr:42"], run=lambda ctx: {"ok": 1})
    runner.wait(first["id"], timeout=30)
    monkeypatch.undo()
    second = runner.start("sort", "second", "you", lock_keys=["lr:42"], run=lambda ctx: {"ok": 2})
    assert runner.wait(second["id"], timeout=10)["status"] == "done"
