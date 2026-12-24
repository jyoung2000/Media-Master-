"""Share links (jShare built in): a link names the file by its identity, so it keeps working after
mediaMaster sorts, moves, renames or compresses the file."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg is not installed")


@pytest.fixture
def share_env(config_dir, monkeypatch):
    monkeypatch.setenv("MEDIAMASTER_SHARE_PORT", "0")  # no public listener; the public app is tested directly
    monkeypatch.setenv("MEDIAMASTER_SHARE_HWACCEL", "none")
    from mediamaster.config import get_settings

    get_settings.cache_clear()
    from mediamaster.share import config as share_config

    share_config.forget()
    yield config_dir


@pytest.fixture
def mm(share_env, client, admin):
    return client


@pytest.fixture
def pub(mm):
    from mediamaster.share.web import make_public_app

    with TestClient(make_public_app()) as c:
        yield c


def make_video(path: Path, seconds: int = 3, size: str = "320x240", crf: int = 30) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate=24",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-crf", str(crf), "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(path)],
        check=True,
    )
    return path


def add_row(path: Path) -> tuple[int, str]:
    """A media_file row for the file, as a scan makes it."""
    from mediamaster.db import new_session
    from mediamaster.models import MediaFile

    st = path.stat()
    with new_session() as db:
        m = MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video", dev=st.st_dev,
                      inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="discovered")
        db.add(m)
        db.commit()
        return m.id, m.uid


def move_row(file_id: int, new: Path) -> None:
    """What a sort/move/rename in mediaMaster does: the file moves and its row's path follows (same uid)."""
    from mediamaster.db import new_session
    from mediamaster.models import MediaFile

    with new_session() as db:
        m = db.get(MediaFile, file_id)
        new.parent.mkdir(parents=True, exist_ok=True)
        os.replace(m.path, new)
        m.path = str(new)
        db.commit()


def wait_status(mm: TestClient, token: str, want: str = "ready", timeout: float = 90) -> dict:
    t0 = time.time()
    s = None
    while time.time() - t0 < timeout:
        s = next(x for x in mm.get("/api/v1/shares").json()["shares"] if x["token"] == token)
        if s["status"] == want or (s["status"] == "error" and want != "error"):
            break
        time.sleep(0.3)
    assert s and s["status"] == want, s
    return s


# ---------------------------------------------------------------- no ffmpeg needed

def test_share_routes_need_sign_in(share_env, client):
    assert client.get("/api/v1/shares").status_code == 401
    assert client.post("/api/v1/shares", json={"file_id": 1}).status_code == 401
    assert client.put("/api/v1/shares-settings", json={"base_url": "https://x.example"}).status_code == 401


def test_public_address_setting(mm):
    r = mm.get("/api/v1/shares-settings").json()
    assert r["base_url"] == "" and r["public_url"].startswith("http://")
    assert mm.put("/api/v1/shares-settings", json={"base_url": "not a url"}).status_code == 400
    for bad in ("https://example.org?x=1", "https://host#x", "https://host:abc", "https://name@host"):
        assert mm.put("/api/v1/shares-settings", json={"base_url": bad}).status_code == 400
    r = mm.put("/api/v1/shares-settings", json={"base_url": "https://share.example.com/"}).json()
    assert r["base_url"] == "https://share.example.com" and r["https"] is True
    assert mm.get("/api/v1/shares").json()["public_url"] == "https://share.example.com"


def test_unknown_link_and_no_admin_routes_on_public_port(pub):
    r = pub.get("/s/nope")
    assert r.status_code == 404 and "Link not found" in r.text
    assert pub.get("/api/v1/shares").status_code == 404  # the admin API is never on the public port
    assert pub.get("/healthz").json() == {"ok": True}


def test_only_media_files_in_the_libraries(mm, tmp_path, data_folder):
    txt = data_folder / "notes.txt"
    data_folder.mkdir(parents=True, exist_ok=True)
    txt.write_text("x")
    assert mm.post("/api/v1/shares", json={"path": str(txt)}).status_code == 400
    outside = tmp_path / "elsewhere" / "movie.mp4"  # no libraries set up: only the data folder counts
    outside.parent.mkdir()
    outside.write_bytes(b"x")
    assert mm.post("/api/v1/shares", json={"path": str(outside)}).status_code == 403
    assert mm.post("/api/v1/shares", json={"file_id": 999999}).status_code == 404


# ---------------------------------------------------------------- the real engine

