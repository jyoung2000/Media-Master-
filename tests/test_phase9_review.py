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
    """A Restore whose second step fails after the compressed file left its place (and cannot
    go back: something took the name). Before: the job still said done (original
    "quarantined") and the nightly purge deleted the original. (Second review: the compressed
    file is now set aside by `apply._swap_out` and removed last, so the fault is injected
    there instead of in `executor.remove_compressed_output`.)"""
    from mediamaster.organize import apply

    src, digest, j = _done_image(client, lib)
    real = apply._swap_out

    def then_something_appears(*a, **k):
        real(*a, **k)
        src.write_bytes(b"another program wrote here")

    monkeypatch.setattr(apply, "_swap_out", then_something_appears)
    r = client.post(f"/api/v1/history/{j['change_id']}/revert")
    monkeypatch.setattr(apply, "_swap_out", real)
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


def _advance_purge_clock(monkeypatch):
    """Exercise replacement and race checks as cleanup becomes due while restore is open."""
    from mediamaster.compress import swap
    from mediamaster.models import utcnow

    monkeypatch.setattr(swap, "utcnow", lambda: utcnow() + timedelta(days=8))


def test_purge_now_keeps_an_original_whose_compressed_file_is_gone_or_changed(client, lib, monkeypatch):
    """Purge now (and the nightly purge) delete an original only while the compressed file is
    there unchanged. Before: the original went, though nothing replaced it."""
    srcs = [cu.png_with_text(lib["movie"] / f"I{i}" / "poster.png", size=96, seed=i) for i in range(3)]
    digests = [sha(p) for p in srcs]
    cu.preview_off(client)
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    jobs = cu.compress(client, [by_path[str(p)] for p in srcs], kind="image").json()["jobs"]
    assert [j["status"] for j in jobs] == ["done"] * 3
    _advance_purge_clock(monkeypatch)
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


# === second review (A1 to A5, two suspicions, B1 to B3) ==========================================
#
# The invariant behind A1, checked after every interleaving below: a user's original leaves
# quarantine for good only when the compressed file that replaces it is provably in place and
# its job is done, and at every instant the original is at its path or restorable.


def _original_safe(client, src: Path, digest: str, j: dict) -> str:
    """After both actions ended: the original is at its path, or whole in quarantine and
    History restores it. Returns where it was."""
    if src.exists() and sha(src) == digest:
        return "at its path"
    q = _qpath(j["id"])
    assert q.exists() and sha(q) == digest, "the original is neither at its path nor in quarantine"
    r = _restore_file(client, j)
    assert r.status_code == 200 and r.json()["restored"] == 1, r.text
    assert sha(src) == digest
    return "restored from quarantine"


def _files_with(base: Path, digest: str) -> list[Path]:
    return [p for p in base.rglob("*") if p.is_file() and not p.is_symlink() and sha(p) == digest]


@pytest.mark.parametrize("purge", ["now", "nightly"])
def test_a_purge_that_checked_first_cannot_delete_during_a_restore(client, lib, monkeypatch, purge):
    """A1, order 1. The purge checks that the compressed file is in place, then the Restore takes
    the compressed file out of its place, then the purge would delete the original. Before: both
    files were lost (nothing made the two wait for each other)."""
    from mediamaster.compress import swap
    from mediamaster.duplicates import executor
    from mediamaster.organize import apply

    src, digest, j = _done_image(client, lib)
    new = sha(src)
    _advance_purge_clock(monkeypatch)
    checked, restore_mid, deleted = threading.Event(), threading.Event(), threading.Event()
    real_rp, real_so, real_pq = swap.replacement_problem, apply._swap_out, executor.purge_quarantined
    first: list = []

    def rp(db, q):  # the purge's first look, then the thread is descheduled
        why = real_rp(db, q)
        if not first:
            first.append(why)
            checked.set()
            restore_mid.wait(10)
        return why

    def so(*a, **k):  # the Restore, right after the compressed file left its place
        real_so(*a, **k)
        restore_mid.set()
        deleted.wait(1.5)  # the purge deletes now, unless something makes it wait

    def pq(*a, **k):
        try:
            return real_pq(*a, **k)
        finally:
            deleted.set()

    monkeypatch.setattr(swap, "replacement_problem", rp)
    monkeypatch.setattr(apply, "_swap_out", so)
    monkeypatch.setattr(executor, "purge_quarantined", pq)
    out: dict = {}
    if purge == "now":
        tp = threading.Thread(target=lambda: out.__setitem__("purge", client.post(
            "/api/v1/compress/purge", json={"job_ids": [j["id"]]}, params={"preview": False})))
    else:
        tp = threading.Thread(target=lambda: out.__setitem__("purge", _nightly()))
    tr = threading.Thread(target=lambda: out.__setitem__("restore", _restore_file(client, j)))
    tp.start()
    assert checked.wait(20) and first == [None]
    tr.start()
    tp.join(60)
    tr.join(60)
    assert not tp.is_alive() and not tr.is_alive()
    assert _original_safe(client, src, digest, j) == "at its path"
    assert out["restore"].status_code == 200 and out["restore"].json()["restored"] == 1, out["restore"].text
    assert cu.job(client, j["id"])["status"] == "restored"
    assert not _files_with(lib["lib"], new), "the compressed file was left behind"


def test_a_restore_that_started_first_keeps_the_purge_out(client, lib, monkeypatch):
    """A1, order 2: the Restore goes first and is paused right after the compressed file left
    its place; Purge now runs to its end in that pause; then the Restore goes on."""
    from mediamaster.organize import apply

    src, digest, j = _done_image(client, lib)
    new = sha(src)
    mid, purged = threading.Event(), threading.Event()
    real_so = apply._swap_out

    def so(*a, **k):
        real_so(*a, **k)
        mid.set()
        purged.wait(3)

    monkeypatch.setattr(apply, "_swap_out", so)
    out: dict = {}
    tr = threading.Thread(target=lambda: out.__setitem__("restore", _restore_file(client, j)))
    tr.start()
    assert mid.wait(20)
    out["purge"] = client.post("/api/v1/compress/purge", json={"job_ids": [j["id"]]}, params={"preview": False})
    purged.set()
    tr.join(60)
    assert out["purge"].status_code in (200, 409) and (out["purge"].status_code == 409
                                                        or out["purge"].json()["deleted"] == 0), out["purge"].text
    assert _original_safe(client, src, digest, j) == "at its path"
    assert cu.job(client, j["id"])["status"] == "restored"
    assert not _files_with(lib["lib"], new), "the compressed file was left behind"


