"""Real series generation, private membership, link lifetime and Discord artwork."""
import json
import os
import shutil
import subprocess
import time

import pytest

from mediamaster.share import db, discord, media
from test_share import make_video, mm, needs_ffmpeg, pub, share_env, wait_status  # noqa: F401

API = "/api/v1/shares"


@pytest.mark.parametrize("size,box", [
    ((640, 360), (80, 0, 559, 359)),
    ((640, 360), (0, 45, 639, 314)),
    ((320, 480), (0, 0, 319, 479)),
    ((720, 300), (0, 0, 719, 299)),
])
def test_video_background_fills_the_entire_thumbnail(tmp_path, size, box):
    from PIL import Image, ImageDraw
    from mediamaster.share import card, config

    frame = Image.new("RGB", size, (8, 8, 8))
    ImageDraw.Draw(frame).rectangle(box, fill=(35, 160, 220))
    frame.save(tmp_path / "thumb.jpg")
    card.video_frame(tmp_path)
    with Image.open(tmp_path / config.VIDEO_THUMB) as cover:
        assert cover.size == (1280, 720)
        assert cover.getextrema()[2][0] > 180  # even the four edges are picture
    assert card.render({"type": "movie", "title": "Example"}, tmp_path, tmp_path / config.VIDEO_THUMB,
                       config.THEME_COLOR) == (1280, 720)
    with Image.open(tmp_path / "card.jpg") as result:
        assert result.size == (1280, 720)
        assert result.getpixel((1279, 350))[2] > 75


def test_series_auth_and_boundaries(share_env, client, data_folder):
    data_folder.mkdir(exist_ok=True)
    assert client.post(API + "/series", json={"path": str(data_folder)}).status_code == 401
    assert client.post(API + "/revoke", json={"tokens": ["x"]}).status_code == 401
    assert client.get(API + "/x/backgrounds").status_code == 401
    assert client.get(API + "/x/background?seconds=1").status_code == 401
    assert client.post(API + "/x/background", json={"seconds": 1}).status_code == 401


def test_frame_score_favours_visible_detail_over_hidden_or_blurry_shots():
    from PIL import Image, ImageDraw, ImageFilter
    from mediamaster.share.frames import _quality

    def shot(left):
        image = Image.new("L", (240, 135), color=100)
        for x in range(left, left + 44, 4):
            ImageDraw.Draw(image).rectangle((x, 25, x + 1, 84), fill=228)
        return image

    visible = shot(176)
    assert _quality(visible) > _quality(shot(20))
    assert _quality(visible) > _quality(visible.filter(ImageFilter.GaussianBlur(3)))
    assert _quality(visible) > _quality(Image.new("L", visible.size, 10))


@needs_ffmpeg
def test_choose_background_preview_save_restore_and_revoke(mm, pub, data_folder, monkeypatch):
    from io import BytesIO
    from PIL import Image

    monkeypatch.setattr(discord, "PROBE_THRESHOLD", 1)
    src = make_video(data_folder / "Example.2004.mp4", seconds=5, size="640x360")
    src.with_suffix(".nfo").write_text("<movie><title>Example</title><rating>8</rating></movie>")
    original = src.read_bytes()
    token = mm.post(API, json={"path": str(src)}).json()["token"]
    first = wait_status(mm, token)
    url = f"{API}/{token}/background"
    card = f"/c/{token}.jpg"
    current = pub.get(card).content
    assert first["options"]["background_auto"]
    choices = mm.get(url + "s").json()
    assert len(choices["frames"]) == 3
    assert all(item["image"].startswith("data:image/jpeg;base64,") for item in choices["frames"])
    assert choices["recommended"] == first["options"]["background_at"]
    for invalid in ("nan", -1, 6):
        assert mm.get(url, params={"seconds": invalid}).status_code == 422
        assert mm.post(url, json={"seconds": invalid}).status_code in (409, 422)
    preview = mm.get(url, params={"seconds": 2.25})
    assert preview.status_code == 200
    with Image.open(BytesIO(preview.content)) as picture:
        assert picture.size == (1280, 720)
    assert pub.get(card).content == current
    assert mm.get(API).json()["shares"][0]["thumb"] == first["thumb"]
    result = mm.post(url, json={"seconds": 2.25})
    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved["options"]["background_at"] == 2.25
    assert not saved["options"]["background_auto"]
    assert saved["thumb"] != first["thumb"]
    assert pub.get(card).content == preview.content == mm.get(saved["thumb"]).content
    assert (media.cache_dir(token) / discord.INDEX).stat().st_size > 0
    assert saved["views"] == first["views"]
    restored = mm.post(url, json={"seconds": None}).json()
    assert restored["options"]["background_auto"]
    assert restored["options"]["background_at"] == choices["recommended"]
    assert pub.get(card).content == current
    assert src.read_bytes() == original
    assert pub.get(f"/v/{token}.mp4").content == original
    mm.delete(f"{API}/{token}")
    assert mm.get(url + "s").status_code == 404
    assert mm.post(url, json={"seconds": 2}).status_code == 404