@needs_ffmpeg
def test_permanent_link_survives_sort_move_and_compress(mm, pub, tmp_path, data_folder):
    lib = data_folder
    src = make_video(lib / "incoming" / "Test.Movie.2001.1080p.mp4")
    (src.parent / "Test.Movie.2001.1080p.nfo").write_text(
        "<movie><title>Test Movie</title><year>2001</year><plot>A film made for a test.</plot>"
        "<rating>7.5</rating><genre>Drama</genre></movie>")
    fid, uid = add_row(src)

    r = mm.post("/api/v1/shares", json={"file_id": fid})
    assert r.status_code == 200, r.text
    s = r.json()
    token = s["token"]
    assert s["permanent"] is True and s["expires_at"] is None and s["file_uid"] == uid
    assert s["url"].endswith(f"/s/{token}")

    # asking again for the same file hands back the same link
    again = mm.post("/api/v1/shares", json={"file_id": fid}).json()
    assert again["token"] == token and again["reused"] is True

    s = wait_status(mm, token)
    assert s["mode"] == "direct"
    assert s["meta"]["matched"] and s["meta"]["title"] == "Test Movie (2001)"

    page = pub.get(f"/s/{token}", headers={"User-Agent": "Mozilla/5.0"})
    assert page.status_code == 200
    assert "<video" in page.text and "Test Movie" in page.text and "A film made for a test." in page.text
    bot = pub.get(f"/s/{token}", headers={"User-Agent": "Discordbot/2.0"}).text
    assert 'property="og:video"' in bot and 'property="og:image"' in bot and f"/c/{token}.jpg" in bot.split("</head>")[0]
    assert f"/c/{token}.jpg" in page.text
    assert pub.get(f"/c/{token}.jpg").status_code == 200
    assert 'application/json+oembed' in page.text and 'application/json+oembed' in bot
    assert "7.5/10" in bot.split("</head>")[0]
    direct = f"/v/{token}.mp4"
    stream = f"/play/{token}.mp4"
    assert s["discord_message"] == s["discord_url"] and s["discord_url"].endswith(direct)
    bot_headers = {"User-Agent": "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)"}
    card = pub.get(direct, headers=bot_headers)
    assert card.status_code == 200 and card.headers["content-type"].startswith("text/html")
    assert "no-store" in card.headers["cache-control"] and "User-Agent" in card.headers["vary"]
    assert pub.head(direct, headers=bot_headers).headers["content-type"].startswith("text/html")
    head = card.text.split("</head>")[0]
    assert f"/c/{token}.jpg" in head and f"/t/{token}.jpg" not in head
    assert "A film made for a test." not in head
    assert 'name="theme-color" content="#54eda1"' in head
    assert "7.5/10" in head and "Test Movie (2001)" in head and f"/oembed/{token}.json" in head
    assert f'property="og:url" content="{s["discord_url"]}"' in head
    assert f'property="og:video" content="{s["discord_url"].replace(direct, stream)}"' in head
    raw = pub.get(direct)
    assert raw.headers["content-type"] == "video/mp4" and "no-store" in raw.headers["cache-control"]
    assert pub.get(stream).content == raw.content
    track = pub.get(stream, headers=bot_headers)
    info = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=width,height",
                                    "-of", "csv=p=0", "-"], input=track.content)
    assert info.strip() == b"800,450"
    assert 'property="og:image:height" content="720"' in head
    assert 'property="og:video:width" content="800"' in head
    for form in (f"/s/{token}", f"/s/{token}?watch=42", direct, direct + "?watch=42"):
        body = pub.get(form, headers=bot_headers).text
        assert f"/c/{token}.jpg" in body and f"/play/{token}.mp4" in body
        assert (f"/play/{token}.mp4?watch=42" in body) == ("?watch" in form)
        assert 'property="og:video:height" content="450"' in body and "7.5/10" in body
    assert "/static/share.css?v=" in page.text
    assert f'poster="/c/{token}.jpg' in page.text and 'class="stage video-stage"' in page.text
    assert pub.head(stream, headers=bot_headers).headers["content-type"] == "video/mp4"
    for endpoint in (direct, stream):
        chunk = pub.get(endpoint, headers={**bot_headers, "Range": "bytes=-256"})
        assert chunk.status_code == 206 and chunk.content == raw.content[-256:]
    assert pub.head(f"/oembed/{token}.json").status_code == 200
    v = pub.get(f"/v/{token}.mp4", headers={"Range": "bytes=0-99"})
    assert v.status_code == 206 and len(v.content) == 100

    # 1. sorted and renamed into the library (the row keeps its uid, as mediaMaster's sort does)
    sorted_to = lib / "Movies" / "Test Movie (2001)" / "Test Movie (2001).mp4"
    move_row(fid, sorted_to)
    assert pub.get(f"/s/{token}", headers={"User-Agent": "Mozilla/5.0"}).status_code == 200
    assert pub.get(f"/v/{token}.mp4", headers={"Range": "bytes=0-9"}).status_code == 206
    s = next(x for x in mm.get("/api/v1/shares").json()["shares"] if x["token"] == token)
    assert s["src_path"] == str(sorted_to)

    # 2. compressed: a new, different file under the same uid. The link is prepared again and plays it.
    from mediamaster.db import new_session
    from mediamaster.models import MediaFile

    newer = make_video(tmp_path / "work" / "new.mkv", seconds=4, size="160x120", crf=40)
    os.replace(newer, sorted_to.with_suffix(".mkv"))
    sorted_to.unlink()
    with new_session() as db:
        m = db.get(MediaFile, fid)
        m.path = str(sorted_to.with_suffix(".mkv"))
        db.commit()
    page = pub.get(f"/s/{token}", headers={"User-Agent": "Mozilla/5.0"})
    assert page.status_code == 200  # "Getting this ready" while it is prepared again
    s = wait_status(mm, token)
    assert s["mode"] == "remux" and s["width"] == 160 and abs(s["duration"] - 4) < 0.6
    assert s["src_path"].endswith(".mkv")
    assert pub.get(f"/v/{token}.mp4", headers={"Range": "bytes=0-9"}).status_code == 206

    # 3. gone from the library for a while: a prepared copy (remux) keeps playing meanwhile
    hidden = tmp_path / "elsewhere.mkv"
    os.replace(s["src_path"], hidden)
    assert pub.get(f"/s/{token}", headers={"User-Agent": "Mozilla/5.0"}).status_code == 200
    assert pub.get(f"/v/{token}.mp4", headers={"Range": "bytes=0-9"}).status_code == 206
    os.replace(hidden, s["src_path"])

    # 4. deleted by the user: the link is gone
    assert mm.delete(f"/api/v1/shares/{token}").json() == {"ok": True}
    assert pub.get(stream, headers=bot_headers).status_code == 404
    assert pub.get(direct, headers=bot_headers).status_code == 404
    assert pub.get(f"/s/{token}").status_code == 404


