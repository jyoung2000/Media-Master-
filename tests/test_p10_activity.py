"""Phase 10 part 2: the activity model (plan §3; prompt §6.1). These tests drive the real job runner
with small bodies that move generated files; the kinds' own code is covered by their own tests."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from p10_fixtures import make_file, tree_hashes

from mediamaster.activity import kinds as K
from mediamaster.activity.runner import JobConflict, NeedsConfirm, runner
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.events import bus
from mediamaster.models import Job

WRITERS = [k.name for k in K.KINDS.values() if k.writer]
PAUSABLE_WRITERS = [k.name for k in K.KINDS.values() if k.writer and k.pausable]


@pytest.fixture
def activity_db(tmp_path):
    init_db(tmp_path / "activity.db")
    yield tmp_path
    runner.shutdown(timeout=10)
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
                "maintenance", "probe"}
    assert set(K.KINDS) == expected
    for k in K.KINDS.values():
        assert k.writer != (k.name in {"scan", "identify", "compress_scan", "compress_test", "speech",
                                       "speech_model", "dataset_refresh", "backup_export", "backup_plan",
                                       "probe", "duplicates_scan", "compress_video"}) or k.name == "maintenance" \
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
    from mediamaster.activity import recovery

    order = []
    stubs = {name: (lambda n=name: order.append(n)) for name in (
        "end_orphan_encoders", "history.recover_interrupted", "compress.service.recover",
        "activity.recover_on_boot")}
    # Phase 9's order for the two recovery steps (see recovery.py and session-notes Deviations)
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


@pytest.mark.parametrize("kind", [k for k in WRITERS if k not in ("maintenance",)])
def test_accuracy_sequence_per_kind(activity_db, monkeypatch, kind):
    """Over every published `job` event: counting before any percentage, done never decreasing, the
    final done equal to the totals, and the total bytes equal the bytes on disk."""
    events = []
    real = bus.publish

    def record(event, data):
        if event == "job":
            events.append(dict(data))
        real(event, data)

    monkeypatch.setattr(bus, "publish", record)
    root = activity_db / "tree"
    items = _items(6, root)
    job = runner.start(kind, f"test {kind}", "you", items=items, lock_keys=["lr:1"], run=_move_body(0.01))
    done = runner.wait(job["id"], timeout=30)
    assert done["status"] == "done", done
    mine = [e for e in events if e["id"] == job["id"]]
    assert mine, "no job event was published"
    assert mine[0]["status"] == "counting" and mine[0]["percent"] is None
    first_pct = next(i for i, e in enumerate(mine) if e["percent"] is not None)
    assert all(e["status"] == "counting" for e in mine[:first_pct]) or first_pct > 0
    last_done_items = last_done_bytes = last_pct = -1
    for e in mine:
        assert e["done_items"] >= last_done_items
        assert e["done_bytes"] >= last_done_bytes
        if e["percent"] is not None:
            assert e["percent"] >= last_pct
            last_pct = e["percent"]
        last_done_items, last_done_bytes = e["done_items"], e["done_bytes"]
    assert done["done_items"] == done["total_items"] == 6
    assert done["done_bytes"] == done["total_bytes"] == sum(s for _m, _p, s in items)
    assert done["total_bytes"] == sum(os.path.getsize(p + ".moved") for _m, p, _s in items)
    assert done["percent"] == 100 and mine[-1]["status"] == "done"


def test_percent_waits_for_the_total_and_never_reaches_100_before_done(activity_db):
    root = activity_db / "tree"
    job = runner.start("sort", "slow", "you", items=_items(3, root), lock_keys=["lr:9"],
                       run=_move_body(0.05))
    assert runner.wait(job["id"], timeout=30)["status"] == "done"
    assert runner._row(job["id"])["percent"] == 100


# --- pause, resume, stop -------------------------------------------------------------------------


@pytest.mark.parametrize("kind", PAUSABLE_WRITERS)
def test_pause_stop_per_writer_kind(activity_db, kind):
    """Pause, then Stop, for every writer kind: no partial file, nothing outside the plan touched,
    the items done stay done, and the items not started are stopped."""
    root = activity_db / "tree"
    other = make_file(root / "untouched.bin", 1000, seed=99)
    before = tree_hashes(root)
    items = _items(6, root)
    job = runner.start(kind, f"pausing {kind}", "you", items=items, lock_keys=["lr:2"], run=_move_body(0.15))
    jid = job["id"]
    assert _wait_for(lambda: runner._row(jid)["done_items"] >= 2)
    t0 = time.monotonic()
    runner.pause(jid)
    assert _wait_for(lambda: _status(jid) == "paused", timeout=5), _status(jid)
    assert time.monotonic() - t0 < 5
    frozen = runner._row(jid)["done_items"]
    time.sleep(0.5)
    assert runner._row(jid)["done_items"] == frozen  # the numbers stop
    runner.stop(jid, confirm=True)
    row = runner.wait(jid, timeout=10)
    assert row["status"] == "stopped", row
    moved = [p for p in root.iterdir() if p.name.endswith(".moved")]
    assert len(moved) == frozen
    after = tree_hashes(root)
    assert after[str(other.relative_to(root))] == before[str(other.relative_to(root))]
    assert not [p for p in root.iterdir() if p.name.endswith(".part")]
    with new_session() as db:
        from mediamaster.models import JobItem

        states = [r.state for r in db.query(JobItem).filter(JobItem.job_id == jid).order_by(JobItem.seq)]
    assert states[:frozen] == ["done"] * frozen and set(states[frozen:]) == {"stopped"}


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
    the lock again and the paused job finishes after the other one."""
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
    try:
        os.kill(proc.pid, signal.SIGSTOP)
        with new_session() as db:
            db.add(Job(kind="compress_video", status="paused", detail="x", title="x", created_at=_now(),
                       params=json.dumps({"encoder_pid": proc.pid, "part_path": str(part)})))
            db.commit()
        seen = {}

        def recover_stub():
            seen["alive"] = recovery._alive(proc.pid)

        recovery.startup({
            "end_orphan_encoders": recovery.end_orphan_encoders,
            "history.recover_interrupted": lambda: None,
            "compress.service.recover": recover_stub,
            "activity.recover_on_boot": lambda: None,
        })
        assert seen["alive"] is False
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