def test_restore_keeps_the_compressed_file_until_the_original_is_back(client, lib, monkeypatch):
    """A1: the Restore moves the compressed file aside and removes it last. Before: it was
    deleted first, so a failure before the original's rename left one copy fewer."""
    from mediamaster.organize import apply

    src, digest, j = _done_image(client, lib)
    new = sha(src)
    real = apply.rename_noreplace
    seen: list = []

    def watch(a, b):
        if str(b) == str(src) and str(a) == str(_qpath(j["id"])):  # the original's way back
            seen.append(bool(_files_with(lib["lib"], new)))
        return real(a, b)

    monkeypatch.setattr(apply, "rename_noreplace", watch)
    r = _restore_file(client, j)
    assert r.status_code == 200 and r.json()["restored"] == 1, r.text
    assert seen == [True], "the compressed file was gone before the original was back"
    assert sha(src) == digest and not _files_with(lib["lib"], new)
    ops = [o["op"] for o in client.get(f"/api/v1/history/{r.json()['change_id']}").json()["ops"]]
    assert ops[:3] == ["aside", "restore", "swap_out"], ops


def test_two_restores_of_one_file_at_once_leave_true_rows(client, lib, monkeypatch):
    """Suspicion 1, reproduced: a second Restore of the same file while the first is in the
    middle. Before: the first one's failure path set the quarantine row back to done although
    the original was at its path (History then offered a Restore that could only fail)."""
    from mediamaster.organize import apply

    src, digest, j = _done_image(client, lib)
    new = sha(src)
    mid, second = threading.Event(), threading.Event()
    real_so = apply._swap_out
    calls: list = []

    def so(*a, **k):
        calls.append(1)
        real_so(*a, **k)
        if len(calls) == 1:
            mid.set()
            second.wait(1.5)

    monkeypatch.setattr(apply, "_swap_out", so)
    out: dict = {}

    def run(key):
        out[key] = _restore_file(client, j)
        if key == "b":
            second.set()

    t1 = threading.Thread(target=run, args=("a",))
    t1.start()
    assert mid.wait(20)
    t2 = threading.Thread(target=run, args=("b",))
    t2.start()
    t1.join(60)
    t2.join(60)
    assert sha(src) == digest
    rows = _rows(j["id"])
    assert ("quarantine", "undone") in rows and ("quarantine", "done") not in rows, rows
    assert ("swap_in", "done") not in rows, rows
    assert cu.job(client, j["id"])["status"] == "restored"
    restored = sorted(r.json().get("restored", 0) for r in out.values())
    assert restored == [0, 1], [(r.status_code, r.json()) for r in out.values()]
    assert not _files_with(lib["lib"], new)
    ch = client.get(f"/api/v1/history/{j['change_id']}").json()
    assert ch["revertible"] is False


def test_resume_with_preview_mode_off_is_no_say_so_for_later(client, lib, monkeypatch):
    """A2. Files queued with preview mode off, Pause and Resume, then preview mode on. Before:
    Resume had approved them, approvals never expired, and they were swapped in preview mode.
    Also an approval given in preview mode ends when preview mode is switched off and on."""
    from datetime import datetime

    from mediamaster.compress.service import get_service

    srcs = [cu.png_with_text(lib["movie"] / f"I{i}" / "poster.png", size=96, seed=i) for i in range(3)]
    digests = [sha(p) for p in srcs]
    cu.preview_off(client)
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    svc = get_service()
    client.patch("/api/v1/settings", json={"compress_window": {"always": False, "start": "00:00", "end": "00:01"}})
    monkeypatch.setattr(svc, "clock", lambda: datetime(2026, 1, 1, 12, 0))  # the window is closed: they wait
    held = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [
        by_path[str(p)] for p in srcs[:2]]}).json()["job_ids"]
    client.post("/api/v1/compress/pause", json={"kind": "image"})
    client.post("/api/v1/compress/resume", json={"kind": "image"})  # preview mode still off
    assert client.patch("/api/v1/settings", json={"dry_run": True}).status_code == 200
    # Applied from the preview with preview mode on (a say-so), then preview mode off and on.
    p = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [by_path[str(srcs[2])]]}).json()
    held += client.post(f"/api/v1/compress/jobs?preview=false&preview_token={p['preview_token']}",
                        json={"kind": "image", "candidate_ids": [by_path[str(srcs[2])]]}).json()["job_ids"]
    client.patch("/api/v1/settings", json={"dry_run": False})
    client.patch("/api/v1/settings", json={"dry_run": True})
    client.patch("/api/v1/settings", json={"compress_window": {"always": True, "start": "01:00", "end": "06:00"}})
    svc.kick("image")

    def settled():
        q = client.get("/api/v1/compress/status").json()["queues"]["image"]
        if q["paused_reason"] == "preview":
            return q
        return all(cu.job(client, i)["status"] not in ("queued", "running", "verifying", "swapping") for i in held)

    q = cu.wait_for(settled, 20)
    assert [cu.job(client, i)["status"] for i in held] == ["queued"] * 3
    assert [sha(p) for p in srcs] == digests
    assert isinstance(q, dict) and q["queued"] == 3 and "Preview mode is on" in q["words"]


def test_a_finished_rollback_is_put_back_after_a_retried_error(client, lib, monkeypatch):
    """A3, in process: an unexpected error between the swap's renames; settling puts the
    original back, but the database fails before the rows are written, and the retry runs.
    Before: the retry called it unclear and left the quarantine row done (Restore refused)."""
    from mediamaster.compress import swap

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    digest = sha(src)
    real = swap.rename_noreplace
    calls: list = []

    def flaky(a, b):
        calls.append(1)
        if len(calls) == 2:  # step 2 of the swap
            raise RuntimeError("I/O stall")
        if len(calls) == 3:  # settle's rollback: the rename runs, then the database fails
            real(a, b)
            raise RuntimeError("database is locked")
        return real(a, b)

    monkeypatch.setattr(swap, "rename_noreplace", flaky)
    j = _optimize_one(client, src)
    monkeypatch.setattr(swap, "rename_noreplace", real)
    assert j["status"] == "failed" and "put back" in (j["error"] or ""), j
    assert sha(src) == digest and not _qpath(j["id"]).exists()
    rows = _rows(j["id"])
    assert ("quarantine", "rolled_back") in rows and ("rollback", "done") in rows, rows
    assert cu.job(client, j["id"])["original"] is None
    assert cu.cand(client, src.name, "image")["state"] == "ready"


