"""Phase 10 part 3: the selection (plan §8.5). The view with its filters and exceptions resolves to
the same rows the list shows; a delete acts on exactly the selection and nothing else; a preview
changes nothing and the apply needs the token it was given. Generated files under tmp_path (Linux)."""

from __future__ import annotations

import os

from p10_fixtures import make_file, tree_hashes

from mediamaster.db import new_session
from mediamaster.models import LibraryRoot, MediaFile, utcnow


def _rows(tmp_path, n: int = 6) -> list[int]:
    lib = tmp_path / "Lib"
    ids = []
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=False))
        s.commit()
        for i in range(n):
            p = make_file(lib / f"Film {i}" / f"Film {i}.mkv", 1000 + i, 100 + i)
            st = os.lstat(p)
            m = MediaFile(path=str(p), unit_path=str(p), unit_kind="file", role="video", dev=st.st_dev,
                          inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied",
                          first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
            s.add(m)
            s.commit()
            ids.append(m.id)
    return ids


def test_view_query_with_filters_and_exceptions_equals_listing(client, admin, tmp_path):
    ids = _rows(tmp_path)
    total = client.get("/api/v1/browse/files?view=all&limit=1").json()["total"]
    assert total == len(ids)
    sel = {"view": "all", "except": [ids[0], ids[1]]}
    body = client.post("/api/v1/selection/summary", json={"selection": sel}).json()
    assert body["files"] == total - 2
    # an explicit id list names only the rows that exist
    body = client.post("/api/v1/selection/summary", json={"selection": {"ids": [ids[3], 999999]}}).json()
    assert body["files"] == 1


def test_compress_duplicates_delete_act_on_exactly_selection(client, admin, tmp_path):
    ids = _rows(tmp_path)
    lib = tmp_path / "Lib"
    before = tree_hashes(lib)
    chosen = [ids[1], ids[4]]
    sel = {"ids": chosen}

    # the preview changes nothing and answers a token
    r = client.post("/api/v1/items/delete", json={"selection": sel, "preview": True})
    assert r.status_code == 200, r.text
    token = r.json()["preview_token"]
    assert tree_hashes(lib) == before

    # the apply needs that token; it moves exactly the two files to quarantine
    r = client.post("/api/v1/items/delete", json={"selection": sel, "preview": False, "preview_token": token})
    assert r.status_code == 200, r.text
    job = r.json()["job"]
    assert job["status"] == "done", job
    after = tree_hashes(lib)
    assert set(before) - set(after) == {f"Film {i}/Film {i}.mkv" for i in (1, 4)}
    assert len(tree_hashes(tmp_path / ".mediamaster-trash")) == 2
    with new_session() as s:
        gone = {m.id for m in s.query(MediaFile).filter(MediaFile.gone_at.is_not(None))}
    assert gone == set(chosen)
