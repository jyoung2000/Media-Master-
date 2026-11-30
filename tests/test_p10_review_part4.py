"""Phase 10 part 4, independent review: reproduction tests (docs/audits/2026-11-30-phase10-part4-review.md).

Each test asserts what the plan requires and fails on the code as reviewed; it is marked
xfail(strict=True) with the finding id, so a fix turns it into an XPASS (and the strict marker
then fails the run until the marker is removed). Generated fixtures in tmp_path only."""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr import identity
from mediamaster.history import Change
from mediamaster.models import ChangeSet, JournalOp, LibraryRoot, MediaFile, WatchRule, utcnow
from mediamaster.organize.apply import rename_noreplace
from mediamaster.restore import follow as F
from p10_fixtures import make_file, tree_hashes
from sqlalchemy import select


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "review4.db")
    yield new_session
    dispose_db()


@pytest.fixture
def lib(tmp_path, db):
    root = tmp_path / "lib" / "Movies"
    root.mkdir(parents=True)
    with db() as s:
        s.add(LibraryRoot(category="movie", path=str(root)))
        # fix pass F: a library folder has its watch rule (the app makes it with the library)
        s.add(WatchRule(path=str(root), include_extensions="[]", ignore_patterns="[]", stability_seconds=0))
        s.commit()
    return root


def _live(s) -> None:
    from mediamaster.settings_store import set_setting

    set_setting(s, "dry_run", False)


def _media(s, path: Path) -> MediaFile:
    st = os.lstat(path)
    m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video", dev=st.st_dev,
                  inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="planned", category="movie")
    s.add(m)
    s.commit()
    return m


def _move(s, batch: str, kind: str, m: MediaFile, dst: Path, op: str = "move") -> JournalOp:
    """One real move, journaled as the app journals it (row first with identity, then the move)."""
    ch = Change(s, batch, kind, "user", None)
    cs = s.scalar(select(ChangeSet).where(ChangeSet.batch == batch))
    if cs is None:
        ch.ensure()
    else:
        ch.id = cs.id
    src = m.path
    row = ch.journal(m.id, op, src, str(dst), m.size, m.mtime)
    dst.parent.mkdir(parents=True, exist_ok=True)
    rename_noreplace(Path(src), dst)
    row.status = "done"
    m.path, m.unit_path = str(dst), str(dst)
    s.commit()
    ch.finish()
    return row


def _scan_touch(s) -> None:
    """What every library scan does to each row it sees (pipeline/scan.py:166:
    `row.last_seen_at = row.updated_at = now`)."""
    for m in s.scalars(select(MediaFile).where(MediaFile.gone_at.is_(None))):
        m.updated_at = utcnow()
    # fix pass F: a completed scan of every enabled folder, started now (the stamps a real scan writes)
    from mediamaster.models import WatchRule

    now = utcnow()
    for r in s.scalars(select(WatchRule).where(WatchRule.enabled.is_(True))):
        r.last_scan_started_at = r.last_scan_at = now
    s.commit()


# --- P4-B1: step 3 takes any identical file the last scan saw, and moves it ---------------------


def test_p4_b1_restore_never_moves_an_older_identical_file_of_another_uid(db, lib):
    """Plan §5.3 step 3: candidates are rows created or merged after the file's last journaled
    place. A file Y that existed before (its own uid, its own history) is not this file. The code
    filters candidates by `updated_at`, which every scan sets on every row, so after one scan Y is
    "the only proven candidate" and the restore moves Y to X's original place."""
    with db() as s:
        _live(s)
        y = lib / "Other" / "y.mkv"
        make_file(y, 900, 3)  # an identical copy that was there all along (another file)
        my = _media(s, y)
        x = lib / "incoming" / "x.mkv"
        make_file(x, 900, 3)
        mx = _media(s, x)
        b = uuid.uuid4().hex
        row = _move(s, b, "sort", mx, lib / "X (2001)" / "x.mkv")
        os.remove(lib / "X (2001)" / "x.mkv")  # deleted outside the app
        s.get(MediaFile, mx.id).gone_at = utcnow()
        s.commit()
        _scan_touch(s)
        before = tree_hashes(lib)
        plans = F.plan(s, [row])
        if plans[0].state == "ok":
            F.run(s, plans, title="Restored x")
        assert tree_hashes(lib) == before, f"another file (uid {my.uid}) was moved"
        # fix pass F rule 2: the identical file is offered as a candidate to pick, never restored by search
        assert plans[0].state == "refused" and plans[0].candidates == [str(y)], plans[0].reason
        assert plans[0].reason.startswith("This may be one of these files:")