@needs_ffmpeg
def test_custom_art_for_unmatched_small_clip_is_scoped_to_the_share(mm, pub, data_folder):
    src = make_video(data_folder / "Unmatched.mp4", seconds=6)
    token = mm.post(API, json={"path": str(src), "metadata": False, "start": "1", "end": "4"}).json()["token"]
    clip = wait_status(mm, token)
    assert 2.5 < clip["duration"] < 3.5
    url = f"{API}/{token}/background"
    assert mm.get(url, params={"seconds": 4.5}).status_code == 422
    preview = mm.get(url, params={"seconds": 1.5}).content
    result = mm.post(url, json={"seconds": 1.5}).json()
    version = result["options"]["background_version"]
    assert pub.get(f"/t/{token}.jpg").content == preview
    for path in (f"/v/{token}.mp4", f"/s/{token}"):
        head = pub.get(path, headers={"User-Agent": "Discordbot/2.0"}).text.split("</head>")[0]
        assert f"/t/{token}.jpg?v={version}" in head and f"/play/{token}.mp4" in head
    assert (media.cache_dir(token) / discord.INDEX).stat().st_size > 0


def test_revoke_only_matching_displayed_tokens(mm, data_folder, monkeypatch):
    monkeypatch.setattr(media, "enqueue", lambda t: None)
    files = []
    for i in range(3):
        path = data_folder / f"movie{i}.mp4"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"fixture")
        files.append(mm.post(API, json={"path": str(path)}).json()["token"])
    selection = files[:2] + [files[0], "../unknown"]
    assert mm.post(API + "/revoke", json={"tokens": selection}).json() == {"removed": 2}
    assert [s["token"] for s in mm.get(API).json()["shares"]] == [files[2]]
    assert len(list(data_folder.glob("*.mp4"))) == 3
    assert mm.post(API + "/revoke", json={"tokens": []}).status_code == 422


def test_series_does_not_share_library_outside_or_empty_folder(mm, data_folder, tmp_path):
    folder = data_folder / "Season"
    folder.mkdir(parents=True)
    (folder / "cover.jpg").write_bytes(b"")
    for path, status in ((data_folder, 403), (tmp_path, 403), (folder, 400)):
        assert mm.post(API + "/series", json={"path": str(path)}).status_code == status
    assert not mm.get(API).json()["shares"]


