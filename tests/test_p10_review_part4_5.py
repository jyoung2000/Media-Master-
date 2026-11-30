"""Phase 10 part 4, fifth independent review (fix pass F, one identity rule): reproduction tests.

Fix pass G (review 5) made these tests pass: each one asserts what the rules now require (the xfail markers were
removed). Its docstring names the assertion that failed before fix pass G ("Failed before fix pass G on"). Generated fixtures in tmp_path only; real scans (`scan_rule`) and real files.
Where a test simulates another filesystem it rewrites the stored dev and inode of the old row before the scan,
as fix pass F's own tests do (`_other_filesystem`), and says so.
Report: docs/audits/2026-11-30-phase10-part4-review-5.md.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path

import pytest
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.duplicates.hashing import fingerprint, stat_key
from mediamaster.filemgr.locks import is_locked, set_file_lock
from mediamaster.history import Change
from mediamaster.models import JournalOp, Lock, LibraryRoot, MediaFile, WatchRule
from mediamaster.organize.apply import rename_noreplace
from mediamaster.pipeline.media_types import DEFAULT_IGNORE_PATTERNS, VIDEO_EXTENSIONS
from mediamaster.pipeline.scan import FolderUnavailable, scan_rule
from mediamaster.restore import follow as F
from p10_fixtures import make_file, tree_hashes
from sqlalchemy import select


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "review5.db")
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


def _live(s) -> None:
    from mediamaster.settings_store import set_setting

    set_setting(s, "dry_run", False)


def _watch(sf, path: Path) -> int:
    path.mkdir(parents=True, exist_ok=True)
    with sf() as s:
        r = WatchRule(path=str(path), include_extensions=json.dumps(sorted(VIDEO_EXTENSIONS)),
                      ignore_patterns=json.dumps(list(DEFAULT_IGNORE_PATTERNS)), stability_seconds=0)
        s.add(r)
        s.commit()
        return r.id


def _row(s, path: Path) -> MediaFile | None:
    return s.scalar(select(MediaFile).where(MediaFile.path == str(path), MediaFile.gone_at.is_(None)))


def _uid(sf, path: Path) -> str | None:
    with sf() as s:
        m = _row(s, path)
        return None if m is None else m.uid


def _locked(sf, path: Path) -> bool:
    with sf() as s:
        return is_locked(str(path), s) is not None


def _lock(sf, path: Path, on: bool = True) -> None:
    with sf() as s:
        set_file_lock(s, str(path), on)
        s.commit()


def _move(s, kind: str, m: MediaFile, dst: Path) -> JournalOp:
    """One real move, journaled as the app journals it (row first with identity, then the move)."""
    batch = uuid.uuid4().hex
    ch = Change(s, batch, kind, "user", None)
    ch.ensure()
    src = m.path
    row = ch.journal(m.id, "move", src, str(dst), m.size, m.mtime)
    dst.parent.mkdir(parents=True, exist_ok=True)
    rename_noreplace(Path(src), dst)
    row.status = "done"
    m.path, m.unit_path = str(dst), str(dst)
    s.commit()
    ch.finish()
    return row


def _sort(sf, lib: Path, rid: int, size: int, seed: int) -> JournalOp:
    make_file(lib / "incoming" / "x.mkv", size, seed)
    scan_rule(sf, rid)
    with sf() as s:
        _live(s)
        return _move(s, "sort", _row(s, lib / "incoming" / "x.mkv"), lib / "X (2001)" / "x.mkv")


def _restore(sf, row: JournalOp, **kw):
    with sf() as s:
        plans = F.plan(s, [s.get(JournalOp, row.id)], **kw)
        if plans[0].state == "ok":
            F.run(s, plans, title="Restored", batch=uuid.uuid4().hex)
        return plans[0]


def _other_filesystem(sf, path: Path) -> None:
    """Test-only, as fix pass F's tests do: the stored dev and inode of the row at `path` (its fingerprint key and its
    file locks too: they were recorded on the other filesystem) are rewritten, as if the file were on another
    filesystem than where it goes next. The file itself is untouched."""
    with sf() as s:
        m = _row(s, path)
        m.dev, m.inode = m.dev + 1000, m.inode + 1000
        if m.fingerprint_key:
            parts = m.fingerprint_key.split(":")
            m.fingerprint_key = f"{m.dev}:{m.inode}:{parts[2]}:{parts[3]}"
        for lk in s.scalars(select(Lock).where(Lock.path == str(path), Lock.kind == "file")):
            lk.dev, lk.inode = lk.dev + 1000, lk.inode + 1000
        s.commit()


# --- R5-B1: a file that is away for a while loses its uid, history and lock to a lone identical copy ---------


def _offline_world(db, lib, tmp_path, *, lock: bool = True, renamed: bool = False):
    """X is sorted into the library (watch folder W1 = the library) and locked. A backup copy made with `cp -p`
    (same bytes, same mtime) sits in a second watch folder W2 (another disk). Then W1's disk goes offline: the
    library folder is not there (an unmounted share, a stopped array, an unplugged USB disk). Both folders are
    scanned twice, as the timer does. `renamed`: X was renamed by hand in its folder before (rule 1A carried its
    uid, correctly)."""
    r1 = _watch(db, lib)
    w2 = tmp_path / "disk2" / "backup"
    r2 = _watch(db, w2)
    row = _sort(db, lib, r1, 900, 71)
    scan_rule(db, r1)
    x = lib / "X (2001)" / "x.mkv"
    if renamed:
        os.rename(x, x.with_name("X (2001) renamed.mkv"))
        x = x.with_name("X (2001) renamed.mkv")
        scan_rule(db, r1)
    if lock:
        _lock(db, x)
    uid = _uid(db, x)
    shutil.copy2(x, w2 / "x.mkv")  # a backup copy, same bytes and mtime (cp -p, rsync -a)
    scan_rule(db, r2)
    copy_uid = _uid(db, w2 / "x.mkv")
    offline = tmp_path / "offline"
    os.rename(lib, offline)  # the library disk is offline: its folder is not there
    for _ in range(2):  # the timer scans every folder, twice; the library's scan is refused (fix pass G, I2)
        with pytest.raises(FolderUnavailable, match="is not there or is empty. If its disk is offline, nothing was changed."):
            scan_rule(db, r1)
        scan_rule(db, r2)
    return r1, r2, row, x, uid, w2 / "x.mkv", copy_uid, offline


def test_r5_b1_a_file_whose_folder_was_offline_keeps_its_uid_and_lock(db, lib, tmp_path):
    """Rule 1B takes "the whole library is scanned since g went gone and exactly one fresh row has its content" as
    proof. A scan of a folder that is not there completes: it marks every row of the folder gone and stamps
    `last_scan_started_at`. The second round of scans then counts as "the whole library scanned since", the backup
    copy is the one fresh row of X's content, and it is merged into X's row: it takes X's uid, history, match and
    lock. When the disk comes back, X's own path has no row any more, so X gets a new uid and no lock.
    Failed before fix pass G on: `the backup copy took X's uid while X's disk was offline` (and, past it, X comes back unlocked)."""
    r1, _r2, _row_, x, uid, copy, copy_uid, offline = _offline_world(db, lib, tmp_path)
    assert _uid(db, copy) == copy_uid, "the backup copy took X's uid while X's disk was offline"
    os.rename(offline, lib)  # the disk comes back
    scan_rule(db, r1)
    assert _uid(db, x) == uid, "X came back under a new uid"
    assert _locked(db, x), "X came back unlocked: its lock went to the backup copy"


def test_r5_b1_after_the_disk_comes_back_the_restore_does_not_move_the_backup_copy(db, lib, tmp_path):
    """The same world without the lock, and X had been renamed by hand in its folder before (rule 1A carried its
    uid). After the offline episode the backup copy holds X's uid; the disk comes back and X gets a new uid. The
    user restores the sort: the chain's place (the sorted name) is empty, step 1 of rule 2 finds the record's uid
    live at the backup copy, the copy proves (same size and mtime), and the copy is moved from the backup disk to
    X's original place, while X sits in the library. (Without the hand rename the chain's place proves and X itself
    is restored; with the lock, the copy carries X's lock and the restore answers "Locked" until it is unlocked.)
    Failed before fix pass G on: `the restore moved the backup copy`."""
    r1, _r2, row, _x, _uid_x, _copy, _copy_uid, offline = _offline_world(db, lib, tmp_path, lock=False, renamed=True)
    os.rename(offline, lib)
    scan_rule(db, r1)
    before = tree_hashes(tmp_path / "disk2")
    fr = _restore(db, row)
    assert tree_hashes(tmp_path / "disk2") == before, f"the restore moved the backup copy {fr.place} to {fr.target}"


# --- R5-B2: a hand swap (or a replace at the same path) keeps the lock and uid on the path, not on the file -----


def test_r5_b2_a_hand_swap_keeps_the_lock_and_the_uid_on_the_files(db, tmp_path):
    """A is locked. The user swaps A and B by hand in one folder (A -> tmp, B -> A, tmp -> B; inside one
    filesystem). The scan finds both paths, so no row is created or marked gone and rule 1A never runs: each row
    takes the other file's stat (`_upsert`, path first), the lock (keyed by path) now covers B, and A is unlocked
    at B's old path. A sort, rename, compress or duplicate removal may now act on A. The same happens when A is
    moved away and another file is put at A's path (a re-download with the same name).
    Failed before fix pass G on: `A is unlocked after the swap`."""
    w = tmp_path / "W"
    r = _watch(db, w)
    a = make_file(w / "a.mkv", 700, 81)
    b = make_file(w / "b.mkv", 800, 82)
    scan_rule(db, r)
    _lock(db, a)
    ua, ub = _uid(db, a), _uid(db, b)
    tmp = w / "tmp.part"
    os.rename(a, tmp)
    os.rename(b, a)
    os.rename(tmp, b)  # A's bytes are now at b.mkv, B's at a.mkv
    scan_rule(db, r)
    # fix pass G (L1): the lock holds on both files: a.mkv is a locked path, and b.mkv now has the inode of the locked A
    assert _locked(db, a), "the file now at the locked path a.mkv is not locked"
    assert _locked(db, b), "A is unlocked after the swap: the lock is not kept by the file's inode (rule L1)"


# --- R5-I1: the user's Unlock of a "may be the locked file" copy is undone by the next scan -------------------


def test_r5_i1_unlock_of_a_may_be_copy_survives_the_next_scan(db, tmp_path):
    """Fix pass F's own scenario (`test_rule1b_locked_file_locks_every_fresh_copy_with_a_note`): a locked file moved
    to another filesystem (stored dev and inode rewritten, test-only) with an identical copy beside it. Both get a
    lock with the note "This may be the locked file …. Unlock it if it is not." The user unlocks the copy, as the
    note asks. Unlock writes no journal row, so the copy is fresh again; the next scan's rule 1B sees C = two rows
    again and `_lock_fresh` locks the copy again, on every scan for 30 days.
    Failed before fix pass G on: `the next scan locked the copy again`."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    f = make_file(w1 / "x.mkv", 800, 83)
    make_file(w1 / "keep.mkv", 300, 4)  # W1 keeps a file: an emptied folder is not scanned (fix pass G, I2)
    scan_rule(db, r1)
    _lock(db, f)
    _other_filesystem(db, f)
    dst, copy = w2 / "x.mkv", w2 / "x copy.mkv"
    shutil.copy2(f, copy)
    os.rename(f, dst)
    scan_rule(db, r1)
    scan_rule(db, r2)
    scan_rule(db, r1)
    assert _locked(db, dst) and _locked(db, copy)  # fix pass F's behaviour, as its test asserts
    _lock(db, copy, False)  # "Unlock it if it is not"
    scan_rule(db, r2)
    assert not _locked(db, copy), "the next scan locked the copy again after the user unlocked it"


