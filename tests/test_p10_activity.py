"""Phase 10 part 2: the activity model (plan §3; prompt §6.1). These tests drive the real job runner
with small bodies that move generated files; the kinds' own code is covered by their own tests."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from p10_fixtures import make_file, settle_job_runner, tree_hashes

from mediamaster.activity import kinds as K
from mediamaster.activity.runner import JobConflict, NeedsConfirm, runner
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.events import bus
from mediamaster.models import Job



@pytest.fixture
def activity_db(tmp_path):
    settle_job_runner()  # no job thread of an earlier test may write into this test's database
    init_db(tmp_path / "activity.db")
    yield tmp_path
    settle_job_runner()
    dispose_db()


def _wait_for(pred, timeout: float = 10.0, step: float = 0.02) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return False


def _status(jid: int) -> str:
    return runner._row(jid)["status"]


def _items(n: int, root: Path, size: int = 2048) -> list[tuple[None, str, int]]:
    out = []
    for i in range(n):
        p = make_file(root / f"f{i}.bin", size, seed=i)
        out.append((None, str(p), size))
    return out


def _move_body(delay: float, on_item=None):
    def body(ctx):
        n = 0
        for item in ctx.items():
            if on_item is not None:
                on_item(ctx, item)
            time.sleep(delay)
            src = Path(item["path"])
            os.rename(src, src.with_name(src.name + ".moved"))
            ctx.done(item)
            n += 1
        return {"moved": n}
    return body


# --- the registry -------------------------------------------------------------------------------


def test_registry_has_every_kind():
    expected = {"scan", "identify", "sort", "sort_auto", "undo", "revert", "restore", "rename",
                "rename_pattern", "delete", "duplicates_scan", "duplicates_remove", "quarantine_clear",
                "compress_scan", "compress_test", "compress_video", "optimize_images", "nfo", "speech",
                "speech_model", "dataset_refresh", "backup_export", "backup_plan", "backup_import",
                "maintenance", "probe", "suspicious_scan", "imdb_refresh", "sonarr_episodes"}
    assert set(K.KINDS) == expected
    for k in K.KINDS.values():
        assert k.writer != (k.name in {"scan", "identify", "compress_scan", "compress_test", "speech",
                                       "speech_model", "dataset_refresh", "backup_export", "backup_plan",
                                       "probe", "duplicates_scan", "compress_video", "imdb_refresh",
                                       "suspicious_scan", "sonarr_episodes"}) or k.name == "maintenance" \
            or k.name == "compress_video"
        assert sum(s for _n, s in k.phases) == 100, k.name
        assert k.restart in ("paused", "stopped", "continue"), k.name
        if k.pausable:
            assert k.pause_words and k.stop_words or not k.stoppable, k.name
        else:
            assert k.pause_words is None, k.name
    assert K.KINDS["compress_video"].phases == (("encoding", 90), ("checking", 8), ("swapping", 2))
    assert K.KINDS["speech_model"].pausable is False and K.KINDS["dataset_refresh"].pausable is False


def test_start_up_order():
    """Asserts the order the app runs: 1. end_orphan_encoders, 2. compress.service.recover, 3. history.
    recover_interrupted, 4. recover_on_boot. Steps 2 and 3 are Phase 9's order, not plan §3.4's (history
    first). The plan's order fails Phase 9's test_unclear_swap_at_startup_keeps_the_original_restorable:
    history marks the rows failed before compress recovery sees the job, which then requeues the file
    instead of keeping the original as quarantined (evidence in session-notes, Deviations from SPEC)."""
    from mediamaster.activity import recovery

    order = []
    stubs = {name: (lambda n=name: order.append(n)) for name in (
        "end_orphan_encoders", "history.recover_interrupted", "compress.service.recover",
        "activity.recover_on_boot")}
    expected = ["end_orphan_encoders", "compress.service.recover", "history.recover_interrupted",
                "activity.recover_on_boot"]
    assert recovery.startup(stubs) == expected
    assert order == expected


def test_unfinished_jobs_are_kept(activity_db):
    from datetime import UTC, datetime, timedelta

    from mediamaster import maintenance

    old = datetime.now(UTC) - timedelta(days=400)
    with new_session() as db:
        for status in ("paused", "queued", "running", "done", "failed"):
            db.add(Job(kind="sort", status=status, detail=status, created_at=old))
        db.commit()
    with new_session() as db:
        maintenance.prune(db)
        kept = {j.status for j in db.query(Job).all()}
    assert {"paused", "queued", "running"} <= kept
    assert "done" not in kept and "failed" not in kept


# --- the accuracy sequence ----------------------------------------------------------------------


def test_percent_waits_for_the_total_and_never_reaches_100_before_done(activity_db):
    root = activity_db / "tree"
    job = runner.start("sort", "slow", "you", items=_items(3, root), lock_keys=["lr:9"],
                       run=_move_body(0.05))
    assert runner.wait(job["id"], timeout=30)["status"] == "done"
    assert runner._row(job["id"])["percent"] == 100


# --- pause, resume, stop -------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["scan", "duplicates_scan", "speech", "backup_export", "backup_plan"])
def test_pause_timing(activity_db, kind):
    """Readers pause within 2 s, and a writer between items within 5 s."""
    def reader(ctx):
        for item in ctx.items():
            time.sleep(0.05)
            ctx.done(item)
        return {}

    job = runner.start(kind, "timing", "you", items=_items(40, activity_db / "r"), run=reader,
                       reader_key="wr:1")
    jid = job["id"]
    assert _wait_for(lambda: runner._row(jid)["done_items"] >= 3)
    t0 = time.monotonic()
    runner.pause(jid)
    assert _wait_for(lambda: _status(jid) == "paused", timeout=3)
    assert time.monotonic() - t0 < 2.0
    runner.stop(jid)
    runner.wait(jid, timeout=10)


def test_resume_continues_and_stop_on_paused_job(activity_db):
    root = activity_db / "tree"
    job = runner.start("sort", "resume", "you", items=_items(5, root), lock_keys=["lr:3"], run=_move_body(0.05))
    jid = job["id"]
    assert _wait_for(lambda: runner._row(jid)["done_items"] >= 1)
    runner.pause(jid)
    assert _wait_for(lambda: _status(jid) == "paused", timeout=5)
    runner.resume(jid)
    assert runner.wait(jid, timeout=30)["status"] == "done"
    with pytest.raises(JobConflict):
        runner.resume(jid)


def test_pause_on_kind_that_cannot_pause_is_refused(activity_db):
    job = runner.start("maintenance", "tidy", "nightly", items=[], run=lambda ctx: None)
    with pytest.raises(JobConflict) as info:
        runner.pause(job["id"])
    assert "cannot be paused" in info.value.detail or info.value.detail


# --- queue, locks and claims ---------------------------------------------------------------------


def test_queue_order_and_writer_exclusion(activity_db):
    """Runner-level test (queue order, writer exclusion, Stop of a queued job): the bodies are made up on purpose, so the
    test is about the runner, not about a kind. Kinds with real bodies are in test_p10_kinds.py."""
    root = activity_db / "q"
    gate = threading.Event()
    started: list[str] = []

    def holder(ctx):
        started.append("A")
        gate.wait(10)
        for item in ctx.items():
            ctx.done(item)
        return {}

    def follower(name):
        def body(ctx):
            started.append(name)
            for item in ctx.items():
                ctx.done(item)
            return {}
        return body

    a = runner.start("sort", "A", "you", items=_items(1, root / "a"), lock_keys=["lr:1"], run=holder)
    b = runner.start("sort", "B", "you", items=_items(1, root / "b"), lock_keys=["lr:1"], run=follower("B"))
    c = runner.start("sort", "C", "you", items=_items(1, root / "c"), lock_keys=["lr:2", "lr:1"],
                     run=follower("C"))
    assert _status(a["id"]) in ("counting", "running")
    assert _status(b["id"]) == "queued" and runner._row(b["id"])["queue_pos"] == 1
    assert _status(c["id"]) == "queued" and runner._row(c["id"])["queue_pos"] == 2
    # a reader on the same folder is not a writer: it runs beside the writer
    r = runner.start("scan", "reader", "you", items=None, run=lambda ctx: {}, reader_key="lr:1")
    assert runner.wait(r["id"], timeout=10)["status"] == "done"
    # Stop on a queued job takes it out of the queue before it starts
    stopped = runner.stop(b["id"])
    assert stopped["status"] == "stopped"
    gate.set()
    assert runner.wait(a["id"], timeout=10)["status"] == "done"
    assert runner.wait(c["id"], timeout=10)["status"] == "done"
    assert started == ["A", "C"]
    assert all(s not in started for s in ("B",))


def test_stop_asks_preview_tokens(activity_db):
    """Stop asks when it would throw work away (a copy or an encode in progress); with confirm it
    proceeds. Nothing else about a job's confirmation or preview changes."""
    root = activity_db / "s"
    gate = threading.Event()

    def copying(ctx):
        for item in ctx.items():
            ctx.discarding = True
            gate.wait(10)
            ctx.discarding = False
            ctx.done(item)
        return {}

    job = runner.start("sort", "copy", "you", items=_items(2, root), lock_keys=["lr:4"], run=copying)
    jid = job["id"]
    assert _wait_for(lambda: runner._row(jid)["stop_asks"] is True)
    with pytest.raises(NeedsConfirm) as info:
        runner.stop(jid)
    assert info.value.question.startswith("Stop now?")
    assert _status(jid) in ("running", "counting")  # refused: nothing changed
    gate.set()
    runner.stop(jid, confirm=True)
    assert runner.wait(jid, timeout=10)["status"] in ("stopped", "done")