@needs_ffmpeg
def test_folder_playlist_range_expiry_retry_and_revoke(mm, pub, data_folder, tmp_path):
    root = data_folder / "Series"
    src = make_video(root / "Season 1" / "Episode.10.mp4")
    first = src.with_name("Episode.2.mp4")
    shutil.copyfile(src, first)
    make_video(root / "Season 2" / "Episode.01.mkv")
    (root / "Season 2" / "broken.mp4").write_bytes(b"invalid")
    (root / ".secret.mp4").write_bytes(b"hidden")
    (root / "extra.txt").write_text("private")
    if os.name != "nt":
        (root / "outside.mp4").symlink_to(src)
        (root / "outside").symlink_to(tmp_path, target_is_directory=True)

    result = mm.post(API + "/series", json={"path": str(root), "title": "<Example>", "expires_hours": 24})
    assert result.status_code == 200, result.text
    token = result.json()["token"]
    page = "/s/" + token
    route = "/series/" + token
    (root / "added.mp4").write_bytes(b"not in snapshot")
    share = wait_status(mm, token)
    opts = share["options"]
    assert opts["count"] == 4 and opts["ready"] == 3 and opts["failed"] == 1
    assert share["kind"] == "series" and share["url"].endswith(page) and not share["discord_url"]
    assert not share["permanent"] and mm.get(share["thumb"]).status_code == 200
    assert len(mm.get(API, params={"path": str(root)}).json()["shares"]) == 1
    assert mm.get(API, params={"path": str(src)}).json()["shares"] == []
    html = pub.get(page, headers={"User-Agent": "Mozilla/5.0"}).text
    assert "&lt;Example&gt;" in html and "Autoplay" in html and "series.js" in html
    assert "/static/series.css?v=" in html and "/static/series.js?v=" in html
    info = pub.get(route + "/items").json()
    assert str(data_folder) not in html + json.dumps(info) and "extra.txt" not in html
    assert [e["title"] for e in info["episodes"]] == ["Episode 2", "Episode 10", "broken", "Episode 01"]
    assert all("file" not in e for e in info["episodes"])
    assert pub.get(route + "/0.mp4", headers={"Range": "bytes=50-70"}).content == first.read_bytes()[50:71]
    assert pub.get(route + "/3.mp4", headers={"Range": "bytes=-12"}).status_code == 206
    assert pub.get(route + "/0.jpg").headers["content-type"] == "image/jpeg"
    assert pub.get(route + "/4.mp4").status_code == pub.get(route + "/-1.mp4").status_code == 404
    assert pub.get(route + "/2.mp4").status_code == pub.get(f"/d/{token}").status_code == 404
    assert db.get(token)["views"] == 1
    assert mm.post(f"{API}/{token}/retry").is_success
    assert wait_status(mm, token)["options"]["failed"] == 1
    first.write_bytes(b"replacement")
    assert pub.get(route + "/0.mp4").status_code == 404
    db.update(token, expires_at=time.time() - 1)
    checks = [page, route + "/items", route + "/1.jpg", route + "/1.mp4", route + "/3.mp4"]
    assert all(pub.get(url).status_code == 404 for url in checks)
    db.update(token, expires_at=None)
    assert pub.get(route + "/1.mp4").status_code == 200
    assert mm.delete(f"{API}/{token}").is_success
    assert all(pub.get(url).status_code == 404 for url in checks)
    assert not media.cache_dir(token).exists() and src.is_file()


@pytest.mark.parametrize("kind,label", [("movie", "MOVIE"), ("episode", "TV")])
def test_card_has_only_requested_details_and_leaves_play_button_clear(kind, label, monkeypatch, tmp_path):
    from PIL import Image, ImageDraw
    from mediamaster.share import card, config

    Image.new("RGB", (300, 450), "#b74b30").save(tmp_path / "meta_poster.jpg")
    Image.new("RGB", (1280, 720), "white").save(tmp_path / "frame.jpg")
    drawn = []
    paint = ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        box = draw.textbbox(xy, text, font=kwargs["font"], anchor=kwargs.get("anchor"))
        drawn.append((text, box))
        return paint(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    m = {"type": kind, "title": "Beyond the Mountains", "year": 2026, "rating": 8.4,
         "genres": ["Adventure", "Drama"], "rating_source": "IMDb", "runtime": 132,
         "plot": "Secret plot", "certification": "PG-13", "show_plot": "Another description"}
    if kind == "episode":
        m["show"] = "Horizon"
    card.render(m, tmp_path, tmp_path / "frame.jpg", config.THEME_COLOR)
    text = " ".join(s for s, _ in drawn)
    for item in [label, "Beyond the Mountains", "2026", "8.4", "IMDb", "Adventure", "Drama"]:
        assert item in text
    assert not any(s in text for s in ("PG-13", "plot", "description", "2h"))
    for _, (x, y, right, bottom) in drawn:
        assert 0 < x < right < 1280 and 0 < y < bottom < 720
        assert bottom <= 288 or y >= 432 or x >= 712 or right <= 568
    with Image.open(tmp_path / "card.jpg") as im:
        r, g, b = im.getpixel((502, 89))
        assert g > r + 65 and g > b + 30
        assert im.getpixel((160, 350))[0] > 150  # poster
        assert im.getpixel((640, 360))[1] > im.getpixel((640, 33))[1]


def test_reject_video_with_full_audio_but_sparse_or_truncated_picture():
    source = {"avg_frame_rate": "30/1", "r_frame_rate": "30/1"}
    video = {"codec_type": "video", "width": 1920, "height": 832, "duration": "8184.1",
             "nb_frames": "13840"}
    output = {"format": {"duration": "8186.496"}, "streams": [video, {"codec_type": "audio"}]}
    with pytest.raises(media.JobError, match="frames"):
        media.validate_video(source, output, 8186.533)
    video.update(duration="145", nb_frames="4350")
    with pytest.raises(media.JobError, match="ended early"):
        media.validate_video(source, output, 8186.533)
    assert media.validate_video(source, output, 145, clipped=True) is video
    video.update(nb_frames="350")
    assert media.validate_video({**source, "avg_frame_rate": "70/29"}, output, 145) is video
    with pytest.raises(media.JobError, match="frames"):
        media.validate_video({"nb_frames": "4350"}, output, 145)


@needs_ffmpeg
def test_short_picture_never_replaces_previous_good_video(tmp_path):
    import asyncio

    dst, tmp = tmp_path / "video.mp4", tmp_path / "video.part.mp4"
    dst.write_bytes(b"last known good rendition")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=d=1:s=160x90:r=24",
                    "-f", "lavfi", "-i", "anullsrc=d=12", "-c:v", "libx264", "-c:a", "aac", str(tmp)],
                   check=True)
    with pytest.raises(media.JobError, match="ended early"):
        asyncio.run(media._publish_video(tmp, dst, {}, True, 12, False, "transcode"))
    assert dst.read_bytes() == b"last known good rendition"


