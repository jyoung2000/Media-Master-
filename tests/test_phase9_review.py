"""Phase 9 fix pass: the independent review of the Compress backend (seven defects) and the
suspicions found real. Each test failed on the code before its fix, for the reason named.

The rule behind defects 1 and 2 (and the recovery's unclear branch): an original leaves
quarantine for good only when the compressed file that replaces it is provably in place
(its `swap_in` row done, the file there unchanged since the swap) and the job is done. Until
then it stays in quarantine and History can restore it."""

from __future__ import annotations

import errno
import os
import subprocess
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import compress_util as cu
from compress_util import FFMPEG, sha


@pytest.fixture
def lib(client, admin, tmp_path):
    return cu.library(client, tmp_path)


# --- helpers -------------------------------------------------------------------------------


def _rows(jid: int) -> list[tuple[str, str]]:
    return [(r.op, r.status) for r in cu.journal(unit=jid)]


def _qpath(jid: int) -> Path:
    return Path(next(r.dst for r in cu.journal(unit=jid) if r.op == "quarantine"))


def _nightly(days: float = 8) -> dict:
    from mediamaster.db import new_session
    from mediamaster.maintenance import nightly
    from mediamaster.models import utcnow

    with new_session() as db:
        return nightly(db, now=utcnow() + timedelta(days=days))


def _optimize_one(client, src: Path) -> dict:
    cu.preview_off(client)
    cu.scan(client, "image")
    r = cu.compress(client, [cu.cand(client, src.name, "image")["id"]], kind="image")
    assert r.status_code == 200, r.text
    return r.json()["jobs"][0]


def _done_image(client, lib, name: str = "poster.png") -> tuple[Path, str, dict]:
    src = cu.png_with_text(lib["movie"] / "S" / name, size=96)
    digest = sha(src)
    j = _optimize_one(client, src)
    assert j["status"] == "done", j
    return src, digest, j


def _restore_file(client, j: dict):
    return client.post(f"/api/v1/history/ops/{j['op_id']}/revert")


def _ff(*args: str) -> None:
    cp = subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-v", "error", "-y", *args],
                        capture_output=True, text=True, check=False)
    assert cp.returncode == 0, cp.stderr


def _app() -> TestClient:
    from mediamaster.app import create_app

    return TestClient(create_app())


def _first(tmp_path):
    c = _app()
    c.__enter__()
    r = c.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 201, r.text
    return c, cu.library(c, tmp_path)


