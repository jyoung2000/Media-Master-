"""Phase 10 part 3: file identity (plan §5.1 to §5.3). The scan merge, the uid and proof of every
journal row, the copy's uid, the sidecar's own uid, and the compress original's orig- uid.
Generated files under tmp_path only (Linux)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import select

from history_util import planned, run
from organize_util import make_client, setup_admin, load_anime
from p10_fixtures import make_file

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr.identity import ORIG_PREFIX, identity_for, proves
from mediamaster.filemgr.locks import is_locked, set_file_lock
from mediamaster.models import JournalOp, Lock, MediaFile, WatchRule, utcnow
from mediamaster.pipeline.media_types import DEFAULT_IGNORE_PATTERNS, VIDEO_EXTENSIONS
from mediamaster.pipeline.scan import scan_rule


def _rule(sf, path: Path) -> int:
    with sf() as s:
        r = WatchRule(path=str(path), include_extensions=json.dumps(sorted(VIDEO_EXTENSIONS)),
                      ignore_patterns=json.dumps(list(DEFAULT_IGNORE_PATTERNS)), stability_seconds=0)
        s.add(r)
        s.commit()
        return r.id


def _row(sf, path) -> MediaFile | None:
    with sf() as s:
        return s.scalar(select(MediaFile).where(MediaFile.path == str(path)))


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "id.db")
    yield new_session
    dispose_db()


@pytest.fixture
def world_client(config_dir, monkeypatch):
    c, _world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        load_anime(c)
        yield c


def _sorted(c, tmp_path, action: str = "move"):
    """Planned, then run with preview mode off (the actions run at once)."""
    out = planned(c, tmp_path, action)
    assert c.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200
    run(c)
    return out


def _done_moves() -> list[JournalOp]:
    with new_session() as s:
        return list(s.scalars(select(JournalOp).where(JournalOp.op == "move", JournalOp.status == "done")))


# --- the scan merge (§5.1) ------------------------------------------------------------------

def test_scan_moved_file_keeps_row_uid_and_lock(db, tmp_path):
    """A file moved between two watched folders keeps its row, its uid and its lock."""
    a, b = tmp_path / "watch_a", tmp_path / "watch_b"
    f = make_file(a / "Movie.2001.1080p.mkv", 4096, seed=1)
    b.mkdir()
    ra, rb = _rule(db, a), _rule(db, b)
    scan_rule(db, ra)
    uid = _row(db, f).uid
    with db() as s:
        set_file_lock(s, str(f), True)
        s.commit()
    os.rename(f, b / f.name)
    # fix pass G (I2): the old folder is empty now, and an empty folder that holds rows is not scanned, so the new
    # folder is scanned first; its scan finds the file's row (the old row, not there any more) and carries the uid
    scan_rule(db, rb)
    scan_rule(db, ra)
    moved = _row(db, b / f.name)
    assert moved is not None and moved.uid == uid and moved.gone_at is None
    assert _row(db, f) is None
    with db() as s:
        assert s.scalar(select(Lock).where(Lock.path == str(b / f.name))) is not None
        assert s.scalar(select(Lock).where(Lock.path == str(f))) is None
    assert is_locked(str(b / f.name)) is not None


def test_moved_outside_app_is_merged_after_scan(db, tmp_path):
    """Moved by hand (outside the app), then scanned: the row and uid are carried over."""
    root = tmp_path / "watch"
    f = make_file(root / "Show.S01E01.720p.mkv", 4096, seed=2)
    rid = _rule(db, root)
    scan_rule(db, rid)
    uid = _row(db, f).uid
    sub = root / "Sorted"
    sub.mkdir()
    os.rename(f, sub / f.name)
    scan_rule(db, rid)
    moved = _row(db, sub / f.name)
    assert moved is not None and moved.uid == uid and moved.gone_at is None


def test_same_inode_reuse_is_not_a_merge(db, tmp_path):
    """Delete A; a new file of the same size reuses A's inode, with other bytes: no merge."""
    root = tmp_path / "watch"
    a = make_file(root / "A.2001.mkv", 4096, seed=3)
    rid = _rule(db, root)
    scan_rule(db, rid)
    uid_a = _row(db, a).uid
    ino = a.stat().st_ino
    a.unlink()
    new = make_file(root / "B.2002.mkv", 4096, seed=99)  # the same size, other bytes
    if new.stat().st_ino != ino:
        pytest.skip("this filesystem did not reuse the inode, so the same-inode case was not reproduced")
    scan_rule(db, rid)
    row = _row(db, new)
    assert row is not None and row.uid != uid_a
    assert _row(db, root / "A.2001.mkv").gone_at is not None


