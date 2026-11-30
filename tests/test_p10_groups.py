"""Phase 10 part 6: series group rows in status views (UI_SPEC v4 §2.4, §2.5; FILE_MANAGER_PROMPT
selection: a group row stands for all its files). The resolver takes group keys (`groups`) and leaves
groups out (`except_groups`); GET /browse/groups counts files under the same filters. Generated files
under tmp_path (Linux)."""

from __future__ import annotations

import os

from p10_fixtures import make_file

from mediamaster.db import new_session
from mediamaster.models import Identity, LibraryRoot, Match, MediaFile, utcnow


def _library(tmp_path):
    """Two files of one identified series, one file that nothing identified (its own group)."""
    lib = tmp_path / "Lib"
    with new_session() as s:
        s.add(LibraryRoot(category="tv", path=str(lib), organize_in_place=True, deletions_allowed=False))
        ident = Identity(category="tv", kind="series", source="tvmaze", ext_id="99", title="Series Name",
                         year=2001)
        s.add(ident)
        s.commit()
        ids = []
        for i, name in enumerate(["Series.Name.S01E01.mkv", "Series.Name.S01E02.mkv", "Loose.Clip.mkv"]):
            p = make_file(lib / "Series" / name, 1000 + i, 200 + i)
            st = os.lstat(p)
            m = MediaFile(path=str(p), unit_path=str(p), unit_kind="file", role="video", dev=st.st_dev,
                          inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="ready",
                          first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
            s.add(m)
            s.commit()
            ids.append(m.id)
            if i < 2:
                s.add(Match(media_file_id=m.id, identity_id=ident.id, season=1, episodes="[1]", score=90,
                            method="test", decided_by="test"))
                s.commit()
        return ident.id, ids


def test_groups_list_counts_files_and_filters(client, admin, tmp_path):
    ident_id, ids = _library(tmp_path)
    body = client.get("/api/v1/browse/groups?view=all").json()
    keys = {g["key"]: g for g in body["items"]}
    assert keys[f"i{ident_id}"]["count"] == 2
    assert keys[f"f{ids[2]}"]["file"] is not None  # a one-file group is its file row
    assert body["total"] == 2 and body["files"] == 3
    # the filters of the list apply to the groups too: these files have no plan, so they are problems
    body = client.get("/api/v1/browse/groups?view=all&status=problem").json()
    assert body["files"] == 3 and body["total"] == 2
    body = client.get("/api/v1/browse/groups?view=all&status=ready").json()
    assert body["files"] == 0 and body["items"] == []


def test_selection_of_a_group_stands_for_its_files(client, admin, tmp_path):
    ident_id, ids = _library(tmp_path)
    group = f"i{ident_id}"
    summary = lambda sel: client.post("/api/v1/selection/summary", json={"selection": sel})  # noqa: E731
    # the group alone: its two files, in its view
    assert summary({"view": "all", "groups": [group]}).json()["files"] == 2
    # a group and one of its files, and another file: each file once
    body = summary({"view": "all", "groups": [group], "ids": [ids[0], ids[2]]}).json()
    assert body["files"] == 3
    # the whole view less a group
    body = summary({"view": "all", "except_groups": [group]}).json()
    assert body["files"] == 1
    # the whole view, less one group's files and one explicit file: nothing left
    body = summary({"view": "all", "except_groups": [group], "except": [ids[2]]}).json()
    assert body["files"] == 0
    # a key that is not a group key is refused
    assert summary({"view": "all", "groups": ["x1; drop"]}).status_code == 400