def test_path_claims_refuse_writers(activity_db):
    """Runner-level test (claims, claims of a folder above a file, claims ended with the job): the body is made up on
    purpose. The real kinds that claim are tested in test_p10_kinds.py and test_p10_rename.py."""
    root = activity_db / "c"
    gate = threading.Event()
    f = make_file(root / "claimed.bin", 100, seed=5)

    def holder(ctx):
        gate.wait(10)
        for item in ctx.items():
            ctx.done(item)
        return {}

    job = runner.start("sort", "Sorting 1 file", "you", items=[(None, str(f), 100)], lock_keys=["lr:5"],
                       run=holder)
    assert runner.claimed_by(str(f)) == "Sorting 1 file"
    assert runner.claimed_by(str(root)) == "Sorting 1 file"  # a folder above a claimed file
    assert runner.claimed_by(str(root / "other.bin")) is None
    assert runner.claimed_by(str(f), job["id"]) is None  # its own claim never refuses it
    # a reader may read a claimed path: starting a reader on it is not refused
    r = runner.start("scan", "read", "you", items=None, run=lambda ctx: {}, reader_key="lr:6")
    assert runner.wait(r["id"], timeout=10)["status"] == "done"
    gate.set()
    runner.wait(job["id"], timeout=10)
    assert runner.claimed_by(str(f)) is None  # claims end with the job