def test_a_finished_rollback_is_put_back_after_two_restarts(client, lib, monkeypatch):
    """A3, at startup: killed between the swap's renames; the first restart is killed again in
    settle's rollback, right after the original went back. Before: the second restart called it
    unclear, the job said 'Check the file and its original in quarantine' and Restore answered
    409, although the original was at its path."""
    from mediamaster.compress import swap
    from mediamaster.compress.service import get_service
    from mediamaster.db import new_session
    from mediamaster.models import ChangeSet, CompressJob, JournalOp

    src, digest, j = _done_image(client, lib)
    get_service().pause("image")  # a requeued job waits
    with new_session() as db:  # a kill between step 1 and step 2: the new file still its .part
        job = db.get(CompressJob, j["id"])
        q, s = list(db.scalars(select(JournalOp).where(JournalOp.unit == job.id).order_by(JournalOp.id)))
        os.rename(s.dst, s.src)
        s.status = "pending"
        job.status, job.part_path = "swapping", s.src
        cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == job.batch))
        cs.status, cs.finished_at = "running", None
        db.commit()
        part = s.src
    real = swap.rename_noreplace

    def killed_after(a, b):
        real(a, b)
        raise Crash()

    monkeypatch.setattr(swap, "rename_noreplace", killed_after)
    with pytest.raises(Crash):
        _startup()
    monkeypatch.setattr(swap, "rename_noreplace", real)
    assert sha(src) == digest  # the rename ran, its rows did not
    _startup()
    now = cu.job(client, j["id"])
    assert now["status"] == "queued" and now["original"] is None, now
    rows = _rows(j["id"])
    assert ("quarantine", "rolled_back") in rows and ("rollback", "done") in rows, rows
    assert sha(src) == digest and not Path(part).exists()


def _startup() -> None:
    """The app's startup order (app.py): compress recover, Phase 8 recovery, compress reconcile."""
    from mediamaster.compress.service import reconcile, recover
    from mediamaster.db import new_session
    from mediamaster.history import recover_interrupted

    with new_session() as db:
        recover(db)
        recover_interrupted(db)
        reconcile(db)


def test_an_unclear_swap_frees_its_candidate(client, lib, monkeypatch):
    """A4: an in-process unclear swap (an error between the renames and another file at the
    path). Before: the candidate stayed 'running' and could not be queued until a scan."""
    from mediamaster.compress import swap

    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=96)
    real = swap.rename_noreplace
    calls: list = []

    def second(a, b):
        calls.append(1)
        if len(calls) == 2:
            src.write_bytes(b"a sync tool wrote here")
            raise RuntimeError("I/O stall")
        return real(a, b)

    monkeypatch.setattr(swap, "rename_noreplace", second)
    j = _optimize_one(client, src)
    monkeypatch.setattr(swap, "rename_noreplace", real)
    assert j["status"] == "failed" and cu.job(client, j["id"])["original"] == "quarantined", j
    c = cu.cand(client, src.name, "image")
    assert c["state"] not in ("running", "queued"), c
    r = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [c["id"]]}, params={"preview": True})
    assert "not ready" not in json_dumps(r.json()), r.text


def json_dumps(x) -> str:
    import json

    return json.dumps(x)


def test_a_restore_killed_after_the_originals_rename_is_finished_at_startup(client, lib, monkeypatch):
    """A5: mediaMaster killed in a Restore right after the original went back, before the rows
    followed. Before: the job stayed done (the totals kept the saving, the file could not be
    compressed again)."""
    from mediamaster.db import new_session
    from mediamaster.models import JournalOp
    from mediamaster.organize import apply

    src, digest, j = _done_image(client, lib)
    new = sha(src)
    real = apply.rename_noreplace

    def killed(a, b):
        real(a, b)
        if str(b) == str(src):
            raise Crash()

    monkeypatch.setattr(apply, "rename_noreplace", killed)
    with new_session() as db:
        ops = list(db.scalars(select(JournalOp).where(JournalOp.unit == j["id"], JournalOp.status == "done")))
        with pytest.raises(Crash):
            apply.revert_ops(db, ops, kind="restore", title="Restore")
    monkeypatch.setattr(apply, "rename_noreplace", real)
    _startup()
    now = cu.job(client, j["id"])
    assert now["status"] == "restored" and now["original"] == "restored" and now["saved_bytes"] is not None, now
    assert sha(src) == digest
    assert cu.cand(client, src.name, "image")["state"] == "restored"
    totals = client.get("/api/v1/compress/status").json()["totals"]["image"]
    assert totals["done"] == 0 and totals["saved_bytes"] == 0, totals
    assert not _files_with(lib["lib"], new), "the compressed file set aside was left behind"


def test_the_scan_reads_job_states_as_it_reaches_each_folder(client, lib, monkeypatch):
    """Suspicion 2, reproduced: the scan read the active jobs once at its start. A job that ended
    during the scan left its file 'queued' (it could not be queued again until the next scan);
    a job queued during the scan was shown 'ready'."""
    from mediamaster.compress import scan as scanmod
    from mediamaster.compress.service import get_service

    a = cu.png_with_text(lib["movie"] / "A" / "poster.png", size=96, seed=1)
    b = cu.png_with_text(lib["movie"] / "B" / "poster.png", size=96, seed=2)
    cu.preview_off(client)
    cu.scan(client, "image")
    ids = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    svc = get_service()
    svc.pause("image")
    ja = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [ids[str(a)]]}).json()["job_ids"][0]
    real = scanmod._scan_dir
    calls: list = []

    def meanwhile(*args, **kw):
        if not calls:
            calls.append(1)
            svc.cancel("image", [ja])  # ends after the scan began
            r = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [ids[str(b)]]})
            assert r.status_code == 200, r.text
        return real(*args, **kw)

    monkeypatch.setattr(scanmod, "_scan_dir", meanwhile)
    cu.scan(client, "image")
    states = {i["path"]: i["state"] for i in cu.candidates(client, "image")}
    assert states[str(a)] == "ready" and states[str(b)] == "queued", states


def test_api_timestamps_are_utc_with_an_offset(client, lib):
    """B1: every timestamp the API sends is UTC with an explicit offset. Before: History, the
    journal and the job objects sent naive times, read by a browser as local time."""
    import re
    from datetime import UTC, datetime

    src, digest, j = _done_image(client, lib)

    def utc(s):
        assert s and (s.endswith("Z") or s.endswith("+00:00")), s
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
        assert abs((t - datetime.now(UTC)).total_seconds()) < 600, s

    for c in client.get("/api/v1/history").json()["items"]:
        utc(c["created_at"])
        utc(c["finished_at"])
    for o in client.get(f"/api/v1/history/{j['change_id']}").json()["ops"]:
        utc(o["at"])
    now = cu.job(client, j["id"])
    for k in ("created_at", "started_at", "finished_at"):
        utc(now[k])
    sc = client.get("/api/v1/compress/status").json()["scan"]
    utc(sc["started_at"])
    utc(sc["finished_at"])
    # No naive time is serialized anywhere else in the API (a source check: every one goes
    # through models.iso_utc).
    root = Path(__file__).resolve().parents[1] / "backend" / "mediamaster"
    naive = [f"{p.relative_to(root)}:{n}" for p in root.rglob("*.py") if p.name != "models.py"
             for n, line in enumerate(p.read_text().splitlines(), 1)
             if re.search(r"\.isoformat\(", line) and "now(UTC)" not in line]
    assert not naive, naive


