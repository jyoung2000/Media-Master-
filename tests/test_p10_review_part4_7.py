"""Phase 10 part 4, seventh independent review (fix pass H: locks everywhere, the way out of an emptied folder).

Reproduction tests, each strict xfail: the assertion states what the rules (or the plan) require, and the test fails
on the code at the last `phase 10 fix H:` commit (d8102a7). Generated fixtures in tmp_path only; real scans
(`scan_rule`) and real files. Where a test simulates another filesystem or inode reuse it rewrites stored values and
says so in its docstring. Report: docs/audits/2026-11-30-phase10-part4-review-7.md.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.duplicates.hashing import fingerprint
from mediamaster.filemgr import delete as delete_mod
from mediamaster.filemgr.locks import set_file_lock
from mediamaster.history import Change
from mediamaster.models import JournalOp, LibraryRoot, Lock, MediaFile
from mediamaster.pipeline.scan import FolderUnavailable, scan_rule
from p10_fixtures import make_file
from sqlalchemy import select
from test_p10_review_part4_5 import (
    _live,
    _lock,
    _locked,
    _move,
    _other_filesystem,
    _row,
    _sort,
    _watch,
)


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "review7.db")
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


def _moved_to_other_disk(db, tmp_path):
    """W1 holds x.mkv (locked); it is moved by hand to W2 on another filesystem (simulated, test-only: the row's and
    the lock's stored dev and inode are rewritten, `_other_filesystem`, as review 6 did). Returns (r1, r2, dst)."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(tmp_path)))
        _live(s)
        s.commit()
    f = make_file(w1 / "x.mkv", 5000, 901)
    make_file(w1 / "keep.mkv", 300, 902)
    make_file(w2 / "other.mkv", 400, 903)
    scan_rule(db, r1)
    scan_rule(db, r2)
    _lock(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    os.rename(f, dst)
    return r1, r2, dst


# --- R7-I1: destination first, the moved locked file is free until the source folder is scanned -------------------


def test_r7_i1_a_locked_file_moved_to_another_disk_is_free_between_the_two_scans(db, tmp_path):
    """The destination folder is scanned first (a New files folder is, and the processor runs right after it). The
    locked row in W1 is still live, so L2 does nothing, and the file at W2/x.mkv is not locked: Delete's planner
    offers it. Rule L1 needs no scan for a file on the same disk; on another disk nothing holds the file until W1 is
    scanned, and a library folder is scanned weekly."""
    _r1, r2, dst = _moved_to_other_disk(db, tmp_path)
    scan_rule(db, r2)  # the destination first
    with db() as s:
        refused = [it.reason for it in delete_mod.plan_items(s, [_row(s, dst).id])]
    assert _locked(db, dst) and refused == ["Locked: unlock it first."], (
        f"the locked file moved to another disk is free until its source folder is scanned (refusals: {refused})")


def test_r7_i1_an_app_action_in_the_window_leaves_the_locked_file_unlocked_for_good(db, tmp_path):
    """As above; in the window the app renames the file (a sort by the processor does the same: any journal row).
    Then W1 is scanned: the locked row goes gone, and L2 skips every candidate with history, so the file is never
    locked again."""
    r1, r2, dst = _moved_to_other_disk(db, tmp_path)
    scan_rule(db, r2)
    with db() as s:
        _move(s, "rename", _row(s, dst), dst.with_name("renamed.mkv"))  # journaled as the app journals a rename
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _locked(db, dst.with_name("renamed.mkv")), "the locked file stays unlocked after both folders are scanned"



@pytest.mark.parametrize("order", ["destination_first", "source_first"])
@pytest.mark.parametrize("action", ["delete", "rename", "sort", "compress_plan", "duplicate_removal"])
def test_r7_i1_the_moved_locked_file_is_refused_straight_after_the_destination_scan(db, tmp_path, action, order):
    """Fix pass I (R7-I1): the locked file moved by hand to another disk is locked when the destination's scan creates
    its row, so each planner refuses it at once, in either scan order (in the source-first order the end-of-scan pass
    does it)."""
    from mediamaster.compress import swap as SW
    from mediamaster.duplicates import executor as X
    from mediamaster.models import CompressCandidate, PlanRow, utcnow
    from mediamaster.organize import apply as A
    from mediamaster.filemgr import rename as RN
    from dup_util import fake_probe, make_group
    from mediamaster.models import DuplicateMember

    r1, r2, dst = _moved_to_other_disk(db, tmp_path)
    if order == "destination_first":
        scan_rule(db, r2)
    else:
        scan_rule(db, r1)
        scan_rule(db, r2)
    assert _locked(db, dst), "the moved locked file is not locked after its destination scan"
    keeper = dst.with_name("keeper.mkv")  # the same bytes as the locked file, in the destination folder
    if action == "duplicate_removal":
        make_file(keeper, 5000, 901)  # the same bytes; make_group records it (not scanned)
    with db() as s:
        m = _row(s, dst)
        mid = m.id
        if action == "delete":
            from mediamaster.filemgr import delete as D

            items = D.plan_items(s, [mid])
            refused = items[0].reason
        elif action == "rename":
            with pytest.raises(RN.RenameError) as exc:
                RN.plan_one(s, m, "Other.mkv")
            refused = str(exc.value)
        elif action == "sort":
            m.state = "planned"
            s.add(PlanRow(media_file_id=mid, action="move", src=str(dst), dst=str(tmp_path / "lib" / "X (2001)" / "x.mkv"),
                          sidecars="[]", status="planned"))
            s.commit()
            ps = A.plan_sort(s, [mid])
            refused = ps[0].reason
        elif action == "compress_plan":
            s.add(CompressCandidate(kind="video", path=str(dst), size=m.size, mtime=m.mtime, verdict="ready",
                                    state="ready", out_ext="mkv", scanned_at=utcnow()))
            s.commit()
            cid = s.scalar(select(CompressCandidate.id).where(CompressCandidate.path == str(dst)))
            _steps, _cands, bad = SW.plan_jobs(s, kind="video", candidate_ids=[cid])
            refused = bad[0]["reason"] if bad else None
        else:
            gid = make_group(s, [keeper], keeper)  # the keeper's group; the locked file joins it as a member
            st = os.stat(dst)
            s.add(DuplicateMember(group_id=gid, media_file_id=mid, path=str(dst), size=st.st_size, mtime=st.st_mtime,
                                  dev=st.st_dev, inode=st.st_ino, fingerprint=fingerprint(dst), link_target=None,
                                  action="delete"))
            s.commit()
            refused = X.plan_group(s, gid, fake_probe).refused
    assert refused and "ocked" in refused, f"{action} did not refuse the locked file: {refused!r}"


# --- R7-I2: an Undo of a link or copy sort leaves live rows for the copies it removed -------------------------------


def test_r7_i2_a_folder_emptied_by_the_apps_own_undo_is_refused_as_offline(db, tmp_path):
    """A sort hard-links staging/x.mkv into the library (Movies/X (2001)/x.mkv); the library folder is scanned, so
    the link has a row. The user undoes the sort: the link and the folder the sort made are removed, but the link's row stays live.
    The library folder is now empty while it "holds" a live row, so every scan of it is refused ("… is not there or
    is empty. If its disk is offline …"): the timer for ever, a user's scan with 409 needs_confirm. The same thing
    fails `test_scripted_series_equals_fresh_walk` in check parts 2 and 4."""
    from mediamaster.organize.apply import undo_batch

    staging, movies = tmp_path / "staging", tmp_path / "lib" / "Movies"
    rs, rl = _watch(db, staging), _watch(db, movies)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(movies)))
        s.add(LibraryRoot(category="movie", path=str(staging)))
        _live(s)
        s.commit()
    src = make_file(staging / "x.mkv", 3000, 911)
    scan_rule(db, rs)
    dst = movies / "X (2001)" / "x.mkv"
    with db() as s:
        m = _row(s, src)
        ch = Change(s, uuid.uuid4().hex, "sort", "user", None)
        ch.ensure()
        mk = ch.journal(m.id, "mkdir", "", str(dst.parent))  # the sort journals the folder it makes
        dst.parent.mkdir(parents=True)
        mk.status = "done"
        j = ch.journal(m.id, "hardlink", str(src), str(dst), m.size, m.mtime)
        os.link(src, dst)
        j.status = "done"
        s.commit()
        ch.finish()
        jid = j.id
    scan_rule(db, rl)
    assert _row_live(db, dst)
    with db() as s:
        res = undo_batch(s, s.get(JournalOp, jid).batch)  # what POST /journal/{id}/undo?whole_batch=true runs
    assert res["errors"] == [] and res["undone_files"] == 1, res
    assert not dst.exists() and src.exists()
    assert list(movies.iterdir()) == []
    try:
        scan_rule(db, rl)  # the timer's scan of the library folder
        refused = None
    except FolderUnavailable as exc:
        refused = str(exc)
    assert refused is None and not _row_live(db, dst), (
        f"the app removed the link itself, yet its row is live and the folder's scan is refused: {refused!r}")