def test_p4_b2_missing_quarantine_copy_never_falls_back_to_the_keeper(db, lib):
    """Plan §5.3 step 2 and §5.8: a file whose chain ends in quarantine is proved by
    quarantine_copy_problem only; a missing or changed copy answers "The copy in quarantine is
    missing or changed" and nothing moves. The code goes on to step 3, where the duplicate's keeper
    (same size, same fingerprint) is the one proven candidate, and moves the keeper."""
    with db() as s:
        _live(s)
        keeper = lib / "Film (2001)" / "Film.mkv"
        make_file(keeper, 1200, 11)
        _media(s, keeper)
        dup = lib / "Film copy" / "Film.mkv"
        make_file(dup, 1200, 11)
        md = _media(s, dup)
        q = lib.parent / ".mediamaster-trash" / "2026-11-30" / "Movies" / "Film copy" / "Film.mkv"
        row = _move(s, "dup-" + uuid.uuid4().hex, "duplicates", md, q, op="quarantine")
        s.get(MediaFile, md.id).gone_at = utcnow()
        s.commit()
        os.remove(q)  # the quarantine copy is gone (cleared by hand)
        _scan_touch(s)
        before = tree_hashes(lib)
        plans = F.plan(s, [row])
        if plans[0].state == "ok":
            F.run(s, plans, title="Restored Film")
        assert keeper.exists() and tree_hashes(lib) == before, "the keeper was moved"
        assert plans[0].state == "refused" and plans[0].reason == F.QUARANTINE_BAD


def test_p4_b1_variant_three_identical_old_files_move_nothing(db, lib):
    """Variation of P4-B1: two identical files were there before X (own uids, own history, not
    touched by a sighting). No candidate was created after X's last place, so nothing is proven and
    nothing moves: "cannot be told apart", not a guess among the three."""
    with db() as s:
        _live(s)
        for name in ("Old/a.mkv", "Old/b.mkv"):
            make_file(lib / name, 900, 3)
            _media(s, lib / name)
        x = lib / "incoming" / "x.mkv"
        make_file(x, 900, 3)
        mx = _media(s, x)
        row = _move(s, uuid.uuid4().hex, "sort", mx, lib / "X (2001)" / "x.mkv")
        os.remove(lib / "X (2001)" / "x.mkv")
        s.get(MediaFile, mx.id).gone_at = utcnow()
        s.commit()
        _scan_touch(s)
        _scan_touch(s)
        before = tree_hashes(lib)
        plans = F.plan(s, [row])
        assert tree_hashes(lib) == before
        # R2-B1: two rows with X's content are "cannot be told apart" (§5.3 step 3), not "not found"
        assert plans[0].state == "refused"
        assert plans[0].reason.startswith("This may be one of these files:")


