"""Phase 10 part 4, fourth independent review: reproduction tests
(docs/audits/2026-11-30-phase10-part4-review-4.md). Each test is a strict xfail with its finding id and fails
on the assertion its docstring names. Generated fixtures in tmp_path only; real scans (`scan_rule`) wherever
the finding depends on what the scan writes."""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path

import pytest
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr.locks import is_locked, set_file_lock
from mediamaster.history import Change
from mediamaster.models import JournalOp, LibraryRoot, MediaFile, WatchRule
from mediamaster.organize.apply import rename_noreplace
from mediamaster.pipeline.media_types import DEFAULT_IGNORE_PATTERNS, VIDEO_EXTENSIONS
from mediamaster.pipeline.scan import scan_rule
from mediamaster.restore import follow as F
from p10_fixtures import make_file, tree_hashes
from sqlalchemy import select


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "review4d.db")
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


def _row(s, path: Path) -> MediaFile:
    m = s.scalar(select(MediaFile).where(MediaFile.path == str(path)))
    assert m is not None, path
    return m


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


def _restore(s, row: JournalOp):
    plans = F.plan(s, [s.get(JournalOp, row.id)])
    if plans[0].state == "ok":
        F.run(s, plans, title="Restored", batch=uuid.uuid4().hex)
    return plans[0]


def _sort(db, lib: Path, rid: int, size: int, seed: int) -> JournalOp:
    make_file(lib / "incoming" / "x.mkv", size, seed)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        return _move(s, "sort", _row(s, lib / "incoming" / "x.mkv"), lib / "X (2001)" / "x.mkv")


# --- R4-B1: the widened merge takes a copy that lived beside the record, while the record sits unscanned ------


def test_r4_b1_a_copy_is_not_merged_into_the_record_while_the_record_sits_in_an_unscanned_folder(db, lib, tmp_path):
    """X is sorted in the library (watch folder W1) and locked. The user copies X into backup/ with its
    modification time kept (cp -p, rsync -a, or a Windows Explorer copy over SMB), and W1 is scanned: the copy
    has its own row, no history. The user then moves X by hand into a second watch folder W2 (new/), and W1's
    timer scans first.

    Fix pass E's merge takes as new rows every history-free live row first seen at or after the gone rows'
    `last_seen_at`. The copy was first seen after X's `last_seen_at`, so it is a new row, and it is the only
    one that proves X: the copy is merged into X and takes X's uid, history and lock. This is R3-B1 again,
    through the merge: no "every folder scanned" guard applies there. When W2 is scanned, the real X gets a
    new uid, and it is unlocked. Here X was locked, so the lock went to the copy and the restore answers
    "Locked". Without the lock (checked with these lines removed) the restore finds X's uid live at the
    copy's path (step 1) and moves the copy to X's original place, while X itself sits in new/.
    Fails on: `the copy took X's uid`."""
    rid = _watch(db, lib)
    w2 = tmp_path / "new"
    _watch(db, w2)
    row = _sort(db, lib, rid, 900, 41)
    scan_rule(db, rid)  # the library is scanned after the sort, as the timer does
    sorted_path = lib / "X (2001)" / "x.mkv"
    with db() as s:
        set_file_lock(s, str(sorted_path), True)
        s.commit()
    time.sleep(0.01)
    (lib / "backup").mkdir()
    shutil.copy2(sorted_path, lib / "backup" / "x copy.mkv")  # same content, same mtime
    scan_rule(db, rid)
    with db() as s:
        copy_uid = _row(s, lib / "backup" / "x copy.mkv").uid
    os.rename(sorted_path, w2 / "x.mkv")  # moved by hand into the other watch folder, not scanned yet
    scan_rule(db, rid)  # W1's timer runs first
    with db() as s:
        assert _row(s, lib / "backup" / "x copy.mkv").uid == copy_uid, "the copy took X's uid"
        # fix pass G (L2): the copy is locked as a "may be" copy of X (its own lock, with the note); X's lock is not moved
        # to it (the uid stays with X's row). Fix pass F expected no lock here; the rule now asks for one.
        lk = is_locked(str(lib / "backup" / "x copy.mkv"), s)
        assert lk is not None and lk.note and lk.note.startswith("This may be the locked file"), "the copy is not locked"
    before = tree_hashes(tmp_path / "lib")
    with db() as s:
        fr = _restore(s, row)
    assert tree_hashes(tmp_path / "lib") == before, f"the copy was moved to {fr.target}; X is in new/"
    assert fr.state == "refused"


# --- R4-I1: following the "Scan, then try again" advice loses the file's uid and lock ----------------------


