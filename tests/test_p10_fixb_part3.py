"""Phase 10, fix pass B: tests for the Part 3 findings that had no test (P3-M6, P3-M7, P3-M9).

The fixes are in the code already (commits 25e5254, eaa5667); these tests pin them. Generated fixtures only, in
tmp_path. Run in part 3 of tools/check_phase10.sh.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from p10_fixtures import make_file

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr import delete as DEL
from mediamaster.filemgr.merge import _merge
from mediamaster.models import LibraryRoot, MediaFile, WatchRule, utcnow


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "fixb3.db")
    yield new_session
    dispose_db()


def _mf(s, path: Path, role: str = "video", parent: MediaFile | None = None) -> MediaFile:
    st = os.lstat(path)
    m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role=role,
                  parent_id=parent.id if parent else None, dev=st.st_dev, inode=st.st_ino,
                  size=st.st_size, mtime=st.st_mtime, state="planned",
                  first_seen_at=utcnow(), last_seen_at=utcnow(), updated_at=utcnow())
    s.add(m)
    s.commit()
    return m


# --- P3-M6: a delete job runs the steps that were previewed ---------------------------------------------------


def test_delete_refuses_a_file_whose_sidecar_appeared_after_the_preview(client, admin, tmp_path, monkeypatch):
    """The preview lists a video with no sidecar. A sidecar row appears before the job's own plan (the one
    call without `check_running`, which holds the job's claims). The job refuses that video, and neither the
    video nor the new sidecar moves: nobody previewed the sidecar's move."""
    root = tmp_path / "Lib"
    video = make_file(root / "Film" / "Film.mkv", 1000, 12)
    with new_session() as s:
        s.add(LibraryRoot(category="movie", path=str(root), organize_in_place=True, deletions_allowed=True))
        s.commit()
        vid = _mf(s, video).id
    prev = client.post("/api/v1/items/delete", json={"selection": {"ids": [vid]}, "preview": True})
    assert prev.status_code == 200, prev.text
    token = prev.json()["preview_token"]

    real = DEL.plan_items
    late = video.with_suffix(".en.srt")

    def spy(d2, ids, check_running=None):
        if check_running is None and not late.exists():  # the job's own plan, after the request's check
            make_file(late, 20, seed=9)
            _mf(d2, late, role="sidecar", parent=d2.get(MediaFile, vid))
        return real(d2, ids, check_running=check_running)

    monkeypatch.setattr(DEL, "plan_items", spy)
    r = client.post("/api/v1/items/delete", json={"selection": {"ids": [vid]}, "preview_token": token,
                                                  "preview": False})
    assert r.status_code in (200, 409), r.text
    assert video.exists(), "the video moved although its sidecar set changed after the preview"
    assert late.exists(), "a sidecar nobody previewed was moved"
    from mediamaster.models import JobItem

    with new_session() as s:
        states = [(i.state, i.reason or "") for i in s.query(JobItem).filter(JobItem.job_id == r.json()["job_id"])]
    assert [st for st, _why in states] == ["refused"], states
    assert "sidecar" in states[0][1], states


# --- P3-M7: a merged child's parent_uid is the new parent's uid -----------------------------------------------


def test_merge_gives_the_children_the_new_parents_uid(db, tmp_path):
    """filemgr/merge.py _merge: N's children move to G. Their parent_uid must be G's uid, or a sidecar keeps
    the uid of a row that is gone."""
    d = tmp_path / "Lib" / "Film"
    n_file = make_file(d / "n.mkv", 100, seed=1)
    g_file = make_file(d / "g.mkv", 100, seed=2)
    side = make_file(d / "n.en.srt", 10, seed=3)
    with db() as s:
        n = _mf(s, n_file)
        g = _mf(s, g_file)
        child = _mf(s, side, role="sidecar", parent=n)
        child.parent_uid = n.uid
        s.commit()
        g_uid = g.uid
        _merge(s, n, g)
        s.commit()
        moved = s.get(MediaFile, child.id)
        assert moved.parent_id == g.id
        assert moved.parent_uid == g_uid, (moved.parent_uid, g_uid)


# --- P3-M9: a New files folder cannot be renamed --------------------------------------------------------------


def test_a_new_files_folder_cannot_be_renamed(client, admin, tmp_path):
    """filemgr/rename.py refuses a watch rule's folder as it refuses a library folder: the rule would point
    at a missing folder otherwise."""
    lib = tmp_path / "Lib"
    newf = lib / "New"
    newf.mkdir(parents=True)
    make_file(newf / "a.mkv", 100, seed=1)
    r = client.post("/api/v1/watch-rules", json={"path": str(newf), "stability_seconds": 0})
    assert r.status_code in (200, 201), r.text
    resp = client.post("/api/v1/items/rename", json={"folder": str(newf), "name": "Renamed"})
    assert resp.status_code >= 400, resp.text
    assert newf.is_dir(), "the New files folder was renamed"
    with new_session() as s:
        assert s.query(WatchRule).filter(WatchRule.path == str(newf)).count() == 1


# --- P3-M8 (part): the test route's quality and video format are used, or refused when unknown --------------


def test_test_route_refuses_an_unknown_quality_or_format(client, admin):
    """/items/test read `quality` and `video_format` and used neither (prompt §K). They map to Phase 9's
    preset and codec now, and an unknown value is a 400 whatever the selection."""
    r = client.post("/api/v1/items/test", json={"selection": {"ids": []}, "quality": "ultra"})
    assert r.status_code == 400, r.text
    assert "quality" in r.text
    r = client.post("/api/v1/items/test", json={"selection": {"ids": []}, "video_format": "mpeg2"})
    assert r.status_code == 400, r.text
    assert "video format" in r.text