def _row_live(db, path: Path) -> bool:
    with db() as s:
        return _row(s, path) is not None


# --- R7-M1: the import proves the app's journal place by size and mtime alone ---------------------------------------


def test_r7_m1_an_import_moves_another_file_with_the_same_size_and_mtime_at_the_apps_place(db, lib):
    """The backup says U was at "Old (2001)/x.mkv" (3000 bytes, a fingerprint). Since then the app sorted U to
    "X (2001)/x.mkv", and that file was replaced by hand with other bytes of the same size and the same mtime.
    `_proves_record` refuses it (other fingerprint), but the branch for the app's journal place calls `_proves`, which
    accepts an equal size and mtime before it looks at the fingerprint, so the import plans to move the other file.
    Fix pass H was told: moved only when proven by size and a fingerprint computed now (plan §6.5)."""
    from mediamaster.backup import format as BF
    from mediamaster.backup import plan as P

    rid = _watch(db, lib)
    sort_row = _sort(db, lib, rid, 3000, 921)
    placed = Path(sort_row.dst)
    fp, size, mtime = fingerprint(placed), sort_row.size, sort_row.mtime
    with db() as s:
        uid = _row(s, placed).uid
    tmp = placed.with_name("x.mkv.new")  # replaced by hand: other bytes, same size, same mtime, other inode
    make_file(tmp, 3000, 922)
    os.utime(tmp, (mtime, mtime))
    os.replace(tmp, placed)
    scan_rule(db, rid)
    header = {"type": "header", "format": "mediamaster-backup", "version": 1,
              "created_at": "2026-11-30T00:00:00.000Z", "app_version": "0.0.1", "install_id": "abc",
              "counts": {"files": 1, "rules": 0},
              "roots": [{"category": "movie", "path": str(lib), "new_titles": False,
                         "organize_in_place": True, "deletions_allowed": False}]}
    rec = {"type": "file", "uid": uid, "parent_uid": None, "name": "x.mkv", "category": "movie", "root": str(lib),
           "rel": "Old (2001)/x.mkv", "status": "applied", "match": None, "size": size, "mtime": mtime,
           "fingerprint": fp, "dev": None, "inode": None, "locked": False, "locked_by": None}
    BF.check_file(rec, {str(lib)})
    rec["path"] = BF.rebuild_path(str(lib), rec["rel"])
    with db() as s:
        _live(s)
        plan = P.build(s, BF.Backup(header=header, files=[rec], rules=[]), file_sha="0" * 64)
    items = [it for it in plan.items if it.kind == "record" and it.uid == uid]
    assert items and items[0].outcome != "move", f"the import would move another file: {items[0].words}"