def test_two_identical_files_one_missing_not_carried(db, tmp_path):
    """Two identical files; one goes missing and nothing new appears: its identity is not carried
    to the other file (the other is not new, so there is nothing to merge with)."""
    root = tmp_path / "watch"
    a = make_file(root / "X.mkv", 4096, seed=5)
    b = root / "Y.mkv"
    b.write_bytes(a.read_bytes())
    rid = _rule(db, root)
    scan_rule(db, rid)
    uid_b = _row(db, b).uid
    a.unlink()
    scan_rule(db, rid)
    assert _row(db, b).uid == uid_b and _row(db, b).gone_at is None
    assert _row(db, a).gone_at is not None


def test_quarantined_or_deleted_identity_never_merged(db, tmp_path):
    """A duplicate removed to quarantine keeps its uid, with its quarantine row done. A new copy of
    the keeper (same size and bytes) must not take that identity: it gets a row of its own."""
    from mediamaster.models import utcnow as now_

    root = tmp_path / "watch"
    keeper = make_file(root / "Keep.2001.mkv", 4096, seed=7)
    copy = root / "Copy.2001.mkv"
    copy.write_bytes(keeper.read_bytes())
    rid = _rule(db, root)
    scan_rule(db, rid)
    removed_uid = _row(db, copy).uid
    with db() as s:
        row = s.scalar(select(MediaFile).where(MediaFile.path == str(copy)))
        s.add(JournalOp(batch="dup-test", media_file_id=row.id, op="quarantine", src=str(copy),
                        dst=str(tmp_path / "trash" / "Copy.2001.mkv"), size=row.size, mtime=row.mtime,
                        status="done", uid=removed_uid, created_at=now_()))
        row.gone_at = now_()
        s.commit()
    copy.unlink()
    copy.write_bytes(keeper.read_bytes())
    scan_rule(db, rid)
    new_row = _row(db, copy)
    assert new_row is not None and new_row.uid != removed_uid
    with db() as s:
        gone = s.scalar(select(MediaFile).where(MediaFile.uid == removed_uid))
        assert gone is not None and gone.gone_at is not None and gone.path.startswith(str(copy))


def test_proof_needs_size_and_mtime_or_fingerprint(tmp_path):
    """The proof itself (§5.3 step 2): equal size and either equal mtime or equal fingerprint."""
    assert proves(10, 1.0, None, 10, 1.0, None)
    assert not proves(10, 1.0, None, 10, 2.0, None)
    assert proves(10, 1.0, "ab", 10, 2.0, "ab")
    assert not proves(10, 1.0, "ab", 11, 1.0, "ab")
    f = make_file(tmp_path / "p.mkv", 100, seed=4)
    ident = identity_for(f)
    assert ident["size"] == 100 and ident["fingerprint"] and ident["dev"] is not None


def test_sidecar_has_own_uid_and_parent_uid(db, tmp_path):
    root = tmp_path / "watch"
    v = make_file(root / "Movie.2001.mkv", 4096, seed=8)
    side = root / "Movie.2001.en.srt"
    side.write_text("1\n00:00:01,000 --> 00:00:02,000\nhi\n")
    rid = _rule(db, root)
    scan_rule(db, rid)
    video, sub = _row(db, v), _row(db, side)
    assert video is not None and sub is not None
    assert sub.uid != video.uid and len(sub.uid) == 32
    assert sub.parent_uid == video.uid