@needs_ffmpeg
def test_direct_link_says_when_its_file_is_away_and_comes_back(mm, pub, tmp_path, data_folder):
    src = make_video(data_folder / "direct.mp4")
    fid, _ = add_row(src)
    token = mm.post("/api/v1/shares", json={"file_id": fid, "metadata": False}).json()["token"]
    assert wait_status(mm, token)["mode"] == "direct"
    hidden = tmp_path / "away.mp4"
    os.replace(src, hidden)
    page = pub.get(f"/s/{token}", headers={"User-Agent": "Mozilla/5.0"})
    assert page.status_code == 503 and "still works" in page.text
    assert pub.get(f"/v/{token}.mp4").status_code == 404
    os.replace(hidden, src)
    assert pub.get(f"/s/{token}", headers={"User-Agent": "Mozilla/5.0"}).status_code == 200
    wait_status(mm, token)
    assert pub.get(f"/v/{token}.mp4", headers={"Range": "bytes=0-9"}).status_code == 206


@needs_ffmpeg
def test_fingerprint_finds_a_file_whose_row_was_replaced(mm, pub, tmp_path, data_folder):
    """A file moved outside mediaMaster gets a new row (new uid) on the next scan: the link finds it by
    its fingerprint and adopts the new identity."""
    src = make_video(data_folder / "clip.mp4")
    fid, uid = add_row(src)
    token = mm.post("/api/v1/shares", json={"file_id": fid, "metadata": False}).json()["token"]
    wait_status(mm, token)

    from mediamaster.db import new_session
    from mediamaster.duplicates.hashing import fingerprint
    from mediamaster.models import MediaFile, utcnow

    moved = data_folder / "Other" / "clip.mp4"
    moved.parent.mkdir(parents=True)
    os.replace(src, moved)
    with new_session() as db:
        old = db.get(MediaFile, fid)
        old.path, old.gone_at = str(src) + ".gone", utcnow()
        st = moved.stat()
        db.add(MediaFile(path=str(moved), unit_path=str(moved), unit_kind="file", role="video", dev=st.st_dev,
                         inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="discovered",
                         fingerprint=fingerprint(moved)))
        db.commit()
        new_uid = db.query(MediaFile.uid).filter(MediaFile.path == str(moved)).scalar()
    assert pub.get(f"/s/{token}", headers={"User-Agent": "Mozilla/5.0"}).status_code == 200
    s = next(x for x in mm.get("/api/v1/shares").json()["shares"] if x["token"] == token)
    assert s["src_path"] == str(moved) and s["file_uid"] == new_uid != uid