def _restart(c) -> TestClient:
    """Stop the app and start a new one on the same config dir (startup recovery runs)."""
    c.__exit__(None, None, None)
    n = _app()
    n.__enter__()
    r = n.post("/api/v1/auth/login", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 204, r.text
    return n


class Crash(BaseException):
    """Stands in for a kill: no `except Exception` catches it."""


# --- defect 1: an error after the original went to quarantine ---------------------------------


def test_io_error_on_the_new_file_leaves_the_original_at_its_path(client, lib, monkeypatch):
    """Before: the .part's fingerprint ran after the original's rename; its EIO deleted the
    verified .part ("could not start") and left nothing at the path; the nightly purge then
    deleted the original."""
    from mediamaster.compress import PART_SUFFIX
    from mediamaster.duplicates import hashing

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    digest = sha(src)
    real = hashing.fingerprint

    def eio_on_part(p, *a, **k):
        if str(p).endswith(PART_SUFFIX):
            raise OSError(errno.EIO, "Input/output error", str(p))
        return real(p, *a, **k)

    monkeypatch.setattr(hashing, "fingerprint", eio_on_part)
    j = _optimize_one(client, src)
    monkeypatch.setattr(hashing, "fingerprint", real)
    assert j["status"] == "failed", j
    assert src.exists() and sha(src) == digest, "the original must still be at its path"
    assert not list(src.parent.glob("*" + PART_SUFFIX))
    assert ("quarantine", "done") not in _rows(j["id"])
    _nightly()
    assert src.exists() and sha(src) == digest


def test_unexpected_error_after_the_original_moved_puts_it_back(client, lib, monkeypatch):
    """Any error after the first rename is settled from the disk at once: here the second
    rename raises something that is not an OSError. Before: the job stayed `swapping`, the
    path stayed empty while the queue went on, and the nightly purge took the original."""
    from mediamaster.compress import swap

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    digest = sha(src)
    real = swap.rename_noreplace
    calls = []

    def second_fails(a, b):
        calls.append((a, b))
        if len(calls) == 2:
            raise RuntimeError("the disk went away for a moment")
        return real(a, b)

    monkeypatch.setattr(swap, "rename_noreplace", second_fails)
    j = _optimize_one(client, src)
    monkeypatch.setattr(swap, "rename_noreplace", real)
    assert j["status"] == "failed", j
    assert "put back" in j["error"], j["error"]
    assert src.exists() and sha(src) == digest
    assert ("rollback", "done") in _rows(j["id"]) and ("quarantine", "rolled_back") in _rows(j["id"])
    _nightly()
    assert src.exists() and sha(src) == digest


# --- defect 2: the purge takes only originals whose compressed file is in place --------------


def test_database_error_between_the_renames_puts_the_original_back(client, lib, monkeypatch):
    """Before: "database is locked" between the renames left the job `swapping`, the path
    empty while the queue went on, and the nightly purge deleted the original."""
    from sqlalchemy.exc import OperationalError

    from mediamaster import history

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    other = cu.png_with_text(lib["movie"] / "T" / "other.png", size=96, seed=7)
    digest = sha(src)
    real = history.Change.journal
    hits = []

    def locked(self, fid, op, *a, **k):
        if op == "swap_in" and "poster" in a[0] and not hits:
            hits.append(1)
            raise OperationalError("UPDATE", {}, Exception("database is locked"))
        return real(self, fid, op, *a, **k)

    monkeypatch.setattr(history.Change, "journal", locked)
    cu.preview_off(client)
    cu.scan(client, "image")
    ids = [cu.cand(client, n, "image")["id"] for n in ("poster.png", "other.png")]
    jobs = {j["name"]: j for j in cu.compress(client, ids, kind="image").json()["jobs"]}
    monkeypatch.setattr(history.Change, "journal", real)
    assert jobs["poster.png"]["status"] == "failed", jobs["poster.png"]
    assert jobs["other.png"]["status"] == "done"
    assert src.exists() and sha(src) == digest
    out = _nightly()
    assert out["compress"]["deleted"] == 1  # other.png's original only
    assert src.exists() and sha(src) == digest and other.exists()


def test_failed_swap_whose_rollback_fails_keeps_the_original(client, lib, monkeypatch):
    """Same name: something raced in at the path, so step 2 and the rollback both fail. The
    original stays in quarantine; before, the nightly purge deleted it."""
    from mediamaster.compress import swap

    src = cu.png_with_text(lib["movie"] / "S" / "cover.png", size=96)
    digest = sha(src)
    real = swap.rename_noreplace
    calls = []

    def racing(a, b):
        real(a, b)
        calls.append(1)
        if len(calls) == 1:  # the original just went to quarantine
            src.write_bytes(b"raced in")

    monkeypatch.setattr(swap, "rename_noreplace", racing)
    j = _optimize_one(client, src)
    monkeypatch.setattr(swap, "rename_noreplace", real)
    assert j["status"] == "failed"
    q = _qpath(j["id"])
    assert sha(q) == digest
    _nightly()
    assert q.exists() and sha(q) == digest, "the original was purged"
    assert cu.job(client, j["id"])["original"] == "quarantined"
    src.unlink()  # the user moves the intruder away; then History restores the original
    r = _restore_file(client, j)
    assert r.status_code == 200 and r.json()["restored"] == 1, r.text
    assert sha(src) == digest


def test_failed_restore_keeps_the_original_and_says_so(client, lib, monkeypatch):
    """A Restore whose second step fails after the compressed file was removed. Before: the
    job still said done (original "quarantined") and the nightly purge deleted the original."""
    from mediamaster.duplicates import executor

    src, digest, j = _done_image(client, lib)
    real = executor.remove_compressed_output

    def then_something_appears(*a, **k):
        real(*a, **k)
        src.write_bytes(b"another program wrote here")

    monkeypatch.setattr(executor, "remove_compressed_output", then_something_appears)
    r = client.post(f"/api/v1/history/{j['change_id']}/revert")
    monkeypatch.setattr(executor, "remove_compressed_output", real)
    assert r.status_code == 200 and r.json()["refused"], r.text
    q = _qpath(j["id"])
    _nightly()
    assert q.exists() and sha(q) == digest, "the original was purged"
    now = cu.job(client, j["id"])
    assert now["status"] != "done" and now["original"] == "quarantined", now
    assert "quarantine" in (now["error"] or "")
    status = client.get("/api/v1/compress/status").json()
    assert status["totals"]["image"]["reclaimable_files"] == 0  # it can't be purged
    src.unlink()
    r = _restore_file(client, j)
    assert r.status_code == 200 and r.json()["restored"] == 1, r.text
    assert sha(src) == digest and cu.job(client, j["id"])["status"] == "restored"


def test_kill_during_restore_keeps_the_original_restorable(config_dir, tmp_path, monkeypatch):
    """mediaMaster killed in a Restore after the compressed file was removed, before the
    original went back. Before: after the restart the job said done and the nightly purge
    deleted the original (nothing at the path, nothing in quarantine)."""
    from mediamaster.db import new_session
    from mediamaster.models import JournalOp
    from mediamaster.organize import apply

    c, lib = _first(tmp_path)
    try:
        src, digest, j = _done_image(c, lib)
        real = apply.rename_noreplace

        def killed(a, b):
            if str(b) == str(src):
                raise Crash()
            return real(a, b)

        monkeypatch.setattr(apply, "rename_noreplace", killed)
        with new_session() as db:
            ops = list(db.scalars(select(JournalOp).where(JournalOp.unit == j["id"], JournalOp.status == "done")))
            with pytest.raises(Crash):
                apply.revert_ops(db, ops, kind="restore", title="Restore")
        monkeypatch.setattr(apply, "rename_noreplace", real)
        c = _restart(c)
        assert not src.exists()
        q = _qpath(j["id"])
        _nightly()
        assert q.exists() and sha(q) == digest, "the original was purged"
        now = cu.job(c, j["id"])
        assert now["status"] != "done" and now["original"] == "quarantined", now
        r = _restore_file(c, j)
        assert r.status_code == 200 and r.json()["restored"] == 1, r.text
        assert sha(src) == digest and cu.job(c, j["id"])["status"] == "restored"
    finally:
        c.__exit__(None, None, None)


def test_unclear_swap_at_startup_keeps_the_original_restorable(config_dir, tmp_path):
    """The startup recovery's unclear branch: a job left `swapping` with its .part still
    there and a foreign file at the path. Before: the quarantine row was left to Phase 8,
    which called it failed (so History could not restore it) or left it done (so the purge
    deleted it)."""
    from mediamaster.db import new_session
    from mediamaster.models import ChangeSet, CompressJob, JournalOp

    c, lib = _first(tmp_path)
    try:
        src, digest, j = _done_image(c, lib)
        with new_session() as db:
            job = db.get(CompressJob, j["id"])
            q, s = list(db.scalars(select(JournalOp).where(JournalOp.unit == job.id).order_by(JournalOp.id)))
            os.rename(s.dst, s.src)  # the new file back to its .part name
            Path(s.dst).write_bytes(b"something else took the name")
            q.status = s.status = "pending"
            job.status, job.part_path = "swapping", s.src
            cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == job.batch))
            cs.status, cs.finished_at = "running", None
            db.commit()
        c = _restart(c)
        q = _qpath(j["id"])
        _nightly()
        assert q.exists() and sha(q) == digest
        now = cu.job(c, j["id"])
        assert now["status"] == "failed" and now["original"] == "quarantined", now
        assert ("quarantine", "done") in _rows(j["id"])
        src.unlink()
        r = _restore_file(c, j)
        assert r.status_code == 200 and r.json()["restored"] == 1, r.text
        assert sha(src) == digest
    finally:
        c.__exit__(None, None, None)


