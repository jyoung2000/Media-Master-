"""Naming templates (SPEC §6), folders API (SPEC §4.9), thumbnails / stills / playback
(UI_SPEC §3)."""

from __future__ import annotations

import shutil

import pytest

from mediamaster.organize import naming
from mediamaster.organize.normalize import normalize_title, similarity
from organize_util import make_client, run, set_folders, setup_admin

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


def test_tokens_format_spec_and_optional_segments():
    v = dict(title="Show", year=2019, season=1, episode=[1, 2], episode_title=None, ext="mkv")
    assert naming.render("{title} - S{season:02d}E{episode:02d}< - {episode_title}>.{ext}", v) \
        == "Show - S01E01-E02.mkv"
    assert naming.render("{title}< [{id_source}-{id}]>", {"title": "X"}) == "X"
    assert naming.render("{title}< {{tmdb-{id}}}>", {"title": "X", "id": "5"}) == "X {tmdb-5}"
    with pytest.raises(naming.TemplateError):
        naming.render("{nope}", {})


def test_fixed_nesting_specials_and_sanitize():
    p = naming.PRESETS["plain"]
    parts = naming.render_path(p.tv, dict(title="A: B?", year=2000, season=0, episode=3,
                                          episode_title="x/y", ext="mkv"), "tv")
    assert parts == ["A - B (2000)", "Specials", "A - B - S00E03 - xy.mkv"]
    with pytest.raises(naming.TemplateError):
        naming.render_path("{title}.{ext}", {"title": "a", "ext": "mkv"}, "movie")
    assert naming.sanitize_component("Name. ") == "Name"
    assert len(naming.sanitize_component("a" * 300 + ".mkv").encode()) <= 255
    # Audit M14: a name made of dots never becomes a hidden folder.
    assert naming.sanitize_component("../..") == "_"
    assert naming.sanitize_component("../../etc") == "etc"
    assert naming.sanitize_component(".hidden") == "hidden"
    assert not naming.sanitize_component(" ...x").startswith(".")


def test_presets_carry_server_id_tags():
    v = naming.SAMPLE_VALUES["movie"]
    assert naming.render_path(naming.PRESETS["plex"].movie, v, "movie")[0] == "The Matrix (1999) {tmdb-603}"
    assert naming.render_path(naming.PRESETS["jellyfin"].movie, v, "movie")[0] == "The Matrix (1999) [tmdbid-603]"


def test_title_normalization():
    assert normalize_title("Office, The") == "the office"
    assert normalize_title("Rocky II") == "rocky 2"
    assert normalize_title("Fast & Furious") == "fast and furious"
    assert similarity("Amelie", ["Amélie"]) == 1.0
    assert similarity("The Matrix", ["The Matrix Reloaded"]) < 0.85


@pytest.fixture
def wc(config_dir, monkeypatch):
    c, world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        yield c


def test_folders_validation_and_browse(wc, tmp_path):
    c = wc
    for d in ("Movies", "TV", "Anime", "Movies/inner"):
        (tmp_path / d).mkdir(parents=True)
    r = c.put("/api/v1/libraries", json={"movie": str(tmp_path / "Movies"), "tv": str(tmp_path / "TV"),
                                         "anime": str(tmp_path / "Movies/inner")})
    assert r.status_code == 400 and "inside each other" in r.json()["detail"]
    r = c.put("/api/v1/libraries", json={"movie": "relative", "tv": "/x", "anime": "/y"})
    assert r.status_code == 400
    r = c.put("/api/v1/libraries", json={"movie": "/etc", "tv": str(tmp_path / "TV"), "anime": str(tmp_path / "Anime")})
    assert r.status_code == 400 and "outside" in r.json()["detail"]
    body = set_folders(c, tmp_path / "Movies", tmp_path / "TV", tmp_path / "Anime")
    assert body["folders"]["movie"] == str(tmp_path / "Movies") and body["folders"]["new"] == ""
    assert all(lib["organize_in_place"] and not lib["deletions_allowed"] for lib in body["libraries"])
    b = c.get("/api/v1/fs/browse").json()
    assert b["folders"][0]["path"] == str(tmp_path)
    b = c.get("/api/v1/fs/browse", params={"path": str(tmp_path / "Movies")}).json()
    assert [f["name"] for f in b["folders"]] == ["inner"] and b["parent"] == str(tmp_path)
    assert c.get("/api/v1/fs/browse", params={"path": "/etc"}).status_code == 400


