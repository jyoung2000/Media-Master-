"""Independent review of Phase 10 Part 2 (docs/audits/2026-11-30-phase10-part2-review.md).

Each test reproduces one finding. They were marked xfail(strict=True) while the findings were open; the fix
pass removed each mark when its fix landed (each failed on the old code with --runxfail). The tests at the
end cover findings the review found by reading (P2-M4, M6, M8, M9). Generated fixtures only, in tmp_path.
Linux only where a process is involved.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime

import pytest

from p10_fixtures import settle_job_runner
from p10_fixtures import make_file

from mediamaster import sizes
from mediamaster.activity import kinds as K
from mediamaster.activity import recovery
from mediamaster.activity.runner import runner
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.models import Job, JobItem, JournalOp, LibraryRoot


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
def review_db(tmp_path):
    init_db(tmp_path / "review.db")
    yield tmp_path
    settle_job_runner(timeout=10)
    dispose_db()


def _wait_for(pred, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def _roots(tmp_path, *names: str) -> dict[str, str]:
    """Library folders (one per name) and their size keys."""
    keys = {}
    with new_session() as db:
        for i, name in enumerate(names):
            r = LibraryRoot(category=("movie", "tv", "anime")[i % 3], path=str(tmp_path / "lib" / name),
                            organize_in_place=True, deletions_allowed=False)
            db.add(r)
            db.commit()
            keys[name] = f"lr:{r.id}"
    return keys


def _size_rows() -> dict:
    with new_session() as db:
        return {(r["scope"], r["key"]): r for r in sizes.snapshot(db)}


def _done_row(db, op: str, src: str, dst: str, size: int, undoes: int | None = None) -> JournalOp:
    """A journal row written pending (journal before the write), then marked done, as the writers do."""
    j = JournalOp(batch="b", op=op, src=src, dst=dst, size=size, status="pending", undoes=undoes,
                  created_at=_now())
    db.add(j)
    db.commit()
    j.status = "done"
    db.commit()
    return j


# --- P2-I1: a writer job takes over another job's claim instead of being refused by it ---------------


def test_writer_job_is_refused_by_a_queued_compress_claim(review_db):
    """A compress item queued on a file claims it (plan §3.4). A sort job over the same file must be
    refused with "In use by a running job: ...". Today runner.start() overwrites the claim with the
    sort's own job id, so the sort's own check (apply._claimed_by_other) finds nothing, and when the
    sort ends the compress item's claim is gone too."""
    from mediamaster.organize.apply import _claimed_by_other

    f = make_file(review_db / "lib" / "Movies" / "a.mkv", 1000, seed=1)
    comp = runner.open_external("compress_video", "Compressing 1 video", [(None, str(f), 1000)], claims=[str(f)])
    assert runner.claimed_by(str(f)) == "Compressing 1 video"
    seen: dict = {}

    def body(ctx):
        for item in ctx.items():
            seen["refusal"] = _claimed_by_other(ctx, item["path"])  # the real sort's check
            ctx.done(item, "refused" if seen["refusal"] else "done")
        return {}

    job = runner.start("sort", "Sorting 1 file", items=[(None, str(f), 1000)], lock_keys=["lr:1"], run=body)
    runner.wait(job["id"], timeout=10)
    still = runner.claimed_by(str(f))
    runner.close_external(comp["id"], "stopped")
    assert seen.get("refusal") == "In use by a running job: Compressing 1 video. Wait or stop it."
    assert still == "Compressing 1 video"  # the compress item's claim outlives the refused sort


# --- P2-I2: size totals lose changes made in another session (read-modify-write of cached rows) ------