def test_purge_now_keeps_an_original_whose_compressed_file_is_gone_or_changed(client, lib):
    """Purge now (and the nightly purge) delete an original only while the compressed file is
    there unchanged. Before: the original went, though nothing replaced it."""
    srcs = [cu.png_with_text(lib["movie"] / f"I{i}" / "poster.png", size=96, seed=i) for i in range(3)]
    digests = [sha(p) for p in srcs]
    cu.preview_off(client)
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    jobs = cu.compress(client, [by_path[str(p)] for p in srcs], kind="image").json()["jobs"]
    assert [j["status"] for j in jobs] == ["done"] * 3
    srcs[0].unlink()  # the user deleted the compressed file
    srcs[1].write_bytes(srcs[1].read_bytes() + b"edited")  # another program changed it
    p = client.post("/api/v1/compress/purge", json={}, params={"preview": True}).json()
    will = {op["src"]: (op["will"], op["reason"]) for op in p["ops"]}
    assert will[str(_qpath(jobs[0]["id"]))][0] == "refused" and will[str(_qpath(jobs[1]["id"]))][0] == "refused"
    assert will[str(_qpath(jobs[2]["id"]))] == ("ok", None)
    assert "compressed file" in will[str(_qpath(jobs[0]["id"]))][1]
    r = client.post("/api/v1/compress/purge", json={}, params={"preview": False, "preview_token": p["preview_token"]})
    assert r.status_code == 200 and r.json()["deleted"] == 1, r.text
    for j, d in zip(jobs[:2], digests[:2]):
        assert sha(_qpath(j["id"])) == d
        assert ("quarantine", "done") in _rows(j["id"])  # still restorable, not "kept"
    assert not _qpath(jobs[2]["id"]).exists()
    _nightly()
    assert all(_qpath(j["id"]).exists() for j in jobs[:2])
    r = _restore_file(client, jobs[0])
    assert r.status_code == 200 and r.json()["restored"] == 1, r.text
    assert sha(srcs[0]) == digests[0]


