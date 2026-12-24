import subprocess
import time

from mediamaster.share import card, media, tracks
from test_share import add_row, mm, needs_ffmpeg, pub, share_env, wait_status  # noqa: F401


def test_quality_backing_preserves_scene_and_softens_edges():
    from PIL import Image, ImageDraw

    scene = Image.new("RGB", (320, 120), (200, 140, 80))
    card._quality_badge(ImageDraw.Draw(scene), "1080p", 56, 26)
    darkened = scene.getpixel((65, 54))
    assert all(abs(a - b) <= 1 for a, b in zip(darkened, (110, 77, 44)))
    assert darkened[0] < scene.getpixel((56, 54))[0] < 200
    assert scene.getpixel((50, 54)) == (200, 140, 80)


def test_quality_above_poster_leaves_title_row_alone(tmp_path):
    from PIL import Image, ImageChops

    Image.new("RGB", (400, 600), "#de5045").save(tmp_path / "meta_poster.jpg")
    meta = {"type": "movie", "title": "Example", "year": 2026}
    card.render(meta, tmp_path, None, "#54eda1")
    with Image.open(tmp_path / "card.jpg") as before:
        row = before.crop((480, 0, 1280, 144))
    card.render(dict(meta, quality_label="1080p"), tmp_path, None, "#54eda1")
    with Image.open(tmp_path / "card.jpg") as after:
        # White type with no colored border, independent of the movie accent.
        badge = after.crop((56, 26, 195, 82))
        assert badge.convert("L").getextrema()[1] > 220
        assert max(badge.getpixel((1, 28))) < 25
        assert max(badge.getpixel((54, 1))) < 25
        assert after.getpixel((120, 108))[0] > 180
        assert not ImageChops.difference(row, after.crop((480, 0, 1280, 144))).getbbox()


def test_watch_language_and_cuts():
    es = dict(index=0, tags={"language": "spa"}, disposition={"default": 1})
    commentary = dict(index=1, tags={"language": "eng", "title": "Commentary"})
    en = dict(index=2, tags={"language": "en-US"})
    assert media.pick([es, commentary, en], None) == en
    assert media.pick([es, commentary, en], 0) == es
    assert card.resolution(1920, 832) == "832p"
    text = "WEBVTT\n\n00:01.000 --> 00:04.000\nfirst\n\n00:05.000 --> 00:06.000\nhidden\n\n00:08.000 --> 00:10.000\nlast\n"
    cue = tracks.retime(text, 0, 6, [(4, 7)])
    assert "hidden" not in cue and "00:00:05.000 --> 00:00:06.000" in cue
    assert "first" not in tracks.retime(text, 5, 2, [])


@needs_ffmpeg
def test_real_watch_choices_and_expiry(mm, pub, data_folder):
    src = data_folder / "Languages.mkv"
    src.parent.mkdir(exist_ok=True)
    sub = src.with_suffix(".eng.srt")
    sub.write_text("1\n00:00:00,100 --> 00:00:02,300\nEnglish cue\n")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=d=3:s=960x540:r=24",
                    "-f", "lavfi", "-i", "anullsrc=d=3", "-i", str(sub),
                    "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:s",
                    "-c:v", "libx264", "-c:a", "aac", "-c:s", "srt",
                    "-metadata:s:a:0", "language=spa", "-metadata:s:a:1", "language=eng",
                    "-metadata:s:s:0", "language=fra", str(src)], check=True)
    fid, _ = add_row(src)
    token = mm.post("/api/v1/shares", json={"file_id": fid, "metadata": False}).json()["token"]
    wait_status(mm, token)
    assert 'id="quality"' in pub.get("/s/" + token).text
    url = f"/watch/{token}/main/"
    for _ in range(100):
        data = pub.get(url + "options").json()
        if not data["pending"]:
            break
        time.sleep(.2)
    assert {x["id"] for x in data["choices"]} == {"full", "saver"}, data
    assert str(data_folder) not in str(data)
    assert [a["lang"] for a in data["tracks"]["audio"]] == ["en", "spa"]
    assert [c["lang"] for c in data["tracks"]["subs"]] == ["fra", "en"]
    assert "English cue" in pub.get(url + "side-0.vtt").text
    for path in [url + "audio-1.mp4", url + "quality/saver"]:
        r = pub.get(path, headers={"Range": "bytes=100-119"})
        assert r.status_code == 206 and len(r.content) == 20
        assert "no-store" in r.headers["cache-control"]
    assert pub.get(url + "tracks.json").status_code == 404
    assert pub.get(url + "quality/preview").status_code == 404
    mm.delete("/api/v1/shares/" + token)
    assert pub.get(url + "side-0.vtt").status_code == 404
    assert pub.get(url + "quality/saver").status_code == 404
