"""Phase 10 fix pass G (review 5): the identity and lock rules, I1 to I3 and L1 to L2, as tests.

Generated fixtures under tmp_path only; real scans (`scan_rule`) and real files. Where a test simulates another
filesystem it rewrites the stored dev and inode (and the lock's and the fingerprint key's stat) of the old row, as
the review-5 tests do (`_other_filesystem`), and says so. Rule texts: docs/plans/ or session-notes.md "Phase 10 fix
pass G".
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path

import pytest
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.duplicates.hashing import fingerprint, stat_key
from mediamaster.filemgr import delete as delete_mod
from mediamaster.filemgr import rename as rename_mod
from mediamaster.filemgr.locks import is_locked
from mediamaster.filemgr.merge import lock_may_be_copies, merge_moved
from mediamaster.models import (Identity, JournalOp, LibraryRoot, Lock, Match, MediaFile, WatchRule, utcnow)
from mediamaster.pipeline import scan as scan_mod
from mediamaster.pipeline.scan import FolderUnavailable, scan_rule
from mediamaster.restore import follow as F
from p10_fixtures import make_file, tree_hashes
from sqlalchemy import event, func, select
from test_p10_review_part4_5 import _lock, _locked, _other_filesystem, _restore, _row, _sort, _uid, _watch


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "fix_g.db")
    yield new_session
    dispose_db()


def _ident_match(sf, path: Path) -> None:
    """A match of the file at `path` (an identity and a match row, as the match step writes them)."""
    with sf() as s:
        m = _row(s, path)
        ident = Identity(category="movie", kind="movie", source="tmdb", ext_id=uuid.uuid4().hex[:8], title="Film",
                         year=2001, external_ids=json.dumps({"tmdb": "1"}), updated_at=utcnow())
        s.add(ident)
        s.flush()
        s.add(Match(media_file_id=m.id, identity_id=ident.id, season=1, episodes="[1]", score=90, method="title",
                    decided_by="auto"))
        s.commit()


def _has_match(sf, path: Path) -> bool:
    with sf() as s:
        m = _row(s, path)
        return m is not None and s.scalar(select(Match.media_file_id).where(Match.media_file_id == m.id).limit(1)) is not None


def _history(sf, uid: str, path: Path) -> None:
    """A journal row of this uid, as a sort writes one; the file is not moved by it."""
    with sf() as s:
        s.add(JournalOp(batch=uuid.uuid4().hex, op="move", src=str(path), dst=str(path) + ".moved", status="done",
                        uid=uid, created_at=utcnow()))
        s.commit()


def _has_history(sf, uid: str) -> bool:
    with sf() as s:
        return s.scalar(select(JournalOp.id).where(JournalOp.uid == uid).limit(1)) is not None


def _lock_row(sf, path: Path):
    with sf() as s:
        return s.scalar(select(Lock).where(Lock.path == str(path), Lock.kind == "file"))


# --- I1: a hand move on one filesystem carries the uid, the match, the history and the lock -----------------------

@pytest.mark.parametrize("order", [("r1", "r2"), ("r2", "r1"), ("r1", "r2", "r1", "r2")],
                         ids=["source-first", "destination-first", "one-round-twice"])
def test_g_hand_move_carries_uid_match_history_and_lock(db, tmp_path, order):
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    f = make_file(w1 / "x.mkv", 900, 101)
    make_file(w1 / "keep.mkv", 300, 102)  # the source keeps a file: an emptied folder is not scanned (I2)
    scan_rule(db, r1)
    scan_rule(db, r2)
    uid = _uid(db, f)
    _ident_match(db, f)
    _history(db, uid, f)
    _lock(db, f)
    dst = w2 / "x.mkv"
    _mv_helpers()(f, dst)
    rules = {"r1": r1, "r2": r2}
    for name in order:
        scan_rule(db, rules[name])
    assert _uid(db, dst) == uid, "the moved file lost its uid"
    assert _has_match(db, dst), "the moved file lost its match"
    assert _has_history(db, uid), "the history is gone"
    assert _locked(db, dst), "the moved file is unlocked"
    assert _lock_row(db, f) is None, "the lock stayed on the old path"


@pytest.mark.parametrize("when", ["before", "after"])
def test_g_cp_p_copy_made_before_or_after_the_move_never_takes_the_uid(db, tmp_path, when):
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    f = make_file(w1 / "x.mkv", 900, 111)
    make_file(w1 / "keep.mkv", 300, 112)
    scan_rule(db, r1)
    scan_rule(db, r2)
    uid = _uid(db, f)
    copy = w1 / "x copy.mkv"
    if when == "before":
        shutil.copy2(f, copy)  # cp -p, the same bytes and mtime, made before the move
        scan_rule(db, r1)
    dst = w2 / "x.mkv"
    _mv_helpers()(f, dst)
    if when == "after":
        copy = w2 / "x copy.mkv"
        shutil.copy2(dst, copy)  # made after the move, in the destination folder
    scan_rule(db, r1)
    scan_rule(db, r2)
    scan_rule(db, r1)
    assert _uid(db, dst) == uid, "the moved file lost its uid"
    assert _uid(db, copy) not in (None, uid), "the copy took the uid of the file"


def test_g_hard_link_in_another_watched_folder_does_not_block_a_hand_move(db, tmp_path):
    """R5-I5: the link was there all along and is still at its own path, so it is not a partner of the moved file."""
    w1, seed = tmp_path / "W1", tmp_path / "seed"
    r1, r2 = _watch(db, w1), _watch(db, seed)
    f = make_file(w1 / "x.mkv", 700, 121)
    make_file(w1 / "keep.mkv", 300, 122)
    os.link(f, seed / "x.mkv")
    scan_rule(db, r1)
    scan_rule(db, r2)
    uid = _uid(db, f)
    _lock(db, f)
    (w1 / "sub").mkdir()
    _mv_helpers()(f, w1 / "sub" / "x.mkv")
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _uid(db, w1 / "sub" / "x.mkv") == uid
    assert _locked(db, w1 / "sub" / "x.mkv")


def test_g_inode_reused_by_another_file_never_merges(db, tmp_path):
    """Inode reuse: X is deleted, and another file of the same size and mtime is created. The inode is forced equal to
    X's stored inode (test-only: the filesystem may not reuse it, and the fingerprint key's inode part is rewritten
    with it, so the stored fingerprint still names X's bytes). The fingerprint differs, so nothing merges."""
    w1 = tmp_path / "W1"
    r1 = _watch(db, w1)
    f = make_file(w1 / "x.mkv", 900, 131)
    make_file(w1 / "keep.mkv", 300, 132)
    scan_rule(db, r1)
    old_uid = _uid(db, f)
    with db() as s:
        m = _row(s, f)
        m.fingerprint, m.fingerprint_key = fingerprint(f), stat_key(os.stat(f))  # as the duplicates scan stores them
        s.commit()
    mtime = os.stat(f).st_mtime
    os.remove(f)
    other = make_file(w1 / "y.mkv", 900, 133)
    os.utime(other, (mtime, mtime))
    with db() as s:
        m = _row(s, f)  # test-only: the old row now stands for the new file's inode
        st = os.stat(other)
        m.inode = st.st_ino
        parts = m.fingerprint_key.split(":")
        m.fingerprint_key = f"{parts[0]}:{st.st_ino}:{parts[2]}:{parts[3]}"
        s.commit()
    scan_rule(db, r1)
    assert _uid(db, other) not in (None, old_uid), "a different file took the uid of the reused inode"