@needs_ffmpeg
def test_timed_link_and_probe(mm, tmp_path, data_folder):
    src = make_video(data_folder / "a.mp4")
    fid, _ = add_row(src)
    p = mm.get(f"/api/v1/shares/probe?file_id={fid}").json()
    assert p["kind"] == "video" and p["width"] == 320 and len(p["audio"]) == 1
    s = mm.post("/api/v1/shares", json={"file_id": fid, "expires_hours": 2, "metadata": False}).json()
    assert s["permanent"] is False and s["expires_at"] > time.time()
    s2 = mm.post("/api/v1/shares", json={"file_id": fid, "expires_hours": 0, "metadata": False}).json()
    assert s2["token"] != s["token"] and s2["permanent"] is True  # a timed link is never handed back as permanent
    s3 = mm.patch(f"/api/v1/shares/{s['token']}", json={"expires_hours": 0}).json()
    assert s3["permanent"] is True


@needs_ffmpeg
def test_online_info_goes_through_the_source_scheduler(share_env, monkeypatch, tmp_path, data_folder):
    """TMDB lookups for a share use mediaMaster's scheduler (its pacing, cache and 429 pause), never
    a network call of their own; the poster is downloaded the same way."""
    import io

    import httpx
    import respx
    from PIL import Image

    monkeypatch.setenv("TMDB_API_KEY", "k" * 32)
    from mediamaster.config import get_settings

    get_settings.cache_clear()
    from mediamaster.share import config as share_config

    share_config.forget()
    buf = io.BytesIO()
    Image.new("RGB", (300, 450), (40, 90, 160)).save(buf, "JPEG")
    with respx.mock(assert_all_called=False) as net:
        net.get(url__regex=r"https://api\.themoviedb\.org/3/search/movie.*").mock(return_value=httpx.Response(
            200, json={"results": [{"id": 603, "title": "The Matrix", "release_date": "1999-03-31",
                                    "popularity": 80, "vote_count": 2000}]}))
        net.get(url__regex=r"https://api\.themoviedb\.org/3/movie/603.*").mock(return_value=httpx.Response(
            200, json={"id": 603, "title": "The Matrix", "release_date": "1999-03-31", "runtime": 136,
                       "overview": "A hacker learns what the Matrix is.", "genres": [{"name": "Action"}],
                       "vote_average": 8.2, "vote_count": 25000, "poster_path": "/p.jpg",
                       "external_ids": {"imdb_id": "tt0133093"}, "credits": {"cast": [], "crew": []},
                       "release_dates": {"results": []}}))
        img = net.get(url__regex=r"https://image\.tmdb\.org/.*").mock(
            return_value=httpx.Response(200, content=buf.getvalue(), headers={"content-type": "image/jpeg"}))
        from fastapi.testclient import TestClient as TC

        from mediamaster.app import create_app

        with TC(create_app()) as c:
            assert c.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"}).status_code == 201
            src = make_video(data_folder / "Movies" / "The Matrix (1999)" / "The.Matrix.1999.mp4")
            fid, _ = add_row(src)
            token = c.post("/api/v1/shares", json={"file_id": fid}).json()["token"]
            s = wait_status(c, token)
            assert s["meta"]["matched"], (s["meta"].get("errors"), s["meta"].get("sources"))
            assert s["meta"]["title"] == "The Matrix (1999)" and "8.2" in (s["meta"]["line"] or "")
            assert s["meta"]["poster"] and img.called
            from mediamaster.sources import get_scheduler

            assert get_scheduler().queue_now("tmdb").cache_misses >= 2  # the lookups went through the scheduler