# --- R7-M2: Unlock through a stale inode removes the lock of another path that still holds its file ----------------


def test_r7_m2_unlock_through_a_stale_inode_unlocks_the_file_still_at_the_locks_path(db, tmp_path):
    """p.mkv is locked. Its lock's stored inode goes stale (p.mkv was copied back by another tool before any scan,
    so it has a new inode) and the old inode is given to z.mkv (simulated, test-only: the lock's stored inode is
    rewritten to z.mkv's). z.mkv shows "Locked as …/p.mkv"; the user unlocks z.mkv. The lock row on p.mkv is deleted,
    so p.mkv, still at the locked path, is unlocked too. Expected: z.mkv is free and p.mkv stays locked (the lock's
    stored inode is refreshed or cleared instead, since its own path still holds a file)."""
    w = tmp_path / "W"
    r = _watch(db, w)
    p = make_file(w / "p.mkv", 800, 931)
    z = make_file(w / "z.mkv", 900, 932)
    scan_rule(db, r)
    _lock(db, p)
    with db() as s:
        lk = s.scalar(select(Lock).where(Lock.path == str(p)))
        st = os.lstat(z)
        lk.dev, lk.inode = st.st_dev, st.st_ino  # simulated stale inode, reused by z.mkv
        s.commit()
    assert _locked(db, z) and _locked(db, p)
    with db() as s:
        removed = set_file_lock(s, str(z), False)  # what POST /items/lock {locked: false} does for z.mkv
        s.commit()
    assert not _locked(db, z)
    assert _locked(db, p), f"unlocking z.mkv unlocked p.mkv, which is still at its locked path (removed: {removed})"


