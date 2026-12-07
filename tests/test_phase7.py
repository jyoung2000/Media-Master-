"""Phase 7: speech worker, queue and API (with a FAKE detector — the real detection test is
tests/test_speech_real.py), model download and unpacking, and opt-in NFO files.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from organize_util import all_plans, make_client, run, set_folders, setup_admin, say_so

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _wait(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


# --- off by default, nothing heavy imported ------------------------------------------------


def test_speech_saved_off_imports_nothing(client, admin):
    """Speech off: its engine and its packages are not imported by the app's requests. Modules that an
    earlier test in the same process imported are not counted (the check is order-independent, FB fix)."""
    assert client.put("/api/v1/speech", json={"enabled": False}).status_code == 200
    before = set(sys.modules)
    st = client.get("/api/v1/speech").json()
    assert st["enabled"] is False and st["state"] == "off"
    assert st["model"]["ready"] is False and st["model"]["download_bytes"] > 100_000_000
    assert "MB download" in st["model"]["size_text"]
    from mediamaster.config import get_settings

    assert not get_settings().models_dir.exists()  # nothing downloaded while off
    imported = set(sys.modules) - before
    assert not {"onnxruntime", "mediamaster.speech.engine"} & imported, sorted(imported)[:20]
    assert client.patch("/api/v1/settings", json={"nfo_write": False}).json()["nfo_write"] is False
    assert client.get("/api/v1/nfo").json() == {"enabled": False, "dry_run": True, "written": 0}


def test_speech_and_nfo_are_on_when_nothing_is_saved(client, admin):
    """No saved choice: both features are on (settings_store.DEFAULTS)."""
    assert client.get("/api/v1/settings").json()["nfo_write"] is True
    assert client.get("/api/v1/speech").json()["enabled"] is True
    assert client.get("/api/v1/nfo").json()["enabled"] is True


def test_speech_endpoints_need_login(client):
    for method, url in (("get", "/api/v1/speech"), ("put", "/api/v1/speech"),
                        ("post", "/api/v1/speech/model"), ("post", "/api/v1/speech/run"),
                        ("get", "/api/v1/nfo"), ("post", "/api/v1/nfo/run")):
        r = getattr(client, method)(url, **({"json": {"enabled": True}} if method == "put" else {}))
        assert r.status_code == 401, (url, r.status_code)


def test_speech_without_packages_says_so_and_downloads_nothing(client, admin, monkeypatch):
    from mediamaster.speech import worker as w

    monkeypatch.setattr(w, "packages_missing", lambda: ["onnxruntime"])
    r = client.put("/api/v1/speech", json={"enabled": True})
    assert r.status_code == 200
    assert _wait(lambda: client.get("/api/v1/speech").json()["state"] == "failed")
    st = client.get("/api/v1/speech").json()
    assert "not installed" in st["message"] and "onnxruntime" in st["message"]
    from mediamaster.config import get_settings

    assert not get_settings().models_dir.exists()
    assert client.put("/api/v1/speech", json={"enabled": "yes"}).status_code == 422


# --- model download and unpacking --------------------------------------------------------


def _tarball(tmp_path, members: dict[str, bytes]) -> Path:
    p = tmp_path / "m.tar.bz2"
    with tarfile.open(p, "w:bz2") as tf:
        for name, data in members.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return p


def _spec(archive: Path, members: dict[str, bytes]):
    from mediamaster.speech.model import ModelSpec

    sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
    return ModelSpec("test", "t", sha(archive.read_bytes()), archive.stat().st_size,
                     {k: (sha(v), len(v)) for k, v in members.items()})


def test_model_extract_checks_hashes_and_takes_only_named_members(tmp_path):
    from mediamaster.speech import model

    members = {"pkg/tiny-encoder.int8.onnx": b"E" * 1000, "pkg/tiny-decoder.int8.onnx": b"D" * 2000}
    archive = _tarball(tmp_path, {**members, "../evil.txt": b"x", "pkg/other.onnx": b"o"})
    spec = _spec(archive, members)
    out = tmp_path / "models"
    model.extract(archive, out, spec)
    assert model.is_ready(out, spec)
    assert sorted(os.listdir(out / "t")) == ["tiny-decoder.int8.onnx", "tiny-encoder.int8.onnx"]
    assert not (tmp_path / "evil.txt").exists() and not (out / "evil.txt").exists()
    # a different archive is refused before anything is written
    bad = _tarball(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path, members)
    spec_bad = spec.__class__("test", "t2", "0" * 64, 1, spec.members)
    with pytest.raises(ValueError, match="not the expected file"):
        model.extract(bad, out, spec_bad)
    assert not (out / "t2").exists()
    # a member whose bytes do not match its hash is refused and leaves nothing behind
    spec_member = spec.__class__("test", "t3", spec.archive_sha256, spec.archive_bytes,
                                 {k: ("1" * 64, n) for k, (_h, n) in spec.members.items()})
    with pytest.raises(ValueError, match="checksum"):
        model.extract(archive, out, spec_member)
    assert [p for p in (out / "t3").iterdir()] == []


def test_model_download_goes_through_the_scheduler(tmp_path):
    import asyncio

    from mediamaster.sources.catalogue import SOURCES
    from mediamaster.speech import model

    members = {"pkg/tiny-encoder.int8.onnx": b"E" * 10, "pkg/tiny-decoder.int8.onnx": b"D" * 20}
    archive = _tarball(tmp_path, members)
    spec = _spec(archive, members)
    calls = []

    class FakeScheduler:
        async def download(self, source, url, dest, **kw):
            calls.append((source, url, kw))
            shutil.copy(archive, dest)
            return {"status": 200, "bytes": archive.stat().st_size}

    out = tmp_path / "models"
    assert asyncio.run(model.ensure(FakeScheduler(), out, "https://example.invalid/m.tar.bz2", spec)) == "downloaded"
    assert calls[0][0] == "speechmodel" and calls[0][2]["max_bytes"] >= spec.archive_bytes
    assert not any((out / ".download").iterdir())  # the archive is removed after unpacking
    assert asyncio.run(model.ensure(FakeScheduler(), out, "x", spec)) == "ready" and len(calls) == 1
    sdef = SOURCES["speechmodel"]
    assert sdef.limits == ((1, 60.0),) and sdef.concurrency == 1 and not sdef.categories


def test_engine_helpers():
    from mediamaster.speech.engine import WHISPER_TO_639_3, window_starts

    assert window_starts(25.0) == [0.0] and window_starts(None) == [0.0]
    assert window_starts(3600.0) == [360.0, 1620.0, 2880.0]
    assert WHISPER_TO_639_3["de"] == "deu" and WHISPER_TO_639_3["jw"] == "jav"
    assert len(WHISPER_TO_639_3) == 99


# --- the worker with a fake detector ------------------------------------------------------


def _video(path: Path, tags: list[str | None], seconds: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
           f"color=c=black:s=64x36:r=5:d={seconds}"]
    for i, _t in enumerate(tags):
        cmd += ["-f", "lavfi", "-i", f"sine=f={300 + 100 * i}:d={seconds}"]
    cmd += ["-map", "0:v"] + sum((["-map", f"{i + 1}:a"] for i in range(len(tags))), [])
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest"]
    for i, t in enumerate(tags):
        if t is not None:
            cmd += [f"-metadata:s:a:{i}", f"language={t}"]
    subprocess.run(cmd + [str(path)], check=True)


class FakeDetector:
    engine = "fake"

    def __init__(self, answers: dict[str, tuple[str | None, float]]):
        self.answers = answers
        self.calls: list[tuple[str, int]] = []
        self.closed = 0

    def detect(self, path, track, duration):
        from mediamaster.speech.engine import Detection

        self.calls.append((Path(path).name, track))
        ans = self.answers[Path(path).name]
        if ans == "boom":
            raise RuntimeError("cannot decode")
        lang, conf = ans
        return Detection(lang, conf, conf, 0.0, 1, [(lang, conf)] if lang else [])

    def close(self):
        self.closed += 1


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg / ffprobe not installed")
def test_worker_detects_only_untagged_tracks_and_stores_them_as_detected(client, admin, tmp_path):
    c = client
    staging, lib = tmp_path / "staging", tmp_path / "lib"
    _video(staging / "Alpha (2001).mkv", [None])  # untagged → detected
    _video(staging / "Beta (2002).mkv", ["und", "eng"])  # und track 0 only
    _video(staging / "Gamma (2003).mkv", ["deu"])  # tagged: never looked at
    _video(staging / "Delta (2004).mkv", [None])  # low confidence → unsure
    _video(staging / "Epsilon (2005).mkv", [None])  # decoder fails → failed, worker goes on
    before = {p.name: p.read_bytes() for p in staging.iterdir()}
    body = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    assert c.post(f"/api/v1/watch-rules/{body['new_rule_id']}/scan?wait=true").status_code == 202
    fake = FakeDetector({"Alpha (2001).mkv": ("fra", 0.91), "Beta (2002).mkv": ("jpn", 0.8),
                         "Delta (2004).mkv": ("eng", 0.3), "Epsilon (2005).mkv": "boom"})
    worker = c.app.state.speech_worker
    worker._factory = lambda: fake
    r = c.put("/api/v1/speech", json={"enabled": True})
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert _wait(lambda: worker.processed >= 4 and worker.state == "idle"), worker.state
    assert sorted(fake.calls) == [("Alpha (2001).mkv", 0), ("Beta (2002).mkv", 0),
                                  ("Delta (2004).mkv", 0), ("Epsilon (2005).mkv", 0)]
    assert fake.closed >= 1  # unloaded when the queue is empty
    files = {Path(f["path"]).name: f["id"] for f in c.get("/api/v1/files?limit=50").json()["items"]}
    facts = lambda n: c.get(f"/api/v1/files/{files[n]}").json()["facts"]  # noqa: E731
    a = facts("Alpha (2001).mkv")
    assert a["audio"] == [] and a["audio_untagged"] == 1
    assert a["audio_detected"] == [{"track": 0, "status": "detected", "language": "fra", "confidence": 0.91}]
    b = facts("Beta (2002).mkv")
    assert b["audio"] == ["eng"] and [d["track"] for d in b["audio_detected"]] == [0]
    assert facts("Gamma (2003).mkv")["audio_detected"] == []
    d = facts("Delta (2004).mkv")["audio_detected"][0]
    assert d["status"] == "unsure" and d["language"] is None
    assert facts("Epsilon (2005).mkv")["audio_detected"][0]["status"] == "failed"
    st = c.get("/api/v1/speech").json()
    assert (st["detected"], st["unsure"], st["failed"], st["pending"]) == (2, 1, 1, 0)
    # the media files are never written
    assert {p.name: p.read_bytes() for p in staging.iterdir()} == before
    # done work is not repeated; a changed file is looked at again
    n = len(fake.calls)
    c.post("/api/v1/speech/run")
    time.sleep(0.5)
    assert len(fake.calls) == n
    alpha = staging / "Alpha (2001).mkv"
    os.utime(alpha, (time.time() - 500, time.time() - 500))
    assert c.post(f"/api/v1/watch-rules/{body['new_rule_id']}/scan?wait=true").status_code == 202
    c.post("/api/v1/speech/run")
    assert _wait(lambda: len(fake.calls) > n)
    assert fake.calls[n] == ("Alpha (2001).mkv", 0)
    # off: the worker does nothing
    c.put("/api/v1/speech", json={"enabled": False})
    assert _wait(lambda: c.get("/api/v1/speech").json()["state"] == "off")
    os.utime(alpha, (time.time() - 900, time.time() - 900))
    c.post(f"/api/v1/watch-rules/{body['new_rule_id']}/scan?wait=true")
    c.post("/api/v1/speech/run")
    time.sleep(0.5)
    assert fake.calls[-1] == ("Alpha (2001).mkv", 0) and len(fake.calls) == n + 1


def test_failed_model_download_is_not_retried_in_a_loop(client, admin, monkeypatch):
    from mediamaster.sources.base import NotReachable
    from mediamaster.speech import model as model_mod
    from mediamaster.speech import worker as w

    monkeypatch.setattr(w, "packages_missing", lambda: [])
    calls = []

    async def failing(*a, **k):
        calls.append(1)
        raise NotReachable("speechmodel", "Speech model download is not reachable from this server right now.")

    monkeypatch.setattr(model_mod, "ensure", failing)
    assert client.put("/api/v1/speech", json={"enabled": True}).status_code == 200
    assert _wait(lambda: client.get("/api/v1/speech").json()["state"] == "failed")
    msg = client.get("/api/v1/speech").json()["message"]
    assert "could not be downloaded" in msg and "tomorrow" in msg
    client.post("/api/v1/speech/run")
    time.sleep(0.3)
    assert len(calls) == 1  # no retry loop: a day later, or on request
    client.post("/api/v1/speech/model")
    assert _wait(lambda: len(calls) == 2)
    client.put("/api/v1/speech", json={"enabled": False})
    assert client.post("/api/v1/speech/model").status_code == 409


# --- NFO files ---------------------------------------------------------------------------


@pytest.fixture
def world(config_dir, monkeypatch):
    c, _w = make_client(monkeypatch)
    with c:
        setup_admin(c)
        yield c


def _sort(c, tmp_path, names: list[str], *, apply_ids=None) -> tuple[Path, dict]:
    staging, lib = tmp_path / "staging", tmp_path / "lib"
    for n in names:
        p = staging / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(os.urandom(2048))
    set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    rid = c.get("/api/v1/libraries").json()["new_rule_id"]
    assert c.post(f"/api/v1/watch-rules/{rid}/scan?wait=true").status_code == 202
    run(c)
    plans = {Path(p["src"]).name: p for p in all_plans(c)}
    return lib, plans


def _apply(c, ids):
    r = say_so(c, "/api/v1/plans/apply", json={"file_ids": ids})
    assert r.status_code == 200, r.text
    return r.json()


def test_nfo_saved_off_writes_nothing(world, tmp_path):
    lib, plans = _sort(world, tmp_path, ["Godzilla.1954.1080p.mkv"])
    world.patch("/api/v1/settings", json={"dry_run": False, "nfo_write": False})
    assert _apply(world, [plans["Godzilla.1954.1080p.mkv"]["file_id"]])["applied"] == 1
    assert not list(lib.rglob("*.nfo"))


def test_nfo_on_by_default_writes_with_no_saved_choice(world, tmp_path):
    lib, plans = _sort(world, tmp_path, ["Godzilla.1954.1080p.mkv"])
    assert world.get("/api/v1/settings").json()["nfo_write"] is True
    world.patch("/api/v1/settings", json={"dry_run": False})
    assert _apply(world, [plans["Godzilla.1954.1080p.mkv"]["file_id"]])["nfo_written"] == 1
    assert len(list(lib.rglob("*.nfo"))) == 1


def test_nfo_movie_and_episode_written_journaled_and_undone(world, tmp_path):
    c = world
    lib, plans = _sort(c, tmp_path, ["Godzilla.1954.1080p.mkv", "Real.Show.S01E01.720p.WEB.x264-FIX.mkv",
                                     "Real.Show.S01E02.720p.WEB.x264-FIX.mkv"])
    assert c.patch("/api/v1/settings", json={"nfo_write": True, "dry_run": False}).json()["nfo_write"]
    ids = [plans[n]["file_id"] for n in plans]
    res = _apply(c, ids)
    assert res["applied"] == 3 and res["nfo_written"] == 4  # 2 episodes + tvshow + movie
    movie_dst = Path(plans["Godzilla.1954.1080p.mkv"]["dst"])
    movie_nfo = movie_dst.with_suffix(".nfo")
    text = movie_nfo.read_text(encoding="utf-8")
    assert text.startswith('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>')
    import xml.etree.ElementTree as ET

    root = ET.fromstring(text.split("\n", 1)[1])
    assert root.tag == "movie" and root.findtext("title") == "Godzilla" and root.findtext("year") == "1954"
    ids_ = root.findall("uniqueid")
    assert [u.get("default") for u in ids_].count("true") == 1
    assert next(u for u in ids_ if u.get("default") == "true").get("type") == "tmdb"
    ep_dst = Path(plans["Real.Show.S01E01.720p.WEB.x264-FIX.mkv"]["dst"])
    ep = ET.fromstring(ep_dst.with_suffix(".nfo").read_text().split("\n", 1)[1])
    assert ep.tag == "episodedetails" and ep.findtext("season") == "1" and ep.findtext("episode") == "1"
    show_nfo = lib / "TV" / ep_dst.relative_to(lib / "TV").parts[0] / "tvshow.nfo"
    show = ET.fromstring(show_nfo.read_text().split("\n", 1)[1])
    assert show.tag == "tvshow" and show.findtext("title") == "Real Show"
    j = [x for x in c.get("/api/v1/journal?limit=100").json()["items"] if x["op"] == "nfo"]
    assert len(j) == 4 and all(x["status"] == "done" for x in j)
    assert c.get("/api/v1/nfo").json()["written"] == 4
    # Undo of episode 1: its NFO goes, tvshow.nfo stays (episode 2 is still there)
    e1 = plans["Real.Show.S01E01.720p.WEB.x264-FIX.mkv"]["file_id"]
    assert say_so(c, f"/api/v1/files/{e1}/undo").status_code == 200
    assert not ep_dst.exists() and not ep_dst.with_suffix(".nfo").exists() and show_nfo.exists()
    e2 = plans["Real.Show.S01E02.720p.WEB.x264-FIX.mkv"]["file_id"]
    assert say_so(c, f"/api/v1/files/{e2}/undo").status_code == 200
    assert not show_nfo.exists()
    # an NFO the user edited is kept on Undo
    movie_nfo.write_text(text + "<!-- my notes -->\n", encoding="utf-8")
    m = plans["Godzilla.1954.1080p.mkv"]["file_id"]
    assert say_so(c, f"/api/v1/files/{m}/undo").status_code == 200
    assert not movie_dst.exists() and movie_nfo.exists()
    kept = [x for x in c.get("/api/v1/journal?limit=100").json()["items"]
            if x["op"] == "nfo" and x["dst"] == str(movie_nfo)]
    assert kept and kept[0]["status"] == "kept"


def test_nfo_never_overwrites_and_preview_writes_nothing(world, tmp_path):
    c = world
    lib, plans = _sort(c, tmp_path, ["Godzilla.1954.1080p.mkv"])
    fid = plans["Godzilla.1954.1080p.mkv"]["file_id"]
    dst = Path(plans["Godzilla.1954.1080p.mkv"]["dst"])
    c.patch("/api/v1/settings", json={"nfo_write": True})  # preview mode still on
    assert _apply(c, [fid])["nfo_written"] == 0  # "Sort this file" in preview: no NFO
    assert dst.exists() and not dst.with_suffix(".nfo").exists()
    r = c.post("/api/v1/nfo/run").json()
    assert r["dry_run"] is True and r["written"] == 0 and r["would_write"] == 1
    assert r["paths"] == [str(dst.with_suffix(".nfo"))] and not dst.with_suffix(".nfo").exists()
    # someone else's NFO is there: never replaced
    foreign = dst.with_suffix(".nfo")
    foreign.write_text("<movie><title>Mine</title></movie>")
    c.patch("/api/v1/settings", json={"dry_run": False})
    r = c.post("/api/v1/nfo/run").json()
    assert r["written"] == 0 and r["left_alone"] == 1 and "left alone" in r["notes"][0]
    assert foreign.read_text() == "<movie><title>Mine</title></movie>"
    foreign.unlink()
    r = c.post("/api/v1/nfo/run").json()
    assert r["written"] == 1 and "Written by mediaMaster" in foreign.read_text()
    # written later, it still belongs to the file's sort: Undo removes it
    assert say_so(c, f"/api/v1/files/{fid}/undo").status_code == 200
    assert not foreign.exists() and not dst.exists()


def test_executor_nfo_removal_guards(tmp_path):
    from mediamaster.duplicates.executor import RemovalRefused, remove_own_nfo
    from mediamaster.organize.nfo import MARKER

    p = tmp_path / "a.nfo"
    p.write_text(MARKER + "\n<movie/>")
    st = p.stat()
    with pytest.raises(RemovalRefused, match="outside"):
        remove_own_nfo(p, st.st_size, st.st_mtime, [tmp_path / "other"], MARKER)
    q = tmp_path / "b.nfo"
    q.write_text("<movie/>")
    with pytest.raises(RemovalRefused, match="not written by this app"):
        remove_own_nfo(q, q.stat().st_size, q.stat().st_mtime, [tmp_path], MARKER)
    v = tmp_path / "c.mkv"
    v.write_text(MARKER)
    with pytest.raises(RemovalRefused, match="not an NFO"):
        remove_own_nfo(v, v.stat().st_size, v.stat().st_mtime, [tmp_path], MARKER)
    remove_own_nfo(p, st.st_size, st.st_mtime, [tmp_path], MARKER)
    assert not p.exists()


def test_unique_ids_have_exactly_one_default():
    from types import SimpleNamespace

    from mediamaster.organize.nfo import unique_ids

    i = SimpleNamespace(source="tmdb", ext_id="movie/603",
                        external_ids=json.dumps({"tmdb": "603", "imdb": "tt0133093", "wikidata": "Q1"}))
    assert unique_ids(i) == [("tmdb", "603", True), ("imdb", "tt0133093", False)]
    a = SimpleNamespace(source="local", ext_id="tvdb/81189", external_ids=json.dumps({"anidb": "69"}))
    assert unique_ids(a) == [("tvdb", "81189", True), ("anidb", "69", False)]
    o = SimpleNamespace(source="omdb", ext_id="imdb/tt1285016", external_ids="{}")
    assert unique_ids(o) == [("imdb", "tt1285016", True)]