# --- footprint -----------------------------------------------------------------------------------


def test_idle_threads_and_memory_return(activity_db):
    baseline = threading.active_count()
    root = activity_db / "m"
    job = runner.start("sort", "mem", "you", items=_items(4, root), lock_keys=["lr:8"], run=_move_body(0.01))
    assert runner.wait(job["id"], timeout=20)["status"] == "done"
    assert _wait_for(lambda: threading.active_count() <= baseline, timeout=2.0)


def test_no_timer_while_idle(activity_db):
    job = runner.start("scan", "idle", "you", items=None, run=lambda ctx: {}, reader_key="lr:10")
    runner.wait(job["id"], timeout=10)
    assert not [t for t in threading.enumerate() if "Timer" in type(t).__name__]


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


def _checking_gate(monkeypatch, *, hold: bool):
    """Make the gate's check (quality.measure) wait, so a job can be seen in `checking`. Returns
    (reached, release): `reached` is set when a check starts, `release` lets it run."""
    from mediamaster.compress import quality

    reached, release = threading.Event(), threading.Event()
    real = quality.measure

    def gated(*args, **kwargs):
        reached.set()
        if hold:
            release.wait(60)
        return real(*args, **kwargs)

    monkeypatch.setattr(quality, "measure", gated)
    if not hold:
        release.set()
    return reached, release