def test_p4_b1_variant_identical_file_first_seen_after_the_move_is_a_candidate(db, lib):
    """Variation of P4-B1, the other side: an identical file that a scan first sees after X's move
    is a candidate (§5.3 step 3: created after the last place). It is proven by size and
    fingerprint, so the plan is restorable; the fix must not drop real candidates."""
    with db() as s:
        _live(s)
        x = lib / "incoming" / "x.mkv"
        make_file(x, 900, 3)
        mx = _media(s, x)
        row = _move(s, uuid.uuid4().hex, "sort", mx, lib / "X (2001)" / "x.mkv")
        os.remove(lib / "X (2001)" / "x.mkv")
        s.get(MediaFile, mx.id).gone_at = utcnow()
        s.commit()
        make_file(lib / "Arrived" / "x-copy.mkv", 900, 3)
        _media(s, lib / "Arrived" / "x-copy.mkv")  # first seen after the move
        _scan_touch(s)
        plans = F.plan(s, [row])
        # fix pass F rule 2: a lone candidate is listed, not restored by search
        assert plans[0].state == "refused" and plans[0].reason.startswith("This may be one of these files:")
        plans = F.plan(s, [row], pick={row.id: str(lib / "Arrived" / "x-copy.mkv")})
        assert plans[0].state == "ok", plans[0].reason


def test_p4_b2_variant_changed_quarantine_copy_is_refused_even_when_confirmed(db, lib):
    """Variation of P4-B2: the quarantine copy is still there but changed (same size, other bytes).
    §5.8: "The copy in quarantine is missing or changed" with no Confirm, even with confirm_changed.
    The keeper stays where it is."""
    with db() as s:
        _live(s)
        keeper = lib / "Film (2001)" / "Film.mkv"
        make_file(keeper, 1200, 11)
        _media(s, keeper)
        dup = lib / "Film copy" / "Film.mkv"
        make_file(dup, 1200, 11)
        md = _media(s, dup)
        q = lib.parent / ".mediamaster-trash" / "2026-11-30" / "Movies" / "Film copy" / "Film.mkv"
        row = _move(s, "dup-" + uuid.uuid4().hex, "duplicates", md, q, op="quarantine")
        s.get(MediaFile, md.id).gone_at = utcnow()
        s.commit()
        make_file(q, 1200, 12)  # same size, other content
        _scan_touch(s)
        before = tree_hashes(lib)
        plans = F.plan(s, [row], confirm_changed=True)
        if plans[0].state == "ok":
            F.run(s, plans, title="Restored Film")
        assert keeper.exists() and tree_hashes(lib) == before, "the keeper was moved"
        assert plans[0].state == "refused" and plans[0].reason == F.QUARANTINE_BAD


# --- P4-I1: the import's target is never resolved, so a symlinked folder takes a file out ---------



def test_p4_i1_import_never_moves_a_file_out_through_a_symlinked_folder(db, lib, tmp_path):
    """Plan §6.4: the target "must resolve inside the root"; FILE_MANAGER_PROMPT §11: real paths are
    resolved and checked before every write. `format.rebuild_path` only normalises the text, and
    neither the plan (`_refusal`) nor the apply step (`_move_step`) resolves the target, so a `rel`
    through a symlinked folder inside the library moves the file outside every configured folder."""
    from mediamaster.backup import apply as IM
    from mediamaster.backup import format as BF
    from mediamaster.backup import plan as P
    from mediamaster.organize import libraries

    outside = tmp_path / "outside"
    outside.mkdir()
    (lib / "link").symlink_to(outside, target_is_directory=True)
    f = lib / "Film" / "Film.mkv"
    make_file(f, 500, 1)
    with db() as s:
        m = _media(s, f)
        header = {"type": "header", "format": "mediamaster-backup", "version": 1,
                  "created_at": "2026-11-30T00:00:00.000Z", "app_version": "0.0.1", "install_id": "abc",
                  "counts": {"files": 1, "rules": 0},
                  "roots": [{"category": "movie", "path": str(lib), "new_titles": False,
                             "organize_in_place": True, "deletions_allowed": False}]}
        rec = {"type": "file", "uid": m.uid, "parent_uid": None, "name": "Film.mkv", "category": "movie",
               "root": str(lib), "rel": "link/Film.mkv", "status": "applied", "match": None,
               "size": m.size, "mtime": m.mtime, "fingerprint": None, "dev": None, "inode": None,
               "locked": False, "locked_by": None}
        BF.check_file(rec, {str(lib)})
        rec["path"] = BF.rebuild_path(str(lib), rec["rel"])  # accepted: the text stays below the root
        plan = P.build(s, BF.Backup(header=header, files=[rec], rules=[]), file_sha="0" * 64)
        item = next(it for it in plan.items if it.kind == "record")
        if item.move_to:
            ch = Change(s, uuid.uuid4().hex, "import", "user", None)
            ch.ensure()
            IM._move_step(s, ch, 0, item, libraries.allowed_roots(s), {})
        assert not (outside / "Film.mkv").exists(), "the file was moved outside the library folders"
        assert f.exists()