def test_purge_follows_the_compressed_file_when_mediamaster_moved_it(client, lib):
    """A later sort that moved the compressed file does not strand the original forever: the
    purge follows the move rows and checks the file at its new place."""
    import uuid

    from mediamaster.db import new_session
    from mediamaster.history import Change

    src, digest, j = _done_image(client, lib)
    dst = src.parent.parent / "Moved" / src.name
    dst.parent.mkdir()
    with new_session() as db:
        ch = Change(db, uuid.uuid4().hex, "sort")
        st = src.stat()
        m = ch.journal(None, "move", str(src), str(dst), st.st_size, st.st_mtime)
        os.rename(src, dst)
        m.status = "done"
        db.commit()
        ch.finish()
    out = _nightly()
    assert out["compress"]["deleted"] == 1 and not _qpath(j["id"]).exists()


# --- defect 3: streams the encode would drop ---------------------------------------------------


def _cover_mp4(folder: Path, work: Path) -> Path:
    from PIL import Image

    work.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (200, 200), (200, 30, 30)).save(work / "cover.png")
    plain = work / "plain.mp4"
    _ff("-f", "lavfi", "-t", "2", "-i", cu.VIDEO, "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
        *cu.H264, "-c:a", "aac", "-t", "2", str(plain))
    folder.mkdir(parents=True, exist_ok=True)
    src = folder / "With Cover (2020).mp4"
    _ff("-i", str(plain), "-i", str(work / "cover.png"), "-map", "0", "-map", "1", "-c", "copy", "-c:v:1", "png",
        "-disposition:v:1", "attached_pic", str(src))
    cu.age(src)
    return src