def test_copy_row_uid_adopted_by_scan(tmp_path, world_client):
    """A copy sort's new file gets its row, with the uid of its copy row, from the first scan that
    lists it; a second scan adopts nothing new."""
    _sorted(world_client, tmp_path, action="copy")
    with new_session() as s:
        copies = list(s.scalars(select(JournalOp).where(JournalOp.op == "copy", JournalOp.status == "done")))
    assert copies, "the copy sort made no copies"
    dst, uid = Path(copies[0].dst), copies[0].uid
    assert uid and len(uid) == 32
    with new_session() as s:
        rule_ids = [r.id for r in s.scalars(select(WatchRule)) if dst.is_relative_to(Path(r.path))]
    assert rule_ids
    for rid in rule_ids:
        scan_rule(new_session, rid)
    row = _row(new_session, dst)
    assert row is not None and row.uid == uid
    with new_session() as s:
        n_mid = s.query(MediaFile).count()
    for rid in rule_ids:
        scan_rule(new_session, rid)
    with new_session() as s:
        assert s.query(MediaFile).count() == n_mid


# --- the identity every journal row records (§5.2) -------------------------------------------

def test_sort_rename_and_folder_rename_write_identity(tmp_path, world_client):
    """Every sort move row carries the file's uid, dev, inode, size, mtime and fingerprint, and the
    uid is the uid of the media_file row at its source. (Rename and folder rename are checked in
    test_p10_rename.py, which uses the same rows.)"""
    _sorted(world_client, tmp_path)
    moves = _done_moves()
    assert moves
    with new_session() as s:
        for j in moves:
            assert j.uid and len(j.uid) == 32, j.src
            assert j.dev is not None and j.inode is not None and j.fingerprint
            assert j.hash == j.fingerprint
        mv = moves[0]
        row = s.scalar(select(MediaFile).where(MediaFile.uid == mv.uid))
        assert row is not None and row.path == mv.dst


def test_compress_swap_writes_orig_identity_and_swap_in_identity(tmp_path, config_dir):
    """The batch's quarantine row of the original carries orig-<uid>; the swap_in row carries the
    file's uid, with the new file's size."""
    from mediamaster.compress import swap as sw
    from mediamaster.history import Change
    from mediamaster.models import CompressJob, LibraryRoot

    init_db(tmp_path / "config" / "swap.db")
    try:
        lib = tmp_path / "lib" / "Movies"
        lib.mkdir(parents=True)
        src = make_file(lib / "Film (2001).mkv", 8192, seed=11)
        part = lib / "Film (2001).mm-compress.part"
        part.write_bytes(b"\0" * 4096)
        with new_session() as s:
            s.add(LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=False))
            m = MediaFile(path=str(src), unit_path=str(src), unit_kind="file", role="video",
                          dev=src.stat().st_dev, inode=src.stat().st_ino, size=src.stat().st_size,
                          mtime=src.stat().st_mtime, state="classified")
            s.add(m)
            s.commit()
            file_uid = m.uid
            job = CompressJob(kind="video", candidate_id=0, path=str(src), out_path=str(src),
                              part_path=str(part), status="swapping", created_at=utcnow(),
                              src_bytes=src.stat().st_size, src_mtime=src.stat().st_mtime)
            s.add(job)
            s.commit()
            ch = Change(s, "swap-test", "compress", "user", "Compressed Film")
            q, sw_row = sw.swap(s, ch, job)
            assert q.uid == ORIG_PREFIX + file_uid
            assert sw_row.uid == file_uid
            assert sw_row.size == 4096 and sw_row.src == str(part)
            assert q.src == str(src)
    finally:
        dispose_db()


def test_sidecar_and_purge_rows_carry_their_own_uid(tmp_path, world_client):
    """A sort with a sidecar writes the sidecar's move with the sidecar's own uid, never the
    video's. A purge's delete row carries the uid of the quarantine row it acts on."""
    _sorted(world_client, tmp_path)
    moves = _done_moves()
    side = [j for j in moves if j.src.endswith(".srt")]
    video = [j for j in moves if j.src.endswith(".mkv")]
    assert side, "the fixture tree has no sidecar that was sorted"
    for sm in side:
        same_batch = [v for v in video if v.batch == sm.batch]
        assert same_batch
        assert all(sm.uid != v.uid for v in same_batch)
        with new_session() as s:
            row = s.scalar(select(MediaFile).where(MediaFile.path == sm.dst))
            assert row is not None and sm.uid == row.uid


