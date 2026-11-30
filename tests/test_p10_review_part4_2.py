"""Phase 10 part 4, second independent review: reproduction tests
(docs/audits/2026-11-30-phase10-part4-review-2.md).

Each test asserts what the plan (or the review's rule: a file is restored only when proven to be the
file the record is about; when it cannot be told apart, nothing moves) requires and fails on the code
as reviewed; it is marked xfail(strict=True) with the finding id. Generated fixtures in tmp_path only.
Real scans (`scan_rule`) are used wherever the finding depends on what the scan writes."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.history import Change
from mediamaster.models import ChangeSet, JournalOp, LibraryRoot, MediaFile, WatchRule
from mediamaster.organize.apply import rename_noreplace
from mediamaster.pipeline.media_types import DEFAULT_IGNORE_PATTERNS, VIDEO_EXTENSIONS
from mediamaster.pipeline.scan import scan_rule
from mediamaster.restore import follow as F
from p10_fixtures import make_file, tree_hashes
from sqlalchemy import select


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "review4b.db")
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


def _restore(s, row: JournalOp, **kw):
    plans = F.plan(s, [s.get(JournalOp, row.id)], **kw)
    if plans[0].state == "ok":
        F.run(s, plans, title="Restored", batch=uuid.uuid4().hex)
    return plans[0]


# --- P4-B1 variants: an identical file of another identity is moved into X's place ----------------


@pytest.mark.xfail(strict=True, reason="R2-B1")
def test_r2_b1_a_twin_moved_by_hand_and_merged_later_is_never_restored_as_x(db, lib):
    """Y is an identical copy that was in the library before X was sorted (its own uid). The user
    moves Y by hand; the scan merges Y's new path into Y's row (unique key), and fix pass C sets the
    merged row's first_seen_at to that scan. Then X is deleted outside the app. The restore of X's
    sort takes Y as "a row merged after X's last place", proves it by size and fingerprint, and moves
    Y to X's original place. Y was proven to be Y by the merge; it is not X. Nothing may move."""
    rid = _watch(db, lib)
    make_file(lib / "incoming" / "x.mkv", 900, 3)
    make_file(lib / "Other" / "y.mkv", 900, 3)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        y_uid = _row(s, lib / "Other" / "y.mkv").uid
        row = _move(s, "sort", _row(s, lib / "incoming" / "x.mkv"), lib / "X (2001)" / "x.mkv")
    (lib / "Moved").mkdir()
    os.rename(lib / "Other" / "y.mkv", lib / "Moved" / "y.mkv")  # Y moved by hand
    scan_rule(db, rid)
    with db() as s:
        assert _row(s, lib / "Moved" / "y.mkv").uid == y_uid  # the merge kept Y's identity
    os.remove(lib / "X (2001)" / "x.mkv")  # X deleted outside the app
    scan_rule(db, rid)
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore(s, row)
        assert (lib / "Moved" / "y.mkv").exists(), f"Y (uid {y_uid}) was moved to {fr.target}"
        assert tree_hashes(lib) == before
        assert fr.state == "refused"


@pytest.mark.xfail(strict=True, reason="R2-B1")
def test_r2_b1_a_twin_the_scan_could_not_tell_apart_is_never_restored_as_x(db, lib):
    """X is deleted outside the app and its identical twin Y is moved by hand before the same scan.
    The scan cannot tell whether the new path is X or Y (two gone rows prove it: §5.1 rule 3, no
    merge, "the restore later reports cannot be told apart"), so the new path gets a new uid. The
    restore of X's sort then takes that new row as the one proven candidate and moves it (Y) to X's
    original place."""
    rid = _watch(db, lib)
    make_file(lib / "incoming" / "x.mkv", 900, 4)
    make_file(lib / "Other" / "y.mkv", 900, 4)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        row = _move(s, "sort", _row(s, lib / "incoming" / "x.mkv"), lib / "X (2001)" / "x.mkv")
    os.remove(lib / "X (2001)" / "x.mkv")
    (lib / "Moved").mkdir()
    os.rename(lib / "Other" / "y.mkv", lib / "Moved" / "y.mkv")
    scan_rule(db, rid)
    before = tree_hashes(lib)
    with db() as s:
        _live(s)
        fr = _restore(s, row)
        assert (lib / "Moved" / "y.mkv").exists(), f"the twin was moved to {fr.target}"
        assert tree_hashes(lib) == before
        assert fr.state == "refused"


# --- P4-M2, the half fix pass C left: a revert leaves the newer rows of the file in effect ----------