# --- C-M1: a hard link that fell back to a copy leaves its partial after a kill -------------------



def test_c_m1_recovery_discards_the_partial_of_a_hardlink_that_fell_back_to_copy(db, lib, tmp_path):
    """Plan §3.8 (sort by copy, hard link or symlink): "a restart discards a partial named by its
    journaled copy row". A hard-link sort across filesystems falls back to `_copy_verified` while its
    row still says `hardlink` (organize/apply.py `_do`; the row's op is set only after the step), so a
    kill during that copy leaves a pending `hardlink` row, and `recover_interrupted` discards the
    partial only for `op == "copy"` (history.py `recover_interrupted`)."""
    from mediamaster import history

    partial = lib / "Film" / ".Film.mkv.mm-partial"
    make_file(partial, 300, 2)
    with db() as s:
        b = uuid.uuid4().hex
        s.add(ChangeSet(batch=b, kind="sort", trigger="user", title="crash", status="running"))
        s.add(JournalOp(batch=b, op="hardlink", src=str(tmp_path / "in" / "Film.mkv"),
                        dst=str(lib / "Film" / "Film.mkv"), status="pending", created_at=utcnow()))
        s.commit()
        history.recover_interrupted(s)
    assert not partial.exists(), "the partial copy is left in the library"


# --- C-I1: a duplicate removal ignores the claim of a running job --------------------------------


from test_p10_kinds import dups, org  # noqa: F401  (the kinds' duplicates fixture)



def test_c_i1_duplicate_removal_refuses_a_copy_a_running_job_claims(dups):  # noqa: F811
    """Plan §3.4 and §3.8: a running job's paths are claimed and every writer refuses a claimed path
    ("In use by a running job: <title>"); a compress encode is a reader that a writer on the same root
    may run beside. `duplicates_remove` (duplicates/executor.py start_removal_job, execute_group) never
    asks `runner.claimed_by`, so the copy being encoded goes to quarantine under the encoder."""
    from mediamaster.activity.runner import runner

    c, _lib = dups
    assert c.post("/api/v1/duplicates/scan").status_code == 200
    groups = c.get("/api/v1/duplicates?members=true").json()["items"]
    alien = next(g for g in groups if g["label"] == "Alien (1979)")
    assert c.post(f"/api/v1/duplicates/{alien['id']}/approve").status_code == 200
    for lb in c.get("/api/v1/libraries").json()["libraries"]:
        c.patch(f"/api/v1/libraries/{lb['id']}", json={"deletions_allowed": True})
    assert c.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200
    copies = sorted(Path(m["path"]) for m in alien["members"])
    assert len(copies) >= 2, alien
    comp = runner.open_external("compress_video", "Compressing 2 videos",
                                [(None, str(p), p.stat().st_size) for p in copies], claims=[str(p) for p in copies])
    try:
        c.post("/api/v1/duplicates/execute", json={})
        still = [p for p in copies if p.exists()]
    finally:
        runner.close_external(comp["id"], "stopped")
    assert still == copies, "a claimed copy was moved to quarantine while a job held it"