# --- R5-I2: a stale stored fingerprint proves "same content" for a file that was changed -----------------------


def test_r5_i2_a_changed_copy_with_a_stale_fingerprint_never_takes_the_uid(db, lib, tmp_path):
    """X is sorted (it has history). A plain copy C (`cp`, a new mtime) is made in the library, and both rows have a
    fingerprint (set here as the duplicates scan stores it: `fingerprint` and `fingerprint_key`). C is then edited
    in place, same size (a tag editor rewrites its header): the scan updates C's stat but keeps its old fingerprint
    (`_upsert` never clears it; the duplicates scan checks `fingerprint_key`, merge.py does not). X is deleted by
    hand. Once the library is scanned since, rule 1B finds C "the same content" by the stale fingerprint and
    merges it: C, a different file, takes X's uid, history and match.
    Failed before fix pass G on: `the changed copy took X's uid`."""
    r1 = _watch(db, lib)
    row = _sort(db, lib, r1, 900, 84)
    x = lib / "X (2001)" / "x.mkv"
    time.sleep(0.01)
    c = lib / "backup" / "c.mkv"
    c.parent.mkdir()
    shutil.copy(x, c)  # a plain copy: new mtime
    scan_rule(db, r1)
    with db() as s:
        for p in (x, c):
            m = _row(s, p)
            m.fingerprint, m.fingerprint_key = fingerprint(p), stat_key(os.stat(p))
        s.commit()
    with open(c, "r+b") as fh:  # edited in place, same size, in the part the fingerprint reads
        fh.write(b"EDITED-HEADER")
    os.utime(c, (time.time() + 5, time.time() + 5))
    scan_rule(db, r1)
    copy_uid = _uid(db, c)
    with db() as s:
        assert _row(s, c).fingerprint != fingerprint(c)  # the stored fingerprint is stale
    os.remove(x)  # X is deleted by hand
    scan_rule(db, r1)
    scan_rule(db, r1)
    assert _uid(db, c) == copy_uid, "the changed copy took X's uid by its stale fingerprint"
    assert row.uid is not None


