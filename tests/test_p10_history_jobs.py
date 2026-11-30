"""Phase 10 part 6: a revert or restore job whose body returns normally ends `done`, with every item
settled (its result says what ran). `stopped` is for a user Stop or a shutdown only (runner._finish)."""

from __future__ import annotations

import pytest

import compress_util as cu  # noqa: E402  (the helpers of the compress tests)


@pytest.fixture
def clib(client, admin, tmp_path):
    return cu.library(client, tmp_path)


def _optimized_image(client, lib):
    src = cu.png_with_text(lib["movie"] / "H0" / "poster.png", size=48, seed=0)
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    cu.preview_off(client)
    r = cu.compress(client, [by_path[str(src)]], kind="image")
    assert r.status_code == 200, r.text
    return src, r.json()["jobs"][0]


def test_revert_job_ends_done_with_items_settled(client, admin, clib):
    src, j = _optimized_image(client, clib)
    r = client.post(f"/api/v1/history/ops/{j['op_id']}/revert")
    assert r.status_code == 200, r.text
    job = r.json()["job"]
    assert job["status"] == "done", job
    assert src.exists()


def test_restore_job_ends_done_with_items_settled(client, admin, clib):
    # a quarantined file restored by the quarantine route (a `restore` job): its item is settled
    from p10_fixtures import make_file
    from test_p10_follow import _live_settings, _media_row, _to_quarantine

    video = clib["movie"] / "Film (2001)" / "Film.mkv"
    make_file(video, 3000, 100)
    _media_row(client, video)
    trash = clib["movie"].parent / ".mediamaster-trash" / "b"
    ids = _to_quarantine(client, [(video, trash / "Film.mkv")])
    _live_settings(client)
    r = client.post("/api/v1/quarantine/restore", json={"op_ids": ids, "mode": "original", "preview": False})
    assert r.status_code == 200, r.text
    job = r.json()["job"]
    assert job["status"] == "done", job
    assert job["done_items"] == job["total_items"] == 1, job
    assert video.exists()