def test_p4_i2_restore_of_a_change_honours_why_not_and_the_window(db, lib):
    """P4-I2 (plan §5.5, §8.4): a restore of a change goes through the same window and why_not as a
    revert. A backfilled change is refused with 409 and nothing moves, for the change and for one
    of its files. (/quarantine/restore is not limited by the window: §8.4.)"""
    from mediamaster.api import history_routes as HR

    with db() as s:
        _live(s)
        x = lib / "incoming" / "x.mkv"
        make_file(x, 400, 5)
        mx = _media(s, x)
        row = _move(s, uuid.uuid4().hex, "sort", mx, lib / "X (2001)" / "x.mkv")
        cs = s.scalar(select(ChangeSet).where(ChangeSet.batch == row.batch))
        cs.backfilled = True
        s.commit()
        before = tree_hashes(lib)
        resp = HR.restore_change(cs.id, HR.RestoreBody(), None, s, False)
        assert resp.status_code == 409, resp.status_code
        resp = HR.restore_op(row.id, HR.RestoreBody(), None, s, False)
        assert resp.status_code == 409, resp.status_code
        assert tree_hashes(lib) == before


def test_p4_i3_restore_into_a_locked_folder_that_does_not_exist_yet_is_refused(db, lib):
    """P4-I3 (plan §8.1): a folder lock covers a path that does not exist yet. The original place
    of x.mkv is inside the locked folder `incoming` (the file is in X (2001), the target does not
    exist), so the restore is refused "Locked" at plan time and nothing moves."""
    from mediamaster.filemgr.locks import set_folder_lock

    with db() as s:
        _live(s)
        x = lib / "incoming" / "x.mkv"
        make_file(x, 400, 5)
        mx = _media(s, x)
        row = _move(s, uuid.uuid4().hex, "sort", mx, lib / "X (2001)" / "x.mkv")
        set_folder_lock(s, str(lib / "incoming"), True)
        s.commit()
        before = tree_hashes(lib)
        plans = F.plan(s, [row])
        assert plans[0].state == "refused" and plans[0].reason == F.LOCKED
        assert tree_hashes(lib) == before


def test_p4_i4_a_sidecar_is_not_moved_when_its_video_is_refused(db, lib):
    """P4-I4 (Part 4 §I, plan §6.5): a sidecar is planned only as a follower of its video's move.
    The video is locked, so its move is refused; its sidecar must not be planned as a move either,
    or the pair is split. The variant (the video is free) plans both moves, the sidecar after its
    video."""
    from mediamaster.backup import format as BF
    from mediamaster.backup import plan as P
    from mediamaster.filemgr.locks import set_file_lock

    def header():
        return {"type": "header", "format": "mediamaster-backup", "version": 1,
                "created_at": "2026-11-30T00:00:00.000Z", "app_version": "0.0.1", "install_id": "abc",
                "counts": {"files": 2, "rules": 0},
                "roots": [{"category": "movie", "path": str(lib), "new_titles": False,
                           "organize_in_place": True, "deletions_allowed": False}]}

    def rec(m, name, rel, parent=None):
        # R6-I2: a file is the record's by its size and fingerprint, so the record carries the fingerprint
        r = {"type": "file", "uid": m.uid, "parent_uid": parent, "name": name, "category": "movie",
             "root": str(lib), "rel": rel, "status": "applied", "match": None, "size": m.size,
             "mtime": m.mtime, "fingerprint": identity.fingerprint(m.path), "dev": None, "inode": None, "locked": False,
             "locked_by": None}
        BF.check_file(r, {str(lib)})
        r["path"] = BF.rebuild_path(str(lib), rel)
        return r

    for locked in (True, False):
        with db() as s:
            _live(s)
            vid = lib / "incoming" / f"Film{locked}.mkv"
            side = lib / "incoming" / f"Film{locked}.srt"
            make_file(vid, 500, 1)
            make_file(side, 40, 2)
            mv = _media(s, vid)
            ms = _media(s, side)
            ms.role = "sidecar"
            ms.parent_uid = mv.uid
            s.commit()
            if locked:
                set_file_lock(s, str(vid), True)
            files = [rec(mv, vid.name, f"Film (2001)/Film{locked}.mkv"),
                     rec(ms, side.name, f"Film (2001)/Film{locked}.srt", parent=mv.uid)]
            backup = BF.Backup(header=header(), files=files, rules=[])
            plan = P.build(s, backup, file_sha="0" * 64)
            moves = {it.uid: it.outcome for it in plan.items if it.kind == "record"}
            if locked:
                assert moves.get(mv.uid) == "refused_locked"
                assert ms.uid not in moves or moves[ms.uid] != "move", "the sidecar moves alone"
            else:
                assert moves.get(mv.uid) == "move" and moves.get(ms.uid) == "move"
                order = [it.seq for it in plan.items if it.uid in (mv.uid, ms.uid)]
                assert order == sorted(order) and order[0] == next(it.seq for it in plan.items if it.uid == mv.uid)