def test_size_totals_keep_a_change_committed_between_read_and_write(review_db, monkeypatch):
    """sizes._bump reads the SizeTotal row (a SELECT outside any write transaction: pysqlite opens one only
    at the first UPDATE), adds in Python and writes the absolute figure back. Two writers on different
    threads (a sort job and the compress swap, or a scan's reconcile; both touch the shared `library` and
    `all` rows) can interleave between that read and that write, and the first commit is lost. The
    interleaving is made deterministic here: the second writer commits right after the first one has read
    the folder row."""
    keys = _roots(review_db, "Movies")
    lib = review_db / "lib" / "Movies"
    with new_session() as s0:
        _done_row(s0, "copy", "/elsewhere/a", str(lib / "a.mkv"), 10)  # the rows exist from here on
    s1, s2 = new_session(), new_session()
    real_row, fired = sizes._row, []

    def interleaved(db, scope, key):
        row = real_row(db, scope, key)
        if db is s1 and not fired:
            fired.append(1)
            _done_row(s2, "copy", "/elsewhere/b", str(lib / "b.mkv"), 20)  # the other thread's commit
        return row

    monkeypatch.setattr(sizes, "_row", interleaved)
    try:
        _done_row(s1, "copy", "/elsewhere/c", str(lib / "c.mkv"), 30)
    finally:
        s1.close()
        s2.close()
    folder = _size_rows()[("folder", keys["Movies"])]
    assert (folder["files"], folder["bytes"]) == (3, 60), folder


# --- P2-I3: reverting a revert counts the move twice --------------------------------------------------


def test_revert_of_a_revert_counts_the_move_once(review_db):
    """Sort (move A->B), revert it (move B->A, the first row undone), revert the revert (move A->B again,
    the reversal undone, and apply._restore_prior brings the first row back to done, exactly as
    revert_ops does). The hook counts every row that *enters* done, so the revived first row moves the
    totals a second time: the target folder shows two files where one file is."""
    from mediamaster.organize.apply import _restore_prior

    keys = _roots(review_db, "Movies", "TV")
    a, b = review_db / "lib" / "Movies" / "x.mkv", review_db / "lib" / "TV" / "x.mkv"
    with new_session() as db:
        r1 = _done_row(db, "move", str(a), str(b), 100)
        r2 = _done_row(db, "move", str(b), str(a), 100, undoes=r1.id)
        r1.status = "undone"
        db.commit()
        r3 = JournalOp(batch="c", op="move", src=str(a), dst=str(b), size=100, status="pending", undoes=r2.id,
                       created_at=_now())
        db.add(r3)
        db.commit()
        r3.status, r2.status = "done", "undone"
        db.commit()
        _restore_prior(db, r2)  # the row r2 reversed (r1) comes back into effect
        db.commit()
    rows = _size_rows()
    tv, movies = rows[("folder", keys["TV"])], rows[("folder", keys["Movies"])]
    # No scan ran, so both folders started at 0: one net move Movies -> TV is -1 / +1 file.
    assert (tv["files"], tv["bytes"]) == (1, 100), tv
    assert (movies["files"], movies["bytes"]) == (-1, -100), movies


# --- P2-I4: a graceful shutdown stops a running writer job, so the restart cannot resume it ------------


def test_shutdown_leaves_a_running_writer_resumable(review_db):
    """app.py's lifespan end calls runner.shutdown(), which sets Stop on every job: a sort in progress ends
    `stopped`, its pending items `stopped`. The next start-up finds nothing unfinished, so the plan's
    restart rule (a writer comes back `paused`, "The app restarted. Resume continues.") never applies."""
    root = review_db / "tree"
    items = [(None, str(make_file(root / f"f{i}.bin", 512, seed=i)), 512) for i in range(6)]

    def body(ctx):
        for item in ctx.items():
            time.sleep(0.2)
            ctx.done(item)
        return {}

    job = runner.start("sort", "Sorting 6 files", items=items, lock_keys=["lr:1"], run=body)
    assert _wait_for(lambda: runner.job(job["id"])["done_items"] >= 1)
    runner.shutdown(timeout=10)  # what the app does when it is stopped (app.py lifespan)
    recovery.recover_on_boot()  # the next start-up's step 4
    row = runner.job(job["id"])
    assert row["status"] == "paused", row
    assert row["reason"] == K.RESTART_REASON