def test_a_running_change_counts_what_is_done(client, lib, monkeypatch):
    """B2: while a run is in progress its History change counts the files already done.
    Before: counts.compressed stayed 0 until the run ended."""
    from mediamaster.compress import images

    srcs = [cu.png_with_text(lib["movie"] / f"I{i}" / "poster.png", size=96, seed=i) for i in range(2)]
    cu.preview_off(client)
    cu.scan(client, "image")
    gate = threading.Event()
    real = images.verify
    calls: list = []
    lock = threading.Lock()

    def second_waits(data, out, ext):
        with lock:
            calls.append(1)
            n = len(calls)
        if n == 2:
            gate.wait(20)
        return real(data, out, ext)

    monkeypatch.setattr(images, "verify", second_waits)
    ids = [i["id"] for i in cu.candidates(client, "image")]
    jids = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": ids}).json()["job_ids"]
    try:
        def running():
            items = client.get("/api/v1/history?kind=compress").json()["items"]
            return next((c for c in items if c["status"] == "running" and c["counts"].get("compressed") == 1), None)

        ch = cu.wait_for(running, 15)
        assert ch["revertible"] is True and ch["counts"]["quarantined"] == 1, ch
    finally:
        gate.set()
    cu.wait_for(lambda: all(cu.job(client, i)["status"] == "done" for i in jids), 30)
    ch = cu.wait_for(lambda: next((c for c in client.get("/api/v1/history?kind=compress").json()["items"]
                                   if c["status"] != "running"), None), 15)
    assert ch["counts"]["compressed"] == 2, ch


def test_jobs_list_in_queue_order(client, lib):
    """B3: GET /compress/jobs?order=oldest lists what runs next first; newest stays the default."""
    from mediamaster.compress.service import get_service

    srcs = [cu.png_with_text(lib["movie"] / f"I{i}" / "poster.png", size=96, seed=i) for i in range(3)]
    cu.preview_off(client)
    cu.scan(client, "image")
    get_service().pause("image")
    ids = [i["id"] for i in cu.candidates(client, "image")]
    jids = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": ids}).json()["job_ids"]
    assert len(jids) == 3 and len(srcs) == 3

    def listed(**p):
        r = client.get("/api/v1/compress/jobs", params={"kind": "image", "status": "queued", **p})
        assert r.status_code == 200, r.text
        return [i["id"] for i in r.json()["items"]]

    assert listed() == sorted(jids, reverse=True)
    assert listed(order="newest") == sorted(jids, reverse=True)
    assert listed(order="oldest") == sorted(jids)
    assert listed(order="oldest", limit=2, offset=1) == sorted(jids)[1:3]
    assert client.get("/api/v1/compress/jobs", params={"order": "random"}).status_code == 422


def test_totals_count_held_originals_apart(client, lib, monkeypatch):
    """UI follow-up observations 1 and 2: an original a purge would refuse is not reclaimable,
    and originals held in quarantine (a compressed file gone, a Restore that stopped partway)
    are counted apart, so the totals add up to what is in quarantine."""
    srcs = [cu.png_with_text(lib["movie"] / f"I{i}" / "poster.png", size=96, seed=i) for i in range(2)]
    cu.preview_off(client)
    cu.scan(client, "image")
    by_path = {i["path"]: i["id"] for i in cu.candidates(client, "image")}
    jobs = cu.compress(client, [by_path[str(p)] for p in srcs], kind="image").json()["jobs"]
    assert [j["status"] for j in jobs] == ["done", "done"]
    _advance_purge_clock(monkeypatch)
    srcs[0].unlink()  # the user deleted one compressed file
    t = client.get("/api/v1/compress/status").json()["totals"]["image"]
    assert t["reclaimable_files"] == 1 and t["held_files"] == 1, t
    assert t["reclaimable_bytes"] == jobs[1]["src_bytes"] and t["held_bytes"] == jobs[0]["src_bytes"], t
    p = client.post("/api/v1/compress/purge", json={}, params={"preview": True}).json()
    assert p["count"] == t["reclaimable_files"], p
    qs = client.get("/api/v1/quarantine/summary").json()["compress"]
    assert qs["files"] == t["reclaimable_files"] + t["held_files"], qs


def test_refused_files_are_named(client, lib):
    """UI follow-up observation 4: a refusal names the file, not only its candidate id."""
    src, digest, j = _done_image(client, lib)
    c = cu.cand(client, src.name, "image")
    r = client.post("/api/v1/compress/jobs", json={"kind": "image", "candidate_ids": [c["id"]]}, params={"preview": False})
    assert r.status_code == 409, r.text
    ref = r.json()["refused"][0]
    assert ref["id"] == c["id"] and ref["name"] == src.name and ref["path"] == str(src), ref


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


# --- open item A (audit 2026-11-29, finding 3): bytes after a picture's end, and the segments ----
# A motion photo keeps its MP4 after the JPEG end-of-image marker; a PNG can carry bytes after
# IEND. The optimizer rewrites only the picture, so those bytes must make the file skipped at scan
# (with the reason) and, as a second guard, verification must refuse a result when the source had
# them. Every APPn and COM segment of a JPEG, and every ancillary chunk of a PNG, must survive.
# The walkers and builders below are the test's own, not the code's.

import struct  # noqa: E402
import zlib  # noqa: E402

TRAILER = b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 400  # the audit's motion-photo tail
XMP = (b"http://ns.adobe.com/xap/1.0/\x00"
       b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"/>'
       b"</x:xmpmeta>")
COMMENT = b"mediaMaster test comment"


