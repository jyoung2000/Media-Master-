"""Phase 9: Optimize images (lossless). PNG and JPEG get smaller with identical pixels; text
chunks and EXIF are kept; restore is byte-identical; what cannot be checked exactly is
skipped with the reason. Images made with Pillow under tmp_path."""

from __future__ import annotations

from pathlib import Path

import pytest

import compress_util as cu
from compress_util import say_so, sha


@pytest.fixture
def lib(client, admin, tmp_path):
    return cu.library(client, tmp_path)


def _pixels(p: Path, mode: str | None = None):
    from PIL import Image

    with Image.open(p) as im:
        im.load()
        if mode:
            im = im.convert(mode)
        return im.size, im.mode, im.tobytes()


def test_png_and_jpeg_smaller_identical_pixels_metadata_kept_restore(client, lib):
    from PIL import Image

    png = cu.png_with_text(lib["movie"] / "Film (2001)" / "poster.png")
    jpg = cu.jpeg_with_exif(lib["movie"] / "Film (2001)" / "fanart.jpg")
    before = {p: (sha(p), p.stat().st_size) for p in (png, jpg)}
    px_png, px_jpg = _pixels(png, "RGBA"), _pixels(jpg)
    with Image.open(png) as im:
        text = dict(im.text)
    with Image.open(jpg) as im:
        exif = im.info["exif"]
    cu.scan(client, "image")
    items = cu.candidates(client, "image")
    assert {i["name"] for i in items} == {"poster.png", "fanart.jpg"}
    assert all(i["state"] == "ready" and i["est_saving_bytes"] is None for i in items)
    r = cu.compress(client, [i["id"] for i in items], kind="image")
    assert r.status_code == 200, r.text
    jobs = {Path(j["path"]).name: j for j in r.json()["jobs"]}
    assert all(j["status"] == "done" for j in jobs.values()), jobs
    assert jobs["poster.png"]["encoder"] == "oxipng" and jobs["fanart.jpg"]["encoder"] == "mozjpeg"
    assert png.stat().st_size < before[png][1] and jpg.stat().st_size < before[jpg][1]
    assert _pixels(png, "RGBA") == px_png and _pixels(jpg) == px_jpg
    with Image.open(png) as im:
        assert dict(im.text) == text
    with Image.open(jpg) as im:
        assert im.info["exif"] == exif and im.getexif()[0x0112] == 6
    hist = client.get("/api/v1/history?kind=compress").json()["items"]
    assert len(hist) == 1 and hist[0]["title"].startswith("Optimized 2 images, saved ")
    r = say_so(client, f"/api/v1/history/{hist[0]['id']}/revert")
    assert r.status_code == 200, r.text
    assert sha(png) == before[png][0] and sha(jpg) == before[jpg][0]


def test_animated_16bit_colour_and_heic_are_skipped(client, lib):
    d = lib["movie"] / "Art"
    cu.animated_png(d / "moving.png")
    cu.png16(d / "deep.png", color=True)
    cu.heic(d / "photo.heic")
    before = cu.tree(lib["lib"])
    cu.scan(client, "image")
    heic = next(i for i in cu.candidates(client, "image") if i["name"] == "photo.heic")
    assert heic["reason_code"] == "heic" and "HEVC" in heic["reason"] and heic["state"] == "skipped"
    ready = [i for i in cu.candidates(client, "image", state="ready")]
    assert {i["name"] for i in ready} == {"moving.png", "deep.png"}
    jobs = {Path(j["path"]).name: j for j in
            cu.compress(client, [i["id"] for i in ready], kind="image").json()["jobs"]}
    assert jobs["moving.png"]["status"] == "skipped" and "nimated" in jobs["moving.png"]["error"]
    assert jobs["deep.png"]["status"] == "skipped" and "16-bit" in jobs["deep.png"]["error"]
    assert cu.tree(lib["lib"]) == before
    cu.scan(client, "image")
    states = {i["name"]: (i["state"], i["reason_code"]) for i in cu.candidates(client, "image")}
    assert states["moving.png"] == ("skipped", "animated") and states["deep.png"] == ("skipped", "png16")


def test_16bit_grey_png_is_checked_in_its_own_mode(client, lib):
    p = cu.png16(lib["movie"] / "Grey" / "grey16.png", color=False)
    size, mode, data = _pixels(p)
    assert mode.startswith("I;16")
    cu.preview_off(client)
    cu.scan(client, "image")
    j = cu.compress(client, [cu.cand(client, "grey16.png", "image")["id"]], kind="image").json()["jobs"][0]
    assert j["status"] == "done", j
    assert _pixels(p) == (size, mode, data)


def test_image_min_saving_not_worth_it(client, lib):
    p = cu.jpeg_with_exif(lib["movie"] / "J" / "fanart.jpg")
    digest = sha(p)
    cu.preview_off(client)
    assert client.patch("/api/v1/settings", json={"compress_image_min_saving": 90}).status_code == 200
    cu.scan(client, "image")
    j = cu.compress(client, [cu.cand(client, "fanart.jpg", "image")["id"]], kind="image").json()["jobs"][0]
    assert j["status"] == "not_worth_it" and sha(p) == digest
    assert not list(p.parent.glob("*.part"))
    cu.scan(client, "image")
    assert cu.cand(client, "fanart.jpg", "image")["state"] == "not_worth_it"


def test_images_switched_off_409(client, lib):
    cu.png_with_text(lib["movie"] / "P" / "poster.png")
    assert client.patch("/api/v1/settings", json={"compress_images": False}).status_code == 200
    r = client.post("/api/v1/compress/scan?wait=true", json={"kind": "image"})
    assert r.status_code == 409 and r.json()["detail"] == "Image optimizing is switched off in Settings."
    r = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [1]})
    assert r.status_code == 409 and r.json()["detail"] == "Image optimizing is switched off in Settings."
    s = cu.scan(client, "all")  # videos only
    assert s["image"]["ready"] == 0 and cu.candidates(client, "image") == []


def test_images_run_on_their_pool_while_the_video_queue_is_paused(client, lib):
    p = cu.png_with_text(lib["movie"] / "P" / "poster.png")
    cu.preview_off(client)
    q = client.post("/api/v1/compress/pause", json={"kind": "video"}).json()
    assert q["video"]["state"] == "paused" and q["video"]["paused_reason"] == "user"
    cu.scan(client, "image")
    r = client.post("/api/v1/compress/jobs", json={"kind": "image",
                                                   "candidate_ids": [cu.cand(client, "poster.png", "image")["id"]]})
    assert r.status_code == 200 and r.json()["queued"] == 1, r.text
    jid = r.json()["job_ids"][0]
    cu.wait_for(lambda: cu.job(client, jid)["status"] == "done", 30)
    st = client.get("/api/v1/compress/status").json()
    assert st["queues"]["video"]["state"] == "paused"
    assert st["totals"]["image"]["done"] == 1 and st["totals"]["image"]["saved_bytes"] > 0
    assert p.exists()