# --- P2-I5: the item in progress at a crash is never settled -------------------------------------------


def test_item_running_at_a_crash_is_settled_after_resume(review_db, monkeypatch):
    """The app dies while item 2 of 3 runs. recover_on_boot pauses the job but leaves the item `running`
    (only external readers' items go back to pending), rebuild_claims skips it (pending items only), and
    Resume runs pending items only. The resumed job ends `done` with 2 of 3 items processed and the third
    `stopped`: the final done figures do not equal the totals (plan §3.3), and its path was not claimed."""
    paths = [str(make_file(review_db / "t" / f"f{i}.bin", 100, seed=i)) for i in range(3)]
    with new_session() as db:
        job = Job(kind="nfo", status="running", detail="Writing 3 NFO files", title="Writing 3 NFO files",
                  who="you", params=json.dumps({"lock_keys": ["lr:1"]}), total_known=True, total_items=3,
                  total_bytes=300, done_items=1, done_bytes=100, created_at=_now())
        db.add(job)
        db.flush()
        for i, (state, p) in enumerate(zip(("done", "running", "pending"), paths, strict=True)):
            db.add(JobItem(job_id=job.id, seq=i, path=p, size=100, state=state, bytes_done=0))
        db.commit()
        jid = job.id
    def body(ctx):
        for item in ctx.items():
            ctx.done(item)
        return {}

    # The resumer is registered before the restart, as the app does at import: a paused kind with no resumer
    # is stopped by the restart policy (B-M3), so Resume could not continue it otherwise.
    monkeypatch.setitem(runner.resumers, "nfo", body)
    recovery.recover_on_boot()
    claimed = runner.claimed_by(paths[1])
    runner.resume(jid)
    row = runner.wait(jid, timeout=10)
    assert claimed is not None  # the file it was on is still the job's after the restart
    assert row["status"] != "done" or row["done_items"] == row["total_items"], row


# --- P2-I6: start-up kills an ffmpeg that does not name the job's file ----------------------------------


def test_end_orphan_encoders_spares_an_ffmpeg_that_is_not_the_jobs(review_db):
    """Plan §3.4: SIGKILL only a recorded pid whose cmdline is ffmpeg *and names the job's part_path*. A
    compress test records its sample encoder without a path (service._test: set_encoder(owner, pid)), so
    after a crash and a reboot any ffmpeg that got the same pid (a media server's transcoder) is killed."""
    if not os.path.isdir("/proc"):
        pytest.skip("POSIX only: needs /proc")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "ffmpeg", "-i",
                              str(review_db / "someone-elses.mkv")])
    try:
        with new_session() as db:
            db.add(Job(kind="compress_test", status="running", detail="t", title="Testing compression of 1 video",
                       created_at=_now(), params=json.dumps({"encoder_pid": other.pid})))
            db.commit()
        ended = recovery.end_orphan_encoders(wait_seconds=2)
        assert other.pid not in ended
        assert other.poll() is None
    finally:
        if other.poll() is None:
            other.kill()
        other.wait()


# --- P2-M1: a background scan of a library folder that is already being scanned now answers 409 ---------


def test_background_library_scan_of_a_busy_folder_keeps_its_old_answer(client, admin, tmp_path, monkeypatch):
    """Before Part 2, POST /libraries/{id}/scan (no wait) had no busy check and answered 200
    {"status": "started"} while the folder was already being scanned (the background task swallowed
    ScanBusy; da53364 organize_routes.py:212-224). Plan §3.9: every route keeps today's default answer,
    with `job` added. Part 2 answers 409 instead. (The watch-rule route already answered 409 before.)"""
    from mediamaster import watcher
    from mediamaster.models import WatchRule

    (tmp_path / "Movies").mkdir()
    rid = client.post("/api/v1/watch-rules", json={"path": str(tmp_path / "Movies"),
                                                   "stability_seconds": 0}).json()["id"]
    with new_session() as db:
        root = LibraryRoot(category="movie", path=str(tmp_path / "Movies"), organize_in_place=True,
                           deletions_allowed=False)
        db.add(root)
        db.commit()
        db.get(WatchRule, rid).library_id = root.id
        db.commit()
        lib_id = root.id
    monkeypatch.setattr(watcher, "is_scanning", lambda _rid: True)  # a scan of this folder is running
    r = client.post(f"/api/v1/libraries/{lib_id}/scan")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "started"