def test_cover_art_and_a_second_video_track_are_left_alone(client, lib, tmp_path):
    """Before: MP4 cover art, a Matroska cover image and a second video track were dropped by
    the encode (it maps 0:V:0 only) and the job still ended done."""
    from PIL import Image

    cover = _cover_mp4(lib["movie"] / "Cover", tmp_path / "w")
    angles = lib["movie"] / "Angles" / "Two Angles (2020).mkv"
    angles.parent.mkdir()
    _ff("-f", "lavfi", "-t", "2", "-i", cu.VIDEO, "-f", "lavfi", "-t", "2", "-i", "testsrc2=s=320x240:r=24",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2",
        "-map", "0:v", "-map", "1:v", "-map", "2:a", *cu.H264, "-c:a", "ac3", "-t", "2", str(angles))
    cu.check_whole(angles, 2, 48)
    cu.age(angles)
    Image.new("RGB", (64, 64), (0, 90, 200)).save(tmp_path / "w" / "cover.jpg")
    attached = lib["movie"] / "Attached" / "Cover Inside (2021).mkv"
    attached.parent.mkdir()
    _ff("-f", "lavfi", "-t", "2", "-i", cu.VIDEO, *cu.H264, "-attach", str(tmp_path / "w" / "cover.jpg"),
        "-metadata:s:t", "mimetype=image/jpeg", "-metadata:s:t", "filename=cover.jpg", "-t", "2", str(attached))
    cu.age(attached)
    cu.preview_off(client)
    cu.scan(client)
    for p in (cover, angles, attached):
        c = cu.cand(client, p.name)
        assert c["state"] == "skipped" and c["reason_code"] == "extra_video", c
        assert "cover" in c["reason"] and "video track" in c["reason"]
    r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cu.cand(client, cover.name)["id"]]})
    assert r.status_code == 409


def test_verification_counts_every_video_stream():
    """Defense in depth (a file scanned before this rule): a dropped cover or second video
    stream fails the check."""
    import json

    from mediamaster.compress import verify

    v = {"codec_type": "video", "codec_name": "h264", "disposition": {"attached_pic": 0}}
    pic = {"codec_type": "video", "codec_name": "png", "disposition": {"attached_pic": 1}}
    a = {"codec_type": "audio", "codec_name": "aac", "channels": 2, "disposition": {"default": 1}}
    src = {"streams": [v, pic, a], "format": {"duration": "2.0"}, "chapters": []}
    out = {"streams": [dict(v, codec_name="hevc"), a], "format": {"duration": "2.0"}, "chapters": []}

    def run(argv, timeout):
        if "-count_packets" in argv:
            return 0, b"48\n"
        if "streamhash" in argv:
            return 0, b"same\n"
        return 0, json.dumps(out).encode()

    res = verify.verify_video("ffmpeg", "ffprobe", "s.mp4", "p.part", src_info=src, codec="hevc", verify_hashes=True,
                              min_saving=10, src_bytes=1000, out_bytes=100, run=run)
    assert res is not None and res[0] == "failed" and "cover" in res[1], res


# --- defect 4: a video with no audio and no subtitles ----------------------------------------------


def test_video_without_audio_or_subtitles_is_compressed(client, lib):
    """Before: the stream hash of `-map 0:a? -map 0:s?` matching nothing hashed the video, so
    every such file failed with "The copied audio or subtitles are not bit-identical"."""
    folder = lib["movie"] / "Silent"
    folder.mkdir()
    src = folder / "Silent Film (1925).mkv"
    _ff("-f", "lavfi", "-t", "2", "-i", cu.VIDEO, *cu.H264, "-t", "2", str(src))
    cu.check_whole(src, 2, 48)
    cu.age(src)
    digest = sha(src)
    cu.preview_off(client)
    cu.scan(client)
    j = cu.compress(client, [cu.cand(client, src.name)["id"]]).json()["jobs"][0]
    assert j["status"] == "done", j
    assert [s["codec_name"] for s in cu.streams(src)] == ["hevc"]
    assert sha(_qpath(j["id"])) == digest


