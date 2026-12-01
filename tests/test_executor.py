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


def test_live_delete_writes_audit(client, lib, db):
    client.patch("/api/v1/settings", json={"duplicate_trash": False})  # the switch no longer makes it permanent
    keep, dup = pair(lib)
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert res.status == "executed" and res.deleted == [str(dup)]
    assert not dup.exists() and keep.read_bytes() == A
    assert res.freed == 0  # moved to quarantine, nothing freed yet
    assert audit_rows(db)[0].mode == "trashed"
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


# --- sidecar ownership (review finding 1): other videos and their subtitles are never sidecars

def _cars(lib):
    root = lib["movies"]
    keep = write(root / "Cars (2006)" / "Cars (2006).mkv", A)
    d = root / "Cars dump"
    dup = write(d / "Cars.mkv", B)
    others = {n: write(d / n, data) for n, data in [
        ("Cars.2.mkv", b"cars two" * 100), ("Cars.2.en.srt", b"cars two subs\n"),
        ("Cars.Toon.Maters.Tall.Tales.mkv", b"toon" * 100)]}
    sub = write(d / "Cars.en.srt", b"cars subs\n")
    poster = write(d / "Cars-poster.jpg", b"jpg")
    return keep, dup, sub, poster, others


def test_p6_other_videos_and_their_subtitles_not_sidecars_dry_run(client, lib, db):
    client.patch("/api/v1/settings", json={"dry_run": True})
    keep, dup, sub, poster, others = _cars(lib)
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert sorted(res.would_delete) == sorted([str(dup), str(poster)])
    assert res.moved == [[str(sub), str(keep.parent / "Cars (2006).en.srt")]]


def test_p6_other_videos_and_their_subtitles_survive_live(lib, db):
    keep, dup, sub, poster, others = _cars(lib)
    before = {p: p.read_bytes() for p in others.values()}
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert res.status == "executed", res.reason
    for p, data in before.items():
        assert p.read_bytes() == data, p
    audited = {r.path for r in audit_rows(db)}
    assert not audited & {str(p) for p in others.values()}
    assert audited == {str(dup), str(poster)}
    assert (keep.parent / "Cars (2006).en.srt").read_bytes() == b"cars subs\n"
    assert not dup.exists() and not sub.exists()


def test_p6_tv_multi_episode_neighbour_not_a_sidecar(lib, db):
    root = lib["tv"]
    keep = write(root / "Show (2020)" / "Season 01" / "Show - S01E01.mkv", A)
    d = root / "Show flat"
    dup = write(d / "Show - 01.mkv", B)
    multi = write(d / "Show - 01-02.mkv", b"multi" * 100)
    multi_sub = write(d / "Show - 01-02.en.srt", b"multi subs\n")
    own_sub = write(d / "Show - 01.en.srt", b"own subs\n")
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert res.status == "executed", res.reason
    assert multi.read_bytes() == b"multi" * 100 and multi_sub.read_bytes() == b"multi subs\n"
    assert not dup.exists() and not own_sub.exists()
    assert (keep.parent / "Show - S01E01.en.srt").read_bytes() == b"own subs\n"
    assert {r.path for r in audit_rows(db)} == {str(dup)}


def test_p6_media_file_row_and_group_member_not_sidecars(lib, db):
    """A file the app knows as a main media file, or a member of any group, is never a sidecar."""
    from dup_util import add_file

    keep, dup = pair(lib)
    odd = write(dup.parent / "Film (2001).part2.dat", b"main?")  # unknown extension, but a row
    m = add_file(db, odd)
    m.role = "video"
    db.commit()
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert res.status == "executed", res.reason
    assert odd.read_bytes() == b"main?"


# --- hardening: the keeper is re-checked right before every removal ---------------------------

def test_keeper_changed_between_removals_stops(lib, db, monkeypatch):
    import mediamaster.duplicates.executor as ex

    root = lib["movies"]
    keep = write(root / "Film (2001)" / "Film (2001).mkv", A)
    d1 = write(root / "c1" / "Film (2001).mkv", B)
    d2 = write(root / "c2" / "Film (2001).mkv", b"D" * 3100)
    gid = make_group(db, [keep, d1, d2], keep)
    real = ex._dispose
    calls = []

    def dispose_then_touch_keeper(*a, **k):
        out = real(*a, **k)
        calls.append(a[0])
        if len(calls) == 1:
            os.utime(keep, (keep.stat().st_atime, keep.stat().st_mtime + 30))
        return out

    monkeypatch.setattr(ex, "_dispose", dispose_then_touch_keeper)
    res = run(db, gid)
    assert len(calls) == 1  # the second copy was never touched
    assert res.status == "stale" and "keeper" in (res.reason or "")
    assert d1.exists() != d2.exists() and keep.exists()
    assert group(db, gid).status == "stale"