# --- findings without a reproduction in the review: regression tests for the fixes (P2-M4, M6, M8, M9) ----


def test_events_from_two_threads_arrive_in_seq_order():
    """P2-M4: seq is given on the loop, in delivery order. Two publishing threads cannot make a subscriber
    see 6 before 5, and every number arrives (no gap, no event without a seq)."""
    import asyncio
    import threading

    from mediamaster.events import EventBus

    async def main() -> list[int]:
        bus_ = EventBus()
        bus_.bind_loop(asyncio.get_running_loop())
        frames = bus_.stream(heartbeat_seconds=30)
        await frames.__anext__()  # retry
        await frames.__anext__()  # heartbeat: the subscriber is registered now

        def publish(tag: str) -> None:
            for i in range(300):
                bus_.publish("job", {"tag": tag, "i": i})

        threads = [threading.Thread(target=publish, args=(t,)) for t in "ab"]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        seqs = []
        for _ in range(600):
            frame = await frames.__anext__()
            seqs.append(json.loads(frame.split("data: ", 1)[1].strip())["seq"])
        await frames.aclose()
        return seqs

    seqs = asyncio.run(main())
    assert seqs == list(range(seqs[0], seqs[0] + 600)), seqs[:20]


def test_snapshot_lists_only_the_last_twenty_finished_jobs(review_db):
    """P2-M6: the snapshot reads the unfinished jobs and the last 20 finished ones, not every job row."""
    for _ in range(25):
        runner.wait(runner.start("nfo", "Writing 0 NFO files", items=[], lock_keys=["lr:9"],
                                 run=lambda ctx: {})["id"], timeout=10)
    snap = runner.snapshot()
    assert len(snap["finished_recent"]) == 20
    assert all(j["status"] == "done" for j in snap["finished_recent"])
    assert [j["id"] for j in snap["finished_recent"]] == sorted((j["id"] for j in snap["finished_recent"]),
                                                               reverse=True)


def test_a_stopped_job_keeps_its_result_and_its_change_batch(review_db):
    """P2-M8: a body that reports its result and batch and is then stopped keeps both (the sort's stats)."""
    f = make_file(review_db / "t" / "a.bin", 10, seed=1)
    reported = threading.Event()

    def body(ctx):
        ctx.set_result({"applied": 1})
        ctx.set_batch("b" * 32)
        reported.set()
        while True:
            ctx.checkpoint()
            time.sleep(0.01)

    job = runner.start("sort", "Sorting 1 file", items=[(None, str(f), 10)], lock_keys=["lr:1"], run=body)
    # This body never starts an item, so the job stays "counting" (its first item has not started): wait for
    # the body to report its result and batch, not for "running".
    assert reported.wait(10)
    assert runner.job(job["id"])["status"] in ("counting", "running")
    runner.stop(job["id"])
    row = runner.wait(job["id"], timeout=10)
    assert row["status"] == "stopped", row
    assert row["result"] == {"applied": 1}, row
    assert row["change_batch"] == "b" * 32, row


def test_unknown_job_answers_404(client, admin):
    """P2-M9: pause, resume and stop of a job id that does not exist answer 404 (not 409)."""
    for action in ("pause", "resume", "stop"):
        r = client.post(f"/api/v1/jobs/999999/{action}")
        assert r.status_code == 404, (action, r.text)