# --- defect 5: upper-case extensions ----------------------------------------------------------------


def test_upper_case_extensions_keep_their_name(client, lib, compress_media):
    """Before: IMG_0001.JPG became IMG_0001.jpg (and Movie.MKV would become Movie.mkv) while
    the candidate and the preview said the name stays."""
    jpg = cu.jpeg_with_exif(lib["movie"] / "Photos" / "IMG_0001.JPG")
    mkv = compress_media.copy("mkv2", lib["movie"] / "Up", "Upper Case (2020).MKV")
    avi = compress_media.copy("avi", lib["movie"] / "Old", "Old Film (1999).AVI") \
        if not compress_media.missing("avi") else None
    cu.preview_off(client)
    cu.scan(client)
    c = cu.cand(client, jpg.name, "image")
    assert c["out_name"] == "IMG_0001.JPG" and c["container_changes"] is False
    cv = cu.cand(client, mkv.name)
    assert cv["out_name"] == mkv.name and cv["container_changes"] is False
    if avi is not None:
        ca = cu.cand(client, avi.name)
        assert ca["out_name"] == "Old Film (1999).mkv" and ca["container_changes"] is True
    p = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [c["id"]]}, params={"preview": True})
    assert p.json()["ops"][0]["dst"] == str(jpg) and p.json()["container_changes"] == 0
    j = cu.compress(client, [c["id"]], kind="image").json()["jobs"][0]
    assert j["status"] == "done" and j["out_path"] == str(jpg)
    assert sorted(x.name for x in jpg.parent.iterdir()) == ["IMG_0001.JPG"]
    jv = cu.compress(client, [cv["id"]]).json()["jobs"][0]
    assert jv["status"] == "done" and jv["out_path"] == str(mkv), jv
    assert sorted(x.name for x in mkv.parent.iterdir()) == [mkv.name]
    assert cu.cand(client, mkv.name)["out_name"] == mkv.name
    r = _restore_file(client, jv)
    assert r.status_code == 200 and r.json()["restored"] == 1
    assert sorted(x.name for x in mkv.parent.iterdir()) == [mkv.name]
    assert cu.cand(client, mkv.name)["out_name"] == mkv.name


# --- defect 6: one file, one active job ------------------------------------------------------------