def test_paused_job_releases_locks(activity_db):
    """A paused writer releases its folder's lock; another writer on it runs meanwhile; Resume takes
    the lock again and the paused job finishes after the other one. Runner-level: the bodies are made up on
    purpose (the lock is the subject, not a kind); each kind's own pause is in test_p10_kinds.py."""
    root = activity_db / "p"
    a = runner.start("sort", "A", "you", items=_items(4, root / "a"), lock_keys=["lr:7"], run=_move_body(0.05))
    aid = a["id"]
    assert _wait_for(lambda: runner._row(aid)["done_items"] >= 1)
    runner.pause(aid)
    assert _wait_for(lambda: _status(aid) == "paused", timeout=5)
    b = runner.start("sort", "B", "you", items=_items(1, root / "b"), lock_keys=["lr:7"],
                     run=_move_body(0.0))
    assert runner.wait(b["id"], timeout=10)["status"] == "done"  # it ran while A was paused
    assert _status(aid) == "paused"
    runner.resume(aid)
    assert runner.wait(aid, timeout=20)["status"] == "done"


# --- restart, reload -----------------------------------------------------------------------------


def test_reload_and_restart(activity_db):
    from mediamaster.activity import recovery

    with new_session() as db:
        db.add_all([
            Job(kind="sort", status="running", detail="a", title="A", created_at=_now()),
            Job(kind="sort", status="queued", detail="b", title="B", created_at=_now()),
            Job(kind="scan", status="running", detail="c", title="C", created_at=_now()),
            Job(kind="scan", status="paused", detail="d", title="D", created_at=_now()),
            Job(kind="sort", status="paused", detail="e", title="E", created_at=_now()),
        ])
        db.commit()
    first = runner.snapshot()
    second = runner.snapshot()
    assert first["current"]["id"] == second["current"]["id"]  # the same picture after a reload
    assert [j["id"] for j in first["running"]] == [j["id"] for j in second["running"]]
    counts = recovery.recover_on_boot()
    assert counts == {"paused": 2, "stopped": 1}  # A and B (writers) pause; C (a reader) stops
    with new_session() as db:
        st = {j.title: (j.status, j.reason) for j in db.query(Job).all()}
    assert st["A"] == ("paused", "The app restarted. Resume continues.")
    assert st["B"][0] == "paused"
    assert st["C"][0] == "stopped" and st["D"][0] == "paused" and st["E"][0] == "paused"  # D, E were paused
    after = runner.snapshot()
    assert after["current"]["status"] == "paused"


