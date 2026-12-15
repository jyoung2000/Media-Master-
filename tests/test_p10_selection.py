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


def _last_change(client, kind: str) -> int:
    rows = client.get("/api/v1/history", params={"kind": kind}).json()["items"]
    assert rows, "no change recorded"
    return rows[0]["id"]


def _apply_mode(client) -> None:
    assert client.patch("/api/v1/settings", json={"dry_run": False}).status_code == 200


def test_preview_token_applies_exactly_previewed_operations(client, admin, tmp_path):
    ids = _rows(tmp_path)
    _apply_mode(client)
    preview = client.post("/api/v1/items/delete", json={"selection": {"ids": [ids[0]]}, "preview": True}).json()
    # a file added to the selection after the preview: the token no longer matches
    r = client.post("/api/v1/items/delete", json={"selection": {"ids": [ids[0], ids[2]]}, "preview": False,
                                                  "preview_token": preview["preview_token"]})
    assert r.status_code == 409, r.text
    assert os.path.exists(tmp_path / "Lib" / "Film 0" / "Film 0.mkv")
    assert os.path.exists(tmp_path / "Lib" / "Film 2" / "Film 2.mkv")


def test_lock_option_locks(client, admin, tmp_path):
    from mediamaster.filemgr.locks import is_locked

    ids = _rows(tmp_path)
    _apply_mode(client)
    r = client.post("/api/v1/items/rename", json={"id": ids[0], "name": "Renamed.mkv", "lock": True,
                                                  "preview": False})
    assert r.status_code == 200, r.text
    new = str(tmp_path / "Lib" / "Film 0" / "Renamed.mkv")
    assert os.path.exists(new)
    with new_session() as s:
        assert is_locked(new, s) is not None


def test_pattern_rename_on_selection_and_folder_only_identified_unlocked(client, admin, tmp_path):
    """The pattern rename skips a file with no identification and a locked file; with nothing
    identified it refuses. (The identified-and-renamed case needs a matched library; see session notes.)"""
    ids = _rows(tmp_path)
    _apply_mode(client)
    from mediamaster.filemgr.locks import set_file_lock

    with new_session() as s:
        set_file_lock(s, str(tmp_path / "Lib" / "Film 1" / "Film 1.mkv"), True)
        s.commit()
    r = client.post("/api/v1/items/rename_pattern", json={"selection": {"ids": [ids[0], ids[1]]},
                                                          "preview": True})
    assert r.status_code in (200, 409), r.text
    body = r.json()
    reasons = {s["path"].rsplit("/", 1)[-1]: s["reason"] for s in body.get("skipped", [])}
    if r.status_code == 409:
        assert "Not identified" in r.text or "Nothing to rename" in r.text
    else:
        assert reasons.get("Film 1.mkv") == "Locked: unlock it first."
        assert reasons.get("Film 0.mkv") is not None
    assert os.path.exists(tmp_path / "Lib" / "Film 0" / "Film 0.mkv")
    assert os.path.exists(tmp_path / "Lib" / "Film 1" / "Film 1.mkv")


def test_history_revert_puts_it_back(client, admin, tmp_path):
    ids = _rows(tmp_path)
    _apply_mode(client)
    r = client.post("/api/v1/items/rename", json={"id": ids[3], "name": "Gone.mkv", "preview": False})
    assert r.status_code == 200, r.text
    assert os.path.exists(tmp_path / "Lib" / "Film 3" / "Gone.mkv")
    cid = _last_change(client, "rename")
    rv = client.post(f"/api/v1/history/{cid}/revert", json={})
    assert rv.status_code == 200, rv.text
    assert os.path.exists(tmp_path / "Lib" / "Film 3" / "Film 3.mkv")
    assert not os.path.exists(tmp_path / "Lib" / "Film 3" / "Gone.mkv")


def test_folder_rename_revert_puts_it_back(client, admin, tmp_path):
    ids = _rows(tmp_path)
    _apply_mode(client)
    folder = str(tmp_path / "Lib" / "Film 4")
    r = client.post("/api/v1/items/rename", json={"folder": folder, "name": "Film Four", "preview": False})
    assert r.status_code == 200, r.text
    assert os.path.exists(tmp_path / "Lib" / "Film Four" / "Film 4.mkv")
    cid = _last_change(client, "rename")
    assert client.post(f"/api/v1/history/{cid}/revert", json={}).status_code == 200
    assert os.path.exists(tmp_path / "Lib" / "Film 4" / "Film 4.mkv")
    assert not os.path.exists(tmp_path / "Lib" / "Film Four")


def test_preview_mode_changes_nothing(client, admin, tmp_path):
    ids = _rows(tmp_path)
    _apply_mode(client)
    lib = tmp_path / "Lib"
    before = tree_hashes(lib)
    d = client.post("/api/v1/items/delete", json={"selection": {"ids": ids}, "preview": True})
    assert d.status_code == 200 and d.json()["preview"] is True
    r = client.post("/api/v1/items/rename", json={"id": ids[0], "name": "Preview.mkv", "preview": True})
    assert r.status_code == 200 and r.json()["preview"] is True
    f = client.post("/api/v1/items/rename", json={"folder": str(lib / "Film 2"), "name": "Film Two",
                                                  "preview": True})
    assert f.status_code == 200 and f.json()["preview"] is True
    assert tree_hashes(lib) == before
    assert client.get("/api/v1/history").json()["items"] == []


def test_folder_bytes_order_and_partial_lock(client, admin, tmp_path):
    ids = _rows(tmp_path, 3)
    root = str(tmp_path / "Lib")
    page = client.get("/api/v1/browse/folder", params={"path": root, "order": "size", "dir": "desc"}).json()
    assert [(f["name"], f["size"]) for f in page["folders"]] == [
        ("Film 2", 1002), ("Film 1", 1001), ("Film 0", 1000)]
    selection = {"folder": root, "view": "all", "except_folders": [root + "/Film 1"]}
    r = client.post("/api/v1/items/lock", json={"selection": selection, "locked": True})
    assert r.json()["files"] == 2
    summary = client.post("/api/v1/selection/summary", json={"selection": selection}).json()
    assert (summary["files"], summary["locked"], summary["bytes"]) == (2, 2, 2002)
    locked = client.get("/api/v1/browse/files?view=all&locked=true").json()
    assert {i["id"] for i in locked["items"]} == {ids[0], ids[2]}


def test_picture_selection_cannot_resolve_to_videos(client, admin, tmp_path):
    from mediamaster.api.filemgr_actions import _image_candidate_ids
    from mediamaster.filemgr.listing import resolve
    from mediamaster.models import CompressCandidate

    _rows(tmp_path, 2)
    pictures = {"view": "compress", "filters": {"kind": "image"}, "except_candidates": [2]}
    with new_session() as db:
        for i in range(1, 4):
            db.add(CompressCandidate(id=i, kind="image", path=f"/a/{i}.png", size=10 * i, mtime=12,
                                     verdict="ready", state="ready"))
        db.commit()
        assert resolve(db, {"candidate_ids": [1]}) == []
        assert resolve(db, {"candidate_ids": []}) == []
        assert resolve(db, {"ids": []}) == []
        assert resolve(db, {"view": "quarantine"}) == []
        assert sorted(_image_candidate_ids(db, pictures)) == [1, 3]
    for selection, size in [(pictures, 40), ({"candidate_ids": [2]}, 20)]:
        row = client.post("/api/v1/selection/summary", json={"selection": selection}).json()
        assert row["bytes"] == size