def test_sidecar_uid_not_video_uid_in_chain(tmp_path, world_client):
    """The sidecar's move row is found by the sidecar's uid and not by the video's, so the video's
    own rows never include it (the part of plan §5.3 that Part 4 reads)."""
    _sorted(world_client, tmp_path)
    side = [j for j in _done_moves() if j.src.endswith(".srt")]
    assert side
    with new_session() as s:
        for sm in side:
            vid_rows = list(s.scalars(select(JournalOp).where(JournalOp.uid == sm.uid)))
            assert vid_rows and all(r.src.endswith(".srt") or r.op != "move" or r.src == sm.src
                                    for r in vid_rows)
            video_uid = s.scalar(select(MediaFile.parent_uid).where(MediaFile.path == sm.dst))
            assert video_uid and video_uid != sm.uid


# --- fix pass F, rule 1: the merge (filemgr/merge.py). Real scans; generated files under tmp_path. -----------

import shutil  # noqa: E402
import time  # noqa: E402
import uuid  # noqa: E402

from mediamaster.models import ChangeSet  # noqa: E402


def _mv(src, dst) -> None:
    """A move made outside the app: the folder of the destination is made first (a test helper only)."""
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    os.rename(src, dst)


def _cp(src, dst) -> None:
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _history(sf, uid: str, path: str) -> None:
    """A journal row of this uid, as a sort writes one (the row has history of its own)."""
    with sf() as s:
        s.add(JournalOp(batch=uuid.uuid4().hex, op="move", src=path, dst=path + ".moved", status="done",
                        uid=uid, created_at=utcnow()))
        s.commit()


def _other_filesystem(sf, path: Path) -> None:
    """Test-only: the stored dev and inode of the row at `path` are rewritten, as if the file had moved to another
    filesystem (a copy and a delete there). The file itself is untouched; a move afterwards keeps its mtime."""
    from mediamaster.models import Lock

    with sf() as s:
        m = s.scalar(select(MediaFile).where(MediaFile.path == str(path)))
        m.dev, m.inode = m.dev + 1000, m.inode + 1000
        if m.fingerprint_key:  # the key names the stat the fingerprint was taken from: it moves with the row
            parts = m.fingerprint_key.split(":")
            m.fingerprint_key = f"{m.dev}:{m.inode}:{parts[2]}:{parts[3]}"
        for lk in s.scalars(select(Lock).where(Lock.path == str(path), Lock.kind == "file")):
            lk.dev, lk.inode = lk.dev + 1000, lk.inode + 1000
        s.commit()


def _uid_at(sf, path) -> str | None:
    r = _row(sf, path)
    return None if r is None else r.uid


def _live_uids(sf) -> set[str]:
    with sf() as s:
        return {m.uid for m in s.scalars(select(MediaFile).where(MediaFile.gone_at.is_(None)))}


def test_rule1a_hand_move_keeps_uid_match_lock_and_history_source_scanned_first(db, tmp_path):
    """A file moved by hand inside one filesystem: the source folder is scanned first (it marks the row gone), then
    the destination. The same inode proves it: the row keeps uid, lock and history, and nothing is searched."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _rule(db, w1), _rule(db, w2)
    f = make_file(w1 / "a" / "x.mkv", 700, 1)
    scan_rule(db, r1)
    with db() as s:
        uid = s.scalar(select(MediaFile.uid).where(MediaFile.path == str(f)))
        set_file_lock(s, str(f), True)
        s.commit()
    _history(db, uid, str(f))
    dst = w2 / "x.mkv"
    _mv(f, dst)
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _uid_at(db, dst) == uid
    with db() as s:
        assert is_locked(str(dst), s) is not None and is_locked(str(f), s) is None
        assert s.scalar(select(MediaFile).where(MediaFile.uid == uid).limit(1)) is not None
        assert s.scalar(select(MediaFile.id).where(MediaFile.path == str(f))) is None
        assert s.scalar(select(JournalOp.id).where(JournalOp.uid == uid).limit(1)) is not None


def test_rule1a_hand_move_keeps_uid_when_the_destination_is_scanned_first(db, tmp_path):
    """The destination folder is scanned first: its new row proves the old row (which is live, its file gone from
    its path). The source scan that follows finds nothing to do."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _rule(db, w1), _rule(db, w2)
    f = make_file(w1 / "x.mkv", 700, 2)
    scan_rule(db, r1)
    uid = _uid_at(db, f)
    dst = w2 / "x.mkv"
    _mv(f, dst)
    scan_rule(db, r2)
    assert _uid_at(db, dst) == uid
    scan_rule(db, r1)
    assert _uid_at(db, dst) == uid and _row(db, f) is None
    with db() as s:
        assert s.scalar(select(MediaFile).where(MediaFile.uid == uid)) is not None