def test_upgrade_adds_card_to_legacy_portrait_share(tmp_path, monkeypatch):
    import asyncio
    from PIL import Image
    from mediamaster.share import config

    monkeypatch.setattr(media, "cache_dir", lambda _: tmp_path)
    monkeypatch.setattr(config, "INFO_CARD", True)
    saved = {}
    monkeypatch.setattr(db, "update", lambda token, **kwargs: saved.update(kwargs))
    Image.new("RGB", (320, 480), "steelblue").save(tmp_path / "thumb.jpg")
    old = {"token": "old", "kind": "video", "options": {}, "size": 100,
           "meta": {"matched": True, "title": "Portrait", "type": "movie"}}
    assert discord.needs_preparation(old)
    asyncio.run(media.rebuild_card(old))
    assert saved["meta"]["card"] and (tmp_path / "card.jpg").is_file()
    assert (saved["thumb_w"], saved["thumb_h"]) == (1280, 720)
    assert discord.use_poster_track(old)


@needs_ffmpeg
def test_discord_probe_uses_wide_card_and_counts_only_player_starts(mm, pub, data_folder, monkeypatch):
    monkeypatch.setattr(discord, "PROBE_THRESHOLD", 1)
    src = make_video(data_folder / "Example.2004.mp4", seconds=5, size="960x540")
    src.with_suffix(".nfo").write_text("<movie><title>Example</title><plot>A synopsis</plot><rating>8</rating></movie>")
    token = mm.post(API, json={"path": str(src)}).json()["token"]
    share = wait_status(mm, token)
    assert share["meta"]["card"]
    bot = {"User-Agent": "Discordbot/2.0"}
    player = {"User-Agent": "Mozilla/5.0"}
    video = f"/v/{token}.mp4"
    inline = f"/play/{token}.mp4"
    assert f"/c/{token}.jpg" in pub.get(video, headers=bot).text.split("</head>")[0]
    track = pub.get(inline, headers=bot)
    probe = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", "-"],
                                                input=track.content))["streams"][0]
    assert probe["width"] == 800 and abs(float(probe["duration"]) - 5) < .5
    assert pub.head(inline, headers=player).status_code == 200
    assert pub.get(inline, headers={**player, "Range": "bytes=200-300"}).status_code == 206
    assert db.get(token)["views"] == 0
    assert pub.get(inline, headers={**player, "Range": "bytes=0-128"}).content == src.read_bytes()[:129]
    assert pub.get(video, headers=player).content == src.read_bytes()
    assert db.get(token)["views"] == 2