# --- R5-I3: with a switched-off watch folder, a locked file moved across filesystems is never locked again -------


def test_r5_i3_a_switched_off_folder_does_not_leave_a_moved_locked_file_unlocked(db, tmp_path):
    """X is locked and moved by hand to another filesystem (stored dev and inode rewritten, test-only) in watch
    folder W2. A third watch folder W3 is switched off. Every enabled folder is scanned after X went gone. The rule
    as written merges here (a switched-off folder is never required), so X's uid and lock follow. Fix pass F's
    judgment withholds rule 1B while any folder is switched off, and `merge_weak` locks the fresh rows of C only when
    C has two or more rows: with one fresh candidate nothing is locked. X stays unlocked at W2 for as long as W3 is
    off. Failed before fix pass G on: `X is unlocked at its new place`."""
    w1, w2, w3 = tmp_path / "W1", tmp_path / "W2", tmp_path / "W3"
    r1, r2, r3 = _watch(db, w1), _watch(db, w2), _watch(db, w3)
    f = make_file(w1 / "x.mkv", 800, 85)
    make_file(w1 / "keep.mkv", 300, 4)  # W1 keeps a file: an emptied folder is not scanned (fix pass G, I2)
    scan_rule(db, r1)
    _lock(db, f)
    _other_filesystem(db, f)
    with db() as s:
        s.get(WatchRule, r3).enabled = False
        s.commit()
    dst = w2 / "x.mkv"
    os.rename(f, dst)
    scan_rule(db, r1)
    scan_rule(db, r2)
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _locked(db, dst), "X is unlocked at its new place while a folder is switched off"