def test_p4_m2_revert_of_a_sort_goes_back_under_a_folder_renamed_since(db, lib):
    """P4-M2 (plan §5.4): the source folder of a sort was renamed later. Reverting the sort puts the
    file back under the folder's NEW name (the `movedir` rows rewrite the original place), never
    re-making the old folder name. The file is at the sort's destination now."""
    from mediamaster.organize.apply import revert_ops

    with db() as s:
        _live(s)
        old = lib / "Old"
        x = old / "x.mkv"
        make_file(x, 300, 7)
        make_file(old / "keep.mkv", 200, 8)
        mx = _media(s, x)
        b = uuid.uuid4().hex
        row = _move(s, b, "sort", mx, lib / "Film (2001)" / "x.mkv")
        ch = Change(s, uuid.uuid4().hex, "rename", "user", None)
        ch.ensure()
        mv = ch.journal(None, "movedir", str(old), str(lib / "New"))
        os.rename(old, lib / "New")
        mv.status = "done"
        s.commit()
        ch.finish()
        revert_ops(s, [row], kind="sort", preview=False)
        assert (lib / "New" / "x.mkv").exists(), "the file did not go back under the folder's new name"
        assert not old.exists(), "the old folder name was re-made"


def test_p4_m4_a_header_count_above_the_cap_is_refused_before_the_records(tmp_path):
    """P4-M4 (SPEC §3.1): a header that counts more records than one import holds is refused as
    TOO_LARGE on its first line, before any record is read; a file holding more records than its
    header counts is refused as incomplete as soon as the surplus record is read."""
    import gzip
    import json

    from mediamaster.backup import format as BF

    def write(path, header_counts, n_records):
        lines = [{"type": "header", "format": "mediamaster-backup", "version": 1,
                  "created_at": "2026-11-30T00:00:00.000Z", "app_version": "0.0.1", "install_id": "abc",
                  "counts": header_counts, "roots": []}]
        lines += [{"type": "rule", "key": "naming", "value": "x"} for _ in range(n_records)]
        body = [json.dumps(x, separators=(",", ":")) for x in lines]
        import hashlib
        raw = [b.encode() for b in body]
        digest = hashlib.sha256(raw[0])
        for r in raw[1:]:
            digest.update(r)
        trailer = {"type": "trailer", "lines": len(raw), "sha256": digest.hexdigest()}
        with gzip.open(path, "wt", encoding="utf-8") as f:
            for b in body:
                f.write(b + "\n")
            f.write(json.dumps(trailer, separators=(",", ":")) + "\n")
        return path

    big = write(tmp_path / "big.gz", {"files": BF.MAX_FILE_RECORDS + 1, "rules": 0}, 0)
    with pytest.raises(BF.BackupRefused) as exc:
        BF.read_backup(big)
    assert exc.value.reason and "more records" in exc.value.reason
    surplus = write(tmp_path / "surplus.gz", {"files": 0, "rules": 2}, 3)
    with pytest.raises(BF.BackupRefused) as exc:
        BF.read_backup(surplus)
    assert "more rule records" in exc.value.reason