def test_g_offline_folder_keeps_uid_match_and_lock_and_a_restore_asked_meanwhile_moves_nothing(db, tmp_path):
    """The library's disk is offline for two scan rounds (its folder is renamed away, then back). Every row keeps its
    uid, match and lock; a backup copy on another disk takes nothing; a restore asked meanwhile answers "unchecked"
    naming the library folder and moves nothing."""
    lib = tmp_path / "lib" / "Movies"
    lib.mkdir(parents=True)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(lib)))
        s.commit()
    r1 = _watch(db, lib)
    w2 = tmp_path / "disk2" / "backup"
    r2 = _watch(db, w2)
    row = _sort(db, lib, r1, 900, 201)
    scan_rule(db, r1)
    x = lib / "X (2001)" / "x.mkv"
    uid = _uid(db, x)
    _ident_match(db, x)
    _lock(db, x)
    shutil.copy2(x, w2 / "x.mkv")
    scan_rule(db, r2)
    copy_uid = _uid(db, w2 / "x.mkv")
    before_backup = tree_hashes(w2)
    offline = tmp_path / "offline"
    os.rename(lib, offline)
    for _ in range(2):
        with pytest.raises(FolderUnavailable):
            scan_rule(db, r1)
        scan_rule(db, r2)
    with db() as s:
        plan = _restore(db, row)
    assert plan.state == "refused" and plan.reason == F.UNCHECKED.format(folder=F._blocking_folders([str(lib)])) + " " + F.LIFTED_BY_SETTINGS, plan.reason
    assert tree_hashes(w2) == before_backup, "the restore asked meanwhile moved or changed the backup"
    os.rename(offline, lib)
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _uid(db, x) == uid and _has_match(db, x) and _locked(db, x), "the library file lost its identity"
    assert _uid(db, w2 / "x.mkv") == copy_uid, "the backup copy took the uid of the library file"