# --- R5-I4: rows of a removed watch folder stay live and are searched by rule 1B --------------------------------


def test_r5_i4_a_copy_in_a_removed_watch_folder_never_takes_the_uid(db, lib, tmp_path):
    """X is sorted in the library. A backup copy (`cp -p`) sits in a second watch folder W2, scanned. The user removes
    W2 from the watch list (`DELETE /watch-rules/{id}` keeps its rows, live, with no watch rule; no scan ever marks
    them gone). X is then moved by hand out of the library (to a USB disk). After two scans of the library, rule
    1B's C (every live row of that content) holds only the copy's stale row outside the library, and the copy takes
    X's uid. The restore then finds the uid live at the copy (step 1) and moves the backup copy into the library.
    The rule: "A switched-off watch rule is not part of the library: it is never required and never searched."
    Failed before fix pass G on: `the copy in the removed folder took X's uid`."""
    r1 = _watch(db, lib)
    w2 = tmp_path / "backup"
    r2 = _watch(db, w2)
    row = _sort(db, lib, r1, 900, 86)
    scan_rule(db, r1)
    x = lib / "X (2001)" / "x.mkv"
    shutil.copy2(x, w2 / "x.mkv")
    scan_rule(db, r2)
    copy_uid = _uid(db, w2 / "x.mkv")
    with db() as s:
        s.delete(s.get(WatchRule, r2))  # as the route does: the rule only; rows stay
        s.commit()
    usb = tmp_path / "usb"
    usb.mkdir()
    shutil.move(str(x), usb / "x.mkv")  # out of the library
    scan_rule(db, r1)
    scan_rule(db, r1)
    assert _uid(db, w2 / "x.mkv") == copy_uid, "the copy in the removed folder took X's uid"
    before = tree_hashes(tmp_path / "backup")
    fr = _restore(db, row)
    assert tree_hashes(tmp_path / "backup") == before, f"the restore moved {fr.place} to {fr.target}"


# --- R5-I5: a hand move of a file that has a hard link elsewhere never carries its uid ------------------------


def test_r5_i5_a_hand_move_of_a_hard_linked_file_keeps_its_uid(db, tmp_path):
    """X has a hard link in a seeding folder (a download client's copy, as the *arr apps make them); both folders
    are watched and scanned, so the link has its own fresh row. The user renames X's folder by hand (one
    filesystem). Rule 1A counts every fresh row with X's inode as a partner: the new row and the link that was
    there all along, so "two partners" and nothing merges. X loses its uid, history, match and lock on every hand
    move or folder rename, and the restore asks the user to pick between the moved file and the seeding link.
    Failed before fix pass G on: `X lost its uid`."""
    w1, seed = tmp_path / "W1", tmp_path / "seed"
    r1, r2 = _watch(db, w1), _watch(db, seed)
    x = make_file(w1 / "Show" / "x.mkv", 700, 87)
    os.link(x, seed / "x.mkv")
    scan_rule(db, r1)
    scan_rule(db, r2)
    uid = _uid(db, x)
    os.rename(w1 / "Show", w1 / "Show (2020)")  # a folder renamed by hand
    scan_rule(db, r1)
    assert _uid(db, w1 / "Show (2020)" / "x.mkv") == uid, "X lost its uid: the seeding link counted as a partner"
