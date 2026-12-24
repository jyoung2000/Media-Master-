"""Per-category colors apply to existing shares without altering media."""
import time

import pytest

from mediamaster.share import accent, media
from test_share import make_video, mm, needs_ffmpeg, pub, share_env, wait_status  # noqa: F401

URL = "/api/v1/shares-settings"
API = "/api/v1/shares"


@pytest.mark.parametrize(("root", "classified", "matched", "expected"), [
    ("other", None, "movie", "movie"), ("tv", None, "movie", "movie"),
    ("other", "movie", "episode", "tv"), ("anime", "tv", "episode", "anime"),
    ("other", "anime", "movie", "anime"), ("other", None, None, "other"),
])
def test_match_and_anime_precedence(monkeypatch, tmp_path, root, classified, matched, expected):
    from mediamaster.share import config
    monkeypatch.setattr(config, "_cached", lambda key, fn: [(tmp_path, root)])
    s = {"kind": "video", "src_path": str(tmp_path / "x.mp4"), "options": {"classified_as": classified},
         "meta": {"matched": bool(matched), "type": matched}}
    assert accent.category(s) == expected


def test_share_colors_validation_and_address(mm):
    defaults = mm.get(URL).json()["default_accents"]
    assert defaults == {"movie": "#54eda1", "tv": "#63b5ff", "anime": "#ff686e", "other": "#bd96ff"}
    for bad in ({"bad": "#005588"}, {"movie": "#xyz123"}, {"anime": "#fff; color:red"}):
        assert mm.put(URL, json={"accents": bad}).status_code == 422
    assert mm.put(URL, json={"base_url": "https://example.org"}).is_success
    saved = mm.put(URL, json={"accents": {"tv": "#3366FF"}}).json()
    assert saved["base_url"] == "https://example.org"
    assert saved["accents"] == dict(defaults, tv="#3366ff")
    assert mm.put(URL, json={"base_url": ""}).json()["accents"] == saved["accents"]
    assert mm.put(URL, json={"accents": defaults}).json()["accents"] == defaults
    assert accent.ink("#001122") == "#ffffff" and accent.ink("#ffefbf") == "#000000"


@needs_ffmpeg
def test_existing_cards_recolor_without_changing_frame_or_movie(mm, pub, data_folder):
    src = make_video(data_folder / "Example.2004.mp4", seconds=5, size="640x360")
    src.with_suffix(".nfo").write_text("<movie><title>Example</title><rating>8</rating></movie>")
    token = mm.post(API, json={"path": str(src)}).json()["token"]
    first = wait_status(mm, token)
    assert first["category"] == "movie"
    saved = mm.post(f"{API}/{token}/background", json={"seconds": 2.25}).json()
    frame = media.video_thumb(media.cache_dir(token))
    bg, video = frame.read_bytes(), src.read_bytes()
    original = pub.get(f"/c/{token}.jpg").content
    stamp = saved["thumb"]
    for color in ("#160a92", "#54eda1"):
        assert mm.put(URL, json={"accents": {"movie": color}}).is_success
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            row = mm.get(API).json()["shares"][0]
            if row["thumb"] != stamp:
                break
            time.sleep(.05)
        assert row["thumb"] != stamp and row["accent"] == color
        stamp = row["thumb"]
        assert row["options"]["background_at"] == 2.25 and frame.read_bytes() == bg and src.read_bytes() == video
        for path in (f"/s/{token}", f"/v/{token}.mp4"):
            head = pub.get(path, headers={"User-Agent": "Discordbot/2.0"}).text.split("</head>")[0]
            assert f'name="theme-color" content="{color}"' in head
        assert (pub.get(f"/c/{token}.jpg").content == original) == (color == "#54eda1")
