"""Phase 10 part 3: the list API (plan §8.6): ordering and each filter on the scale fixture (5,000
generated rows, paginated), the compress facts joined by path, images only in the compress views,
and the Files preferences round trip. The rows are written straight to the database; no folder is
walked."""

from __future__ import annotations

import json
import pytest

from mediamaster.db import new_session
from mediamaster.models import CompressCandidate, CompressJob, LibraryRoot, Lock, MediaFile, utcnow

N = 5000


@pytest.fixture
def scale(client, admin, tmp_path):
    """N video rows in two library folders, states spread over every status word, sizes varied,
    a few locks, and compress candidates for some rows."""
    lib_a, lib_b = tmp_path / "A", tmp_path / "B"
    lib_a.mkdir()
    lib_b.mkdir()
    now = utcnow()
    states = ["discovered", "matched", "applied", "failed", "needs_review"]
    with new_session() as s:
        ra = LibraryRoot(category="movie", path=str(lib_a), organize_in_place=True, deletions_allowed=False)
        rb = LibraryRoot(category="tv", path=str(lib_b), organize_in_place=True, deletions_allowed=False)
        s.add_all([ra, rb])
        s.flush()
        ids = {"a": ra.id, "b": rb.id}
        for i in range(N):
            folder = lib_a if i % 2 == 0 else lib_b
            path = folder / f"Title {i:05d}.mkv"
            m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video",
                          dev=1, inode=i + 10, size=1000 + (i * 7919) % 5000, mtime=1_700_000_000.0 + i,
                          state=states[i % len(states)], first_seen_at=now, last_seen_at=now, updated_at=now)
            s.add(m)
        s.flush()
        for i in range(0, N, 97):
            s.add(Lock(path=str(lib_a / f"Title {i:05d}.mkv"), kind="file", created_at=now))
        s.commit()
    yield {"lib_a": lib_a, "lib_b": lib_b, "ids": ids}


def _page_all(client, query: str) -> list[dict]:
    out, off = [], 0
    while True:
        r = client.get(f"/api/v1/browse/files?{query}&limit=200&offset={off}")
        assert r.status_code == 200, r.text
        body = r.json()
        out += body["items"]
        off += 200
        if off >= body["total"] or not body["items"]:
            return out


def test_ordering_and_each_filter_on_scale_fixture(client, scale):
    total = client.get("/api/v1/browse/files?view=all&limit=1").json()["total"]
    assert total == N
    by_size = _page_all(client, "view=all&order=size&dir=asc")
    sizes = [r["size"] for r in by_size]
    assert sizes == sorted(sizes) and len(by_size) == N
    desc = _page_all(client, "view=all&order=size&dir=desc")
    assert [r["size"] for r in desc] == sorted(sizes, reverse=True)
    by_name = _page_all(client, "view=all&order=name&dir=asc")
    names = [r["name"] for r in by_name]
    assert names == sorted(names)
    by_changed = _page_all(client, "view=all&order=changed&dir=desc")
    assert by_changed[0]["name"] == "Title 04999.mkv"
    sorted_only = _page_all(client, "view=all&status=sorted")
    assert sorted_only and all(r["status"] == "sorted" for r in sorted_only)
    assert len(sorted_only) == N // 5
    by_status = _page_all(client, "view=all&order=status&dir=asc")
    assert len(by_status) == N
    lib = _page_all(client, f"view=all&library={scale['ids']['b']}")
    assert len(lib) == N // 2 and all("Title" in r["name"] for r in lib)
    # a lock is on a path in folder A; the files of folder A are the even numbers
    n_locked = sum(1 for i in range(0, N, 97) if i % 2 == 0)
    locked = _page_all(client, "view=all&locked=true")
    assert len(locked) == n_locked
    unlocked = client.get("/api/v1/browse/files?view=all&locked=false&limit=1").json()["total"]
    assert unlocked == N - n_locked
    page = client.get("/api/v1/browse/files?view=all&limit=50&offset=4950").json()
    assert len(page["items"]) == 50 and page["total"] == N
    bad = client.get("/api/v1/browse/files?view=all&order=bogus")
    assert bad.status_code == 422
    bad = client.get("/api/v1/browse/files?view=all&compress=nope")
    assert bad.status_code == 400


def test_compress_facts_join_by_path(client, scale):
    p = scale["lib_a"] / "Title 00000.mkv"
    with new_session() as s:
        s.add(CompressCandidate(kind="video", path=str(p), size=1000, mtime=1.0, verdict="can_shrink",
                                state="ready", codec="h264", width=1920, height=1080, bitrate=8_000_000,
                                gone=False))
        s.add(CompressJob(kind="video", candidate_id=1, path=str(p), out_path=str(p) + ".out",
                          status="done", src_bytes=1000, out_bytes=400, created_at=utcnow()))
        s.commit()
    rows = _page_all(client, "view=compress&kind=video")
    mine = [r for r in rows if r["path"] == str(p)]
    assert len(mine) == 1
    facts = mine[0]["compress"]
    assert facts["codec"] == "h264" and facts["resolution"] == "1920x1080"
    assert facts["bitrate"] == 8_000_000 and facts["saving_bytes"] == 600
    assert facts["state"] == "can_shrink"
    only = _page_all(client, "view=all&compress=can_shrink")
    assert [r["path"] for r in only] == [str(p)]
    assert _page_all(client, "view=all&compress=skipped") == []


def test_images_only_in_compress_views(client, scale, tmp_path):
    img = tmp_path / "A" / "poster.png"
    with new_session() as s:
        s.add(CompressCandidate(kind="image", path=str(img), size=500, mtime=1.0, verdict="can_shrink",
                                state="ready", gone=False))
        s.commit()
    assert client.get("/api/v1/browse/files?view=left&kind=image").json()["items"] == []
    assert client.get("/api/v1/browse/files?view=all&kind=image").json()["items"] == []
    got = client.get("/api/v1/browse/files?view=compress&kind=image").json()
    assert got["total"] == 1 and got["items"][0]["name"] == "poster.png"
    plain = client.get("/api/v1/browse/files?view=all&limit=200").json()
    assert all(r["kind"] != "image" for r in plain["items"])


def test_prefs_round_trip(client, admin):
    assert client.get("/api/v1/prefs/files").json() == {}
    body = {"filters": {"status": "sorted", "locked": "true"}, "columns": ["name", "size"], "dir": "desc"}
    r = client.put("/api/v1/prefs/files", json=body)
    assert r.status_code == 200
    got = client.get("/api/v1/prefs/files").json()
    assert got == body
    with new_session() as s:
        from mediamaster.models import Setting

        row = s.get(Setting, "files_prefs")
        assert row is not None and json.loads(row.value) == body