# --- L1: a locked file is locked wherever it is, before any scan sees it -----------------------------------------

def test_g_locked_file_moved_by_hand_is_locked_before_any_scan(db, tmp_path):
    w = tmp_path / "W"
    r = _watch(db, w)
    f = make_file(w / "a.mkv", 700, 141)
    make_file(w / "keep.mkv", 300, 142)
    scan_rule(db, r)
    _lock(db, f)
    other = w / "Elsewhere" / "a.mkv"
    other.parent.mkdir()
    os.rename(f, other)  # no scan
    with db() as s:
        info = is_locked(str(other), s)
        assert info is not None and info.words == f"Locked as {f}. Unlock it first.", info
    make_file(f, 700, 143)  # another file is put at the locked path
    assert _locked(db, f), "a file at a locked path is not locked"


def test_g_hand_swap_of_a_locked_and_an_unlocked_file_refuses_both(db, tmp_path):
    w = tmp_path / "W"
    r = _watch(db, w)
    a = make_file(w / "a.mkv", 700, 151)
    b = make_file(w / "b.mkv", 800, 152)
    scan_rule(db, r)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(w)))
        s.commit()
    _lock(db, a)
    tmp = w / "tmp.part"
    os.rename(a, tmp)
    os.rename(b, a)
    os.rename(tmp, b)  # A's bytes are at b.mkv now, B's at a.mkv
    assert _locked(db, a) and _locked(db, b), "a swapped file is not locked"
    with db() as s:
        row_a = s.scalar(select(MediaFile).where(MediaFile.path == str(a)))
        row_b = s.scalar(select(MediaFile).where(MediaFile.path == str(b)))
        for row in (row_a, row_b):
            with pytest.raises(rename_mod.RenameError, match="Locked"):
                rename_mod.plan_one(s, row, "renamed.mkv")
        items = delete_mod.plan_items(s, [row_a.id, row_b.id])
        assert [it.reason for it in items] == ["Locked: unlock it first.", "Locked: unlock it first."]


# --- L2: a copy of a locked file that is gone is locked too, and an Unlock stays ------------------------------

def test_g_copy_on_another_filesystem_is_locked_with_note_and_unlock_stays(db, tmp_path):
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    f = make_file(w1 / "x.mkv", 800, 161)
    make_file(w1 / "keep.mkv", 300, 162)
    scan_rule(db, r1)
    _lock(db, f)  # the lock stores the file's fingerprint (rule L2 needs it)
    _other_filesystem(db, f)  # the file's row and its lock are on another filesystem
    dst, copy = w2 / "x.mkv", w2 / "x copy.mkv"
    w2.mkdir(exist_ok=True)
    shutil.copy2(f, copy)
    os.rename(f, dst)
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _locked(db, dst) and _locked(db, copy), "the copy of the locked file is not locked"
    with db() as s:
        note = is_locked(str(copy), s).note
    assert note == f"This may be the locked file {f}. Unlock it if it is not.", note
    _lock(db, copy, False)  # the user unlocks the copy, as the note says
    for _ in range(3):
        scan_rule(db, r1)
        scan_rule(db, r2)
    assert not _locked(db, copy), "a scan locked the copy again after the user unlocked it"
    assert _lock_row(db, f) is not None, "the original lock is gone"


# --- I2: a folder that is not there, or is empty while it holds rows, marks nothing gone -------------------------

def test_g_a_missing_folder_marks_nothing_and_sets_no_time(db, tmp_path):
    w = tmp_path / "W"
    r = _watch(db, w)
    f = make_file(w / "a.mkv", 500, 171)
    make_file(w / "b.mkv", 500, 172)
    scan_rule(db, r)
    uid = _uid(db, f)
    _lock(db, f)
    with db() as s:
        before = s.get(WatchRule, r).last_scan_started_at
    away = tmp_path / "away"
    os.rename(w, away)  # the folder is not there (an unmounted share)
    with pytest.raises(FolderUnavailable, match="is not there or is empty. If its disk is offline, connect it and scan again."):
        scan_rule(db, r)
    with db() as s:
        assert s.scalar(select(func.count()).select_from(MediaFile).where(MediaFile.gone_at.is_not(None))) == 0
        assert s.get(WatchRule, r).last_scan_started_at == before
    os.rename(away, w)  # the disk comes back
    scan_rule(db, r)
    assert _uid(db, f) == uid and _locked(db, f)


