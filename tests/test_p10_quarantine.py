"""Phase 10 part 3: the quarantine list (plan §8.4). Recorded items come from the journal and the
files still in quarantine; a file in a quarantine folder with no journal row is listed read-only.
Pagination and the `why` and `q` filters. Generated files under tmp_path (Linux)."""

from __future__ import annotations

import os

from p10_fixtures import make_file

from mediamaster.db import new_session
from mediamaster.filemgr import delete as DEL
from mediamaster.history import Change
from mediamaster.models import LibraryRoot, MediaFile, new_uid, utcnow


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
    # the one change is among the last changes, so it is kept; its purge date is given
    assert item["kept"].startswith("Kept while it's among your last")
    assert item["purge_after"] is not None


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
