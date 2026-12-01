"""Duplicate scan (SPEC §8.1, §8.2), keeper ranking (§8.3), review (§8.4) and the two
Phase 3 safety fixes in organize/apply.py. Files live under pytest's tmp_path only."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from dup_util import add_file, fake_probe, setup_library, write

MiB = 1 << 20


@pytest.fixture
def lib(client, tmp_path):
    return setup_library(client, tmp_path)


@pytest.fixture
def db(lib):
    from mediamaster.db import new_session

    s = new_session()
    yield s
    s.close()


def scan(db, **kw):
    from mediamaster.duplicates.scan import scan as run

    return run(db, probe=fake_probe, **kw)


def groups(db):
    from mediamaster.models import DuplicateGroup, DuplicateMember

    db.expire_all()
    out = {}
    for g in db.scalars(select(DuplicateGroup).where(DuplicateGroup.status.in_(("open", "approved")))):
        out[g.id] = sorted(m.path for m in db.scalars(
            select(DuplicateMember).where(DuplicateMember.group_id == g.id)))
    return out


def identity(db, ext_id="movie/1", kind="movie", ext=None, title="Film", year=2001):
    from mediamaster.models import Identity

    i = Identity(category="movie" if kind == "movie" else "tv", kind=kind, source="tmdb",
                 ext_id=ext_id, title=title, year=year, external_ids=json.dumps(ext or {}))
    db.add(i)
    db.flush()
    return i


def matched(db, path: Path, ident, *, parsed=None, season=None, episodes=None):
    from mediamaster.models import Match, ParsedNameRow

    m = add_file(db, path)
    db.add(Match(media_file_id=m.id, identity_id=ident.id, season=season,
                 episodes=json.dumps(episodes or []), score=90, method="search", decided_by="auto"))
    db.add(ParsedNameRow(media_file_id=m.id, parser_version=1, data=json.dumps(parsed or {})))
    db.flush()
    return m


# --- §8.1 exact: size → fingerprint → full hash ------------------------------------------

def test_exact_reads_little_and_hashes_only_collisions(lib, db):
    root = lib["movies"]
    a = write(root / "a" / "A.mkv", b"x" * 3000)
    b = write(root / "b" / "B.mkv", b"x" * 3000)  # exact copy of a
    u = write(root / "c" / "C.mkv", b"y" * 4000)  # unique size: never read
    # Same size, same first and last MiB, different middle: fingerprints collide, full hash differs.
    head, tail = b"h" * MiB, b"t" * MiB
    m1 = write(root / "d" / "D.mkv", head + b"1" * 1000 + tail)
    m2 = write(root / "e" / "E.mkv", head + b"2" * 1000 + tail)
    for p in (a, b, u, m1, m2):
        add_file(db, p)
    db.commit()
    out = scan(db)
    assert out["fingerprinted"] == 4 and out["hashed"] == 4  # u never read
    assert list(groups(db).values()) == [sorted([str(a), str(b)])]
    # Do work once: an unchanged file is not read again.
    out = scan(db)
    assert out["fingerprinted"] == 0 and out["hashed"] == 0


def test_hard_links_and_symlinks_are_not_duplicates(lib, db, tmp_path):
    root = lib["movies"]
    a = write(root / "a" / "A.mkv", b"x" * 3000)
    hl = root / "hl" / "A.mkv"
    hl.parent.mkdir()
    os.link(a, hl)
    sl = root / "sl" / "A.mkv"
    sl.parent.mkdir()
    sl.symlink_to(a)
    for p in (a, hl, sl):
        add_file(db, p)
    db.commit()
    out = scan(db)
    assert groups(db) == {} and out["linked"] == 2


def test_hard_linked_copy_shows_linked_note(lib, db):
    from mediamaster.models import DuplicateMember

    root = lib["movies"]
    a = write(root / "a" / "A.mkv", b"x" * 3000)
    b = write(root / "b" / "B.mkv", b"x" * 3000)
    hl = root / "c" / "A-link.mkv"
    hl.parent.mkdir()
    os.link(a, hl)
    for p in (a, b, hl):
        add_file(db, p)
    db.commit()
    scan(db)
    gs = groups(db)
    assert len(gs) == 1 and len(next(iter(gs.values()))) == 2  # one copy per inode
    notes = [json.loads(m.reasons)["facts"] for m in db.scalars(select(DuplicateMember))]
    assert any(any("linked, no extra space" in n for n in f) for f in notes)


# --- §8.1 identity ---------------------------------------------------------------------------

def test_identity_unified_across_sources_and_not_parts_or_editions(client, lib, db):
    root = lib["movies"]
    i1 = identity(db, "movie/603", ext={"imdb": "tt0133093"})
    i2 = identity(db, "movie/9999", ext={"imdb": "tt0133093"})  # same film, other record
    a = matched(db, write(root / "M1" / "M.mkv", b"1" * 1000), i1)
    b = matched(db, write(root / "M2" / "M.mkv", b"2" * 2000), i2)
    p1 = matched(db, write(root / "P" / "P-cd1.mkv", b"3" * 1100), i1, parsed={"part": 1})
    p2 = matched(db, write(root / "P" / "P-cd2.mkv", b"4" * 1200), i1, parsed={"part": 2})
    e1 = matched(db, write(root / "E" / "E.mkv", b"5" * 1300), i1, parsed={"edition": "Director's Cut"})
    x = matched(db, write(root / "X" / "X.mkv", b"6" * 1400), i1, parsed={"is_extra": True})
    tv = identity(db, "tv/1", kind="series")
    s1 = matched(db, write(lib["tv"] / "S" / "a.mkv", b"7" * 900), tv, season=1, episodes=[1])
    s2 = matched(db, write(lib["tv"] / "S" / "b.mkv", b"8" * 950), tv, season=1, episodes=[1])
    s3 = matched(db, write(lib["tv"] / "S" / "c.mkv", b"9" * 960), tv, season=1, episodes=[2])
    db.commit()
    scan(db)
    found = sorted(groups(db).values())
    assert found == sorted([sorted([a.path, b.path]), sorted([s1.path, s2.path])]), found
    assert all(p not in sum(found, []) for p in (p1.path, p2.path, e1.path, x.path, s3.path))
    # Opt in: different editions count as duplicates.
    client.patch("/api/v1/settings", json={"duplicate_editions": True})
    db.expire_all()
    scan(db)
    assert any(e1.path in g for g in groups(db).values())


# --- §8.3 ranking -------------------------------------------------------------------------------

def test_ranking_order_and_reasons():
    from datetime import UTC, datetime

    from mediamaster.duplicates.rank import rank, specs_for

    t0 = datetime(2020, 1, 1, tzinfo=UTC)

    def s(name, h=1080, size=1000, seen=0, **info):
        return specs_for(f"/m/{name}", size, {"height": h, "duration": 100, **info}, {},
                         t0 + timedelta(days=seen))

    names = ["F.Remux.mkv", "F.BluRay.mkv", "F.WEB-DL.mkv", "F.WEBRip.mkv", "F.HDTV.mkv", "F.DVDRip.mkv"]
    out = rank([s(n) for n in reversed(names)])
    assert [Path(x[0].path).name for x in out] == names
    assert "source" in out[0][2] and "Remux" in out[0][2]
    out = rank([s("F.1080p.mkv"), s("F.2160p.mkv", h=2160)])
    assert out[0][0].height == 2160 and "resolution (2160p vs 1080p)" in out[0][2]
    out = rank([s("F.WEB-DL.mkv", size=2000), s("F.WEB-DL.PROPER.mkv", size=1000)])
    assert out[0][0].proper, "proper beats the original at the same tier, before size"
    out = rank([s("F.WEB-DL.HDR.mkv", size=10), s("F.WEB-DL.PROPER.mkv")])
    assert out[0][0].hdr[0] == 1, "a proper never beats a better tier"
    out = rank([s("new.mkv", seen=5), s("old.mkv", seen=1)])
    assert out[0][0].path.endswith("old.mkv") and "longest" in out[0][2]
    out = rank([s("a.mkv", audio_codecs=["aac"], channels=2),
                s("b.mkv", audio_codecs=["truehd"], channels=8)])
    assert out[0][0].path.endswith("b.mkv") and "audio" in out[0][2]


# --- §8.4 review: keeper, keep both, dismiss, approve, stale --------------------------------

def _pair(lib, db):
    root = lib["movies"]
    a = write(root / "a" / "A.mkv", b"x" * 3000)
    b = write(root / "b" / "B.mkv", b"x" * 3000)
    for p in (a, b):
        add_file(db, p)
    db.commit()
    scan(db)
    return a, b


def test_review_flow_keeper_keep_both_dismiss(client, lib, db):
    a, b = _pair(lib, db)
    g = client.get("/api/v1/duplicates?members=true").json()["items"][0]
    ids = [m["media_file_id"] for m in g["members"]]
    other = next(i for i in ids if i != g["keeper_id"])
    r = client.post(f"/api/v1/duplicates/{g['id']}/approve")
    assert r.json()["status"] == "approved"
    # Changing the keeper after approval needs a new approval.
    r = client.put(f"/api/v1/duplicates/{g['id']}/keeper", json={"keeper_id": other})
    assert r.json()["status"] == "open" and r.json()["keeper_by"] == "user"
    # Keep both: nothing to delete, so approve is refused.
    client.put(f"/api/v1/duplicates/{g['id']}/keeper", json={"keeper_id": other, "keep_ids": ids})
    assert client.post(f"/api/v1/duplicates/{g['id']}/approve").status_code == 400
    # Dismiss: a permanent exception; the same files are not offered again.
    assert client.post(f"/api/v1/duplicates/{g['id']}/dismiss").json()["status"] == "dismissed"
    db.expire_all()
    scan(db)
    assert client.get("/api/v1/duplicates").json()["total"] == 0
    # A third copy is a different set: offered again.
    c3 = write(lib["movies"] / "c" / "C.mkv", b"x" * 3000)
    add_file(db, c3)
    db.commit()
    scan(db)
    assert client.get("/api/v1/duplicates").json()["total"] == 1
    # Bulk approve needs exact-only or an explicit selection.
    assert client.post("/api/v1/duplicates/approve", json={}).status_code == 400


def test_changed_after_approval_goes_stale_then_rescan_reopens(client, lib, db):
    a, b = _pair(lib, db)
    g = client.get("/api/v1/duplicates?members=true").json()["items"][0]
    client.post(f"/api/v1/duplicates/{g['id']}/approve")
    client.patch("/api/v1/settings", json={"dry_run": False})
    victim = Path(next(m["path"] for m in g["members"] if not m["keeper"]))
    os.utime(victim, (victim.stat().st_atime, victim.stat().st_mtime + 60))
    out = client.post("/api/v1/duplicates/execute", json={}).json()
    assert out["stale"] == 1 and out["deleted"] == 0 and a.exists() and b.exists()
    assert client.get(f"/api/v1/duplicates/{g['id']}").json()["status"] == "stale"
    # Not stale-approved: a stale group cannot be approved until it is scanned again.
    assert client.post(f"/api/v1/duplicates/{g['id']}/approve").status_code == 409
    db.expire_all()
    from mediamaster.models import MediaFile

    for m in db.scalars(select(MediaFile)):  # what the next discovery scan would record
        st = os.stat(m.path)
        m.size, m.mtime = st.st_size, st.st_mtime
    db.commit()
    scan(db)
    assert client.get(f"/api/v1/duplicates/{g['id']}").json()["status"] == "open"


# --- Phase 3 safety findings, fixed with the executor ----------------------------------------

def test_undo_of_copy_refuses_when_original_is_gone(lib, tmp_path):
    from mediamaster.duplicates.executor import RemovalRefused, remove_own_copy

    src = write(lib["data"] / "staging" / "f.mkv", b"orig")
    dst = lib["movies"] / "f.mkv"
    os.link(src, dst)
    st = dst.stat()
    allowed = [lib["movies"]]
    os.rename(src, tmp_path / "away.mkv")  # the download folder was cleared
    with pytest.raises(RemovalRefused):
        remove_own_copy("hardlink", str(src), str(dst), st.st_size, st.st_mtime, allowed)
    assert dst.read_bytes() == b"orig"
    # A copy whose original is back but different is also kept.
    write(src, b"other!")
    with pytest.raises(RemovalRefused):
        remove_own_copy("copy", str(src), str(dst), st.st_size, st.st_mtime, allowed)
    assert dst.exists()


def test_move_across_drives_is_refused(tmp_path, monkeypatch):
    import mediamaster.organize.apply as ap

    src = write(tmp_path / "a" / "f.mkv", b"x")
    dst = tmp_path / "b" / "f.mkv"
    dst.parent.mkdir()
    real = os.stat

    class St:
        def __init__(self, st):
            self._st = st

        def __getattr__(self, k):
            return 999 if k == "st_dev" else getattr(self._st, k)

    monkeypatch.setattr(ap.os, "stat", lambda p, *a, **k: St(real(p)) if Path(p) == dst.parent else real(p, *a, **k))
    with pytest.raises(ap.ApplyError):
        ap._do("move", src, dst, "fail")
    assert src.exists() and not dst.exists()


# --- audio and images, not only video ----------------------------------------------------------


def loose(db, path: Path, role: str = "other"):
    """A loose music or photo file as discovery records it: its own unit, no video parent."""
    m = add_file(db, path)
    m.role, m.parent_id, m.category = role, None, None
    db.flush()
    return m


def test_audio_copies_are_one_group(lib, db):
    root = lib["movies"]
    a = write(root / "Album" / "Song.flac", b"s" * 3000)
    b = write(root / "Backup" / "Song (1).flac", b"s" * 3000)  # the same bytes
    for p in (a, b):
        loose(db, p)
    db.commit()
    scan(db)
    assert sorted(next(iter(groups(db).values()))) == sorted([str(a), str(b)])


def test_photo_copies_are_one_group(lib, db):
    root = lib["movies"]
    a = write(root / "Photos" / "IMG_0001.jpg", b"p" * 2500)
    b = write(root / "Photos copy" / "IMG_0001.jpg", b"p" * 2500)
    for p in (a, b):
        loose(db, p, role="sidecar")  # .jpg is a sidecar type, but this one has no video
    db.commit()
    scan(db)
    assert sorted(next(iter(groups(db).values()))) == sorted([str(a), str(b)])


def test_different_audio_files_are_not_duplicates(lib, db):
    root = lib["movies"]
    for name, data in (("One.mp3", b"1" * 3000), ("Two.mp3", b"2" * 4000)):
        loose(db, write(root / "Album" / name, data))
    db.commit()
    scan(db)
    assert groups(db) == {}


def test_a_poster_beside_a_video_is_never_a_duplicate(lib, db):
    """Artwork that belongs to a film is its sidecar: two films may share a poster byte for byte."""
    root = lib["movies"]
    poster = b"poster" * 500
    for n, data in ((1, b"a" * 3000), (2, b"b" * 4000)):
        video = write(root / f"Film {n}" / f"Film {n}.mkv", data)
        art = write(root / f"Film {n}" / f"Film {n}.jpg", poster)
        v = add_file(db, video)
        m = add_file(db, art)
        m.role, m.parent_id, m.category = "sidecar", v.id, None
    db.commit()
    scan(db)
    assert groups(db) == {}


def test_audio_and_photo_facts_leave_out_the_video_only_steps():
    from mediamaster.duplicates.rank import rank, specs_for

    pics = [specs_for("/m/IMG_1.jpg", 4000, {"width": 4000, "height": 3000}, {}, None, kind="image"),
            specs_for("/m/IMG_1 small.jpg", 1000, {"width": 800, "height": 600}, {}, None, kind="image")]
    out = rank(pics, kind="image")
    assert Path(out[0][0].path).name == "IMG_1.jpg"
    assert "4000 × 3000" in out[0][1]
    assert not [f for f in out[0][1] if "HDR" in f or "unknown" in f]

    songs = [specs_for("/m/Song.flac", 3000, {"duration": 200.0, "audio_codecs": ["flac"],
                                              "channels": 2}, {}, None, kind="audio"),
             specs_for("/m/Song.mp3", 3000, {"duration": 200.0, "audio_codecs": ["mp3"],
                                             "channels": 2}, {}, None, kind="audio")]
    out = rank(songs, kind="audio")
    assert Path(out[0][0].path).name == "Song.flac" and "lossless" in out[0][2]
    assert not [f for f in out[0][1] if "resolution" in f or "HDR" in f]


def test_loose_music_and_photos_are_found_by_a_real_library_scan(client, lib):
    """End to end through the app's own routes: a library scan records loose music and photos,
    and the duplicate scan offers each pair as a group (no identity, matched on content)."""
    root = lib["movies"]
    write(root / "Album" / "Song.flac", b"s" * 3000)
    write(root / "Album copy" / "Song.flac", b"s" * 3000)
    write(root / "Photos" / "IMG_0001.jpg", b"p" * 2500)
    write(root / "Photos copy" / "IMG_0001.jpg", b"p" * 2500)
    for lb in client.get("/api/v1/libraries").json()["libraries"]:
        assert client.post(f"/api/v1/libraries/{lb['id']}/scan?wait=true").status_code == 200
    assert client.post("/api/v1/duplicates/scan").status_code == 200
    items = client.get("/api/v1/duplicates?members=true").json()["items"]
    found = {tuple(sorted(Path(m["path"]).name for m in g["members"])) for g in items}
    assert ("Song.flac", "Song.flac") in found
    assert ("IMG_0001.jpg", "IMG_0001.jpg") in found


def test_the_duplicates_view_lists_music_and_photos(client, lib):
    """The one Files view that shows them: music and photos in a duplicate group, with the
    sidebar count to match. The other views stay films and episodes."""
    root = lib["movies"]
    write(root / "Album" / "Song.flac", b"s" * 3000)
    write(root / "Album copy" / "Song.flac", b"s" * 3000)
    write(root / "Photos" / "IMG_0001.jpg", b"p" * 2500)
    write(root / "Photos copy" / "IMG_0001.jpg", b"p" * 2500)
    write(root / "Film (2001)" / "Film (2001).mkv", b"v" * 5000)
    for lb in client.get("/api/v1/libraries").json()["libraries"]:
        assert client.post(f"/api/v1/libraries/{lb['id']}/scan?wait=true").status_code == 200
    assert client.post("/api/v1/duplicates/scan").status_code == 200
    rows = client.get("/api/v1/browse/files?view=duplicates&limit=50").json()["items"]
    names = sorted(Path(r["path"]).name for r in rows)
    assert names == ["IMG_0001.jpg", "IMG_0001.jpg", "Song.flac", "Song.flac"], names
    assert client.get("/api/v1/summary").json()["duplicates"] == 4
    # the film is not a duplicate, and the other views are unchanged
    allrows = client.get("/api/v1/browse/files?view=all&limit=50").json()["items"]
    assert [Path(r["path"]).name for r in allrows] == ["Film (2001).mkv"]