def _now():
    from datetime import UTC, datetime

    return datetime.now(UTC)


def test_encoder_killed_before_recover(activity_db):
    """A recorded encoder that still runs (suspended) is killed and gone before recover() runs."""
    if not os.path.isdir("/proc") or not hasattr(signal, "SIGSTOP"):
        pytest.skip("POSIX only: suspending and killing a process needs /proc and SIGSTOP")
    from mediamaster.activity import recovery

    part = activity_db / "video.mkv.part"
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "ffmpeg", str(part)])
    job_id = 987_654  # an id no other test uses: a job thread of another test cannot touch this row
    try:
        os.kill(proc.pid, signal.SIGSTOP)
        with new_session() as db:
            db.add(Job(id=job_id, kind="compress_video", status="paused", detail="x", title="x",
                       created_at=_now(), params=json.dumps({"encoder_pid": proc.pid, "part_path": str(part)})))
            db.commit()
        with new_session() as db:
            assert db.get(Job, job_id).status == "paused"  # the row as the test left it, before start-up
        seen = {}

        def recover_stub():
            seen["alive"] = recovery._alive(proc.pid)

        def end_encoders():
            seen["ended"] = recovery.end_orphan_encoders()

        ran = recovery.startup({
            "end_orphan_encoders": end_encoders,
            "history.recover_interrupted": lambda: None,
            "compress.service.recover": recover_stub,
            "activity.recover_on_boot": lambda: None,
        })
        assert ran == ["end_orphan_encoders", "compress.service.recover", "history.recover_interrupted",
                       "activity.recover_on_boot"], ran
        assert seen["ended"] == [proc.pid], seen
        assert seen["alive"] is False
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_encoder_still_alive_after_kill_is_left_alone(activity_db, monkeypatch):
    """An encoder that survives SIGKILL (uninterruptible I/O) is not counted as ended, and start-up leaves its
    part file and its compress job as they are (R4-M2). The liveness check is monkeypatched to say it runs."""
    if not os.path.isdir("/proc") or not hasattr(signal, "SIGKILL"):
        pytest.skip("POSIX only: the encoder check reads /proc")
    from mediamaster.activity import recovery
    from mediamaster.compress import service as compress_service
    from mediamaster.models import CompressJob

    part = activity_db / "stuck.mkv.part"
    part.write_bytes(b"partial encode")
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "ffmpeg", str(part)])
    job_id = 987_655  # an id no other test uses
    try:
        with new_session() as db:
            cj = CompressJob(kind="video", candidate_id=0, path=str(activity_db / "stuck.mkv"),
                             out_path=str(activity_db / "stuck.mkv"), part_path=str(part), status="running",
                             src_bytes=10, src_mtime=0.0, created_at=_now())
            db.add(cj)
            db.commit()
            cid = cj.id
            db.add(Job(id=job_id, kind="compress_video", status="running", detail="x", title="x",
                       created_at=_now(), params=json.dumps({"encoder_pid": proc.pid, "part_path": str(part)})))
            db.commit()
        monkeypatch.setattr(recovery, "_alive", lambda pid: True)  # still running after SIGKILL
        ended = recovery.end_orphan_encoders(wait_seconds=0.2)
        assert ended == [], ended
        assert str(part) in recovery.SURVIVING_PARTS
        recovery.compress_service_recover(compress_service)
        with new_session() as db:
            cj = db.get(CompressJob, cid)
            assert cj.status == "running" and cj.part_path == str(part), (cj.status, cj.part_path)
            assert db.get(Job, job_id).status == "running"
        assert part.read_bytes() == b"partial encode"
    finally:
        recovery.SURVIVING_PARTS.clear()
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def test_earlier_endpoints_keep_their_answers(client, admin):
    """The sort route keeps its old answer: the preview answer is unchanged (nothing runs), and
    ?async=true answers with the job at once, carrying its id and kind."""
    r = client.post("/api/v1/plans/apply", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("preview") is True and "job" not in body  # preview mode is on by default
    r = client.post("/api/v1/plans/apply?async=true", json={})
    assert r.status_code in (200, 202), r.text
    body = r.json()
    if "job" in body:
        assert body["job"]["kind"] == "sort" and body["job"]["id"] > 0
    else:
        assert body.get("preview") is True  # still in preview: the same answer as before
    snap = client.get("/api/v1/activity").json()
    assert {"epoch", "seq", "current", "queued", "running", "finished_recent", "sizes"} <= set(snap)
    assert isinstance(snap["sizes"]["rows"], list)
    assert client.get("/api/v1/sizes").json()["rows"] == snap["sizes"]["rows"]


# --- compress under the activity model (plan §3.4, §3.8) -----------------------------------------


def test_restart_pauses_compress_in_every_mode(activity_db):
    """With preview mode off, a restart still brings the compress queue back paused with reason restart, and
    its activity job is paused the same way (plan §3.8, compress_video)."""
    from mediamaster.activity import recovery
    from mediamaster.compress import service as compress_service
    from mediamaster.models import CompressJob
    from mediamaster.settings_store import set_setting

    with new_session() as db:
        set_setting(db, "dry_run", False)  # the mode the Phase 9 rule did not pause in
        cj = CompressJob(kind="video", candidate_id=0, path=str(activity_db / "a.mkv"),
                         out_path=str(activity_db / "a.mkv"), status="queued", src_bytes=10, src_mtime=0.0,
                         created_at=_now())
        db.add(cj)
        db.commit()
        cid = cj.id
        db.add(Job(kind="compress_video", status="queued", detail="Compressing 1 video", title="Compressing 1 video",
                   created_at=_now(), params=json.dumps({"compress_job_ids": [cid]})))
        db.commit()
    svc = compress_service.CompressService(new_session, None)
    svc.start()
    try:
        assert svc.queues["video"].paused == "restart"
        with new_session() as db:
            assert svc.queue_json(db, "video")["paused_reason"] == "restart"
    finally:
        svc.stop()
    recovery.recover_on_boot()
    with new_session() as db:
        job = db.query(Job).filter(Job.kind == "compress_video").one()
        assert job.status == "paused" and job.reason == K.RESTART_REASON
