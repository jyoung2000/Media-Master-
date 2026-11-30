"""Phase 10 part 4, fix pass I: the cost of the creation-time lock check (R7-I1) and its batching (R7-M5).

Generated fixtures under tmp_path only. A scan of new files is measured by its SQL statements on the lock table and
by the fingerprints it computes; the lock check runs once per scan (the missing locked files are asked once) and
computes no fingerprint when no new row has the size of a missing locked file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr import merge as merge_mod
from mediamaster.models import Lock, MediaFile
from mediamaster.pipeline import scan as scan_mod
from mediamaster.pipeline.scan import scan_rule
from p10_fixtures import make_file
from sqlalchemy import event, select
from test_p10_review_part4_5 import _lock, _watch

LOCK_SQL = re.compile(r"(FROM|JOIN) lock\b")


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "fix_i.db")
    yield new_session
    dispose_db()


INODE_SQL = re.compile(r"\binode IN \(")


def _new_files(w: Path, n: int, size: int = 1000) -> None:
    for i in range(n):
        make_file(w / f"d{i // 500}" / f"f{i:05d}.mkv", size, 5000 + i)


def test_i_a_first_scan_of_5000_new_files_looks_up_the_locks_once_and_no_more_per_batch(db, tmp_path, monkeypatch):
    """R7-M5: a first scan of 5,000 new files (ten batches of 500), with no file lock, reads the missing locked files
    once for the whole scan and computes no fingerprint; its lock-table statements do not grow with the batches."""
    w = tmp_path / "W"
    r = _watch(db, w)
    _new_files(w, 5000, size=256)
    calls = {"n": 0}
    real = merge_mod.missing_locked_files

    def counted(s):
        calls["n"] += 1
        return real(s)

    fps = {"n": 0}
    real_fp = merge_mod.fp_now

    def counted_fp(path):
        fps["n"] += 1
        return real_fp(path)

    monkeypatch.setattr(scan_mod, "missing_locked_files", counted)
    monkeypatch.setattr(merge_mod, "fp_now", counted_fp)
    counts = {"lock": 0, "inode": 0}
    engine = db().get_bind()

    def count(_conn, _cur, statement, *_a):
        counts["lock"] += bool(LOCK_SQL.search(statement))
        counts["inode"] += bool(INODE_SQL.search(statement))

    event.listen(engine, "before_cursor_execute", count)
    try:
        stats = scan_rule(db, r)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert stats.new == 5000, stats
    assert calls["n"] == 1, calls
    assert fps["n"] == 0, fps
    # the batched inode lookup of the merge: one query per batch of 500 at most (ten batches here)
    assert counts["inode"] <= 10, f"more than one inode lookup per batch of 500: {counts}"
    # the lock table is read by the one missing-files query and the end-of-scan pass only: no query per batch
    assert counts["lock"] <= 3, counts


def test_i_with_no_file_lock_the_scan_adds_no_lock_and_no_fingerprint_for_the_new_rows(db, tmp_path, monkeypatch):
    w = tmp_path / "W"
    r = _watch(db, w)
    _new_files(w, 1200)
    fps = {"n": 0}
    real_fp = merge_mod.fp_now

    def counted_fp(path):
        fps["n"] += 1
        return real_fp(path)

    monkeypatch.setattr(merge_mod, "fp_now", counted_fp)
    scan_rule(db, r)
    with db() as s:
        assert s.scalar(select(Lock.id).where(Lock.kind == "file").limit(1)) is None
    assert fps["n"] == 0, fps


def test_i_a_missing_lock_whose_size_no_new_row_has_costs_no_fingerprint(db, tmp_path, monkeypatch):
    """A locked file missing from another folder, 64 bytes long: no new row has that size, so no new file is read."""
    w, other = tmp_path / "W", tmp_path / "Other"
    r = _watch(db, w)
    ro = _watch(db, other)
    make_file(other / "gone.mkv", 64, 7)
    scan_rule(db, ro)
    _lock(db, other / "gone.mkv")
    os.remove(other / "gone.mkv")
    _new_files(w, 600)
    fps = {"n": 0}
    real_fp = merge_mod.fp_now

    def counted_fp(path):
        fps["n"] += 1
        return real_fp(path)

    monkeypatch.setattr(merge_mod, "fp_now", counted_fp)
    scan_rule(db, r)
    assert fps["n"] == 0, fps