def test_templates_api(wc):
    c = wc
    t = c.get("/api/v1/templates").json()
    assert t["preset"] == "plain" and {p["id"] for p in t["presets"]} >= {"plex", "jellyfin", "emby", "kodi"}
    pv = c.post("/api/v1/templates/preview", json={"preset": "plex"}).json()
    assert pv["movie"]["result"] == "The Matrix (1999) {tmdb-603}/The Matrix (1999).mkv"
    assert pv["tv"]["result"].endswith("Season 01/Breaking Bad - S01E01-E02 - Pilot.mkv")
    bad = c.post("/api/v1/templates/preview", json={"movie": "{title}.{ext}"}).json()
    assert bad["movie"]["error"]
    assert c.put("/api/v1/templates", json={"preset": "plain", "movie": "{title}.{ext}"}).status_code == 400
    assert c.put("/api/v1/templates", json={"preset": "jellyfin"}).json()["preset"] == "jellyfin"


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg / ffprobe not installed")
def test_thumbnail_stills_and_range_stream(wc, tmp_path, fixture_tree):
    c = wc
    out, manifest, _mod = fixture_tree
    if manifest["video_status"] != "made":
        pytest.skip("fixture videos were not made")
    staging = tmp_path / "in"
    staging.mkdir()
    src = out / "staging" / "videos"
    for name in ("Real.Movie.2020.1080p.WEB.x264-FIX.mkv", "Real.Film.2021.FRENCH.720p.mp4"):
        shutil.copy(src / name, staging / name)
    (staging / "Broken.Film.2001.mkv").write_bytes(b"not a video")
    f = set_folders(c, tmp_path / "Movies", tmp_path / "TV", tmp_path / "Anime", staging)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    files = {i["name"]: i for i in c.get("/api/v1/browse/files?view=all").json()["items"]}
    vid = files["Real.Movie.2020.1080p.WEB.x264-FIX.mkv"]["id"]
    d = c.get(f"/api/v1/files/{vid}").json()
    assert d["facts"]["duration"] and 0.5 < d["facts"]["duration"] < 2
    assert d["facts"]["audio"] == ["eng"] and d["status"] == "ready"
    assert d["plan"]["dst_short"] == "Movies/Real Movie (2020)/Real Movie (2020).mkv"
    r = c.get(f"/api/v1/files/{vid}/thumb")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    thumbs = list((tmp_path / "config" / "thumbs").rglob("*.jpg"))
    assert len(thumbs) == 1  # only the poster: stills wait until the file is opened
    for n in range(4):
        assert c.get(f"/api/v1/files/{vid}/frames/{n}").status_code == 200
    assert c.get(f"/api/v1/files/{vid}/frames/4").status_code == 404
    r = c.get(f"/api/v1/files/{vid}/stream", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    assert r.headers["content-range"].startswith("bytes 0-99/")
    mp4 = files["Real.Film.2021.FRENCH.720p.mp4"]["id"]
    assert c.get(f"/api/v1/files/{mp4}").json()["playable"] is False  # mpeg4 part 2: not for browsers
    broken = files["Broken.Film.2001.mkv"]["id"]
    r = c.get(f"/api/v1/files/{broken}/thumb")
    assert r.status_code == 404 and r.json()["detail"] == "No preview"


def test_thumbnail_cache_is_capped(tmp_path):
    from mediamaster import media

    d = media.thumbs_dir(tmp_path)
    for i in range(5):
        p = d / "ab" / f"{i}.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1000)
    assert media.evict(tmp_path, cap=2500) == 3
    assert len(list(d.rglob("*.jpg"))) == 2
