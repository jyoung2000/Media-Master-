"""Delete executor preconditions (SPEC §8.5). One test per precondition: when it is violated,
nothing is deleted, the group is marked stale and no audit row is written. Positive tests
follow each group of negatives. Every file lives under pytest's tmp_path."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from dup_util import audit_rows, fake_probe, group, make_group, setup_library, write

A = b"A" * 5000  # keeper
B = b"B" * 3000  # second copy


@pytest.fixture
def lib(client, tmp_path):
    return setup_library(client, tmp_path)


@pytest.fixture
def db(lib):
    from mediamaster.db import new_session

    s = new_session()
    yield s
    s.close()


def run(db, gid, **kw):
    from mediamaster.duplicates.executor import execute_group

    kw.setdefault("probe", fake_probe)
    return execute_group(db, gid, **kw)


def pair(lib, sub="Movies"):
    root = lib["movies"]
    keep = write(root / "Film (2001)" / "Film (2001).mkv", A)
    dup = write(root / "Film (2001) copy" / "Film (2001).mkv", B)
    return keep, dup


def assert_nothing_deleted(db, gid, res, *paths: Path, reason_has: str = ""):
    for p in paths:
        assert os.path.lexists(p), f"{p} was removed"
    g = group(db, gid)
    assert g.status == "stale", g.status
    assert res.deleted == [] and res.status == "stale"
    assert audit_rows(db) == []
    if reason_has:
        assert reason_has in (g.reason or ""), g.reason


# --- 1. real path inside a library root with deletions allowed -------------------------

def test_p1_deletions_switched_off_deletes_nothing(client, lib, db):
    keep, dup = pair(lib)
    r = client.get("/api/v1/libraries").json()
    for lb in r["libraries"]:
        client.patch(f"/api/v1/libraries/{lb['id']}", json={"deletions_allowed": False})
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="Deletions are switched off")


def test_p1_real_path_outside_roots_deletes_nothing(lib, db, tmp_path):
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    # The folder holding the copy is swapped for a symlink that leads outside every root.
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    write(outside / dup.name, B)
    os.utime(outside / dup.name, (dup.stat().st_atime, dup.stat().st_mtime))
    moved = dup.parent.with_name("moved-away")
    dup.parent.rename(moved)
    dup.parent.symlink_to(outside, target_is_directory=True)
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, outside / dup.name, moved / dup.name,
                           reason_has="outside")


# --- 2. size, mtime and fingerprint equal the scan's values ------------------------------

def test_p2_size_changed_deletes_nothing(lib, db):
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    st = dup.stat()
    dup.write_bytes(B + b"more")
    os.utime(dup, (st.st_atime, st.st_mtime))
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="changed")


def test_p2_mtime_changed_deletes_nothing(lib, db):
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    os.utime(dup, (dup.stat().st_atime, dup.stat().st_mtime + 30))
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="changed")


def test_p2_fingerprint_changed_deletes_nothing(lib, db):
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    st = dup.stat()
    dup.write_bytes(b"C" * len(B))  # same size, same mtime, other bytes
    os.utime(dup, (st.st_atime, st.st_mtime))
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="changed")


# --- 3. the keeper exists, is unchanged and plays ----------------------------------------

def test_p3_keeper_missing_deletes_nothing(lib, db, tmp_path):
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    keep.rename(tmp_path / "keeper-gone.mkv")
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, dup, reason_has="keeper")


def test_p3_keeper_changed_deletes_nothing(lib, db):
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    st = keep.stat()
    keep.write_bytes(b"Z" * len(A))
    os.utime(keep, (st.st_atime, st.st_mtime))
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="keeper")


def test_p3_keeper_without_duration_deletes_nothing(lib, db):
    """Real ffprobe (or none at all): a keeper that is not a playable video blocks deletion."""
    from mediamaster.media import probe_sync

    keep, dup = pair(lib)  # 5 KB of "A": not a video
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid, probe=probe_sync)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="keeper")


# --- 4. at least one member remains -----------------------------------------------------

def test_p4_every_member_marked_for_deletion_deletes_nothing(lib, db):
    from mediamaster.models import DuplicateMember

    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    for m in db.query(DuplicateMember).filter_by(group_id=gid):
        m.action = "delete"
    db.commit()
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="remain")


def test_p4_keeper_not_a_member_deletes_nothing(lib, db):
    from mediamaster.models import DuplicateGroup

    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    db.get(DuplicateGroup, gid).keeper_id = None
    db.commit()
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="remain")


def test_p4_copy_is_the_keeper_itself_deletes_nothing(lib, db):
    """A member path that resolves to the keeper (same real file) would leave nothing."""
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    from mediamaster.models import DuplicateMember

    st = keep.stat()
    for m in db.query(DuplicateMember).filter_by(group_id=gid, action="delete"):
        m.path = str(keep.parent / ".." / keep.parent.name / keep.name)  # same file, other spelling
        m.size, m.mtime, m.dev, m.inode = st.st_size, st.st_mtime, st.st_dev, st.st_ino
        from mediamaster.duplicates.hashing import fingerprint
        m.fingerprint = fingerprint(keep)
    db.commit()
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="remain")


# --- 5. a symlink is removed as a link; hard links report freed space honestly ----------

def test_p5_symlink_repointed_deletes_nothing(lib, db, tmp_path):
    keep, _ = pair(lib)
    target = write(tmp_path / "data" / "staging" / "Film.mkv", B)
    link = lib["movies"] / "Film link" / "Film (2001).mkv"
    link.parent.mkdir()
    link.symlink_to(target)
    gid = make_group(db, [keep, link], keep)
    other = write(tmp_path / "data" / "staging" / "Other.mkv", B)
    link.unlink()  # test setup, not the app
    link.symlink_to(other)
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, link, target, other, reason_has="changed")


def test_p5_symlink_removed_as_link_target_kept(lib, db, tmp_path):
    keep, _ = pair(lib)
    target = write(tmp_path / "data" / "staging" / "Film.mkv", B)
    link = lib["movies"] / "Film link" / "Film (2001).mkv"
    link.parent.mkdir()
    link.symlink_to(target)
    gid = make_group(db, [keep, link], keep)
    res = run(db, gid)
    assert res.status == "executed", res.reason
    assert not os.path.lexists(link)
    assert target.read_bytes() == B and keep.read_bytes() == A
    rows = audit_rows(db)
    assert [(r.path, r.kind, r.freed) for r in rows] == [(str(link), "link", 0)]


def test_p5_hard_link_reports_no_space_freed(lib, db, tmp_path):
    keep, _ = pair(lib)
    staging = write(tmp_path / "data" / "staging" / "Film.mkv", B)
    hl = lib["movies"] / "Film hl" / "Film (2001).mkv"
    hl.parent.mkdir()
    os.link(staging, hl)
    gid = make_group(db, [keep, hl], keep)
    res = run(db, gid)
    assert res.status == "executed", res.reason
    assert not hl.exists() and staging.read_bytes() == B
    assert res.freed == 0
    assert any("last link" in n for n in res.notes)
    assert audit_rows(db)[0].freed == 0


# --- 6. sidecars, empty folders -----------------------------------------------------------

def test_p6_sidecar_move_failure_deletes_nothing(lib, db, monkeypatch):
    keep, dup = pair(lib)
    sub = write(dup.with_suffix(".en.srt"), b"1\n")
    gid = make_group(db, [keep, dup], keep)
    import mediamaster.duplicates.executor as ex

    def broken(*_a, **_k):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(ex, "_move_sidecar", broken)
    res = run(db, gid)
    assert_nothing_deleted(db, gid, res, keep, dup, sub, reason_has="subtitle")
    assert not keep.with_suffix(".en.srt").exists()


def test_p6_sidecars_moved_removed_and_folder_pruned(lib, db):
    keep, dup = pair(lib)
    sub_new = write(dup.parent / "Film (2001).en.srt", b"english\n")
    sub_have = write(dup.parent / "Film (2001).de.srt", b"theirs\n")
    mine_de = write(keep.parent / "Film (2001).de.srt", b"mine\n")
    nfo = write(dup.parent / "Film (2001).nfo", b"<movie/>")
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert res.status == "executed", res.reason
    assert (keep.parent / "Film (2001).en.srt").read_bytes() == b"english\n"  # moved to keeper
    assert mine_de.read_bytes() == b"mine\n"  # never overwritten
    assert not dup.parent.exists()  # emptied folder pruned
    assert not sub_new.exists() and not sub_have.exists() and not nfo.exists()
    assert lib["movies"].is_dir()  # the root itself stays
    kinds = sorted((r.kind, Path(r.path).name) for r in audit_rows(db))
    assert kinds == [("sidecar", "Film (2001).de.srt"), ("sidecar", "Film (2001).nfo"),
                     ("video", "Film (2001).mkv")]
    a = [r for r in audit_rows(db) if r.kind == "video"][0]
    assert a.keeper_path == str(keep) and a.size == len(B) and a.group_id == gid and a.hash


# --- global switches and approval -----------------------------------------------------------

def test_dry_run_deletes_nothing_and_reports(client, lib, db):
    client.patch("/api/v1/settings", json={"dry_run": True})
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert keep.exists() and dup.exists()
    assert res.would_delete == [str(dup)] and res.deleted == []
    assert group(db, gid).status == "approved"  # nothing changes in preview
    assert audit_rows(db) == []


def test_unapproved_group_deletes_nothing(lib, db):
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep, status="open")
    res = run(db, gid)
    assert keep.exists() and dup.exists() and res.deleted == []
    assert audit_rows(db) == []


def test_live_delete_writes_audit(lib, db):
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert res.status == "executed" and res.deleted == [str(dup)]
    assert not dup.exists() and keep.read_bytes() == A
    assert res.freed == len(B)
    assert group(db, gid).status == "executed"


def test_trash_mode_moves_instead_of_deleting(client, lib, db):
    client.patch("/api/v1/settings", json={"duplicate_trash": True})
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert res.status == "executed", res.reason
    assert not dup.exists()
    trashed = list((lib["data"] / ".mediamaster-trash").rglob("*.mkv"))
    assert len(trashed) == 1 and trashed[0].read_bytes() == B
    assert audit_rows(db)[0].mode == "trashed"