# --- R7-I2: no live row may point at a path the app itself has removed --------------------------------------------

from test_p10_locks_everywhere import ROWS, Out, SortCopyRow, SortLinkRow, World  # noqa: E402  (the lock table actions, free)
from mediamaster.db import dispose_db, init_db  # noqa: E402
from mediamaster.models import JournalOp  # noqa: E402


class _UndoCopySort:
    """Mixin for the lock table's copy and link sorts: the sort runs free, the library is scanned (the copy gets its
    row), then the Undo of the whole batch runs (the removal of the app's own copy, R7-I2)."""

    def run(self, s, out):
        from mediamaster.organize.apply import undo_batch

        res = super().run(s, out)
        if res.refused:
            return res
        s.commit()
        self.w.scan()
        batch = s.scalar(select(JournalOp.batch).where(JournalOp.op == self.action, JournalOp.status == "done")
                         .order_by(JournalOp.id.desc()).limit(1))
        undone = undo_batch(s, batch)
        return Out(bool(undone["errors"]), "; ".join(undone["errors"]) or None)


class UndoCopySortRow(_UndoCopySort, SortCopyRow):
    pass


class UndoLinkSortRow(_UndoCopySort, SortLinkRow):
    pass


_I2_ROWS = ROWS + [UndoCopySortRow, UndoLinkSortRow]


@pytest.mark.parametrize("row_cls", _I2_ROWS, ids=lambda c: c.__name__)
def test_r7_i2_no_live_row_points_at_a_missing_path_after_the_apps_own_action(row_cls, tmp_path, monkeypatch, request):
    """Each action of the lock table, run free (no lock), removes or moves files itself: Undo, History revert and
    restore (including a link or copy sort's copies), quarantine and its restore, duplicate removal, the compress swap
    and its rollback, the import apply, the purge. After it, no live row may name a path that does not exist (the
    emptied-folder refusal's words, "the disk is offline", are true only when something outside the app emptied the
    folder). Positive control: the action itself must be accepted (not refused) in this free run."""

    monkeypatch.setenv("MEDIAMASTER_BROWSE_ROOTS", str(tmp_path))
    init_db(tmp_path / "config" / "i2.db")
    try:
        client = None
        if getattr(row_cls, "needs_client", False):  # the rows that call a route run against the app
            client = request.getfixturevalue("client")
            request.getfixturevalue("admin")
        w = World(client, tmp_path)
        row = row_cls(w)
        row.build(None)
        with w.sf() as s:
            out = row.plan(s)
            assert not out.refused, f"the free action is refused at the plan: {out.words}"
            res = row.run(s, out)
        assert not (res and res.refused), f"the free action is refused at the run: {res.words if res else None}"
        with w.sf() as s:
            from mediamaster.models import MediaFile as _MF

            live = [m.path for m in s.scalars(select(_MF).where(_MF.gone_at.is_(None)))]
        missing = [p for p in live if not os.path.lexists(p)]
        assert missing == [], f"live rows name paths the app removed: {missing}"
    finally:
        dispose_db()