def test_two_requests_for_one_file_make_one_job(client, lib, monkeypatch):
    """Before: two requests that both passed the "Already in the queue" check made two queued
    jobs for one file."""
    from mediamaster.compress import swap
    from mediamaster.compress.service import get_service
    from mediamaster.db import new_session
    from mediamaster.models import CompressJob

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    cu.preview_off(client)
    cu.scan(client, "image")
    cid = cu.cand(client, src.name, "image")["id"]
    get_service().pause("image")
    barrier = threading.Barrier(2, timeout=20)
    real = swap.create_jobs

    def both_checked_first(*a, **k):
        barrier.wait()
        return real(*a, **k)

    monkeypatch.setattr(swap, "create_jobs", both_checked_first)
    res = []
    ts = [threading.Thread(target=lambda: res.append(client.post(
        "/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [cid]}))) for _ in range(2)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    with new_session() as db:
        active = list(db.scalars(select(CompressJob.id).where(CompressJob.candidate_id == cid,
                                                             CompressJob.status == "queued")))
    assert len(active) == 1, active
    codes = sorted(r.status_code for r in res)
    assert codes == [200, 409], [(r.status_code, r.json()) for r in res]
    refused = next(r for r in res if r.status_code == 409).json()
    assert refused["refused"][0]["reason"] == "Already in the queue."


# --- defect 7: the preview token covers preset and codec ----------------------------------------------


def test_preview_token_covers_preset_and_codec(client, lib, compress_media):
    """Before: a preview made for `transparent` queued the file as `smaller`."""
    from mediamaster.compress.service import get_service
    from mediamaster.db import new_session
    from mediamaster.models import CompressJob

    src = compress_media.copy("mkv2", lib["movie"] / "P")
    cu.scan(client)  # preview mode is on (the default)
    cid = cu.cand(client, src.name)["id"]
    get_service().pause("video")
    p = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cid], "preset": "transparent"})
    tok = p.json()["preview_token"]
    bad = client.post(f"/api/v1/compress/jobs?preview=false&preview_token={tok}",
                      json={"kind": "video", "candidate_ids": [cid], "preset": "smaller"})
    assert bad.status_code == 409 and "changed since the preview" in bad.json()["detail"], bad.text
    bad = client.post(f"/api/v1/compress/jobs?preview=false&preview_token={tok}",
                      json={"kind": "video", "candidate_ids": [cid], "preset": "transparent", "codec": "av1"})
    assert bad.status_code == 409
    ok = client.post(f"/api/v1/compress/jobs?preview=false&preview_token={tok}",
                     json={"kind": "video", "candidate_ids": [cid], "preset": "transparent"})
    assert ok.status_code == 200 and ok.json()["queued"] == 1, ok.text
    with new_session() as db:
        assert db.scalar(select(CompressJob.preset)) == "transparent"


# --- suspicion: a source rewritten during the job with its size and mtime put back -------------------


def test_source_rewritten_in_place_during_the_job_is_not_swapped(client, lib, monkeypatch):
    """Before: a rewrite that kept the size and put the mtime back went unnoticed: the
    user's edited file went to quarantine and the compressed old content replaced it."""
    from mediamaster.compress import images

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    real = images.verify
    edited = {}

    def rewrite_during(data, out, ext):
        st = src.stat()
        b = bytearray(src.read_bytes())
        mid = len(b) // 2
        b[mid:mid + 8] = bytes(x ^ 0xFF for x in b[mid:mid + 8])
        src.write_bytes(bytes(b))
        os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns))
        edited["sha"] = sha(src)
        return real(data, out, ext)

    monkeypatch.setattr(images, "verify", rewrite_during)
    j = _optimize_one(client, src)
    monkeypatch.setattr(images, "verify", real)
    assert j["status"] == "skipped" and "changed" in j["error"], j
    assert sha(src) == edited["sha"]
    assert all(op != "quarantine" for op, _s in _rows(j["id"]))


# --- suspicion: preview mode switched on while files are queued ---------------------------------------


def test_preview_mode_switched_on_holds_the_queue(client, lib, monkeypatch):
    """COMPRESS_PROMPT §5.7, the safer reading: while preview mode is on, a queued file starts
    and is swapped only with the user's say-so (the preview's Apply, or Resume for what is
    already queued). The queue says why it waits. Before: files queued with preview mode off
    kept running after it was switched on."""
    from mediamaster.compress.service import get_service

    srcs = [cu.png_with_text(lib["movie"] / f"I{i}" / "poster.png", size=96, seed=i) for i in range(3)]
    digests = [sha(p) for p in srcs]
    cu.preview_off(client)
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    client.patch("/api/v1/settings", json={"compress_window": {"always": False, "start": "00:00", "end": "00:01"}})
    svc = get_service()
    from datetime import datetime

    monkeypatch.setattr(svc, "clock", lambda: datetime(2026, 1, 1, 12, 0))  # the window is closed
    r = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [by_path[str(p)] for p in srcs[:2]]})
    held = r.json()["job_ids"]
    assert len(held) == 2
    assert client.patch("/api/v1/settings", json={"dry_run": True}).status_code == 200
    client.patch("/api/v1/settings", json={"compress_window": {"always": True, "start": "01:00", "end": "06:00"}})
    svc.kick("image")
    q = cu.wait_for(lambda: (lambda s: s if s["paused_reason"] == "preview" else None)(
        client.get("/api/v1/compress/status").json()["queues"]["image"]), 20)
    assert q["state"] == "paused" and q["queued"] == 2
    assert "Preview mode is on" in q["words"] and "Resume" in q["words"]
    assert [cu.job(client, i)["status"] for i in held] == ["queued", "queued"]
    assert [sha(p) for p in srcs[:2]] == digests[:2]
    # An apply from the preview dialog runs its own file only.
    r = cu.compress(client, [by_path[str(srcs[2])]], kind="image")
    assert r.json()["jobs"][0]["status"] == "done", r.json()
    assert [cu.job(client, i)["status"] for i in held] == ["queued", "queued"]
    # The words follow what still waits.
    client.post("/api/v1/compress/cancel", json={"kind": "image", "job_ids": [held[0]]})
    cu.wait_for(lambda: "1 queued file waits" in (client.get("/api/v1/compress/status").json()
                                                   ["queues"]["image"]["words"] or ""), 20)
    # Resume is the say-so for what is already queued.
    client.post("/api/v1/compress/resume", json={"kind": "image"})
    cu.wait_for(lambda: cu.job(client, held[1])["status"] == "done", 30)
    assert cu.job(client, held[0])["status"] == "cancelled" and sha(srcs[0]) == digests[0]


