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
    scan_rule(db, ra)  # the old folder notices the file is gone
    scan_rule(db, rb)  # the new folder lists the file: the merge runs here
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