def test_r7_m2_unlocking_a_file_moved_by_hand_keeps_the_lock_on_its_old_path_when_another_file_is_there(db, tmp_path):
    """Fix pass I (R7-M2), the case the user meets: X is locked, moved by hand (its lock now names an inode that is
    elsewhere), another file is put at X's old path, and the user unlocks the moved X. The moved X is unlocked; the file
    at the old path stays locked (its lock is kept and re-pointed to the file there)."""
    w = tmp_path / "W"
    r = _watch(db, w)
    x = make_file(w / "x.mkv", 800, 941)
    scan_rule(db, r)
    _lock(db, x)
    moved = w / "moved.mkv"
    os.rename(x, moved)
    make_file(x, 900, 942)  # another file at the old path
    with db() as s:
        for m in s.scalars(select(MediaFile).where(MediaFile.path == str(x))):
            m.path = m.unit_path = str(moved)
        s.commit()
    assert _locked(db, moved) and _locked(db, x)
    with db() as s:
        set_file_lock(s, str(moved), False)
        s.commit()
    assert not _locked(db, moved), "the moved file is still locked after its own Unlock"
    assert _locked(db, x), "the file at the locked path lost its lock with the moved file's Unlock"


def test_r7_m6_an_import_record_without_a_fingerprint_says_it_cannot_be_proven(db, lib):
    """Fix pass I (R7-M6): a backup record with no fingerprint cannot be proven; its words say so, and not that the
    file changed (the file did not necessarily change). The file stays where it is."""
    from mediamaster.backup import format as BF
    from mediamaster.backup import plan as P

    rid = _watch(db, lib)
    sort_row = _sort(db, lib, rid, 3000, 951)
    placed = Path(sort_row.dst)
    with db() as s:
        uid = _row(s, placed).uid
    tmp = placed.with_name("x.mkv.new")  # other bytes, another size: the record's file is no longer there
    make_file(tmp, 3100, 952)
    os.replace(tmp, placed)
    header = {"type": "header", "format": "mediaMaster-backup", "version": 1,
              "created_at": "2026-11-30T00:00:00.000Z", "app_version": "0.0.1", "install_id": "abc",
              "counts": {"files": 1, "rules": 0},
              "roots": [{"category": "movie", "path": str(lib), "new_titles": False,
                         "organize_in_place": True, "deletions_allowed": False}]}
    rec = {"type": "file", "uid": uid, "parent_uid": None, "name": "x.mkv", "category": "movie", "root": str(lib),
           "rel": "Old (2001)/x.mkv", "status": "applied", "match": None, "size": 3000, "mtime": sort_row.mtime,
           "fingerprint": None, "dev": None, "inode": None, "locked": False, "locked_by": None}
    BF.check_file(rec, {str(lib)})
    rec["path"] = BF.rebuild_path(str(lib), rec["rel"])
    with db() as s:
        _live(s)
        plan = P.build(s, BF.Backup(header=header, files=[rec], rules=[]), file_sha="0" * 64)
    items = [it for it in plan.items if it.kind == "record" and it.uid == uid]
    assert items and items[0].outcome == "refused_changed"
    assert items[0].words == P.NO_FINGERPRINT, items[0].words
    assert placed.exists()