def test_g_an_emptied_folder_with_rows_is_not_scanned_and_an_empty_one_without_rows_is(db, tmp_path):
    w, e = tmp_path / "W", tmp_path / "E"
    r, re_ = _watch(db, w), _watch(db, e)
    f = make_file(w / "a.mkv", 500, 173)
    scan_rule(db, r)
    uid = _uid(db, f)
    _mv_helpers()(f, tmp_path / "elsewhere.mkv")
    with pytest.raises(FolderUnavailable, match="is not there or is empty"):
        scan_rule(db, r)  # the folder is empty and holds a row: refused, nothing marked gone
    with db() as s:
        assert s.scalar(select(func.count()).select_from(MediaFile).where(MediaFile.gone_at.is_not(None))) == 0
    stats = scan_rule(db, re_)  # an empty folder that holds no rows: an ordinary scan
    assert stats.files == 0
    _mv_helpers()(tmp_path / "elsewhere.mkv", f)
    scan_rule(db, r)
    assert _uid(db, f) == uid


def test_g_a_gone_row_comes_back_with_its_uid_match_and_lock(db, tmp_path):
    w = tmp_path / "W"
    r = _watch(db, w)
    f = make_file(w / "a.mkv", 600, 181)
    make_file(w / "keep.mkv", 300, 182)
    scan_rule(db, r)
    uid = _uid(db, f)
    _ident_match(db, f)
    _lock(db, f)
    aside = tmp_path / "aside.mkv"
    os.rename(f, aside)
    scan_rule(db, r)  # the row is marked gone
    with db() as s:
        assert _row(s, f) is None
    os.rename(aside, f)  # the same path, the same size and mtime
    scan_rule(db, r)
    assert _uid(db, f) == uid and _has_match(db, f) and _locked(db, f)


# --- cost (R5-I6): the merge and lock passes of a scan that marks 2,000 same-size rows gone ---------------------

def test_g_merge_and_lock_passes_cost_under_fifty_queries_for_2000_gone_rows(db, tmp_path, monkeypatch):
    w = tmp_path / "W"
    r = _watch(db, w)
    for i in range(2000):
        make_file(w / f"f{i:04d}.mkv", 1000, 1000 + i)
    scan_rule(db, r)
    for i in range(1999):
        os.remove(w / f"f{i:04d}.mkv")
    counter = {"n": 0}
    engine = new_session().get_bind()

    def count(*_a, **_k):
        counter["n"] += 1

    seen: dict[str, int] = {}

    def counted(name, fn):
        def wrapper(*a, **k):
            before = counter["n"]
            out = fn(*a, **k)
            seen[name] = counter["n"] - before
            return out
        return wrapper

    monkeypatch.setattr(scan_mod, "merge_moved", counted("merge", merge_moved))
    monkeypatch.setattr(scan_mod, "lock_may_be_copies", counted("lock", lock_may_be_copies))
    event.listen(engine, "before_cursor_execute", count)
    try:
        stats = scan_rule(db, r)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert stats.gone == 1999, stats
    assert seen["merge"] < 50 and seen["lock"] < 50, seen


# --- R5-M5: the refusals a "may be" or a swapped locked file meets ------------------------------------------------

def test_g_refusals_name_the_lock_for_a_may_be_copy(db, tmp_path):
    """A "may be" copy (rule L2) is locked on its own path, so rename and delete refuse it."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _watch(db, w1), _watch(db, w2)
    f = make_file(w1 / "x.mkv", 800, 191)
    make_file(w1 / "keep.mkv", 300, 192)
    scan_rule(db, r1)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(tmp_path)))
        s.commit()
    _lock(db, f)
    _other_filesystem(db, f)
    copy = w2 / "x copy.mkv"
    w2.mkdir(exist_ok=True)
    shutil.copy2(f, copy)
    os.rename(f, w2 / "x.mkv")
    scan_rule(db, r1)
    scan_rule(db, r2)
    with db() as s:
        row = s.scalar(select(MediaFile).where(MediaFile.path == str(copy)))
        with pytest.raises(rename_mod.RenameError, match="Locked"):
            rename_mod.plan_one(s, row, "renamed.mkv")
        assert delete_mod.plan_items(s, [row.id])[0].reason == "Locked: unlock it first."


# --- the helpers for moves made by hand (a rename only, no journal) -----------------------------------------------

def _mv_helpers():
    def mv(src, dst):
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)
    return mv