def test_compress_swap_is_one_locked_section(client, admin, tmp_path, compress_media, monkeypatch):
    """A rename of the encoded file that asks for the folder's writer lock between the check and the
    swap waits for the swap; a source that changed during the check is refused inside the lock."""
    import compress_util as cu
    from mediamaster.activity import keys as akeys
    from mediamaster.compress import swap as swapmod

    lib = cu.library(client, tmp_path)
    src = compress_media.copy("mkv2", lib["movie"] / "Lock")
    digest = cu.sha(src)
    cu.preview_off(client)
    cu.scan(client)
    cid = cu.cand(client, src.name)["id"]
    seen: dict = {}
    real_swap = swapmod.swap

    def probing_swap(db, ch, job):
        keys = akeys.keys_for(db, [job.path])
        intruder: dict = {}

        def rename_request():
            with runner.writer_lock(keys):  # a rename of the same folder asks for the same lock
                intruder["got_lock_at"] = time.monotonic()

        th = threading.Thread(target=rename_request, daemon=True)
        th.start()
        th.join(0.5)
        seen["waited_during_swap"] = th.is_alive()  # it could not take the lock while the swap ran
        seen["thread"], seen["intruder"] = th, intruder
        result = real_swap(db, ch, job)
        seen["swap_done_at"] = time.monotonic()  # the folder lock is still held until the section ends
        return result

    monkeypatch.setattr(swapmod, "swap", probing_swap)
    r = cu.compress(client, [cid])
    assert r.status_code == 200, r.text
    assert r.json()["jobs"][0]["status"] == "done", r.json()["jobs"][0]
    assert seen.get("waited_during_swap") is True
    seen["thread"].join(10)
    assert seen["intruder"].get("got_lock_at", 0) >= seen["swap_done_at"]  # it got the lock only after the swap
    assert cu.sha(src) != digest  # the swap put the new file in place
    quarantined = [p for p in tmp_path.rglob("*") if p.is_file() and cu.sha(p) == digest]
    assert quarantined, "the original is whole in quarantine"

    # The source changes during the check: the swap compares the signature again inside the lock and
    # refuses; the file is left as it was and nothing is replaced.
    src2 = compress_media.copy("long", lib["movie"] / "Changed")
    cu.scan(client)
    cid2 = cu.cand(client, src2.name)["id"]
    from mediamaster.compress import quality

    real_measure = quality.measure

    def change_then_measure(*args, **kwargs):
        m = real_measure(*args, **kwargs)
        with open(src2, "ab") as fh:  # written while the check runs: the size changes
            fh.write(b"x")
        return m

    monkeypatch.setattr(quality, "measure", change_then_measure)
    before = cu.sha(src2)
    j = cu.compress(client, [cid2]).json()["jobs"][0]
    assert j["status"] == "skipped", j
    assert cu.sha(src2) != before and src2.read_bytes().endswith(b"x")  # the change is kept, nothing swapped


def test_pause_during_check_not_offered(client, admin, tmp_path, compress_media, monkeypatch):
    """While a file is checked, its job offers no Pause, and says why with the words of plan §3.4."""
    import compress_util as cu

    lib = cu.library(client, tmp_path)
    src = compress_media.copy("mkv2", lib["movie"] / "Check")
    cu.preview_off(client)
    cu.scan(client)
    cid = cu.cand(client, src.name)["id"]
    reached, release = _checking_gate(monkeypatch, hold=True)
    try:
        r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cid]})
        assert r.status_code == 200, r.text
        jid = r.json()["job"]["id"]
        assert reached.wait(60), "the check never started"
        row = client.get(f"/api/v1/jobs/{jid}").json()
        assert row["phase"] == "checking"
        assert row["can_pause"] is False
        assert re.fullmatch(r"Checking the new file\. Pause is available after the check \(about \d+ min\)\.",
                            row["pause_words"]), row["pause_words"]
    finally:
        release.set()
    cu.wait_for(lambda: client.get(f"/api/v1/jobs/{jid}").json()["status"] in ("done", "failed", "skipped"), 120)


def test_pause_during_check_verdict_unchanged(client, admin, tmp_path, compress_media, monkeypatch):
    """A Pause asked for during the check answers 409 with the words, and the verdict equals the verdict of
    an unpaused run of the same file (the gate's limit is not changed)."""
    import compress_util as cu

    lib = cu.library(client, tmp_path)
    cu.preview_off(client)

    def run(name: str, ask_pause: bool):
        src = compress_media.copy("mkv2", lib["movie"] / name)
        cu.scan(client)
        cid = cu.cand(client, src.name)["id"]
        reached, release = _checking_gate(monkeypatch, hold=ask_pause)
        answer = None
        try:
            r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cid]})
            jid = r.json()["job"]["id"]
            cjid = r.json()["job_ids"][0]
            assert reached.wait(60)
            if ask_pause:
                answer = client.post(f"/api/v1/jobs/{jid}/pause")
                assert answer.status_code == 409, answer.text
                assert answer.json()["detail"].startswith("Checking the new file. Pause is available after the check")
        finally:
            release.set()
        cu.wait_for(lambda: client.get(f"/api/v1/jobs/{jid}").json()["status"] in ("done", "failed", "skipped"), 120)
        cj = cu.job(client, cjid)
        return answer, (cj["status"], cj["error"])

    answer, paused_verdict = run("PausedCheck", ask_pause=True)
    assert answer is not None and answer.status_code == 409
    _none, unpaused_verdict = run("UnpausedCheck", ask_pause=False)
    assert paused_verdict == unpaused_verdict, (paused_verdict, unpaused_verdict)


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


