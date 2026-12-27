"""Phase 9 safety: a killed ffmpeg, a restart mid-job, a crash mid-swap, preview mode, the
two new guarded removals, never overwriting, a source that changes, the free-space guard,
paths outside the roots, and no heavy imports while idle."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import compress_util as cu
from compress_util import sha


@pytest.fixture
def lib(client, admin, tmp_path):
    return cu.library(client, tmp_path)


def _svc():
    from mediamaster.compress.service import get_service

    return get_service()


def test_kill_ffmpeg_mid_job(client, lib, compress_media, realtime_encode):
    src = compress_media.copy("long", lib["movie"] / "K")
    digest, st0 = sha(src), src.stat()
    cu.preview_off(client)
    cu.scan(client)
    r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cu.cand(client, src.name)["id"]]})
    assert r.status_code == 200, r.text
    jid = r.json()["job_ids"][0]
    cu.wait_for(lambda: (cu.job(client, jid)["progress"] or 0) > 0, 60)
    proc = _svc().current_process("video")
    assert proc is not None and cu.job(client, jid)["status"] == "running"
    assert list(src.parent.glob("*.mm-compress.part"))
    os.kill(proc.pid, signal.SIGKILL)
    j = cu.wait_for(lambda: (lambda x: x if x["status"] == "failed" else None)(cu.job(client, jid)), 30)
    assert "ffmpeg" in j["error"]
    assert not list(src.parent.glob("*.part"))
    assert sha(src) == digest and src.stat().st_mtime_ns == st0.st_mtime_ns
    # The queue is alive: the next file runs.
    small = compress_media.copy("mkv2", lib["movie"] / "Next")
    cu.scan(client)
    nxt = cu.compress(client, [cu.cand(client, small.name)["id"]]).json()["jobs"][0]
    assert nxt["status"] == "done", nxt


def _insert_job(**kw) -> int:
    from mediamaster.db import new_session
    from mediamaster.models import CompressJob, utcnow

    with new_session() as db:
        j = CompressJob(kind="video", candidate_id=0, created_at=utcnow(), **kw)
        db.add(j)
        db.commit()
        return j.id


def _job_row(jid: int):
    from mediamaster.db import new_session
    from mediamaster.models import CompressJob

    with new_session() as db:
        j = db.get(CompressJob, jid)
        db.expunge(j)
        return j


def _app():
    from mediamaster.app import create_app

    return TestClient(create_app())


def _first(tmp_path):
    """A first app on the test's config dir: admin and library set up."""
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


def test_restart_requeues_and_removes_only_the_recorded_part(config_dir, tmp_path):
    first, lib = _first(tmp_path)
    folder = lib["movie"] / "R"
    folder.mkdir()
    src = folder / "Film.mkv"
    src.write_bytes(b"x" * 1000)
    rec = folder / "Film.mkv.mm-compress.part"
    rec.write_bytes(b"half an encode")
    foreign = folder / "X.mkv.part"
    foreign.write_bytes(b"someone else's download")
    unrecorded = folder / "Y.mkv.mm-compress.part"
    unrecorded.write_bytes(b"not recorded by any job")
    jid = _insert_job(path=str(src), out_path=str(src), part_path=str(rec), status="running",
                      src_bytes=1000, src_mtime=src.stat().st_mtime, progress=0.4, fps=12.0)
    c = _restart(first)
    try:
        j = _job_row(jid)
        assert j.status == "queued" and j.part_path is None and j.progress is None
        assert not rec.exists() and foreign.exists() and unrecorded.exists() and src.exists()
        q = c.get("/api/v1/compress/status").json()["queues"]["video"]
        assert q["state"] == "paused" and q["paused_reason"] == "restart" and q["words"]
        assert c.get("/api/v1/compress/status").json()["queues"]["image"]["state"] == "idle"
        scan = c.post("/api/v1/compress/scan?wait=true", json={"kind": "video"}).json()
        assert scan["leftover_parts"] == 1 and unrecorded.exists()
    finally:
        c.__exit__(None, None, None)


