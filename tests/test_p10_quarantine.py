"""Phase 10 part 3: the quarantine list (plan §8.4). Recorded items come from the journal and the
files still in quarantine; a file in a quarantine folder with no journal row is listed read-only.
Pagination and the `why` and `q` filters. Generated files under tmp_path (Linux)."""

from __future__ import annotations

import os
from datetime import timedelta

from sqlalchemy import update

from p10_fixtures import make_file

from mediamaster.db import new_session
from mediamaster.filemgr import delete as DEL
from mediamaster.history import Change
from mediamaster.models import ChangeSet, JournalOp, LibraryRoot, MediaFile, new_uid, utcnow


def _quarantine_some(tmp_path, n: int) -> list[str]:
    lib = tmp_path / "Lib"
    names = []
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=False))
        s.commit()
        ids = []
        for i in range(n):
            p = make_file(lib / f"Film {i:02d}" / f"Film {i:02d}.mkv", 500 + i, 200 + i)
            st = os.lstat(p)
            m = MediaFile(path=str(p), unit_path=str(p), unit_kind="file", role="video", dev=st.st_dev,
                          inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied",
                          first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
            s.add(m)
            s.commit()
            ids.append(m.id)
            names.append(p.name)
        items = DEL.plan_items(s, ids)
        ch = Change(s, "q-" + new_uid()[:8], "remove", "user", "t")
        moved, refused = DEL.run_items(ch, items)
        assert moved == n and refused == []
        ch.finish()
    return names


def test_list_pagination_and_filters(client, admin, tmp_path):
    names = _quarantine_some(tmp_path, 5)
    page1 = client.get("/api/v1/quarantine?limit=2&offset=0").json()
    page2 = client.get("/api/v1/quarantine?limit=2&offset=2").json()
    page3 = client.get("/api/v1/quarantine?limit=2&offset=4").json()
    assert page1["total"] == 5 and page1["recorded_total"] == 5
    got = [i["name"] for i in page1["items"] + page2["items"] + page3["items"]]
    assert sorted(got) == sorted(names)
    assert all(i["why"] == "deleted" and i["recorded"] for i in page1["items"])
    assert client.get("/api/v1/quarantine?why=duplicate").json()["total"] == 0
    assert client.get("/api/v1/quarantine?why=deleted").json()["total"] == 5
    by_name = client.get("/api/v1/quarantine?q=Film%2003").json()
    assert [i["name"] for i in by_name["items"]] == ["Film 03.mkv"]
    assert client.get("/api/v1/quarantine?why=unknown").status_code == 400


def test_kept_words(client, admin, tmp_path):
    _quarantine_some(tmp_path, 1)
    item = client.get("/api/v1/quarantine").json()["items"][0]
    assert item["kept"].startswith("Eligible for cleanup on")
    assert item["protected_until"] == item["purge_after"]
    assert item["purge_after"] is not None
    # An explicit longer retention still preserves the extra days.
    assert client.patch("/api/v1/settings", json={"duplicate_trash_days": 30}).status_code == 200
    item = client.get("/api/v1/quarantine").json()["items"][0]
    assert item["protected_until"] < item["purge_after"]


def test_unrecorded_files_listed_read_only(client, admin, tmp_path):
    _quarantine_some(tmp_path, 1)
    stray_dir = tmp_path / ".mediamaster-trash" / "2020-01-01" / "Old"
    stray_dir.mkdir(parents=True)
    stray = stray_dir / "Stray.mkv"
    stray.write_bytes(b"x" * 10)
    body = client.get("/api/v1/quarantine?limit=200").json()
    rows = [i for i in body["items"] if not i["recorded"]]
    assert [r["name"] for r in rows] == ["Stray.mkv"]
    assert rows[0]["kept"] == "No record of where this came from"
    assert rows[0]["op_id"] is None and rows[0]["original_path"] is None
    assert stray.read_bytes() == b"x" * 10
    assert client.get("/api/v1/quarantine?why=deleted").json()["total"] == 1


# --- Force delete (right-click in Quarantine): always confirmed, only quarantined files ----------------


def _items(client):
    return client.get("/api/v1/quarantine?limit=200").json()["items"]


def test_force_delete_needs_a_confirmed_preview(client, admin, tmp_path):
    _quarantine_some(tmp_path, 2)
    items = _items(client)
    body = {"op_ids": [items[0]["op_id"]]}
    r = client.post("/api/v1/quarantine/delete?preview=false", json=body)
    assert r.status_code == 409 and "Confirm first" in r.json()["detail"]
    r = client.post("/api/v1/quarantine/delete?preview=false&preview_token=wrong", json=body)
    assert r.status_code == 409
    assert all(os.path.exists(i["quarantine_path"]) for i in items)
    # no files chosen: refused, nothing happens
    assert client.post("/api/v1/quarantine/delete", json={}).status_code == 400


def _age():
    old = utcnow() - timedelta(days=8)
    with new_session() as db:
        db.execute(update(ChangeSet).values(finished_at=old, created_at=old))
        db.execute(update(JournalOp).values(created_at=old))
        db.commit()


def test_force_delete_removes_only_the_chosen_file(client, admin, tmp_path):
    _quarantine_some(tmp_path, 2)
    items = _items(client)
    gone, kept = items[0], items[1]
    body = {"op_ids": [gone["op_id"]]}
    protected = client.post("/api/v1/quarantine/delete?preview=true", json=body).json()
    assert protected["count"] == 0 and "seven days" in protected["ops"][0]["reason"]
    r = client.post(f"/api/v1/quarantine/delete?preview=false&preview_token={protected['preview_token']}", json=body)
    assert r.json()["deleted"] == 0 and os.path.exists(gone["quarantine_path"])
    _age()
    prev = client.post("/api/v1/quarantine/delete?preview=true", json=body).json()
    assert prev["preview"] is True and prev["count"] == 1 and prev["refused_count"] == 0
    assert os.path.exists(gone["quarantine_path"])  # a preview changes nothing
    r = client.post(f"/api/v1/quarantine/delete?preview=false&preview_token={prev['preview_token']}", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["deleted"] == 1 and out["failed"] == 0
    assert not os.path.exists(gone["quarantine_path"])
    assert os.path.exists(kept["quarantine_path"])
    assert [i["op_id"] for i in _items(client)] == [kept["op_id"]]
    # it can no longer be restored or deleted again
    again = client.post("/api/v1/quarantine/delete?preview=true", json=body)
    assert again.status_code == 400


def test_force_delete_changed_file_is_stale(client, admin, tmp_path):
    _quarantine_some(tmp_path, 1)
    item = _items(client)[0]
    _age()
    body = {"op_ids": [item["op_id"]]}
    prev = client.post("/api/v1/quarantine/delete?preview=true", json=body).json()
    with open(item["quarantine_path"], "ab") as fh:
        fh.write(b"more")
    r = client.post(f"/api/v1/quarantine/delete?preview=false&preview_token={prev['preview_token']}", json=body)
    assert r.status_code == 409
    assert os.path.exists(item["quarantine_path"])


def test_force_delete_refuses_unrecorded_and_live_files(client, admin, tmp_path):
    _quarantine_some(tmp_path, 1)
    stray = tmp_path / ".mediamaster-trash" / "2020-01-01" / "Stray.mkv"
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"x" * 10)
    live = make_file(tmp_path / "Lib" / "Live" / "Live.mkv", 300, 100)
    outside = {"paths": [str(live), str(tmp_path / ".mediamaster-trash" / ".." / "Lib" / "Live" / "Live.mkv")]}
    prev = client.post("/api/v1/quarantine/delete?preview=true", json=outside).json()
    assert prev["count"] == 0 and prev["refused_count"] == 2
    r = client.post(f"/api/v1/quarantine/delete?preview=false&preview_token={prev['preview_token']}", json=outside)
    assert r.status_code == 200 and r.json()["deleted"] == 0
    assert os.path.exists(live)
    body = {"paths": [str(stray)]}
    prev = client.post("/api/v1/quarantine/delete?preview=true", json=body).json()
    assert prev["count"] == 0 and prev["refused_count"] == 1
    r = client.post(f"/api/v1/quarantine/delete?preview=false&preview_token={prev['preview_token']}", json=body)
    assert r.status_code == 200 and r.json()["deleted"] == 0
    assert stray.exists()
    # a recorded quarantine file is not taken by path (it has its own row)
    rec = _items(client)[0]["quarantine_path"]
    assert client.post("/api/v1/quarantine/delete?preview=true", json={"paths": [rec]}).json()["count"] == 0


def test_quarantine_order_and_recorded_media(client, admin, tmp_path):
    from pathlib import Path

    names = _quarantine_some(tmp_path, 3)
    items = client.get("/api/v1/quarantine?order=name&dir=asc").json()["items"]
    assert [i["name"] for i in items] == names
    assert client.get("/api/v1/quarantine?order=size&dir=desc").json()["items"][0]["name"] == names[-1]
    assert client.get("/api/v1/quarantine", params={"q": "%"}).json()["total"] == 0
    path = Path(items[0]["quarantine_path"])
    url = "/api/v1/quarantine/" + str(items[0]["op_id"])
    for suffix in ["/stream", "/download"]:
        response = client.get(url + suffix, headers={"Range": "bytes=5-14"})
        assert response.status_code == 206
        assert response.content == path.read_bytes()[5:15]
    assert "attachment" in client.get(url + "/download").headers["content-disposition"]
    path.unlink()
    assert client.get(url + "/stream").status_code == 404
    path.symlink_to(make_file(tmp_path / "other.mkv", 500, 5))
    assert client.get(url + "/download").status_code == 403