@needs_ffmpeg
def test_pending_video_has_no_discord_link(mm, pub, data_folder, monkeypatch):
    from mediamaster.share import media

    monkeypatch.setattr(media, "enqueue", lambda token: None)
    fid, _ = add_row(make_video(data_folder / "pending.mp4"))
    share = mm.post("/api/v1/shares", json={"file_id": fid, "metadata": False}).json()
    assert share["status"] == "queued" and share["discord_url"] is share["discord_message"] is None
    page = pub.get(f"/s/{share['token']}", headers={"User-Agent": "Discordbot/2.0"})
    assert page.headers["cache-control"] == "no-store"
    assert 'property="og:video"' not in page.text


@needs_ffmpeg
def test_discord_full_video(mm, pub, data_folder, monkeypatch, caplog):
    from mediamaster.share import config, media

    monkeypatch.setattr(config, "PREVIEW_SECONDS", 1)
    monkeypatch.setattr(media, "PREVIEW_MAX_BYTES", 120000)
    src = make_video(data_folder / "full.mkv", seconds=12, crf=18)
    fid, _ = add_row(src)
    host = "https://share.example.com"
    assert mm.put("/api/v1/shares-settings", json={"base_url": host}).is_success
    token = mm.post("/api/v1/shares", json={"file_id": fid, "metadata": False}).json()["token"]
    path = f"/v/{token}.mp4"
    share = wait_status(mm, token)
    assert share["discord_url"] == share["discord_message"] == host + path
    watch = f"/s/{token}"
    assert pub.head(watch, headers={"User-Agent": "Mozilla/5.0"}).status_code == 200
    assert pub.head(f"/e/{token}").status_code == 200
    assert wait_status(mm, token)["views"] == share["views"]
    tag = f'property="og:video" content="{host}/play/{token}.mp4"'
    assert pub.head(path, headers={"User-Agent": "Discordbot/2.0"}).headers["content-type"] == "video/mp4"
    ua = "Mozilla/5.0 (compatible; Discordbot/2.0; +https://discordapp.com)"
    with caplog.at_level("INFO", logger="mediamaster.share"):
        page = pub.get(watch, headers={"User-Agent": ua}).text
    assert "Discordbot GET /s/{token} 200" in caplog.messages
    assert tag in page and "twitter:player" not in page
    for agent in ("Mozilla/5.0", ""):
        assert tag.replace("/play/", "/stream/") in pub.get(watch, headers={"User-Agent": agent}).text
    apple = {"User-Agent": "Applebot"}
    assert f"/p/{token}.mp4" in pub.get(watch, headers=apple).text
    retry = watch + "?discord=123"
    fresh = pub.get(retry, headers=apple).text
    assert tag in fresh and f'property="og:url" content="{host}{retry}"' in fresh
    assert "?discord=" not in pub.get(watch + "?discord=invalid", headers=apple).text
    head = pub.head(path)
    assert head.headers["content-type"] == "video/mp4"
    size = int(head.headers["content-length"])
    clip = pub.get(f"/p/{token}.mp4")
    assert clip.is_success and len(clip.content) < size
    tail = pub.get(path, headers={"Range": "bytes=-256"})
    assert tail.status_code == 206 and len(tail.content) == 256
    video = pub.get(path).content
    assert len(video) == size and video.endswith(tail.content)
    playback = f"/play/{token}.mp4"
    probe = pub.get(playback, headers={"User-Agent": ua})
    assert probe.content == video and "no-store" in probe.headers["cache-control"]
    assert pub.get(playback).content == video
    for agent in (ua, "Mozilla/5.0"):
        seek = pub.get(playback, headers={"User-Agent": agent, "Range": "bytes=-256"})
        assert seek.status_code == 206 and seek.content == tail.content
        assert seek.headers["content-range"].endswith(f"/{size}")
    duration = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                        "-of", "csv=p=0", "-"], input=video)
    assert abs(float(duration) - 12) < 0.5
    assert mm.delete(f"/api/v1/shares/{token}").is_success
    assert pub.get(path).status_code == 404
    assert pub.head(watch).status_code == 404
    assert pub.get(retry).status_code == 404