def _done_job(client, lib, media):
    """A finished job to rewind (an image: the swap and its recovery are shared by both queues)."""
    src = cu.png_with_text(lib["movie"] / "S" / "poster.png", size=64)
    digest = sha(src)
    cu.preview_off(client)
    cu.scan(client, "image")
    j = cu.compress(client, [cu.cand(client, src.name, "image")["id"]], kind="image").json()["jobs"][0]
    assert j["status"] == "done", j
    return src, digest, j


def _rewind(jid: int, *, undo_second_rename: bool) -> None:
    """Put the database (and, optionally, the disk) back to the middle of the swap."""
    from mediamaster.db import new_session
    from mediamaster.models import ChangeSet, CompressJob, JournalOp

    with new_session() as db:
        j = db.get(CompressJob, jid)
        rows = list(db.scalars(select(JournalOp).where(JournalOp.unit == jid).order_by(JournalOp.id)))
        assert [r.op for r in rows] == ["quarantine", "swap_in"]
        swap_in = rows[1]
        if undo_second_rename:
            os.rename(swap_in.dst, swap_in.src)  # the new file back to its .part name
            swap_in.status = "pending"
        j.status, j.part_path = "swapping", swap_in.src
        cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == j.batch))
        cs.status, cs.finished_at = "running", None
        db.commit()


def test_crash_between_the_two_renames_puts_the_original_back(config_dir, tmp_path, compress_media):
    first, lib = _first(tmp_path)
    src, digest, j = _done_job(first, lib, compress_media)
    first.patch("/api/v1/settings", json={"dry_run": True})  # the queue comes back paused
    _rewind(j["id"], undo_second_rename=True)
    part = Path(str(src) + ".mm-compress.part")
    assert part.exists() and not src.exists()
    c = _restart(first)
    try:
        assert src.exists() and sha(src) == digest and not part.exists()
        row = _job_row(j["id"])
        assert row.status == "queued" and row.part_path is None
        assert c.get("/api/v1/compress/status").json()["queues"]["image"]["paused_reason"] == "restart"
        assert cu.journal(status="pending") == []
        ops = [(r.op, r.status) for r in cu.journal(unit=j["id"])]
        assert ("rollback", "done") in ops
        ch = c.get(f"/api/v1/history/{j['change_id']}").json()
        assert ch["status"] != "running" and ch["finished_at"]
    finally:
        c.__exit__(None, None, None)


def test_crash_after_both_renames_finishes_the_job(config_dir, tmp_path, compress_media):
    first, lib = _first(tmp_path)
    src, digest, j = _done_job(first, lib, compress_media)
    new_sha = sha(src)
    _rewind(j["id"], undo_second_rename=False)
    c = _restart(first)
    try:
        row = _job_row(j["id"])
        assert row.status == "done" and row.part_path is None
        assert sha(src) == new_sha
        assert [(r.op, r.status) for r in cu.journal(unit=j["id"])] == [("quarantine", "done"), ("swap_in", "done")]
        assert c.get(f"/api/v1/history/{j['change_id']}").json()["status"] == "done"
    finally:
        c.__exit__(None, None, None)