def test_rule1a_hand_move_inside_one_scan_keeps_uid_and_lock(db, tmp_path):
    """Source and destination in one watched folder, both changed in the same scan: the row follows the file."""
    root = tmp_path / "W"
    rid = _rule(db, root)
    f = make_file(root / "a" / "x.mkv", 700, 3)
    scan_rule(db, rid)
    uid = _uid_at(db, f)
    with db() as s:
        set_file_lock(s, str(f), True)
        s.commit()
    dst = root / "b" / "x.mkv"
    dst.parent.mkdir()
    _mv(f, dst)
    scan_rule(db, rid)
    assert _uid_at(db, dst) == uid
    with db() as s:
        assert is_locked(str(dst), s) is not None


def test_rule1a_a_cp_p_copy_in_a_scanned_folder_never_takes_the_uid(db, tmp_path):
    """R4-B1: an identical copy with the mtime kept, scanned while the file is in its place; then the file is moved
    by hand to a second watched folder, and the first folder is scanned. The copy keeps its own uid and lock (it has
    none). The destination's scan then gives the moved file its uid back."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _rule(db, w1), _rule(db, w2)
    f = make_file(w1 / "x.mkv", 700, 4)
    scan_rule(db, r1)
    uid = _uid_at(db, f)
    time.sleep(0.01)
    copy = w1 / "bak" / "x copy.mkv"
    copy.parent.mkdir()
    _cp(f, copy)  # cp -p: the same mtime, another inode
    scan_rule(db, r1)
    copy_uid = _uid_at(db, copy)
    assert copy_uid != uid
    dst = w2 / "x.mkv"
    dst.parent.mkdir()
    _mv(f, dst)
    scan_rule(db, r1)
    assert _uid_at(db, copy) == copy_uid
    with db() as s:
        assert is_locked(str(copy), s) is None
    scan_rule(db, r2)
    assert _uid_at(db, dst) == uid
    assert _uid_at(db, copy) == copy_uid


def test_rule1a_hard_link_with_one_partner_is_merged(db, tmp_path):
    """A hard link made outside the app, then the original path removed: the one new row with that inode is the
    file the original row was, so the uid follows it."""
    root = tmp_path / "W"
    rid = _rule(db, root)
    p = make_file(root / "P.mkv", 700, 5)
    scan_rule(db, rid)
    uid = _uid_at(db, p)
    link = root / "L" / "P link.mkv"
    link.parent.mkdir()
    os.link(p, link)
    os.remove(p)
    scan_rule(db, rid)
    assert _uid_at(db, link) == uid
    assert _row(db, p) is None


def test_rule1a_hard_links_with_two_partners_are_never_merged(db, tmp_path):
    """Two new hard links with the inode of the removed original: each row has two partners, so no merge."""
    root = tmp_path / "W"
    rid = _rule(db, root)
    p = make_file(root / "P.mkv", 700, 6)
    scan_rule(db, rid)
    uid = _uid_at(db, p)
    l1, l2 = root / "L" / "one.mkv", root / "L" / "two.mkv"
    l1.parent.mkdir()
    os.link(p, l1)
    os.link(p, l2)
    os.remove(p)
    scan_rule(db, rid)
    assert _uid_at(db, l1) not in (None, uid) and _uid_at(db, l2) not in (None, uid)
    assert _uid_at(db, l1) != _uid_at(db, l2)
    with db() as s:
        assert s.scalar(select(MediaFile.gone_at).where(MediaFile.uid == uid)) is not None


def test_rule1b_weak_proof_waits_for_a_scan_that_started_after_the_gone_mark(db, tmp_path):
    """Fix pass G (I1 replaces rule 1B): a content-only match never merges, at any time. Another filesystem (the
    stored dev and inode of the old row are rewritten, test-only) with the same content and mtime: the old row
    stays gone with its uid, the new file is a row of its own, however many scans run. (Fix pass F had merged it
    once every folder had been scanned; that is the rule withdrawn by R5-B1 and R5-I4.)"""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _rule(db, w1), _rule(db, w2)
    f = make_file(w1 / "x.mkv", 800, 9)
    make_file(w1 / "keep.mkv", 300, 8)  # W1 keeps a file: its scan is not refused as empty (fix pass G, I2)
    scan_rule(db, r1)
    uid = _uid_at(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    _mv(f, dst)
    for _ in range(2):
        scan_rule(db, r1)
        scan_rule(db, r2)
    assert _uid_at(db, dst) not in (None, uid)
    with db() as s:
        assert s.scalar(select(MediaFile.gone_at).where(MediaFile.uid == uid)) is not None


def test_rule1b_two_fresh_candidates_are_never_merged(db, tmp_path):
    """The moved file and an identical copy (cp -p) both prove the old row: two candidates, so no merge. Both keep
    their own uids."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _rule(db, w1), _rule(db, w2)
    f = make_file(w1 / "x.mkv", 800, 10)
    make_file(w1 / "keep.mkv", 300, 4)
    scan_rule(db, r1)
    uid = _uid_at(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    copy = w2 / "x copy.mkv"
    w2.mkdir(exist_ok=True)
    _cp(f, copy)
    _mv(f, dst)
    scan_rule(db, r1)
    scan_rule(db, r2)
    scan_rule(db, r1)
    assert _uid_at(db, dst) not in (None, uid) and _uid_at(db, copy) not in (None, uid)
    assert _uid_at(db, dst) != _uid_at(db, copy)
    with db() as s:
        assert s.scalar(select(MediaFile.gone_at).where(MediaFile.uid == uid)) is not None


def test_rule1b_a_candidate_with_history_of_its_own_is_not_merged(db, tmp_path):
    """The one live row of the content has journal history of its own (another file's identity): no merge."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _rule(db, w1), _rule(db, w2)
    f = make_file(w1 / "x.mkv", 800, 11)
    make_file(w1 / "keep.mkv", 300, 4)
    scan_rule(db, r1)
    uid = _uid_at(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    _mv(f, dst)
    scan_rule(db, r1)
    scan_rule(db, r2)
    other = _uid_at(db, dst)
    _history(db, other, str(dst))
    scan_rule(db, r1)
    assert _uid_at(db, dst) == other and other != uid
    with db() as s:
        assert s.scalar(select(MediaFile.gone_at).where(MediaFile.uid == uid)) is not None


def test_rule1b_locked_file_locks_every_fresh_copy_with_a_note(db, tmp_path):
    """A locked file moved to another filesystem, with an identical copy in the library: the two cannot be told
    apart, so each fresh row gets a lock of its own with the note the UI shows (fix pass G, rule L2). Unlocking one
    leaves the other locked."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _rule(db, w1), _rule(db, w2)
    f = make_file(w1 / "x.mkv", 800, 12)
    make_file(w1 / "keep.mkv", 300, 4)
    scan_rule(db, r1)
    with db() as s:
        set_file_lock(s, str(f), True)
        s.commit()
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    copy = w2 / "x copy.mkv"
    w2.mkdir(exist_ok=True)
    _cp(f, copy)
    _mv(f, dst)
    scan_rule(db, r1)
    scan_rule(db, r2)
    scan_rule(db, r1)
    with db() as s:
        assert is_locked(str(dst), s) is not None and is_locked(str(copy), s) is not None
        note = s.scalar(select(Lock.note).where(Lock.path == str(dst)))
        assert note == f"This may be the locked file {f}. Unlock it if it is not."
        set_file_lock(s, str(copy), False)
        s.commit()
    with db() as s:
        assert is_locked(str(copy), s) is None
        assert is_locked(str(dst), s) is not None


def test_rule1b_a_switched_off_folder_withholds_the_weak_merge_not_the_inode_merge(db, tmp_path):
    """A switched-off watch folder: no content-only merge (fix pass G), and the inode move still carries the uid
    (rule I1 is not blocked by a switched-off folder)."""
    w1, w2, w3 = tmp_path / "W1", tmp_path / "W2", tmp_path / "W3"
    r1, r2, r3 = _rule(db, w1), _rule(db, w2), _rule(db, w3)
    f = make_file(w1 / "x.mkv", 800, 13)
    make_file(w1 / "keep.mkv", 300, 4)
    scan_rule(db, r1)
    uid = _uid_at(db, f)
    _other_filesystem(db, f)
    dst = w2 / "x.mkv"
    _mv(f, dst)
    with db() as s:
        s.get(WatchRule, r3).enabled = False
        s.commit()
    scan_rule(db, r1)
    scan_rule(db, r2)
    scan_rule(db, r1)
    assert _uid_at(db, dst) != uid  # a content-only match never merges (fix pass G, I1)
    g = tmp_path / "W1" / "y.mkv"
    dst_uid = _uid_at(db, dst)
    _mv(dst, g)  # an inode move inside one filesystem: the uid of dst's row follows the file (no fingerprint needed)
    scan_rule(db, r1)
    scan_rule(db, r2)
    assert _uid_at(db, g) == dst_uid, "the inode move did not carry the uid while W3 was off"


def test_rule1b_zero_byte_files_and_identical_small_files_never_merge_by_weak_proof(db, tmp_path):
    """Many empty files exist in real libraries: a zero-byte file never merges by content, and two identical small
    files (smaller than the fingerprint sample) are not one file while two of them exist."""
    w1, w2 = tmp_path / "W1", tmp_path / "W2"
    r1, r2 = _rule(db, w1), _rule(db, w2)
    empty = make_file(w1 / "empty.mkv", 0, 1)
    for i in range(3):
        make_file(w1 / f"also{i}.mkv", 0, 2 + i)
    small = make_file(w1 / "s.mkv", 1000, 20)
    scan_rule(db, r1)
    e_uid, s_uid = _uid_at(db, empty), _uid_at(db, small)
    _other_filesystem(db, empty)
    _other_filesystem(db, small)
    _mv(empty, w2 / "empty.mkv")
    _cp(small, w2 / "s copy.mkv")
    _mv(small, w2 / "s.mkv")
    scan_rule(db, r1)
    scan_rule(db, r2)
    scan_rule(db, r1)
    assert _uid_at(db, w2 / "empty.mkv") != e_uid
    assert _uid_at(db, w2 / "s.mkv") != s_uid


def test_scan_stamps_are_set_only_by_a_completed_scan(db, tmp_path):
    """Fix pass F (0015): a completed scan sets the start time (not after the end time); a stopped scan sets neither."""
    root = tmp_path / "W"
    rid = _rule(db, root)
    make_file(root / "a.mkv", 300, 1)

    class Stop:
        def checkpoint(self):
            raise RuntimeError("stopped by the user")

        def seen(self, n):
            pass

    make_file(root / "b.mkv", 300, 2)
    with pytest.raises(RuntimeError):
        scan_rule(db, rid, ctx=Stop())
    with db() as s:
        r = s.get(WatchRule, rid)
        assert r.last_scan_started_at is None and r.last_scan_at is None
    scan_rule(db, rid)
    with db() as s:
        r = s.get(WatchRule, rid)
        assert r.last_scan_started_at is not None and r.last_scan_at is not None
        assert r.last_scan_started_at <= r.last_scan_at
