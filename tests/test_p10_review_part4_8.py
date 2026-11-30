"""Phase 10 part 4, eighth independent review (fix pass I).

Reproduction tests. A test marked strict xfail states what the rules require and fails on the code at the last
`phase 10 fix I:` commit (61e7d3d). Tests without the mark record behaviour the report describes (they pass today).
Generated fixtures in tmp_path only; real scans (`scan_rule`) and real files. Where a test simulates another
filesystem it rewrites stored values and says so in its docstring (`_other_filesystem`, as reviews 5 to 7 did).
Report: docs/audits/2026-11-30-phase10-part4-review-8.md.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr import delete as delete_mod
from mediamaster.history import Change
from mediamaster.models import CompressJob, JournalOp, LibraryRoot, Lock, MediaFile, utcnow
from mediamaster.pipeline.scan import scan_rule
from p10_fixtures import make_file
from sqlalchemy import select
from test_p10_review_part4_5 import _live, _lock, _locked, _move, _other_filesystem, _row, _watch


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMASTER_BROWSE_ROOTS", str(tmp_path))
    init_db(tmp_path / "config" / "review8.db")
    yield new_session
    dispose_db()


def _two_folders(db, tmp_path):
    """W1 holds x.mkv (locked, 5000 bytes); W2 is another watch folder (simulated other filesystem, see the module
    docstring). Returns (r1, r2, f, w2)."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(tmp_path), organize_in_place=True, deletions_allowed=True))
        _live(s)
        s.commit()
    f = make_file(w1 / "x.mkv", 5000, 901)
    make_file(w1 / "keep.mkv", 300, 902)
    make_file(w2 / "other.mkv", 400, 903)
    return r1, r2, f, w2


def _delete_refusal(db, path: Path) -> str | None:
    with db() as s:
        return delete_mod.plan_items(s, [_row(s, path).id])[0].reason


# --- R8-I1: the R7-I1 fix covers only a row the scan creates; a row it revives or updates at the destination is free --