def test_keeper_gone_before_first_removal_deletes_nothing(lib, db, monkeypatch, tmp_path):
    import mediamaster.duplicates.executor as ex

    keep, dup = pair(lib)
    write(dup.with_suffix(".en.srt"), b"1\n")
    gid = make_group(db, [keep, dup], keep)
    real = ex._move_sidecar

    def move_then_lose_keeper(src, dst):
        real(src, dst)
        keep.rename(tmp_path / "gone.mkv")

    monkeypatch.setattr(ex, "_move_sidecar", move_then_lose_keeper)
    res = run(db, gid)
    assert res.status == "stale" and dup.exists() and audit_rows(db) == []


# --- allow-list (review finding 2): only known sidecar types go -------------------------------

def _cars_mixed(lib):
    root = lib["movies"]
    keep = write(root / "Cars (2006)" / "Cars (2006).mkv", A)
    d = root / "Cars mixed"
    dup = write(d / "Cars.mkv", B)
    sub = write(d / "Cars.en.srt", b"subs\n")
    nfo = write(d / "Cars.nfo", b"<movie/>")
    poster = write(d / "Cars-poster.jpg", b"jpg")
    left = {n: write(d / n, n.encode() * 10) for n in
            ("Cars.Extras.zip", "Cars.Soundtrack.flac", "Cars.2.mkv.part", "Cars.2.mkv.!qB")}
    return keep, dup, sub, nfo, poster, left


def _left_noted(res, left):
    text = " ".join(res.notes)
    for n in left:
        assert n in text, (n, res.notes)


def test_p6_unknown_types_left_alone_dry_run(client, lib, db):
    client.patch("/api/v1/settings", json={"dry_run": True})
    keep, dup, sub, nfo, poster, left = _cars_mixed(lib)
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert sorted(res.would_delete) == sorted([str(dup), str(nfo), str(poster)])
    assert res.moved == [[str(sub), str(keep.parent / "Cars (2006).en.srt")]]
    _left_noted(res, left)


def test_p6_unknown_types_left_alone_live(lib, db):
    keep, dup, sub, nfo, poster, left = _cars_mixed(lib)
    before = {p: p.read_bytes() for p in left.values()}
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid)
    assert res.status == "executed", res.reason
    for p, data in before.items():
        assert p.read_bytes() == data, p
    assert {r.path for r in audit_rows(db)} == {str(dup), str(nfo), str(poster)}
    assert not sub.exists() and (keep.parent / "Cars (2006).en.srt").exists()
    assert dup.parent.is_dir()  # still holds the left-alone files: not pruned
    _left_noted(res, left)


# --- the keeper check matches the kind of file: music and photos, not only video -----------


def image_probe(_path: str) -> dict:
    """ffprobe on a photo: a picture with no length."""
    return {"width": 4000, "height": 3000, "has_video": True, "duration": None}


def audio_probe(_path: str) -> dict:
    return {"duration": 185.0, "has_video": False, "audio_codecs": ["flac"], "channels": 2}


def _copies(lib, name: str):
    root = lib["movies"]
    return (write(root / "Keep" / name, A), write(root / "Copy" / name, A))


def test_photo_copy_is_removed_with_an_image_keeper(lib, db):
    keep, dup = _copies(lib, "IMG_0001.jpg")
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid, probe=image_probe)
    assert res.status == "executed", res.reason
    assert keep.exists() and not dup.exists()
    assert audit_rows(db)[0].mode == "trashed"


def test_audio_copy_is_removed_with_an_audio_keeper(lib, db):
    keep, dup = _copies(lib, "Song.flac")
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid, probe=audio_probe)
    assert res.status == "executed", res.reason
    assert keep.exists() and not dup.exists()


def test_unreadable_photo_keeper_deletes_nothing(lib, db):
    keep, dup = _copies(lib, "IMG_0001.jpg")
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid, probe=lambda _p: {"error": "The file could not be read."})
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="readable image")


def test_silent_audio_keeper_deletes_nothing(lib, db):
    keep, dup = _copies(lib, "Song.flac")
    gid = make_group(db, [keep, dup], keep)
    res = run(db, gid, probe=lambda _p: {"duration": 0, "error": "ffprobe found no length"})
    assert_nothing_deleted(db, gid, res, keep, dup, reason_has="playable audio file")