@needs_ffmpeg
def test_large_discord_share_is_full_length_across_all_link_types(mm, pub, data_folder, monkeypatch):
    from mediamaster.share import db, discord, media

    # Force both size thresholds with a real short fixture rather than a multi-GB upload.
    monkeypatch.setattr(discord, "MAX_BYTES", 850_000)
    monkeypatch.setattr(discord, "PROBE_THRESHOLD", 100_000)
    monkeypatch.setattr(media, "PREVIEW_MAX_BYTES", 500_000)
    data_folder.mkdir(parents=True, exist_ok=True)
    src = data_folder / "large.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=d=16:s=640x360:r=24",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "16", "-c:v", "libx264",
                    "-crf", "17", "-c:a", "aac", "-movflags", "+faststart", str(src)], check=True)
    fid, _ = add_row(src)
    token = mm.post("/api/v1/shares", json={"file_id": fid, "metadata": False}).json()["token"]
    share = wait_status(mm, token)
    assert share["size"] > discord.MAX_BYTES and share["discord_url"].endswith(f"/v/{token}.mp4")
    ua = {"User-Agent": "Discordbot/2.0"}
    stream = f"/play/{token}.mp4"
    for route in (f"/v/{token}.mp4", f"/s/{token}", f"/s/{token}?watch=123", f"/s/{token}?discord=456"):
        head = pub.get(route, headers=ua).text.split("</head>")[0]
        assert stream in head and f"/p/{token}.mp4" not in head
    assert f"/p/{token}.mp4" in pub.get(f"/s/{token}", headers={"User-Agent": "Applebot"}).text
    raw = pub.get(f"/v/{token}.mp4").content
    assert len(raw) == share["size"] and raw == pub.get(f"/stream/{token}.mp4").content
    inspection = pub.get(stream, headers=ua)
    playback = pub.get(stream)
    assert 0 < len(inspection.content) < len(playback.content) <= discord.MAX_BYTES
    for response in (inspection, playback):
        assert "no-store" in response.headers["cache-control"]
        duration = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                            "-of", "csv=p=0", "-"], input=response.content)
        assert abs(float(duration) - 16) < 0.5
    for agent in ("Mozilla/5.0", "Discordbot/2.0"):
        tail = pub.get(stream, headers={"User-Agent": agent, "Range": "bytes=-8192"})
        assert tail.status_code == 206 and tail.content == playback.content[-8192:]
    assert pub.head(stream).headers["content-length"] == str(len(playback.content))
    # Even if preparation fails, a previous eight-second clip cannot be advertised.
    discord.invalidate(token)
    assert not discord.available(db.get_live(token))
    assert pub.get(stream).status_code == 404
    assert 'property="og:video"' not in pub.get(f"/s/{token}", headers=ua).text
    assert pub.get(f"/v/{token}.mp4").content == raw
    assert mm.delete(f"/api/v1/shares/{token}").is_success
    assert pub.get(stream, headers=ua).status_code == 404


def test_discord_bitrate_budget_keeps_full_timeline(tmp_path):
    from mediamaster.share import discord, media

    for seconds in (1500, 5800, 8200):
        s = dict(kind="video", size=4_000_000_000, duration=seconds, width=1920, height=1080)
        for hardware in (True, False):
            args = discord._encode_args(s, tmp_path / "in.mp4", tmp_path / "out.mp4", hardware, 0.9)
            rate = sum(int(args[args.index(flag) + 1]) for flag in ("-b:v", "-b:a"))
            assert rate * seconds / 8 < discord.MAX_BYTES
            assert "-ss" not in args and "-t" not in args and "-fs" not in args
            assert ("h264_vaapi" if hardware else "libx264") in args
    s["duration"] = 0
    with pytest.raises(media.JobError, match="duration"):
        discord._encode_args(s, tmp_path / "in.mp4", tmp_path / "out.mp4", False, 0.9)


@needs_ffmpeg
def test_discord_failure_keeps_browser_and_cannot_publish_a_partial_file(mm, pub, data_folder, monkeypatch):
    from mediamaster.share import discord, media

    src = make_video(data_folder / "test.mp4", seconds=3)
    fid, _ = add_row(src)
    monkeypatch.setattr(discord, "MAX_BYTES", 1)
    share = mm.post("/api/v1/shares", json={"file_id": fid, "metadata": False}).json()
    token = share["token"]
    s = wait_status(mm, token)
    assert not s["discord_url"] and "browser" in s["discord_error"]
    assert not (media.cache_dir(token) / "discord.mp4").exists()
    assert pub.get(f"/v/{token}.mp4").content == src.read_bytes()
    assert pub.get(f"/play/{token}.mp4").status_code == 404
    assert mm.delete(f"/api/v1/shares/{token}").is_success
    assert token not in discord.failed