@pytest.mark.xfail(strict=True, reason="R2-I2")
def test_r2_i2_reverting_the_newer_rename_after_reverting_the_sort_does_not_re_sort(db, lib):
    """Sort s0 -> p1 (change A), rename p1 -> p2 (change B). Revert A: the revert follows the file
    from p2 back to s0, but leaves B's row `done` (a restore would set it `superseded`, plan §5.5).
    B is still offered, and its revert follows the file from s0 to B's src p1: a re-sort into A's
    folder that nobody asked for. B's effect is already gone; its revert must move nothing."""
    from mediamaster.organize.apply import RevertRefused, revert_ops

    rid = _watch(db, lib)
    s0 = lib / "incoming" / "x.mkv"
    make_file(s0, 500, 21)
    scan_rule(db, rid)
    with db() as s:
        _live(s)
        m = _row(s, s0)
        a = _move(s, "sort", m, lib / "X (2001)" / "x.mkv")
        b = _move(s, "rename", s.get(MediaFile, m.id), lib / "X (2001)" / "X (2001).mkv")
        revert_ops(s, [s.get(JournalOp, a.id)], kind="revert", preview=False)
        assert s0.exists()
        b_row = s.get(JournalOp, b.id)
        try:
            revert_ops(s, [b_row], kind="revert", preview=False)
        except RevertRefused:
            pass
        assert s0.exists(), "reverting the rename moved the file from s0 into the sorted folder"


# --- /items/restore skips the window and why_not ------------------------------------------------


@pytest.mark.xfail(strict=True, reason="R2-I3")
def test_r2_i3_items_restore_honours_the_window_like_the_history_routes(db, lib):
    """POST /items/restore is "the same plan for a selection of Files items (their latest change)"
    (Part 4 §B); only /quarantine/restore is exempt from the window (§8.4, both its forms). For a
    backfilled latest change, /history/ops/{op}/restore answers 409 (P4-I2), and /items/restore must
    too. It plans the restore instead (a run would move the file)."""
    from mediamaster.api import history_routes as HR

    with db() as s:
        _live(s)
        x = lib / "incoming" / "x.mkv"
        make_file(x, 400, 22)
        st = x.stat()
        m = MediaFile(path=str(x), unit_path=str(x), unit_kind="file", role="video", size=400,
                      mtime=st.st_mtime, dev=st.st_dev, inode=st.st_ino, state="planned", category="movie")
        s.add(m)
        s.commit()
        row = _move(s, "sort", m, lib / "X (2001)" / "x.mkv")
        cs = s.scalar(select(ChangeSet).where(ChangeSet.batch == row.batch))
        cs.backfilled = True
        s.commit()
        assert HR.restore_op(row.id, HR.RestoreBody(), None, s, False).status_code == 409
        resp = HR.restore_items(HR.ItemsRestoreBody(selection={"ids": [m.id]}, preview=True), None, s, False)
        assert getattr(resp, "status_code", 200) == 409, f"planned: {resp}"


# --- a sidecar whose video is not placed vanishes from the import plan ---------------------------


@pytest.mark.xfail(strict=True, reason="R2-M1")
def test_r2_m1_a_sidecar_left_out_with_its_video_still_has_a_line_with_words(db, lib):
    """Plan §6.7: every record of the backup has an outcome and words in the preview. When the video
    is not placed (here: it is not found), P4-I4's fix drops the sidecar's item and only adds 1 to
    `left_out`: no path, no words, while the sidecar itself sits in the library (or in quarantine)."""
    from mediamaster.backup import format as BF
    from mediamaster.backup import plan as P

    with db() as s:
        _live(s)
        side = lib / "Film (2001)" / "Film.srt"
        make_file(side, 40, 23)
        st = side.stat()
        ms = MediaFile(path=str(side), unit_path=str(side), unit_kind="file", role="sidecar", size=40,
                       mtime=st.st_mtime, dev=st.st_dev, inode=st.st_ino, state="planned", category="movie")
        s.add(ms)
        s.commit()
        vid_uid = "ab" * 16
        header = {"type": "header", "format": "mediamaster-backup", "version": 1,
                  "created_at": "2026-11-30T00:00:00.000Z", "app_version": "0.0.1", "install_id": "abc",
                  "counts": {"files": 2, "rules": 0},
                  "roots": [{"category": "movie", "path": str(lib), "new_titles": False,
                             "organize_in_place": True, "deletions_allowed": False}]}

        def rec(uid, name, rel, size, mtime, parent=None):
            r = {"type": "file", "uid": uid, "parent_uid": parent, "name": name, "category": "movie",
                 "root": str(lib), "rel": rel, "status": "applied", "match": None, "size": size,
                 "mtime": mtime, "fingerprint": None, "dev": None, "inode": None, "locked": False,
                 "locked_by": None}
            BF.check_file(r, {str(lib)})
            r["path"] = BF.rebuild_path(str(lib), rel)
            return r

        files = [rec(vid_uid, "Film.mkv", "Film (2001)/Film.mkv", 999, 1.0),  # the video is gone
                 rec(ms.uid, "Film.srt", "Film (2001)/Film.srt", 40, st.st_mtime, parent=vid_uid)]
        plan = P.build(s, BF.Backup(header=header, files=files, rules=[]), file_sha="0" * 64)
        uids = {it.uid for it in plan.items if it.kind == "record"}
        assert ms.uid in uids, f"the sidecar has no line in the plan (left_out={plan.left_out})"