def test_r4_i1_a_locked_file_moved_by_hand_keeps_its_lock_when_a_later_copy_exists(db, lib):
    """R3-B1's own scenario, then the scan the new answer asks for. X is sorted and locked. A copy of X is
    made in backup/ and scanned. X is moved by hand to Moved/. The restore answers "Scan …, then try again"
    (fix pass E, correct). The user scans. Before fix pass E the scan's one new row (Moved/x.mkv) merged into
    X. Now the copy is a new row too (history-free, first seen after X's stale `last_seen_at`), two new rows
    prove X, and nothing merges: X gets a new uid, its lock stays on the empty sorted path, and the moved
    file is unlocked (a sort, compress, duplicate removal or rename may now act on it).
    Fails on: `X lost its uid`."""
    rid = _watch(db, lib)
    row = _sort(db, lib, rid, 900, 43)
    scan_rule(db, rid)  # the library is scanned after the sort, as the timer does
    sorted_path = lib / "X (2001)" / "x.mkv"
    with db() as s:
        uid = _row(s, sorted_path).uid
        set_file_lock(s, str(sorted_path), True)
        s.commit()
    time.sleep(0.01)
    (lib / "backup").mkdir()
    shutil.copy2(sorted_path, lib / "backup" / "x copy.mkv")  # same content, same mtime
    scan_rule(db, rid)
    (lib / "Moved").mkdir()
    os.rename(sorted_path, lib / "Moved" / "x.mkv")  # moved by hand
    with db() as s:
        assert F.plan(s, [s.get(JournalOp, row.id)])[0].reason.startswith("mediaMaster can't find this file yet")
    scan_rule(db, rid)  # the scan the answer asks for
    with db() as s:
        m = _row(s, lib / "Moved" / "x.mkv")
        assert m.uid == uid, "X lost its uid: the copy competed in the merge"
        assert is_locked(str(lib / "Moved" / "x.mkv"), s) is not None, "the moved file is unlocked"


# --- R4-I2: a scan that finished after the record went gone, but walked past the file before it came --------


def test_r4_i2_a_scan_that_walked_past_the_moved_file_does_not_count_as_a_scan_after_it(db, lib, tmp_path):
    """X is sorted in the library (watch folder W1). A copy of X is made in backup/ and scanned. A second watch
    folder W2 (new/) is being scanned: its walk has listed new/ already. While it runs, X is moved by hand
    into new/, and W1's scan marks X gone. W2's scan then finishes. `last_scan_at` is written when a scan
    *ends*, so W2 now counts as "scanned after the record went gone", although its walk never saw X. Every
    folder looks scanned, the copy is the lone candidate, and the restore moves the copy while X sits in new/.
    The same holds inside one folder (the walk passes a/ before X is moved from b/ to a/).
    Fails on: `the copy was moved`."""
    rid = _watch(db, lib)
    w2 = tmp_path / "new"
    rid2 = _watch(db, w2)
    make_file(w2 / "other.mkv", 700, 5)
    row = _sort(db, lib, rid, 900, 47)
    time.sleep(0.01)
    (lib / "backup").mkdir()
    shutil.copyfile(lib / "X (2001)" / "x.mkv", lib / "backup" / "x copy.mkv")
    scan_rule(db, rid)  # the copy gets its row; X is seen at its sorted place in the same scan
    state = {"done": False}

    class Ctx:
        job_id = None

        def checkpoint(self):
            if not state["done"]:  # new/ has been listed: the walk is at its first unit
                state["done"] = True
                os.rename(lib / "X (2001)" / "x.mkv", w2 / "x.mkv")  # moved by hand, into a folder already walked
                scan_rule(db, rid)  # W1's timer: X's row goes gone

        def seen(self, n):
            pass

    scan_rule(db, rid2, ctx=Ctx())
    assert state["done"]
    with db() as s:
        assert _row(s, lib / "backup" / "x copy.mkv").gone_at is None
        assert s.get(JournalOp, row.id) is not None
        x_row = s.scalar(select(MediaFile).where(MediaFile.path == str(lib / "X (2001)" / "x.mkv")))
        assert x_row is not None and x_row.gone_at is not None  # X's row is gone, not merged into the copy
        assert s.scalar(select(MediaFile).where(MediaFile.path == str(w2 / "x.mkv"))) is None  # no scan saw X there
    before = tree_hashes(tmp_path / "lib")
    with db() as s:
        fr = _restore(s, row)
    assert (lib / "backup" / "x copy.mkv").exists(), f"the copy was moved to {fr.target}; X is in new/"
    assert tree_hashes(tmp_path / "lib") == before
    assert fr.state == "refused"


# --- R4-M1: "Scan <folder>, then try again" names a folder no scan can reach -------------------------------


def test_r4_m1_a_record_under_a_switched_off_watch_folder_is_not_refused_forever(db, lib, tmp_path):
    """X is sorted in the library (watch folder W1). The user switches W1 off, then moves X by hand into a second
    watch folder W2 and scans W2 (every enabled folder is now scanned). X's own row is still live at its old
    path, because only W1's scan could mark it gone. Step 1 answers "Scan /…/Movies, then try again", naming a
    folder no scan reaches (W1 is off; the library has no rule of its own). The answer stays after every scan
    the user can run. Before fix pass E, step 3 found X at its new place (the only new row, no history, inserted
    after the sort) and restored it. Nothing wrong moves; the restore is refused for good with words that ask
    for something the user cannot do.
    Fails on: `refused for good`."""
    rid = _watch(db, lib)
    w2 = tmp_path / "new"
    rid2 = _watch(db, w2)
    row = _sort(db, lib, rid, 900, 53)
    scan_rule(db, rid)
    with db() as s:
        s.get(WatchRule, rid).enabled = False
        s.commit()
    os.rename(lib / "X (2001)" / "x.mkv", w2 / "x.mkv")
    scan_rule(db, rid2)
    with db() as s:
        fr = _restore(s, row)
    assert fr.state == "ok", f"refused for good: {fr.reason}"
    assert (lib / "incoming" / "x.mkv").exists()
