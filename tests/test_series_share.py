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