def test_preview_hold_ends_when_the_waiting_files_are_cancelled(client, lib):
    from mediamaster.compress.service import get_service

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    cu.preview_off(client)
    cu.scan(client, "image")
    get_service().pause("image")
    jid = client.post("/api/v1/compress/jobs", json={"kind": "image",
                                                     "candidate_ids": [cu.cand(client, src.name, "image")["id"]]}).json()["job_ids"][0]
    client.patch("/api/v1/settings", json={"dry_run": True})
    q = get_service().queues["image"]
    q.paused = None  # as if the user's pause had not been there: the preview hold takes over
    get_service().kick("image")
    cu.wait_for(lambda: client.get("/api/v1/compress/status").json()["queues"]["image"]["paused_reason"] == "preview", 20)
    client.post("/api/v1/compress/cancel", json={"kind": "image"})
    st = cu.wait_for(lambda: (lambda s: s if s["paused_reason"] is None else None)(
        client.get("/api/v1/compress/status").json()["queues"]["image"]), 20)
    assert st["state"] == "idle" and st["words"] is None and cu.job(client, jid)["status"] == "cancelled"


def test_preview_mode_switched_on_during_a_job_stops_its_swap(client, lib, monkeypatch):
    """A file queued with preview mode off whose check ends after preview mode was switched
    on is not swapped: it goes back to the queue, its .part removed, the original untouched."""
    from mediamaster.compress import PART_SUFFIX, images
    from mediamaster.db import new_session
    from mediamaster.settings_store import set_setting

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    digest = sha(src)
    real = images.verify

    def preview_on_meanwhile(data, out, ext):
        with new_session() as db:
            set_setting(db, "dry_run", True)
            db.commit()
        return real(data, out, ext)

    monkeypatch.setattr(images, "verify", preview_on_meanwhile)
    j = _optimize_one(client, src)
    monkeypatch.setattr(images, "verify", real)
    assert j["status"] == "queued", j
    assert sha(src) == digest and not list(src.parent.glob("*" + PART_SUFFIX))
    assert _rows(j["id"]) == []
    q = client.get("/api/v1/compress/status").json()["queues"]["image"]
    assert q["paused_reason"] == "preview"
    client.post("/api/v1/compress/resume", json={"kind": "image"})
    cu.wait_for(lambda: cu.job(client, j["id"])["status"] == "done", 30)


# --- part B: fixtures are whole on every ffmpeg ---------------------------------------------------


def test_fixtures_are_whole(compress_media):
    """Every video fixture this ffmpeg can build has the packets and length it was meant to
    have (ffmpeg 4.4 cut the subtitle fixtures short with -shortest)."""
    built = 0
    for name in cu.FIXTURES:
        if compress_media.missing(name):
            continue
        p = compress_media.path(name)
        d, frames = cu.FIXTURE_LENGTH.get(name, (2, 48))
        assert cu.packets(p) == frames, name
        assert abs(float(cu.ffprobe(p)["format"]["duration"]) - d) < 0.2, name
        built += 1
    assert built >= 8
