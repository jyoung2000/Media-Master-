"""Phase 10 part 4, sixth independent review (fix pass G: identity only on inode proof; fail-safe locks).

Reproduction tests, each strict xfail: the assertion states what the rules (or the plan) require, and the test fails
on the code at the last `phase 10 fix G:` commit. Generated fixtures in tmp_path only; real scans (`scan_rule`) and
real files. Where a test simulates another filesystem or inode reuse it rewrites stored values and says so.
Report: docs/audits/2026-11-30-phase10-part4-review-6.md.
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
from mediamaster.models import JournalOp, LibraryRoot, Lock
from mediamaster.pipeline.scan import FolderUnavailable, scan_rule
from mediamaster.restore import follow as F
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
    _uid,
    _watch,
)


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "review6.db")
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


def _plan(sf, row: JournalOp, **kw):
    with sf() as s:
        return F.plan(s, [s.get(JournalOp, row.id)], **kw)[0]


def _restore(sf, row: JournalOp, **kw):
    with sf() as s:
        plans = F.plan(s, [s.get(JournalOp, row.id)], **kw)
        if plans[0].state == "ok":
            F.run(s, plans, title="Restored", batch=uuid.uuid4().hex)
        return plans[0]


# --- R6-B1: a revert moves a locked file: the lock is checked on the row's src and dst, not where the file is ----


@pytest.mark.xfail(strict=True, reason="R6-B1: the revert checks is_locked on j.src and j.dst, not on the chain's place")
def test_r6_b1_a_revert_moves_a_locked_file_from_where_its_chain_left_it(db, lib):
    """Sort (incoming/x.mkv -> X (2001)/x.mkv), then an app rename (-> X (2001)/X.mkv), then the user locks X.mkv.
    Reverting the sort follows the chain to X.mkv (`here_for`) and moves it back to incoming/x.mkv. `_inverse` and
    `_busy_for_revert` call `is_locked` on the sort row's src (incoming/x.mkv, empty) and dst (X (2001)/x.mkv, empty
    since the rename), never on X.mkv, so the locked file is moved without the user unlocking it. A restore of the
    same change is refused (follow.plan checks the chain's place)."""
    from mediamaster.organize.apply import RevertRefused, revert_ops

    rid = _watch(db, lib)
    sort_row = _sort(db, lib, rid, 3000, 601)
    here = lib / "X (2001)" / "X.mkv"
    with db() as s:
        _move(s, "rename", _row(s, lib / "X (2001)" / "x.mkv"), here)
    _lock(db, here)
    assert _locked(db, here)
    assert _plan(db, sort_row).reason == F.LOCKED  # the restore refuses it
    with db() as s:
        try:
            revert_ops(s, [s.get(JournalOp, sort_row.id)], kind="revert")
        except RevertRefused:
            pass
    assert here.exists() and not (lib / "incoming" / "x.mkv").exists(), "the revert moved the locked file"


# --- R6-I1: L2 looks only in the scanned folder, so a locked file moved to another disk stays unlocked -----------


@pytest.mark.xfail(strict=True, reason="R6-I1: L2 checks only the folder being scanned, so destination-first order misses it")
def test_r6_i1_a_locked_file_moved_to_another_disk_is_unlocked_when_the_destination_is_scanned_first(db, tmp_path):
    """A locked file is moved by hand to a watch folder on another filesystem (simulated, test-only: the row's and the
    lock's stored dev and inode are rewritten, `_other_filesystem`). The destination folder is scanned first: its new
    row is created, but the locked row is not gone yet, so L2 adds nothing. Then the source folder is scanned: the
    locked row is marked gone, and L2 looks for copies only among rows of the *source* folder. The moved file stays
    unlocked (and is offered to delete, rename, sort, compress) until the destination folder is scanned again."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    f = make_file(w1 / "x.mkv", 5000, 611)
    make_file(w1 / "keep.mkv", 300, 612)
    make_file(w2 / "other.mkv", 400, 613)
    scan_rule(db, r1)
    scan_rule(db, r2)
    _lock(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    os.rename(f, dst)  # with the stored stat rewritten, this stands for a copy and delete onto another disk
    scan_rule(db, r2)  # the destination first
    scan_rule(db, r1)  # the source: the locked row is marked gone here
    with db() as s:
        refused = [it.reason for it in delete_mod.plan_items(s, [_row(s, dst).id])]
    assert _locked(db, dst) and refused == ["Locked: unlock it first."], (
        f"the moved locked file is unlocked; Delete would move it to quarantine (refusals: {refused})")


# --- R6-I2: a file replaced at its path keeps the row's uid; an import moves it, a restore moves it on confirm ----


def _replace_at(path: Path, size: int, seed: int) -> None:
    """By hand: the file at `path` is deleted and another file (other bytes, other size) is put at the same name."""
    path.unlink()
    make_file(path, size, seed)


@pytest.mark.xfail(strict=True, reason="R6-I2: the import proves the uid's row against the row's own stat, not the record's")
def test_r6_i2_an_import_moves_a_different_file_that_sits_at_the_uid_rows_path(db, lib):
    """The backup says file U was at "Old (2001)/x.mkv" with size 3000 and a fingerprint. Since then U was sorted to
    "X (2001)/x.mkv", and then that file was replaced by hand with another file (4500 bytes, other bytes). The scan
    keeps U's row on the path and gives it the new file's stat. `_locate` finds the row by uid and proves it with the
    row's own size and mtime (always true after a scan), never with the record's, so the import plans to move the
    other file to "Old (2001)/x.mkv"."""
    from mediamaster.backup import format as BF
    from mediamaster.backup import plan as P

    rid = _watch(db, lib)
    sort_row = _sort(db, lib, rid, 3000, 621)
    placed = Path(sort_row.dst)
    fp, size, mtime = fingerprint(placed), sort_row.size, sort_row.mtime
    with db() as s:
        uid = _row(s, placed).uid
    _replace_at(placed, 4500, 622)
    scan_rule(db, rid)
    assert _uid(db, placed) == uid  # the row kept the uid on the path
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
    assert items and items[0].outcome != "move", (
        f"the import would move {items[0].path} (4500 bytes, other bytes) as the record's 3000-byte file")


@pytest.mark.xfail(strict=True, reason="R6-I2: a file with another inode, size and bytes is offered as 'changed' and moved on confirm")
def test_r6_i2_a_restore_confirm_moves_a_different_file_put_at_the_place(db, lib):
    """Sorted file X (2001)/x.mkv is replaced by hand with another file (other inode, size and bytes). The restore
    says "This file was changed after that change. Confirm …", which tells the user it is the same file, edited. The
    app holds the evidence that it is not (the journal recorded another inode and size). On confirm the other file is
    moved to incoming/x.mkv. Expected: the words say another file is at this place, and confirm does not move it."""
    rid = _watch(db, lib)
    sort_row = _sort(db, lib, rid, 3000, 631)
    placed = Path(sort_row.dst)
    _replace_at(placed, 4500, 632)
    scan_rule(db, rid)
    fr = _plan(db, sort_row)
    assert fr.reason == F.CHANGED  # the words as they stand
    _restore(db, sort_row, confirm_changed=True)
    assert placed.exists() and not (lib / "incoming" / "x.mkv").exists(), (
        "the confirm moved a different file (another inode, size and bytes) as the sorted file")


# --- R6-I3: Unlock does not remove a lock that holds a file through its inode (a stale lock is permanent) ---------


@pytest.mark.xfail(strict=True, reason="R6-I3: Unlock deletes locks by path only; a lock that covers a file by inode stays")
def test_r6_i3_unlock_of_a_file_locked_through_a_stale_inode_does_nothing(db, tmp_path):
    """old.mkv is locked and then deleted by hand; its row is marked gone and its lock (path, dev, inode) stays. The
    filesystem gives the freed inode to new.mkv (simulated, test-only: the lock's stored inode is rewritten to
    new.mkv's; ext4 and xfs reuse freed inodes). new.mkv is now "Locked as …/old.mkv". The user selects new.mkv and
    presses Unlock (POST /items/lock calls set_file_lock with the row's path): nothing is removed, the answer says
    files: 1, and new.mkv stays locked. old.mkv has no live row, so the UI cannot select it to unlock it either."""
    w = tmp_path / "W"
    r = _watch(db, w)
    old = make_file(w / "old.mkv", 800, 641)
    new = make_file(w / "new.mkv", 900, 642)
    scan_rule(db, r)
    _lock(db, old)
    old.unlink()
    scan_rule(db, r)
    with db() as s:
        lk = s.scalar(select(Lock).where(Lock.path == str(old)))
        st = os.lstat(new)
        lk.dev, lk.inode = st.st_dev, st.st_ino  # simulated inode reuse
        s.commit()
    assert _locked(db, new)
    with db() as s:
        set_file_lock(s, str(new), False)  # what POST /items/lock does for the selected row
        s.commit()
    assert not _locked(db, new), "Unlock did nothing: new.mkv is still 'Locked as …/old.mkv'"


# --- R6-I4: an emptied (or offline) folder blocks every step-2 restore, and the words send the user to a scan that fails


@pytest.mark.xfail(strict=True, reason="R6-I4: the restore tells the user to scan a folder whose scan is refused by I2")
def test_r6_i4_a_folder_emptied_on_purpose_blocks_restores_with_words_that_cannot_be_followed(db, lib, tmp_path):
    """W1 is a second watch folder. The user empties it on purpose (its last file deleted by hand). Rule I2 refuses
    every scan of W1 from then on ("… is not there or is empty …"), with no way to confirm the scan. A sorted file
    is then deleted by hand, so its restore needs step 2, which waits until every enabled folder has a completed
    scan: the answer is "Scan {lib}, {W1}, then try again." for ever, although scanning W1 cannot succeed. Expected:
    the words name W1 as not scannable and say how to go on (switch it off, or scan it anyway after confirming)."""
    rid = _watch(db, lib)
    w1 = tmp_path / "W1"
    r1 = _watch(db, w1)
    gone_file = make_file(w1 / "old.mkv", 300, 651)
    scan_rule(db, r1)
    sort_row = _sort(db, lib, rid, 3000, 652)
    gone_file.unlink()  # W1 emptied on purpose
    Path(sort_row.dst).unlink()  # the sorted file is deleted by hand
    scan_rule(db, rid)
    with pytest.raises(FolderUnavailable):
        scan_rule(db, r1)
    fr = _plan(db, sort_row)
    assert "is not there or is empty" in (fr.reason or ""), f"the restore says: {fr.reason!r}"


# --- R6-M1: a different file with the same size and mtime at a locked path takes the lock's inode ------------------


@pytest.mark.xfail(strict=True, reason="R6-M1: refresh_lock_inode compares size and mtime only, not the locked file's fingerprint")
def test_r6_m1_a_same_size_same_mtime_file_at_the_locked_path_takes_the_locks_inode(db, tmp_path):
    """a.mkv is locked (the lock stores a fingerprint). By hand: a.mkv is moved to W2, and another file with the same
    size and mtime (other bytes) is put at a.mkv. The scan of W1 sees "same size and mtime, new inode" at the locked
    path and moves the lock's (dev, inode) to the impostor (`refresh_lock_inode`), so the real locked file in W2,
    locked by its inode until then, is unlocked; the scan of W2 then creates a fresh row for it (I1 finds no partner:
    the old row now holds the impostor's inode)."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    a = make_file(w1 / "a.mkv", 5000, 661)
    make_file(w2 / "other.mkv", 400, 662)
    scan_rule(db, r1)
    scan_rule(db, r2)
    _lock(db, a)
    st = os.lstat(a)
    moved = w2 / "a.mkv"
    os.rename(a, moved)
    make_file(a, 5000, 663)
    os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert _locked(db, moved)  # locked by its inode (L1)
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _locked(db, moved), "the locked file moved to W2 is unlocked: the lock's inode went to the impostor"


# --- R6-M4: a folder rename sees locks by path only, so a locked file moved into the folder by hand moves with it --


@pytest.mark.xfail(strict=True, reason="R6-M4: plan_folder checks locks_under by path; a file locked by its inode inside is missed")
def test_r6_m4_a_folder_rename_moves_a_locked_file_moved_into_it_by_hand(db, lib):
    """x.mkv in the library is locked. The user moves it by hand into "Show" (same filesystem) and, before any scan,
    renames "Show" in the app. `is_locked(x)` at its new path answers locked (L1, by inode), but `plan_folder`
    asks `locks_under(Show)`, which looks for lock paths under the folder, and the lock path is still the old one."""
    from mediamaster.filemgr import rename as rename_mod

    rid = _watch(db, lib)
    x = make_file(lib / "x.mkv", 3000, 681)
    make_file(lib / "Show" / "s.mkv", 400, 682)
    scan_rule(db, rid)
    _lock(db, x)
    inside = lib / "Show" / "x.mkv"
    os.rename(x, inside)
    assert _locked(db, inside)  # L1: locked through its inode
    with db() as s:
        try:
            rename_mod.plan_folder(s, str(lib / "Show"), "Show 2")
            refused = None
        except rename_mod.RenameError as exc:
            refused = str(exc)
    assert refused is not None and "lock" in refused.lower(), (
        f"the folder rename would move the locked file inside it (answer: {refused!r})")


# --- R6-M2: inode reuse with the same size and mtime and no stored fingerprint carries history (the I1 deviation) --


@pytest.mark.xfail(strict=True, reason="R6-M2: without a valid stored fingerprint, I1 merges on (dev, inode), size and mtime alone")
def test_r6_m2_inode_reuse_with_same_size_and_mtime_carries_the_history_to_another_file(db, lib):
    """Sorted file X (uid U, history, no stored fingerprint: scans store none) is deleted by hand. Another file N
    (other bytes) is created in the library with X's size and mtime and gets X's freed inode (simulated, test-only:
    X's stored inode is rewritten to N's). The scan creates N's row, I1 finds X's row with that (dev, inode), gone,
    same size and mtime, no fingerprint to check, and merges: N takes U, X's match and history. A restore of X's
    sort then proves N by size and mtime (step 1) and moves N to X's original place."""
    rid = _watch(db, lib)
    sort_row = _sort(db, lib, rid, 3000, 671)
    placed = Path(sort_row.dst)
    with db() as s:
        uid = _row(s, placed).uid
    st = os.lstat(placed)
    placed.unlink()
    n = make_file(lib / "Other (2002)" / "n.mkv", 3000, 672)
    os.utime(n, ns=(st.st_atime_ns, st.st_mtime_ns))
    with db() as s:
        m = _row(s, placed)
        nst = os.lstat(n)
        m.dev, m.inode = nst.st_dev, nst.st_ino  # simulated inode reuse
        s.commit()
    scan_rule(db, rid)
    assert _uid(db, n) != uid, "a different file took the uid, match and history of the deleted file"
