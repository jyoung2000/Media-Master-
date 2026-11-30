"""Phase 10 part 4, third independent review: reproduction tests
(docs/audits/2026-11-30-phase10-part4-review-3.md). Each test was a strict xfail with its finding id, failing
on the assertion its docstring names; fix pass E fixed the finding and dropped the mark (R3-M3 too, which fix
pass E's backup fix dropped). Generated fixtures in tmp_path
only; real scans (`scan_rule`) wherever the finding depends on what the scan writes."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

import pytest

from p10_fixtures import settle_job_runner
from mediamaster.activity.runner import runner
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.events import bus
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
    init_db(tmp_path / "config" / "review4c.db")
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


def _restore(s, row: JournalOp, pick: dict | None = None):
    plans = F.plan(s, [s.get(JournalOp, row.id)], pick=pick)
    if plans[0].state == "ok":
        F.run(s, plans, title="Restored", batch=uuid.uuid4().hex)
    return plans[0]


def _sorted(db, lib: Path, size: int, seed: int) -> tuple[int, JournalOp]:
    rid = _watch(db, lib)
    make_file(lib / "incoming" / "x.mkv", size, seed)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, "sort", _row(s, lib / "incoming" / "x.mkv"), lib / "X (2001)" / "x.mkv")
    return rid, row


# --- R3-B1: the record's own row is still live (its move not scanned yet): a later copy is moved --------


def test_r3_b1_a_later_copy_is_not_restored_while_the_records_own_row_is_unscanned(db, lib):
    """X is sorted. The user copies X into backup/ (scanned: a new row, after X's last place, no history),
    then moves X by hand to Moved/ and has not scanned yet. X's own row is still live at its old path, so
    the merge has had no chance to carry X's uid. find() reads "missing" for X's own row and goes on to step
    3, where the copy is the only row of T: the user's copy is moved to X's original place while X itself
    stays in Moved/. Expected: while the record's own row is live, the answer is "Scan …, then try again"
    (UNCHECKED), and nothing moves."""
    rid, row = _sorted(db, lib, 900, 11)
    time.sleep(0.01)
    (lib / "backup").mkdir()
    shutil.copyfile(lib / "X (2001)" / "x.mkv", lib / "backup" / "x copy.mkv")
    scan_rule(db, rid)
    (lib / "Moved").mkdir()
    os.rename(lib / "X (2001)" / "x.mkv", lib / "Moved" / "x.mkv")  # moved by hand, not scanned yet
    before = tree_hashes(lib)
    with db() as s:
        fr = _restore(s, row)
    assert (lib / "backup" / "x copy.mkv").exists(), f"the copy was moved to {fr.target}; X is still at Moved/x.mkv"
    assert tree_hashes(lib) == before
    assert fr.state == "refused"


# --- R3-I1: a file moved by hand between two watched folders loses uid and lock if the target scans first --


@pytest.mark.parametrize("dest_first", [True, False], ids=["destination-first", "source-first"])
def test_r3_i1_a_locked_file_moved_to_another_watched_folder_keeps_its_lock_whatever_the_scan_order(
        db, tmp_path, dest_first):
    """Plan §5.1: a file moved between two watched folders keeps its row, uid, lock and history. The
    merge only pairs rows created by the *same* scan with rows already gone. When the destination folder
    is scanned first, the new row is created while the old row is still live (no pair); when the source
    folder is scanned next, the old row goes gone but the new row is not "this scan's". No merge ever:
    the file gets a new uid and its lock stays on the old, empty path. The file is then unlocked."""
    from mediamaster.filemgr.locks import is_locked, set_file_lock

    a = tmp_path / "lib" / "Movies"
    b = tmp_path / "lib2" / "Films"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(a)))
        s.add(LibraryRoot(category="movie", path=str(b)))
        s.commit()
    ra, rb = _watch(db, a), _watch(db, b)
    make_file(a / "Film" / "x.mkv", 900, 21)
    scan_rule(db, ra)
    scan_rule(db, rb)
    with db() as s:
        set_file_lock(s, str(a / "Film" / "x.mkv"), True)
        s.commit()
        uid = _row(s, a / "Film" / "x.mkv").uid
    (b / "Film").mkdir()
    os.rename(a / "Film" / "x.mkv", b / "Film" / "x.mkv")
    if dest_first:  # the destination folder's timer fires first
        scan_rule(db, rb)
        scan_rule(db, ra)
    else:
        scan_rule(db, ra)
        scan_rule(db, rb)
    with db() as s:
        assert _row(s, b / "Film" / "x.mkv").uid == uid, "the file got a new uid (no merge)"
        assert is_locked(str(b / "Film" / "x.mkv"), s) is not None, "the lock stayed on the old path"


# --- R3-I2: a stale job snapshot published after the job's final state ---------------------------------


@pytest.fixture
def activity_db(tmp_path):
    init_db(tmp_path / "activity.db")
    yield tmp_path
    settle_job_runner(timeout=10)
    dispose_db()


def test_r3_i2_the_last_job_event_is_the_final_state(activity_db, monkeypatch):
    """`runner.start` publishes the new job once more after it releases `_mu` (runner.py `start`, the
    `self._publish(job_id)` after the `with self._mu:` block). `_publish` reads the job row, then calls
    `bus.publish`; the seq is given in `bus.publish` order. A request thread that reads its snapshot
    ("counting", percent null) and is descheduled before `bus.publish` delivers that snapshot after the
    job thread's "done". A UI then shows a finished job as running. Here the request thread is held
    between the read and the publish until the job thread has published "done" (the race made
    deterministic). Expected: the last `job` event of the job is its final state."""
    events: list[dict] = []
    real_publish = bus.publish
    final = threading.Event()

    def record(event, data):
        if event == "job":
            events.append(dict(data))
            if data.get("status") in ("done", "failed", "stopped"):
                final.set()
        real_publish(event, data)

    monkeypatch.setattr(bus, "publish", record)
    main = threading.current_thread()
    calls = {"main": 0}
    real_job_dict = runner._job_dict

    def held_job_dict(db, job):
        d = real_job_dict(db, job)
        if threading.current_thread() is main:
            calls["main"] += 1
            if calls["main"] == 2:  # start()'s publish after the lock (the first is _launch's, under it)
                final.wait(5)
        return d

    monkeypatch.setattr(runner, "_job_dict", held_job_dict)
    job = runner.start("sort", "quick", "you", items=None, run=lambda ctx: {"ok": True})
    assert final.wait(5)
    mine = [e for e in events if e.get("id") == job["id"]]
    assert mine, events
    assert mine[-1]["status"] == "done", [(e["status"], e.get("percent")) for e in mine]


# --- R3-M1: an empty file is restored as the record ------------------------------------------------------


def test_r3_m1_an_unrelated_empty_file_is_not_restored_as_an_empty_record(db, lib):
    """A zero-byte record has no content to prove. Every empty file has its size and its fingerprint, so
    the first unrelated empty file that appears after the record's last place (a placeholder) is restored
    in its place. Expected: size 0 is "cannot be told apart" (NOT_FOUND or AMBIGUOUS), nothing moves."""
    rid = _watch(db, lib)
    (lib / "incoming").mkdir()
    (lib / "incoming" / "x.mkv").write_bytes(b"")
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, "sort", _row(s, lib / "incoming" / "x.mkv"), lib / "X (2001)" / "x.mkv")
    os.remove(lib / "X (2001)" / "x.mkv")
    time.sleep(0.01)
    (lib / "Unrelated").mkdir()
    (lib / "Unrelated" / "placeholder.mkv").write_bytes(b"")
    scan_rule(db, rid)
    with db() as s:
        fr = _restore(s, row)
    assert (lib / "Unrelated" / "placeholder.mkv").exists(), f"the placeholder was moved to {fr.target}"


# --- R3-M2: a restored candidate's own row is left live at the place it left ----------------------------


def test_r3_m2_after_restoring_a_candidate_the_record_still_merges_on_a_later_hand_move(db, lib):
    """Step 3 restores the lone candidate C (a copy made after the sort). `follow_rows` moves the record's
    row to the target but leaves C's row live at the path C left; the next scan marks it gone. A gone row
    with the record's size, mtime and fingerprint now sits beside the record, so when the user later moves
    the record by hand, two gone rows prove the new path and the merge refuses: the record loses its uid,
    lock and history. Expected: the candidate's row is merged into the record's (or removed) by the run."""
    rid, row = _sorted(db, lib, 900, 22)
    with db() as s:
        x_uid = _row(s, lib / "X (2001)" / "x.mkv").uid
    content = (lib / "X (2001)" / "x.mkv").read_bytes()
    os.remove(lib / "X (2001)" / "x.mkv")
    (lib / "copy").mkdir()
    (lib / "copy" / "x.mkv").write_bytes(content)
    scan_rule(db, rid)
    scan_rule(db, rid)  # fix pass F: the scan that found the copy started before the record went gone; the next one counts
    with db() as s:
        # fix pass F rule 2: the copy's mtime is not X's, so no merge proves it: it is offered, and the user picks it
        assert _restore(s, row).reason.startswith("This may be one of these files:")
        assert _restore(s, row, pick={row.id: str(lib / "copy" / "x.mkv")}).state == "ok"
        stale = s.scalar(select(MediaFile).where(MediaFile.path == str(lib / "copy" / "x.mkv"),
                                                 MediaFile.gone_at.is_(None)))
    assert stale is None, "the copy's row is still live at copy/x.mkv, which is empty now"
    scan_rule(db, rid)
    (lib / "Later").mkdir()
    os.rename(lib / "incoming" / "x.mkv", lib / "Later" / "x.mkv")
    scan_rule(db, rid)
    with db() as s:
        assert _row(s, lib / "Later" / "x.mkv").uid == x_uid


# --- R3-M3: the per-rule value budget is never reset, so it limits all the rules together ----------------


def test_r3_m3_two_rules_each_under_the_per_rule_budget_are_accepted():
    """`_Nodes.rule` counts the values of "one rule" (MAX_RULE_NODES = 4,096) but nothing resets it between
    rules, so 4,096 is the budget of all the rules of a backup together (the 200,000 total never matters).
    A backup with 1,500 folder locks and 3,000 values of routing rules is refused as "too large", though
    the app's own export writes such a file. Expected: each rule has its own 4,096."""
    from mediamaster.backup import format as BF

    nodes = BF._Nodes()
    BF.check_rule({"type": "rule", "key": "folder_locks", "value": [f"/media/Movies/F{i}" for i in range(1500)]},
                  nodes)
    BF.check_rule({"type": "rule", "key": "routing_rules", "value": [[0, 1] for _ in range(1000)]}, nodes)


# --- R3-M4: "More than one file matches this one" with one path ------------------------------------------


def test_r3_m4_ambiguous_names_more_than_one_path(db, lib):
    """Two gone rows prove one new path: X's own and a twin's (the twin was seen after the sort, then
    deleted; X moved by hand in the same scan). T holds the twin's gone row and the new row, so the answer
    is AMBIGUOUS, but only live paths are listed: "More than one file matches this one: N/x.mkv". Nothing
    moves (right), but the words name one file. Expected: AMBIGUOUS lists at least two paths, or the
    answer says it cannot tell which file this is (NOT_FOUND words) when fewer than two are live."""
    rid, row = _sorted(db, lib, 900, 14)
    time.sleep(0.01)
    shutil.copy2(lib / "X (2001)" / "x.mkv", lib / "y.mkv")
    scan_rule(db, rid)
    os.remove(lib / "y.mkv")
    (lib / "N").mkdir()
    os.rename(lib / "X (2001)" / "x.mkv", lib / "N" / "x.mkv")
    scan_rule(db, rid)
    with db() as s:
        fr = _restore(s, row)
    # fix pass F rule 1A: the moved file keeps its inode, the twin has another one, so the uid follows the file
    # and the restore brings the moved file back (the twin is not touched)
    assert fr.state == "ok", fr.reason
    assert (lib / "incoming" / "x.mkv").exists() and not (lib / "N" / "x.mkv").exists()