def _icc() -> bytes:
    from PIL import ImageCms

    return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _seg(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def _jpeg_segments(data: bytes) -> list[tuple[int, int, int]]:
    """(marker, start, end) of each header segment before the image data."""
    out, i = [], 2
    while data[i] == 0xFF and data[i + 1] not in (0xDA, 0xD9):
        n = struct.unpack(">H", data[i + 2:i + 4])[0]
        out.append((data[i + 1], i, i + 2 + n))
        i += 2 + n
    return out


def _kept_jpeg_segments(data: bytes) -> list[bytes]:
    """Every APPn and COM segment, whole (marker and length included), in order."""
    return [data[s:e] for m, s, e in _jpeg_segments(data) if m == 0xFE or 0xE0 <= m <= 0xEF]


def _png_chunks(data: bytes) -> list[tuple[bytes, int, int]]:
    out, i = [], 8
    while i + 8 <= len(data):
        n = struct.unpack(">I", data[i:i + 4])[0]
        kind = data[i + 4:i + 8]
        out.append((kind, i, i + 12 + n))
        if kind == b"IEND":
            break
        i += 12 + n
    return out


def _kept_png_chunks(data: bytes) -> list[bytes]:
    """Every ancillary chunk (first letter lower case) other than IDAT, in order. An iCCP is
    compared by its inflated profile: the optimizer recompresses it and renames the profile
    (mm-profile -> icc), which keeps the profile."""
    out = []
    for k, s, e in _png_chunks(data):
        if not (k[0] & 0x20) or k == b"IDAT":
            continue
        body = data[s:e]
        if k == b"iCCP":
            _name, _, rest = data[s + 8:e - 4].partition(b"\x00")
            body = k + zlib.decompress(rest[1:])
        out.append(body)
    return out


def _jpeg_full(p: Path) -> Path:
    """A JPEG with JFIF, EXIF (APP0, APP1), an XMP packet (APP1), an ICC profile (APP2) and a comment."""
    cu.jpeg_with_exif(p)
    data = p.read_bytes()
    keep = [e for m, _s, e in _jpeg_segments(data) if m == 0xFE or 0xE0 <= m <= 0xEF]
    at = max(keep)
    extra = _seg(0xE1, XMP) + _seg(0xE2, b"ICC_PROFILE\x00\x01\x01" + _icc()) + _seg(0xFE, COMMENT)
    p.write_bytes(data[:at] + extra + data[at:])
    cu.age(p)
    return p


def _png_full(p: Path) -> Path:
    """A PNG with tEXt (from Pillow), gAMA and iCCP, the ancillary chunks before IDAT."""
    cu.png_with_text(p, size=96)
    data = p.read_bytes()
    at = next(s for k, s, _e in _png_chunks(data) if k == b"IDAT")
    extra = cu._chunk(b"gAMA", struct.pack(">I", 45455)) + \
        cu._chunk(b"iCCP", b"mm-profile\x00\x00" + zlib.compress(_icc()))
    p.write_bytes(data[:at] + extra + data[at:])
    cu.age(p)
    return p


def _drop_jpeg(data: bytes, pred) -> bytes:
    for m, s, e in _jpeg_segments(data):
        if m in (0xFE,) or 0xE0 <= m <= 0xEF:
            if pred(m, data[s + 4:e]):
                return data[:s] + data[e:]
    raise AssertionError("no such segment")


def _drop_png(data: bytes, kind: bytes) -> bytes:
    for k, s, e in _png_chunks(data):
        if k == kind:
            return data[:s] + data[e:]
    raise AssertionError(kind)


XMP_OF = lambda m, body: body.startswith(b"http://ns.adobe.com/xap/")  # noqa: E731
ICC_OF = lambda m, body: body.startswith(b"ICC_PROFILE")  # noqa: E731
COM_OF = lambda m, body: m == 0xFE  # noqa: E731


def test_motion_photo_jpeg_is_skipped_at_scan_and_its_video_is_kept(client, lib):
    p = cu.jpeg_with_exif(lib["movie"] / "Photos" / "MVIMG_20240101.jpg")
    p.write_bytes(p.read_bytes() + TRAILER)
    cu.age(p)
    digest = sha(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == "trailing", item
    assert "extra data" in item["reason"] and "left as it is" in item["reason"], item
    assert sha(p) == digest and TRAILER in p.read_bytes()


def test_png_with_data_after_iend_is_skipped_at_scan_and_kept(client, lib):
    p = cu.png_with_text(lib["movie"] / "Art" / "poster.png", size=96)
    p.write_bytes(p.read_bytes() + TRAILER)
    cu.age(p)
    digest = sha(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == "trailing", item
    assert sha(p) == digest and TRAILER in p.read_bytes()


def test_a_stale_scan_cannot_let_a_jpeg_with_a_trailer_through_the_job(client, lib, monkeypatch):
    """The scan saw no trailer (it was judged ready); the job reads the file and skips it."""
    from mediamaster.compress import scan as scan_mod

    p = cu.jpeg_with_exif(lib["movie"] / "Photos" / "MVIMG_1.jpg")
    p.write_bytes(p.read_bytes() + TRAILER)
    cu.age(p)
    digest = sha(p)
    monkeypatch.setattr(scan_mod, "_picture_problem", lambda path, ext: None, raising=False)
    cu.preview_off(client)
    cu.scan(client, "image")
    assert cu.cand(client, p.name, "image")["state"] == "ready"
    j = _optimize_one(client, p)
    assert j["status"] == "skipped" and "extra data" in (j["error"] or ""), j
    assert sha(p) == digest


def test_verification_refuses_a_result_when_the_source_had_trailing_bytes(client, lib, monkeypatch):
    """The second guard, without the scan and without the job's own check: verify refuses."""
    from mediamaster.compress import images

    src = cu.jpeg_with_exif(lib["movie"] / "Photos" / "MVIMG_2.jpg").read_bytes() + TRAILER
    clean = images.optimize(src[:-len(TRAILER)], ".jpg")
    why = images.verify(src, clean, ".jpg")
    assert why and "extra data" in why, why
    png = cu.png_with_text(lib["movie"] / "Art" / "p.png", size=64).read_bytes() + TRAILER
    why = images.verify(png, images.optimize(png[:-len(TRAILER)], ".png"), ".png")
    assert why and "extra data" in why, why


def test_job_with_the_scan_and_inspect_guards_bypassed_is_still_refused(client, lib, monkeypatch):
    from mediamaster.compress import images, scan as scan_mod

    p = cu.png_with_text(lib["movie"] / "Art" / "poster.png", size=96)
    p.write_bytes(p.read_bytes() + TRAILER)
    cu.age(p)
    digest = sha(p)
    monkeypatch.setattr(scan_mod, "_picture_problem", lambda path, ext: None, raising=False)
    monkeypatch.setattr(images, "inspect", lambda data, ext: None)
    j = _optimize_one(client, p)
    assert j["status"] == "failed" and "extra data" in (j["error"] or ""), j
    assert sha(p) == digest and TRAILER in p.read_bytes()


def test_jpeg_segments_all_survive_the_optimizer(client, lib):
    p = _jpeg_full(lib["movie"] / "Photos" / "full.jpg")
    src = p.read_bytes()
    digest = sha(p)
    j = _optimize_one(client, p)
    assert j["status"] == "done", j
    out = p.read_bytes()
    assert out != src
    assert _kept_jpeg_segments(out) == _kept_jpeg_segments(src)
    assert [c for c in _kept_jpeg_segments(out) if c.startswith(b"\xff\xe1")] and len(_kept_jpeg_segments(src)) == 5
    assert _kept_jpeg_segments(src)[-1] == _seg(0xFE, COMMENT)
    assert digest != sha(p)


def test_png_ancillary_chunks_all_survive_the_optimizer(client, lib):
    p = _png_full(lib["movie"] / "Art" / "full.png")
    src = p.read_bytes()
    j = _optimize_one(client, p)
    assert j["status"] == "done", j
    kinds = [k for k, _s, _e in _png_chunks(p.read_bytes())]
    assert b"gAMA" in kinds and b"iCCP" in kinds and b"tEXt" in kinds, kinds
    assert _kept_png_chunks(p.read_bytes()) == _kept_png_chunks(src)


@pytest.mark.parametrize("pred,words", [(XMP_OF, "XMP"), (ICC_OF, "ICC"), (COM_OF, "comment")])
def test_verification_refuses_a_jpeg_that_lost_a_segment(lib, pred, words):
    from mediamaster.compress import images

    src = _jpeg_full(lib["movie"] / "Photos" / "lost.jpg").read_bytes()
    out = _drop_jpeg(images.optimize(src, ".jpg"), pred)
    why = images.verify(src, out, ".jpg")
    assert why and words in why and "was not kept" in why, why


@pytest.mark.parametrize("kind,words", [(b"gAMA", "gAMA"), (b"iCCP", "iCCP"), (b"tEXt", "text")])
def test_verification_refuses_a_png_that_lost_a_chunk(lib, kind, words):
    from mediamaster.compress import images

    src = _png_full(lib["movie"] / "Art" / "lost.png").read_bytes()
    out = _drop_png(images.optimize(src, ".png"), kind)
    why = images.verify(src, out, ".png")
    assert why and words in why and "was not kept" in why, why


def test_a_job_that_lost_a_segment_fails_and_the_original_stays(client, lib, monkeypatch):
    from mediamaster.compress import images

    p = _jpeg_full(lib["movie"] / "Photos" / "lost-job.jpg")
    digest = sha(p)
    real = images.optimize
    monkeypatch.setattr(images, "optimize", lambda d, e: _drop_jpeg(real(d, e), COM_OF))
    j = _optimize_one(client, p)
    assert j["status"] == "failed" and "comment" in (j["error"] or ""), j
    assert sha(p) == digest


# --- open item A, second fix (review3: 2947f6d / f2865b4 / 7efacb8) -----------------------
# Each test below failed on the code of f2865b4 for the reason its docstring names.

PNG_SIG_BYTES = b"\x89PNG\r\n\x1a\n"


def _stray_after_first_segment(data: bytes) -> bytes:
    """One byte that is not FF between two header segments: the picture's end cannot be found."""
    _m, _s, e = _jpeg_segments(data)[0]
    return data[:e] + b"\x41" + data[e:]


def _jpeg_exif_before_jfif(data: bytes) -> bytes:
    """The same picture with its APP1 (EXIF) written before its APP0 (JFIF)."""
    (am, a_s, a_e), (xm, x_s, x_e) = _jpeg_segments(data)[0], _jpeg_segments(data)[1]
    assert am == 0xE0 and xm == 0xE1 and a_e == x_s, (am, xm)
    return data[:a_s] + data[x_s:x_e] + data[a_s:a_e] + data[x_e:]


def _jpeg_with_jfif_thumbnail(data: bytes) -> bytes:
    """A JFIF APP0 whose thumbnail is 4 x 4 RGB (the optimizer writes its own JFIF, without one)."""
    m, s, e = _jpeg_segments(data)[0]
    assert m == 0xE0
    body = b"JFIF\x00\x01\x02\x01\x00\x48\x00\x48\x04\x04" + bytes(range(48))
    return data[:s] + _seg(0xE0, body) + data[e:]


def _palette_png_with_trns(p: Path) -> Path:
    from PIL import Image

    p.parent.mkdir(parents=True, exist_ok=True)

    img = Image.new("P", (96, 96))
    img.putdata([((x // 12) * 3 + (y // 12) * 5) % 7 for y in range(96) for x in range(96)])
    img.putpalette(bytes(c for i in range(8) for c in (i * 30, 255 - i * 25, (i * 77) % 256)))
    img.save(p, transparency=3)
    cu.age(p)
    return p


def test_stray_byte_between_jpeg_segments_is_skipped_at_scan_with_its_own_words(client, lib):
    """Defect 1: the end cannot be found, so the scan must not call the file ready and must not
    say 'extra data' (it is not known that there is any)."""
    p = lib["movie"] / "Photos" / "MVIMG_stray.jpg"
    p.write_bytes(_stray_after_first_segment(cu.jpeg_with_exif(p).read_bytes()) + TRAILER)
    cu.age(p)
    digest = sha(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == "no_end", item
    assert "could not be found" in item["reason"] and "extra data" not in item["reason"], item
    assert sha(p) == digest


def test_stray_byte_job_is_skipped_and_the_video_stays(client, lib, monkeypatch):
    """A stale scan (it saw nothing wrong) cannot get the file through: the job's own check skips it."""
    from mediamaster.compress import scan as scan_mod

    p = lib["movie"] / "Photos" / "MVIMG_stray_job.jpg"
    p.write_bytes(_stray_after_first_segment(cu.jpeg_with_exif(p).read_bytes()) + TRAILER)
    cu.age(p)
    digest = sha(p)
    monkeypatch.setattr(scan_mod, "_picture_problem", lambda path, ext: None)
    j = _optimize_one(client, p)
    assert j["status"] == "skipped" and "could not be found" in (j["error"] or ""), j
    assert sha(p) == digest and TRAILER in p.read_bytes()


def test_verification_refuses_when_the_jpeg_end_cannot_be_found(lib):
    from mediamaster.compress import images

    clean = cu.jpeg_with_exif(lib["movie"] / "Photos" / "MVIMG_v.jpg").read_bytes()
    src = _stray_after_first_segment(clean) + TRAILER
    out = images.optimize(clean, ".jpg")
    why = images.verify(src, out, ".jpg")
    assert why and "could not be found" in why, why


def _garbage(p: Path, tmp: Path) -> None:
    p.write_bytes(bytes(range(256)) * 2)


def _truncated_png(p: Path, tmp: Path) -> None:
    whole = cu.png_with_text(tmp / "whole.png", size=64).read_bytes()
    p.write_bytes(whole[:-40])  # cut inside the image data: no IEND


def _truncated_jpeg(p: Path, tmp: Path) -> None:
    p.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00")


@pytest.mark.parametrize("make,name,reason", [
    (_garbage, "garbage.png", "unreadable"),
    (_truncated_png, "cut.png", "no_end"),
    (_truncated_jpeg, "cut.jpg", "no_end"),
])
def test_a_picture_the_parser_cannot_read_is_skipped_with_words_that_say_so(client, lib, tmp_path, make, name,
                                                                          reason):
    p = lib["movie"] / "Art" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    make(p, tmp_path)
    cu.age(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == reason, item
    assert "extra data" not in item["reason"], item


def test_palette_png_with_transparency_is_optimized_not_failed(client, lib):
    """Defect 2: oxipng rewrites tRNS when it reorders the palette; the pixels (RGBA, which
    carry the transparency) are identical, so the job must be done."""
    p = _palette_png_with_trns(lib["movie"] / "Art" / "logo.png")
    src = p.read_bytes()
    assert b"tRNS" in src
    j = _optimize_one(client, p)
    assert j["status"] == "done", j
    assert b"tRNS" in p.read_bytes() and p.read_bytes() != src


def test_exif_before_jfif_is_optimized_not_failed(client, lib):
    """Suspicion 1: the APPn segments are compared as a set, not a sequence. libjpeg writes JFIF first."""
    src = cu.jpeg_with_exif(lib["movie"] / "Photos" / "exif_src.jpg").read_bytes()
    p = lib["movie"] / "Photos" / "exif_first.jpg"
    p.write_bytes(_jpeg_exif_before_jfif(src))
    cu.age(p)
    j = _optimize_one(client, p)
    assert j["status"] == "done", j


def test_jfif_thumbnail_is_skipped_for_its_true_reason_not_failed(client, lib):
    """Suspicion 2: the optimizer writes a JFIF without the thumbnail, so the picture is skipped
    at scan for that reason (the job is refused, the file stays)."""
    src = cu.jpeg_with_exif(lib["movie"] / "Photos" / "thumb_src.jpg").read_bytes()
    p = lib["movie"] / "Photos" / "thumb.jpg"
    p.write_bytes(_jpeg_with_jfif_thumbnail(src))
    cu.age(p)
    digest = sha(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == "thumbnail", item
    assert sha(p) == digest


def test_a_comment_after_the_first_scan_must_survive(lib):
    """Suspicion 3: segments after the first SOS are compared too."""
    from mediamaster.compress import images

    data = cu.jpeg_with_exif(lib["movie"] / "Photos" / "after_sos.jpg").read_bytes()
    k = data.rindex(b"\xff\xd9")  # before the end-of-image marker: after the first scan
    src = data[:k] + _seg(0xFE, COMMENT) + data[k:]
    out = _drop_jpeg(images.optimize(src, ".jpg"), COM_OF)
    why = images.verify(src, out, ".jpg")
    assert why and "comment" in why, why


def test_scan_of_a_200_mb_png_reads_its_headers_not_its_bytes(lib):
    """Defect 4: the scan holds only the headers in memory (tracemalloc; mmap is not counted)."""
    import tracemalloc
    from mediamaster.compress import scan as scan_mod

    p = lib["movie"] / "Art" / "huge.png"
    p.parent.mkdir(parents=True, exist_ok=True)
    size = 200 * 1024 * 1024
    ihdr = cu._chunk(b"IHDR", struct.pack(">IIBBBBB", 8192, 8192, 8, 2, 0, 0, 0))
    with open(p, "wb") as f:
        f.write(PNG_SIG_BYTES + ihdr + struct.pack(">I", size) + b"IDAT")
        f.seek(len(PNG_SIG_BYTES) + len(ihdr) + 8 + size)  # a hole: no 200 MB is written
        f.write(b"\x00\x00\x00\x00" + cu._chunk(b"IEND", b""))
    cu.age(p)

    def measured(path):
        tracemalloc.start()
        try:
            result = scan_mod._picture_problem(str(path), ".png")
            _cur, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        return result, peak

    result, peak = measured(p)
    assert peak < 4 * 1024 * 1024, f"peak {peak} bytes"
    assert result is None, result
    with open(p, "ab") as f:
        f.write(TRAILER)
    result, peak = measured(p)
    assert peak < 4 * 1024 * 1024, f"peak {peak} bytes"
    assert result == "trailing", result


def test_photoshop_cmyk_with_its_own_adobe_flags_is_optimized_not_failed(client, lib):
    """The Adobe APP14 flags (a Photoshop CMYK) differ after the optimizer; the transform is
    covered by the pixel comparison, so the job is done."""
    from PIL import Image

    lib["movie"].joinpath("Photos").mkdir(parents=True, exist_ok=True)
    p = lib["movie"] / "Photos" / "cmyk.jpg"
    img = Image.new("CMYK", (64, 48), (10, 200, 30, 0))
    img.save(p, "JPEG", quality=90)
    data = p.read_bytes()
    i = data.index(b"\xff\xee")
    n = struct.unpack(">H", data[i + 2:i + 4])[0]
    seg = bytearray(data[i:i + 2 + n])
    seg[-7] = 0x80  # flags0 = 0x8000, as Photoshop writes it
    p.write_bytes(data[:i] + bytes(seg) + data[i + 2 + n:])
    cu.age(p)
    j = _optimize_one(client, p)
    # 'done', or 'not_worth_it' when a 64 x 48 picture saves too little: never 'failed'
    assert j["status"] in ("done", "not_worth_it"), j


# --- open item A, third fix (review4: bfbe658; /tmp/p9-review4/REPORT.md) -------------------
# Each test below fails on the code of bfbe658 for the reason its docstring names.

import mmap  # noqa: E402
import re  # noqa: E402
import tracemalloc  # noqa: E402


def _progressive_jpeg(p: Path) -> Path:
    from PIL import Image

    p.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (96, 64))
    img.putdata([((x * 7) % 256, (y * 9) % 256, (x * y) % 256) for y in range(64) for x in range(96)])
    img.save(p, "JPEG", quality=85, progressive=True)
    cu.age(p)
    return p


def _second_scan_marker(data: bytes) -> int:
    """Offset of the marker that follows the first scan's entropy-coded data (a later scan's
    marker in a progressive file)."""
    sos = data.index(b"\xff\xda")
    n = struct.unpack(">H", data[sos + 2:sos + 4])[0]
    m = re.compile(rb"\xff(?=[^\x00\xd0-\xd7\xff])").search(data, sos + 2 + n)
    return m.start()


def test_jpeg_bytes_without_ff_before_the_end_are_refused_by_the_job(client, lib):
    """Defect 1: bytes with no FF between the last scan and EOI are not read by the decoder;
    the job used to end done and drop them. The job now skips the picture, the file stays."""
    p = cu.jpeg_with_exif(lib["movie"] / "Photos" / "junk_eoi.jpg")
    data = p.read_bytes()
    p.write_bytes(data[:-2] + MARK_BYTES + data[-2:])
    cu.age(p)
    digest = sha(p)
    j = _optimize_one(client, p)
    assert j["status"] == "skipped" and "left as it is" in (j["error"] or ""), j
    assert sha(p) == digest and MARK_BYTES in p.read_bytes()


def test_verification_refuses_bytes_between_scans_of_a_progressive_jpeg(lib):
    """Defect 1, every scan: a byte that the decoder does not read between two scans is dropped
    too, so verification refuses it (the decode without that byte is the same picture)."""
    from mediamaster.compress import images

    clean = _progressive_jpeg(lib["movie"] / "Photos" / "prog.jpg").read_bytes()
    k = _second_scan_marker(clean)
    src = clean[:k] + MARK_BYTES + clean[k:]
    out = images.optimize(src, ".jpg")
    why = images.verify(src, out, ".jpg")
    assert why and "left as it is" in why, why
    assert images.verify(clean, images.optimize(clean, ".jpg"), ".jpg") is None


def test_png_with_data_in_iend_is_skipped_and_verify_refuses(client, lib):
    """Defect 2: a non-empty IEND counts as end not found; the data is not dropped."""
    from mediamaster.compress import images

    p = cu.png_with_text(lib["movie"] / "Art" / "iend.png", size=96)
    data = p.read_bytes()
    ie = data.rfind(b"IEND") - 4
    src = data[:ie] + cu._chunk(b"IEND", MARK_BYTES)
    p.write_bytes(src)
    cu.age(p)
    digest = sha(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == "no_end", item
    assert sha(p) == digest
    why = images.verify(src, images.optimize(data, ".png"), ".png")
    assert why and "could not be found" in why, why


def test_png_bytes_after_the_zlib_end_inside_idat_are_refused(client, lib):
    """Defect 2, inside IDAT: the zlib stream ends before the last IDAT byte (and a further IDAT
    after the end). Verification refuses; the job skips the picture and the file stays."""
    from mediamaster.compress import images

    data = cu.png_with_text(lib["movie"] / "Art" / "idat.png", size=96).read_bytes()
    kind_at = {k: (s, e) for k, s, e in _png_chunks(data)}
    s, e = kind_at[b"IDAT"]
    n = struct.unpack(">I", data[s:s + 4])[0]
    body = data[s + 8:s + 8 + n]
    src = data[:s] + cu._chunk(b"IDAT", body + MARK_BYTES) + data[e:]
    why = images.verify(src, images.optimize(data, ".png"), ".png")
    assert why and "compressed picture data" in why, why
    extra = data[:e] + cu._chunk(b"IDAT", MARK_BYTES) + data[e:]
    why = images.verify(extra, images.optimize(data, ".png"), ".png")
    assert why and "compressed picture data" in why, why
    p = lib["movie"] / "Art" / "idat_job.png"
    p.write_bytes(src)
    cu.age(p)
    digest = sha(p)
    j = _optimize_one(client, p)
    assert j["status"] == "skipped" and "left as it is" in (j["error"] or ""), j
    assert sha(p) == digest


def test_scan_never_maps_a_picture(lib, monkeypatch):
    """Defect 3: a picture cut short while it is mapped kills the server with SIGBUS. The scan
    reads its headers with seeks and reads; no memory map is made."""
    from mediamaster.compress import scan as scan_mod

    p = cu.png_with_text(lib["movie"] / "Art" / "nomap.png", size=96)
    cu.age(p)

    def no_map(*a, **k):
        raise AssertionError("the scan made a memory map")

    monkeypatch.setattr(mmap, "mmap", no_map)
    assert scan_mod._picture_problem(str(p), ".png") is None


def test_recent_picture_is_not_read_at_scan(client, lib, monkeypatch):
    """Defect 3: a picture changed in the last 15 minutes is skipped as 'recent' without being read
    (as videos are), since it may still be written."""
    from mediamaster.compress import images

    p = cu.png_with_text(lib["movie"] / "Art" / "fresh.png", size=96)
    os.utime(p, None)  # changed just now (the helper ages its fixtures)

    def no_read(*a, **k):
        raise AssertionError("a recent picture was read at scan")

    monkeypatch.setattr(images, "problem", no_read)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == "recent", item


@pytest.mark.parametrize("kind", ["png", "jpeg"])
def test_header_walk_gives_up_after_a_few_thousand_parts(lib, tmp_path, kind):
    """Defect 4: a picture with more parts than a few thousand is skipped as 'too many parts to
    check', and the walk holds a few MB at most (tracemalloc)."""
    from mediamaster.compress import scan as scan_mod

    if kind == "png":
        data = PNG_SIG_BYTES + cu._chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0))
        data += b"".join(struct.pack(">I", 0) + b"prVt" + struct.pack(">I", 0) for _ in range(6000))
        data += cu._chunk(b"IEND", b"")
        ext, p = ".png", lib["movie"] / "Art" / "many.png"
    else:
        data = b"\xff\xd8" + b"\xff\xfe\x00\x02" * 6000 + b"\xff\xd9"
        ext, p = ".jpg", lib["movie"] / "Photos" / "many.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    cu.age(p)
    tracemalloc.start()
    try:
        found = scan_mod._picture_problem(str(p), ext)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert found == "too_many", found
    assert peak < 4 * 1024 * 1024, peak


def test_adobe_app14_with_extra_bytes_is_skipped_not_optimized(client, lib):
    """Defect 5 (minor): bytes inside an Adobe APP14 segment would be dropped by the optimizer;
    the picture is skipped with its own words (the file stays)."""
    from PIL import Image

    p = lib["movie"] / "Photos" / "cmyk_extra.jpg"
    p.parent.mkdir(parents=True, exist_ok=True)
    Image.new("CMYK", (64, 48), (10, 200, 30, 0)).save(p, "JPEG", quality=90)
    data = p.read_bytes()
    i = data.index(b"\xff\xee")
    n = struct.unpack(">H", data[i + 2:i + 4])[0]
    seg = data[i:i + 2 + n] + MARK_BYTES
    seg = seg[:2] + struct.pack(">H", n + len(MARK_BYTES)) + seg[4:]
    p.write_bytes(data[:i] + seg + data[i + 2 + n:])
    cu.age(p)
    digest = sha(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == "adobe", item
    assert sha(p) == digest


def test_rgb_png_with_bkgd_that_oxipng_reduces_is_skipped_not_failed(client, lib):
    """Defect 5 (minor): oxipng reduces an RGB picture of greys to grey and rewrites bKGD, so the
    byte comparison failed the job. A PNG with bKGD or sBIT is skipped with its own reason."""
    from PIL import Image

    p = lib["movie"] / "Art" / "grey_bkgd.png"
    p.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (96, 96))
    img.putdata([((x * 3) % 256,) * 3 for y in range(96) for x in range(96)])
    img.save(p)
    data = p.read_bytes()
    at = next(s for k, s, _e in _png_chunks(data) if k == b"IDAT")
    p.write_bytes(data[:at] + cu._chunk(b"bKGD", b"\x00\x00\x00\x00\x00\x00") + data[at:])
    cu.age(p)
    digest = sha(p)
    cu.preview_off(client)
    cu.scan(client, "image")
    item = cu.cand(client, p.name, "image")
    assert item["state"] == "skipped" and item["reason_code"] == "png_meta", item
    assert sha(p) == digest


MARK_BYTES = b"PAYLOAD-KEEP-ME"