@pytest.mark.xfail(strict=True, reason="R8-I1: a row revived at the destination path is not locked by L2 at creation")
def test_r8_i1_a_locked_file_moved_back_by_hand_to_a_path_with_a_gone_row_is_free_after_the_destination_scan(
        db, tmp_path):
    """A round trip by hand: x.mkv was in W2 once (its row went gone when it left), it now lives in W1 and is locked,
    and the user moves it back to W2/x.mkv on the other disk. The destination is scanned first: the scan finds the
    gone row at that path and revives it ("changed"), it does not create one, so `lock_new_copies` never sees it, and
    Delete's planner offers the locked file until W1 is scanned."""
    r1, r2, f, w2 = _two_folders(db, tmp_path)
    old = make_file(w2 / "x.mkv", 7000, 904)  # another file once at the same path
    scan_rule(db, r1)
    scan_rule(db, r2)
    os.remove(old)  # gone (outside the app): its row goes gone at W2's next scan
    scan_rule(db, r2)
    _lock(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    os.rename(f, dst)
    scan_rule(db, r2)  # the destination first
    assert _locked(db, dst) and _delete_refusal(db, dst) == "Locked: unlock it first.", (
        f"the locked file at a revived row is free (Delete answers {_delete_refusal(db, dst)!r})")


@pytest.mark.xfail(strict=True, reason="R8-I1: a live row updated in place at the destination is not locked")
def test_r8_i1_a_locked_file_moved_by_hand_over_another_file_on_another_disk_is_free(db, tmp_path):
    """The user moves the locked x.mkv over W2/x.mkv (another file of that name) on the other disk. W2's scan sees a
    changed file on a live row, not a new row: nothing locks it."""
    r1, r2, f, w2 = _two_folders(db, tmp_path)
    make_file(w2 / "x.mkv", 7000, 904)
    scan_rule(db, r1)
    scan_rule(db, r2)
    _lock(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    os.replace(f, dst)
    scan_rule(db, r2)
    assert _locked(db, dst), f"the locked file over another file is free (Delete: {_delete_refusal(db, dst)!r})"


@pytest.mark.xfail(strict=True, reason="R8-I1: an app action in the window leaves the revived row unlocked for good")
def test_r8_i1_an_app_rename_in_the_window_leaves_the_revived_row_unlocked_after_both_scans(db, tmp_path):
    """As the round trip above; in the window the app renames the file (journaled). Then W1 is scanned: the locked
    row goes gone, and L2 skips every candidate with history, so the file is never locked again (R7-I1's second case,
    which fix pass I closed only for a created row)."""
    r1, r2, f, w2 = _two_folders(db, tmp_path)
    old = make_file(w2 / "x.mkv", 7000, 904)
    scan_rule(db, r1)
    scan_rule(db, r2)
    os.remove(old)
    scan_rule(db, r2)
    _lock(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    os.rename(f, dst)
    scan_rule(db, r2)
    with db() as s:
        _move(s, "rename", _row(s, dst), dst.with_name("renamed.mkv"))
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _locked(db, dst.with_name("renamed.mkv")), "the locked file stays unlocked after both folders are scanned"


def test_r8_control_a_locked_file_moved_to_a_new_path_on_another_disk_is_locked_by_the_destination_scan(db, tmp_path):
    """Control for R8-I1: the case fix pass I fixed (a new path) holds."""
    r1, r2, f, w2 = _two_folders(db, tmp_path)
    scan_rule(db, r1)
    scan_rule(db, r2)
    _lock(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    os.rename(f, dst)
    scan_rule(db, r2)
    assert _locked(db, dst) and _delete_refusal(db, dst) == "Locked: unlock it first."


# --- the open gap fix pass I names: a compressed file moved by hand, then its compress reverted --------------------


def _compressed(db, tmp_path):
    """A library folder W with Film.mkv (scanned), compressed by the app (Phase 9 swap: the original to quarantine,
    the new file at Film.mkv, the original kept 30 days). Returns (rid, place, job id)."""
    from mediamaster.compress import swap as SW
    from mediamaster.settings_store import set_setting

    w = tmp_path / "lib" / "Movies"
    rid = _watch(db, w)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(w), organize_in_place=True, deletions_allowed=True))
        _live(s)
        set_setting(s, "compress_keep_originals_days", 30)
        s.commit()
    place = make_file(w / "Film" / "Film.mkv", 3000, 911)
    make_file(w / "Other" / "Other.mkv", 300, 912)
    scan_rule(db, rid)
    part = place.with_name("Film.mm-compress.part")
    part.write_bytes(b"\1" * 1500)
    st = os.lstat(place)
    with db() as s:
        job = CompressJob(kind="video", candidate_id=0, path=str(place), out_path=str(place), part_path=str(part),
                          status="swapping", created_at=utcnow(), src_bytes=st.st_size, src_mtime=st.st_mtime)
        s.add(job)
        s.commit()
        ch = Change(s, uuid.uuid4().hex, "compress", "user", "t")
        ch.ensure()
        SW.swap(s, ch, job)
        ch.finish()
        s.commit()
        jid = job.id
    return rid, place, jid


def _revert_compress(db, jid):
    from mediamaster.organize.apply import RevertRefused, plan_revert, revert_ops

    with db() as s:
        ops = list(s.scalars(select(JournalOp).where(JournalOp.unit == jid, JournalOp.status == "done")
                             .order_by(JournalOp.id)))
        planned = plan_revert(s, ops)
        refused_at_plan = planned[0].refused
        try:
            res = revert_ops(s, ops, kind="revert")
        except RevertRefused as exc:
            return refused_at_plan, {"refused": exc.refused}
        return refused_at_plan, res


def _files(root: Path) -> dict[str, int]:
    return {str(p.relative_to(root)): p.stat().st_size for p in sorted(root.rglob("*")) if p.is_file()}


def test_r8_gap_the_lock_on_the_compressed_files_own_path_still_refuses_the_revert_after_a_hand_move(db, tmp_path):
    """What the user does in the UI: lock the compressed file at its place, then move it by hand (no scan). The lock
    stays on the place, and the revert's planner asks is_locked(place): refused. Recorded, passes."""
    _rid, place, jid = _compressed(db, tmp_path)
    _lock(db, place)
    os.rename(place, place.with_name("Film (moved).mkv"))
    refused, res = _revert_compress(db, jid)
    assert refused and "Locked" in refused


@pytest.mark.xfail(strict=True, reason="R8-M1: the compress revert does not find a compressed file moved by hand and "
                                       "scanned, so its lock does not refuse; the original comes back beside it")
def test_r8_m1_a_compressed_file_locked_moved_by_hand_and_scanned_does_not_refuse_its_compress_revert(db, tmp_path):
    """After the compress, the folder's scan (the row takes the compressed file's stat); the user locks the compressed
    file, moves it by hand in its folder, and the folder is scanned (the merge keeps its row and moves the lock with
    it, rule L3). The revert's chain (`follow.here_for`) still names the swap's place, which is empty, so the planner
    takes the compressed file as "already gone": it plans and runs, and puts the original back at the place. The
    locked file is not moved or changed, and both files exist (never neither holds), but the action the user reverted
    is the compress of the locked file, and the lock did not stop it."""
    rid, place, jid = _compressed(db, tmp_path)
    scan_rule(db, rid)  # the folder's weekly scan after the compress: the row now has the compressed file's stat
    _lock(db, place)
    moved = place.with_name("Film (moved).mkv")
    os.rename(place, moved)
    scan_rule(db, rid)
    assert _locked(db, moved)
    with db() as s:
        assert s.scalar(select(Lock.path).where(Lock.kind == "file")) == str(moved)  # L3: the lock went with the row
    size_before = moved.stat().st_size
    refused, res = _revert_compress(db, jid)
    w = tmp_path / "lib" / "Movies"
    files = _files(w)

    # what happens today (the report quotes it): the locked file stays where the user put it, unchanged; the
    # original is back at the place, out of quarantine
    assert moved.exists() and moved.stat().st_size == size_before
    assert refused and "Locked" in refused, (
        f"the revert of the locked file's compress was not refused: plan {refused!r}, run {res}, files {files}")


# --- R7-I2: the rows of the app's own removals, Undo, its rollback, and the Revert of the Undo ------------------------

from test_p10_locks_everywhere import SortCopyRow, World  # noqa: E402  (the lock table's copy sort, run free)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("MEDIAMASTER_BROWSE_ROOTS", str(tmp_path))
    init_db(tmp_path / "config" / "review8-world.db")
    try:
        yield World(None, tmp_path)
    finally:
        dispose_db()


def _copy_sorted(world, sidecar: bool):
    row = SortCopyRow(world)
    row.build("sidecar" if sidecar else None)
    with world.sf() as s:
        out = row.plan(s)
        assert not out.refused
        assert not row.run(s, out).refused
        s.commit()
    world.scan()  # the copies get their rows (with the copy's uid)
    with world.sf() as s:
        batch = s.scalar(select(JournalOp.batch).where(JournalOp.op == "copy", JournalOp.status == "done")
                         .order_by(JournalOp.id.desc()).limit(1))
    return row, batch


def _live_rows(world) -> dict[str, bool]:
    with world.sf() as s:
        return {m.path: os.path.lexists(m.path) for m in s.scalars(select(MediaFile).where(MediaFile.gone_at.is_(None)))}


def _rows_at(world, path: Path) -> list[tuple[str, bool]]:
    with world.sf() as s:
        return [(m.uid, m.gone_at is None) for m in s.scalars(select(MediaFile).where(MediaFile.path == str(path)))]


def test_r8_r7i2_the_rollback_of_an_undo_revives_the_copy_row(world, monkeypatch):
    """Fix pass I said the rollback's revive of a copy's row was checked by reading only. Here: a copy sort of a
    video and its subtitle, scanned, then the Undo of the batch; the second removal of the group fails (forced), so the
    rollback makes the first copy again. After it, every copy on disk has a live row and no live row names a missing
    path."""
    from mediamaster.organize import apply as A

    row, batch = _copy_sorted(world, sidecar=True)
    copy = world.lib / "X (2001)" / "x.mkv"
    side = world.lib / "X (2001)" / "x.srt"
    assert copy.exists() and side.exists()
    real = A._undo_step
    calls = {"n": 0}

    def failing(j, src, dst, allowed):
        if j.op in A.REMOVE_OF:
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(5, "forced failure of the second removal")
        return real(j, src, dst, allowed)

    monkeypatch.setattr(A, "_undo_step", failing)
    with world.sf() as s:
        res = A.undo_batch(s, batch)
    assert calls["n"] >= 2, f"the group had only {calls['n']} removal(s); res {res}"
    assert copy.exists() and side.exists(), "the rollback did not make the copy again"
    live = _live_rows(world)
    assert all(live.values()), f"live rows name missing paths: {live}"
    assert any(alive for _u, alive in _rows_at(world, copy)), f"the copy is back but its row is gone: {_rows_at(world, copy)}"
    assert any(alive for _u, alive in _rows_at(world, side)), f"the subtitle copy's row is gone: {_rows_at(world, side)}"


@pytest.mark.xfail(strict=True, reason="R8-M2: a Revert of the Undo makes the copy again and leaves its row gone")
def test_r8_m2_a_revert_of_the_undo_of_a_copy_sort_leaves_the_remade_copy_without_a_live_row(world):
    """Copy sort, scan, Undo (the copy is removed and, since fix pass I, its row marked gone), then the History revert
    of that Undo (the copy is made again: `_undo_step`'s REDO branch). The re-made copy has no live row until the next
    scan of its folder: the library does not list it, and a planner that starts from rows cannot see it."""
    from mediamaster.organize import apply as A

    _row_obj, batch = _copy_sorted(world, sidecar=False)
    copy = world.lib / "X (2001)" / "x.mkv"
    with world.sf() as s:
        A.undo_batch(s, batch)
    assert not copy.exists()
    with world.sf() as s:
        undo_ops = list(s.scalars(select(JournalOp).where(JournalOp.op == "uncopy", JournalOp.status == "done")))
        assert undo_ops, "no done uncopy row to revert"
        res = A.revert_ops(s, undo_ops, kind="revert")
    assert copy.exists(), f"the revert of the Undo did not make the copy again: {res}"
    assert any(alive for _u, alive in _rows_at(world, copy)), (
        f"the re-made copy has no live row: {_rows_at(world, copy)}")


def test_r8_m2_the_next_scan_brings_the_remade_copys_row_back(world):
    """Recorded for R8-M2's weight: the folder's next scan revives the re-made copy's row with its uid."""
    from mediamaster.organize import apply as A

    _row_obj, batch = _copy_sorted(world, sidecar=False)
    copy = world.lib / "X (2001)" / "x.mkv"
    with world.sf() as s:
        uid_before = _row(s, copy).uid
        A.undo_batch(s, batch)
    with world.sf() as s:
        A.revert_ops(s, list(s.scalars(select(JournalOp).where(JournalOp.op == "uncopy", JournalOp.status == "done"))),
                     kind="revert")
    world.scan()
    assert _rows_at(world, copy) == [(uid_before, True)]


def test_r8_r7i1_the_lock_is_written_in_the_scans_own_transaction(db, tmp_path, monkeypatch):
    """R7-I1 check: the lock of the created copy is added before the batch's commit, so no reader sees the new row
    without its lock (the batch commit is wrapped to look at the lock table at the moment the new row first appears
    committed)."""
    from mediamaster.pipeline import scan as SC

    r1, r2, f, w2 = _two_folders(db, tmp_path)
    scan_rule(db, r1)
    scan_rule(db, r2)
    _lock(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    os.rename(f, dst)
    seen = []
    real_flush = SC._Batch.flush

    def flush(self):
        real_flush(self)
        with db() as s:  # a separate session: what another reader sees right after the commit
            if _row(s, dst) is not None:
                seen.append(s.scalar(select(Lock.id).where(Lock.path == str(dst))) is not None)

    monkeypatch.setattr(SC._Batch, "flush", flush)
    scan_rule(db, r2)
    assert seen and all(seen), f"the new row was committed without its lock: {seen}"