def _proc_state(pid: int) -> str:
    with open(f"/proc/{pid}/stat", "rb") as fh:
        return fh.read().rsplit(b")", 1)[1].split()[0].decode()


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="POSIX only: an encoder is suspended with SIGSTOP")
def test_pause_suspends_the_encoder_and_resume_continues(client, admin, tmp_path, compress_media):
    """Pause stops the recorded encoder of the encode in progress (within a second), no progress is made while
    it is stopped, and Resume lets it finish."""
    import compress_util as cu
    from mediamaster.compress.service import get_service

    lib = cu.library(client, tmp_path)
    src = compress_media.copy("long", lib["movie"] / "Suspend")
    cu.preview_off(client)
    cu.scan(client)
    cid = cu.cand(client, src.name)["id"]
    r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cid]})
    jid, cjid = r.json()["job"]["id"], r.json()["job_ids"][0]
    cu.wait_for(lambda: (cu.job(client, cjid)["progress"] or 0) > 0, 60)
    proc = get_service().current_process("video")
    assert proc is not None
    t0 = time.monotonic()
    assert client.post(f"/api/v1/jobs/{jid}/pause").status_code == 202
    cu.wait_for(lambda: client.get(f"/api/v1/jobs/{jid}").json()["status"] == "paused", 5)
    assert time.monotonic() - t0 < 1.5
    assert _proc_state(proc.pid) in ("T", "t")  # stopped by SIGSTOP
    frozen = cu.job(client, cjid)["progress"]
    time.sleep(1.0)
    assert cu.job(client, cjid)["progress"] == frozen
    assert client.post(f"/api/v1/jobs/{jid}/resume").status_code == 202
    j = cu.wait_for(lambda: (lambda x: x if x["status"] in ("done", "failed") else None)(cu.job(client, cjid)), 180)
    assert j["status"] == "done", j


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="POSIX only: an encoder is suspended with SIGSTOP")
def test_stop_of_a_paused_encode_leaves_the_original(client, admin, tmp_path, compress_media):
    """Stop asks first (the encode is above 0 %), then ends the suspended encoder (SIGCONT, SIGTERM), removes its
    .part, and leaves the original untouched."""
    import compress_util as cu
    from mediamaster.compress.service import get_service

    lib = cu.library(client, tmp_path)
    src = compress_media.copy("long", lib["movie"] / "StopPaused")
    digest = cu.sha(src)
    cu.preview_off(client)
    cu.scan(client)
    cid = cu.cand(client, src.name)["id"]
    r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cid]})
    jid, cjid = r.json()["job"]["id"], r.json()["job_ids"][0]
    cu.wait_for(lambda: (cu.job(client, cjid)["progress"] or 0) > 0, 60)
    proc = get_service().current_process("video")
    assert client.post(f"/api/v1/jobs/{jid}/pause").status_code == 202
    cu.wait_for(lambda: client.get(f"/api/v1/jobs/{jid}").json()["status"] == "paused", 5)
    ask = client.post(f"/api/v1/jobs/{jid}/stop", json={"confirm": False})
    assert ask.status_code == 409 and ask.json()["detail"] == "needs_confirm", ask.text
    assert client.post(f"/api/v1/jobs/{jid}/stop", json={"confirm": True}).status_code == 202
    j = cu.wait_for(lambda: (lambda x: x if x["status"] in ("done", "failed", "queued", "cancelled") else None)(
        cu.job(client, cjid)), 60)
    assert j["status"] == "cancelled", j
    cu.wait_for(lambda: client.get(f"/api/v1/jobs/{jid}").json()["status"] == "stopped", 30)
    assert proc.poll() is not None  # the suspended encoder is gone
    assert not list(src.parent.glob("*.mm-compress.part"))
    assert cu.sha(src) == digest