def test_preview_mode_changes_nothing(client, lib, compress_media):
    src = compress_media.copy("mkv2", lib["movie"] / "P")
    root = lib["lib"]
    before = cu.tree(root)
    n0 = cu.db_counts()
    assert client.get("/api/v1/settings").json()["dry_run"] is True
    cu.scan(client)
    cid = cu.cand(client, src.name)["id"]
    r = client.post("/api/v1/compress/test?wait=true", json={"candidate_ids": [cid]})
    assert r.status_code == 200 and r.json()["results"][0]["test"]["status"] == "done"
    n1 = cu.db_counts()
    assert cu.tree(root) == before
    assert (n1["journal"], n1["changes"], n1["jobs"]) == (n0["journal"], n0["changes"], n0["jobs"])
    body = {"kind": "video", "candidate_ids": [cid]}
    pr = client.post("/api/v1/compress/jobs", json=body)
    assert pr.status_code == 200, pr.text
    p = pr.json()
    assert p["preview"] is True and p["count"] == 1 and p["ops"][0]["op"] == "compress"
    assert p["ops"][0]["src"] == str(src) and p["ops"][0]["dst"] == str(src) and p["title"] == "Compress 1 video"
    assert {"bytes", "est_saving_bytes", "container_changes", "keep_originals_days", "preview_token"} <= set(p)
    assert cu.db_counts()["jobs"] == 0 and cu.tree(root) == before
    r = client.post("/api/v1/compress/jobs?preview=false", json=body)
    assert r.status_code == 409 and r.json()["detail"].startswith("Preview mode is on")
    r = client.post("/api/v1/compress/jobs?preview=false&preview_token=" + "0" * 64, json=body)
    assert r.status_code == 409 and r.json()["detail"] == "Something changed since the preview; preview again"
    pp = client.post("/api/v1/compress/purge", json={})
    assert pp.status_code == 409 and pp.json()["detail"] == "There are no originals in quarantine."
    assert cu.tree(root) == before and cu.db_counts()["jobs"] == 0
    r = client.post(f"/api/v1/compress/jobs?wait=true&preview=false&preview_token={p['preview_token']}", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["queued"] == 1 and [j["path"] for j in r.json()["jobs"]] == [str(src)]
    assert r.json()["jobs"][0]["status"] == "done"
    assert client.get("/api/v1/settings").json()["dry_run"] is True
    pp = client.post("/api/v1/compress/purge", json={})
    assert pp.status_code == 200 and pp.json()["preview"] is True and pp.json()["ops"][0]["op"] == "delete"
    assert pp.json()["count"] == 0 and pp.json()["bytes"] == 0
    assert "seven days" in pp.json()["ops"][0]["reason"]
    q = Path(pp.json()["ops"][0]["src"])
    assert q.exists()
    r = client.post(f"/api/v1/compress/purge?preview=false&preview_token={pp.json()['preview_token']}", json={})
    assert r.status_code == 200 and r.json()["deleted"] == 0 and q.exists()


# --- the two new guarded removals --------------------------------------------------------------


def test_discard_compress_part_refusals(tmp_path):
    from mediamaster.duplicates import executor as ex

    allowed = [tmp_path / "lib"]
    d = tmp_path / "lib" / "M"
    d.mkdir(parents=True)
    good = d / "A.mkv.mm-compress.part"
    good.write_bytes(b"x")
    wrong = d / "A.mkv.part"
    wrong.write_bytes(b"x")
    with pytest.raises(ex.RemovalRefused):
        ex.discard_compress_part(wrong, str(wrong), allowed)
    link = d / "L.mkv.mm-compress.part"
    os.symlink(good, link)
    with pytest.raises(ex.RemovalRefused):
        ex.discard_compress_part(link, str(link), allowed)
    with pytest.raises(ex.RemovalRefused):
        ex.discard_compress_part(good, str(d / "B.mkv.mm-compress.part"), allowed)
    outside = tmp_path / "out"
    outside.mkdir()
    o = outside / "A.mkv.mm-compress.part"
    o.write_bytes(b"x")
    with pytest.raises(ex.RemovalRefused):
        ex.discard_compress_part(o, str(o), allowed)
    folder = d / "F.mkv.mm-compress.part"
    folder.mkdir()
    with pytest.raises(ex.RemovalRefused):
        ex.discard_compress_part(folder, str(folder), allowed)
    assert wrong.exists() and link.is_symlink() and good.exists() and o.exists() and folder.exists()
    assert ex.discard_compress_part(good, str(good), allowed) is True and not good.exists()
    assert ex.discard_compress_part(good, str(good), allowed) is False


def test_remove_compressed_output_refusals(tmp_path):
    from mediamaster.duplicates import executor as ex
    from mediamaster.duplicates.hashing import fingerprint

    allowed = [tmp_path / "lib"]
    d = tmp_path / "lib" / "M"
    d.mkdir(parents=True)
    trash = tmp_path / ".mediamaster-trash" / "2026-11-29" / "lib" / "M"
    trash.mkdir(parents=True)
    new = d / "A.mkv"
    new.write_bytes(b"n" * 100)
    orig = trash / "A.mkv"
    orig.write_bytes(b"o" * 300)

    def args(p=new):
        st, qst = p.stat(), orig.stat()
        return (p, st.st_size, st.st_mtime, fingerprint(p),
                (str(orig), qst.st_size, qst.st_mtime, fingerprint(orig)), allowed)

    good = args()
    new.write_bytes(b"N" * 100)  # changed after the swap
    with pytest.raises(ex.RemovalRefused):
        ex.remove_compressed_output(*good)
    good = args()
    q = good[4]
    with pytest.raises(ex.RemovalRefused):  # the quarantine copy changed
        ex.remove_compressed_output(*good[:4], (q[0], q[1] + 1, q[2], q[3]), allowed)
    os.rename(orig, trash / "moved.mkv")
    with pytest.raises(ex.RemovalRefused):  # the quarantine copy is gone
        ex.remove_compressed_output(*good)
    os.rename(trash / "moved.mkv", orig)
    out = tmp_path / "elsewhere"
    out.mkdir()
    o = out / "A.mkv"
    o.write_bytes(b"n" * 100)
    with pytest.raises(ex.RemovalRefused):
        ex.remove_compressed_output(*args(o)[:5], allowed)
    assert new.exists() and orig.exists() and o.exists()
    ex.remove_compressed_output(*args())
    assert not new.exists() and orig.exists()


# --- never overwrite --------------------------------------------------------------------------


def test_part_name_taken_fails_and_touches_nothing(client, lib, compress_media):
    src = compress_media.copy("mkv2", lib["movie"] / "O")
    taken = Path(str(src) + ".mm-compress.part")
    taken.write_bytes(b"something with our name")
    digest, tdigest = sha(src), sha(taken)
    cu.preview_off(client)
    cu.scan(client)
    j = cu.compress(client, [cu.cand(client, src.name)["id"]]).json()["jobs"][0]
    assert j["status"] == "failed" and "already there" in j["error"]
    assert sha(src) == digest and sha(taken) == tdigest


def test_final_name_taken_before_the_swap(client, lib, compress_media, monkeypatch):
    from mediamaster.compress import commands

    src = compress_media.copy("avi", lib["movie"] / "F")
    digest = sha(src)
    final = src.with_suffix(".mkv")
    real = commands.encode_argv

    def appear(*a, **k):
        final.write_bytes(b"appeared during the encode")
        return real(*a, **k)

    monkeypatch.setattr(commands, "encode_argv", appear)
    cu.preview_off(client)
    cu.scan(client)
    j = cu.compress(client, [cu.cand(client, src.name)["id"]]).json()["jobs"][0]
    assert j["status"] == "failed" and final.name in j["error"]
    assert sha(src) == digest and final.read_bytes() == b"appeared during the encode"
    assert not list(src.parent.glob("*.part"))


def test_final_name_appears_between_the_renames_rolls_back(client, lib, compress_media, monkeypatch):
    from mediamaster.compress import swap

    src = compress_media.copy("avi", lib["movie"] / "G")
    digest = sha(src)
    final = src.with_suffix(".mkv")
    real = swap.rename_noreplace
    calls = []

    def racing(a, b):
        real(a, b)
        calls.append((str(a), str(b)))
        if len(calls) == 1:  # the original just went to quarantine
            final.write_bytes(b"raced in")

    monkeypatch.setattr(swap, "rename_noreplace", racing)
    cu.preview_off(client)
    cu.scan(client)
    j = cu.compress(client, [cu.cand(client, src.name)["id"]]).json()["jobs"][0]
    assert j["status"] == "failed", j
    assert sha(src) == digest and final.read_bytes() == b"raced in"
    assert not list(src.parent.glob("*.part"))
    ops = [(r.op, r.status) for r in cu.journal(unit=j["id"])]
    assert ("quarantine", "rolled_back") in ops and ("rollback", "done") in ops and ("swap_in", "failed") in ops


def test_source_changed_during_the_encode_is_skipped(client, lib, compress_media, monkeypatch):
    from mediamaster.compress import commands

    src = compress_media.copy("mkv2", lib["movie"] / "C")
    real = commands.encode_argv

    def touch(*a, **k):
        with open(src, "ab") as fh:
            fh.write(b"\0" * 16)
        return real(*a, **k)

    monkeypatch.setattr(commands, "encode_argv", touch)
    cu.preview_off(client)
    cu.scan(client)
    j = cu.compress(client, [cu.cand(client, src.name)["id"]]).json()["jobs"][0]
    changed = sha(src)
    assert j["status"] == "skipped" and "changed" in j["error"]
    assert not list(src.parent.glob("*.part")) and sha(src) == changed
    assert cu.journal(op="quarantine") == []


def test_free_space_guard_pauses_and_resume_runs(client, lib, monkeypatch):
    import shutil as _shutil

    from mediamaster.compress import service

    src = cu.png_with_text(lib["movie"] / "D" / "poster.png", size=64)  # the guard is shared by both queues
    real = _shutil.disk_usage
    monkeypatch.setattr(service.shutil, "disk_usage", lambda p: real(p)._replace(free=10))
    cu.preview_off(client)
    cu.scan(client, "image")
    r = cu.compress(client, [cu.cand(client, src.name, "image")["id"]], kind="image")
    j = r.json()["jobs"][0]
    assert j["status"] == "queued"
    q = client.get("/api/v1/compress/status").json()["queues"]["image"]
    assert q["state"] == "paused" and q["paused_reason"] == "disk_full" and "Not enough free space" in q["words"]
    monkeypatch.setattr(service.shutil, "disk_usage", real)
    q = client.post("/api/v1/compress/resume", json={"kind": "image"}).json()
    assert q["image"]["paused_reason"] is None
    cu.wait_for(lambda: cu.job(client, j["id"])["status"] == "done", 60)


def test_paths_outside_the_roots_are_never_accepted(client, lib, compress_media, tmp_path):
    outside = tmp_path / "outside"
    compress_media.copy("mkv2", outside, "Secret.mkv")
    os.symlink(outside, lib["movie"] / "LinkedFolder")
    inside = compress_media.copy("mkv", lib["movie"] / "In")
    cu.preview_off(client)
    cu.scan(client)
    names = {i["name"] for i in cu.candidates(client)}
    assert "Secret.mkv" not in names and inside.name in names
    r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [987654]})
    assert r.status_code == 409 and r.json()["detail"] == "None of these files can be compressed."
    cid = cu.cand(client, inside.name)["id"]
    other = tmp_path / "other"
    cu.library(client, other)  # the library folders move elsewhere: the old candidate is outside
    r = client.post("/api/v1/compress/jobs?preview=true", json={"kind": "video", "candidate_ids": [cid]})
    assert r.status_code == 200 and r.json()["ops"][0]["will"] == "refused"
    assert "outside" in r.json()["ops"][0]["reason"]
    r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cid]})
    assert r.status_code == 409


def test_no_heavy_imports_at_idle(tmp_path):
    code = (
        "import sys, os\n"
        "from fastapi.testclient import TestClient\n"
        "from mediamaster.app import create_app\n"
        "with TestClient(create_app()) as c:\n"
        "    c.get('/api/v1/health')\n"
        "    print(json.dumps(sorted(m for m in ('PIL', 'oxipng', 'mozjpeg_lossless_optimization') if m in sys.modules)))\n"
    )
    env = dict(os.environ, MEDIAMASTER_CONFIG_DIR=str(tmp_path / "config"), MEDIAMASTER_WATCH_ENABLED="false",
               MEDIAMASTER_DATASETS_AUTO="false", MEDIAMASTER_COMPRESS_PROBE_AT_START="true",
               MEDIAMASTER_FRONTEND_DIR=str(tmp_path / "nofe"), MEDIAMASTER_BROWSE_ROOTS=str(tmp_path))
    cp = subprocess.run([sys.executable, "-c", "import json\n" + code], env=env, capture_output=True, text=True,
                        timeout=120)
    assert cp.returncode == 0, cp.stderr[-2000:]
    assert json.loads(cp.stdout.strip().splitlines()[-1]) == []
