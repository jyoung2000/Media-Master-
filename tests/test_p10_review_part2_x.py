"""Cross-check of two other reviews of Phase 10 Part 2 (docs/audits/2026-11-30-phase10-part2-crosscheck.md).

Each test reproduces, against this code line, one finding of review a
(docs/audits/2026-11-30-phase10-part2-review-a.md, ids A-...) or review b
(docs/audits/2026-11-30-phase10-part2-review-b.md, ids B-...) that still holds here. Each is
xfail(strict=True): it fails today, and the fix pass removes the mark with its fix. Written against this
line's API (the other line's helpers are not imported). Generated fixtures only, in tmp_path. Linux only
where a process is involved. Two tests use the app and one a real ffmpeg sample encode; the rest drive the
runner, the size hook or recovery directly.
"""

from __future__ import annotations

import inspect
import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from p10_fixtures import settle_job_runner
from p10_fixtures import make_file

from mediamaster import sizes
from mediamaster.activity import kinds as K
from mediamaster.activity import recovery
from mediamaster.activity import runner as runner_mod
from mediamaster.activity.runner import JobConflict, runner
from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.models import Job, JobItem, JournalOp, LibraryRoot, MediaFile

POSIX_SUSPEND = pytest.mark.skipif(not hasattr(signal, "SIGSTOP") or not os.path.isdir("/proc"),
                                   reason="POSIX with /proc only: an encoder is suspended with SIGSTOP")


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
def xdb(tmp_path):
    init_db(tmp_path / "cross.db")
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


def _status(jid: int) -> str:
    return (runner.job(jid) or {}).get("status")


def _proc_state(pid: int) -> str:
    with open(f"/proc/{pid}/stat", "rb") as fh:
        return fh.read().rsplit(b")", 1)[1].split()[0].decode()


def _sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])


def _insert_job(kind: str, status: str, paths: list[str] = (), title: str | None = None) -> int:
    """A job row as a run leaves it when the app dies (no thread behind it), with pending items."""
    now = _now()
    with new_session() as db:
        j = Job(kind=kind, status=status, detail=title or kind, title=title or kind, who="you",
                params=json.dumps({"lock_keys": ["lr:1"]} if K.kind(kind).writer else {}),
                total_known=True, total_items=len(paths), total_bytes=10 * len(paths), done_items=0,
                done_bytes=0, can_pause=False, can_stop=False, created_at=now, updated_at=now)
        db.add(j)
        db.flush()
        db.add_all(JobItem(job_id=j.id, seq=i, path=p, size=10, state="pending", bytes_done=0)
                   for i, p in enumerate(paths))
        db.commit()
        return j.id


# --- B-B1: a writer queued behind a writer that then pauses never starts; wait() hangs ----------------------


def test_queued_writer_starts_when_the_writer_ahead_of_it_pauses(xdb):
    """B is queued on A's folder before A pauses. A's pause releases its keys (plan §3.4), so B must start
    then, and a waiting request on B must come back (compat rule: no request hangs behind a paused
    writer). Today checkpoint() releases the keys but never dispatches, and _settled() looks only at jobs
    still in the queue, so B stays queued and wait() runs to its timeout."""
    gate = threading.Event()

    def slow(ctx):
        for item in ctx.items():
            gate.wait(5)
            ctx.done(item)
        return {}

    a_items = [(None, str(make_file(xdb / "a" / f"f{i}.bin", 10, seed=i)), 10) for i in range(3)]
    a = runner.start("sort", "A", items=a_items, lock_keys=["lr:1"], run=slow)
    b = runner.start("sort", "B", items=[(None, str(make_file(xdb / "b" / "g.bin", 10, seed=9)), 10)],
                     lock_keys=["lr:1"], run=lambda ctx: [ctx.done(i) for i in ctx.items()] and {})
    assert _status(b["id"]) == "queued"
    runner.pause(a["id"])
    gate.set()
    assert _wait_for(lambda: _status(a["id"]) == "paused", 5)
    row = runner.wait(b["id"], timeout=1.5)
    assert row["status"] == "done", f"B is {row['status']} while A is paused"


# --- B-B2: the size hook treats every delete and rollback row as a quarantine row ----------------------------


def _library(tmp_path: Path):
    lib = tmp_path / "lib" / "Movies"
    db = new_session()
    root = LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=True)
    db.add(root)
    db.commit()
    files = []
    for i in range(2):
        f = make_file(lib / f"m{i}.mkv", 1000 * (i + 1), seed=i)
        st = os.stat(f)
        db.add(MediaFile(path=str(f), unit_path=str(f), unit_kind="file", role="video", dev=st.st_dev,
                         inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied",
                         first_seen_at=_now()))
        files.append(f)
    db.commit()
    sizes.reconcile_folder(db, str(lib))
    db.commit()
    return db, f"lr:{root.id}", lib, files


def _rows(db) -> dict:
    return {(r["scope"], r["key"]): r for r in sizes.snapshot(db)}


def test_delete_from_a_library_folder_takes_the_file_from_the_folder(xdb):
    """With quarantine off, a duplicate removal journals `delete` with src in the library
    (duplicates/executor.py:790). The hook (sizes.py:277) takes it from quarantine instead of the folder."""
    db, key, _lib, files = _library(xdb)
    try:
        j = JournalOp(batch="b", op="delete", src=str(files[0]), dst="", size=1000, status="pending",
                      created_at=_now())
        db.add(j)
        db.commit()
        os.rename(files[0], xdb / "gone")
        j.status = "done"
        db.commit()
        rows = _rows(db)
        assert (rows[("folder", key)]["files"], rows[("folder", key)]["bytes"]) == (1, 2000)
        assert rows.get(("quarantine", ""), {"files": 0})["files"] == 0
    finally:
        db.close()


def test_rollback_inside_the_library_is_a_move_not_a_restore(xdb):
    """A `rollback` whose src and dst are both in the library (an Undo step put back,
    organize/apply.py:985; Part 3's case-only rename put back, filemgr/rename.py:167) is a move inside the
    folder. The hook (sizes.py:273) takes one from quarantine and adds dst without removing src."""
    db, key, lib, files = _library(xdb)
    try:
        dst = lib / "Sub" / files[1].name
        dst.parent.mkdir()
        j = JournalOp(batch="b", op="rollback", src=str(files[1]), dst=str(dst), size=2000, status="pending",
                      created_at=_now())
        db.add(j)
        db.commit()
        os.rename(files[1], dst)
        j.status = "done"
        db.commit()
        rows = _rows(db)
        assert (rows[("folder", key)]["files"], rows[("folder", key)]["bytes"]) == (2, 3000)
        assert rows.get(("quarantine", ""), {"files": 0})["files"] == 0
    finally:
        db.close()


# --- B-I2 (and A-I5 at runner level): an encoder recorded after a Pause is not suspended --------------------


@POSIX_SUSPEND
def test_encoder_recorded_after_a_pause_is_suspended(xdb):
    """Pause while the file is being prepared (no encoder yet) persists `paused` at once
    (runner.py:661-662). The encode then starts and set_encoder (runner.py:1027) records it without
    looking at the job's state: the bar says paused while ffmpeg runs at full speed."""
    job = runner.open_external("compress_video", "Compressing 1 video", [(None, str(xdb / "a.mkv"), 10)])
    runner.start_external(job["id"])
    runner.pause(job["id"])
    assert _status(job["id"]) == "paused"
    proc = _sleeper()
    try:
        runner.set_encoder(job["id"], proc.pid, str(xdb / "a.mkv.part"))
        time.sleep(0.2)
        assert _proc_state(proc.pid) in ("T", "t"), "the job says paused but its encoder runs"
    finally:
        proc.kill()
        proc.wait()
        runner.close_external(job["id"], "stopped")


# --- A-I1: Stop of a job that a restart paused keeps its path claims ----------------------------------------


def test_stop_of_a_job_paused_by_a_restart_releases_its_claims(xdb):
    """recover_on_boot() rebuilds the claims of a paused writer (runner.py:1136). Stop of that job goes
    through _stop_without_thread (runner.py:761), which releases claims only through a control object, and
    a job paused by a restart has none. Every later writer on the path is refused until the next restart."""
    f = make_file(xdb / "lib" / "Movies" / "a.mkv", 10, seed=1)
    jid = _insert_job("sort", "running", [str(f)], title="Sorting 1 file")
    recovery.recover_on_boot()
    assert _status(jid) == "paused"
    assert runner.claimed_by(str(f)) == "Sorting 1 file"
    runner.stop(jid)
    assert _status(jid) == "stopped"
    assert runner.claimed_by(str(f)) is None, "a stopped job still claims the file"


# --- A-I2: the bar goes backwards on a compress run of two files ---------------------------------------------


def test_compress_run_of_two_files_never_goes_backwards(xdb):
    """The phase shares (encoding 90, checking 8, swapping 2) are applied to the whole job
    (runner.py:235, _phase_share), but the compress queue sets the phases again for each file. The calls
    below follow the queue's order for two files of the same size."""
    paths = [str(xdb / "a.mkv"), str(xdb / "b.mkv")]
    job = runner.open_external("compress_video", "Compressing 2 videos", [(None, p, 1000) for p in paths])
    jid = job["id"]
    runner.start_external(jid)
    ctl = runner._ctls[jid]
    seen: list[float] = []

    def look():
        seen.append(runner.job(jid)["percent"] or 0.0)

    try:
        for p in paths:
            runner.mark_item(jid, p, "running")
            runner.set_phase(jid, "encoding")
            look()
            runner.progress(ctl, force=True, pos_bytes=1000)
            look()
            runner.end_encoder(jid, "Checking the new file.")
            look()
            runner.set_phase(jid, "swapping")
            look()
            runner.mark_item(jid, p, "done")
            look()
        drops = [(a, b) for a, b in zip(seen, seen[1:]) if b < a]
        assert not drops, f"percent went down: {drops} in {seen}"
    finally:
        runner.close_external(jid, "done")


# --- A-I5 / B-I6: a Pause between two samples of a compress test is shown but not done -----------------------


@POSIX_SUSPEND
def test_pause_between_samples_holds_the_next_sample(client, admin, tmp_path, monkeypatch):
    """A Pause that lands after a sample's check, before the next sample's encoder is recorded, is
    persisted as `paused` (no encoder, not checking). _test (compress/service.py:1263) checks only
    _test_stop before each sample, so the next sample encodes at full speed under a paused bar. The test
    stops the job as soon as the second sample starts (or after 5 s if it is held)."""
    import compress_util as cu

    lib = cu.library(client, tmp_path)
    src = lib["movie"] / "Samples (2020)" / "Samples (2020).mkv"  # 6 s, small: three short samples
    src.parent.mkdir(parents=True)
    subprocess.run([cu.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=d=6:s=160x120:r=24", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-t", "6", str(src)], check=True)
    cu.age(src)  # a file changed in the last 15 minutes is not tested
    cu.scan(client)
    cid = cu.cand(client, src.name)["id"]
    orig_phase, orig_encoder = runner.set_phase, runner.set_encoder
    calls = {"encoding": 0}
    injected, second = threading.Event(), threading.Event()
    seen: list[tuple[str, str]] = []

    def set_phase(job_id, name, check_words=None):
        orig_phase(job_id, name, check_words)
        if name == "encoding" and runner.job(job_id)["kind"] == "compress_test":
            calls["encoding"] += 1
            if calls["encoding"] == 2:  # the user's Pause lands between two samples
                try:
                    runner.pause(job_id)
                except JobConflict:
                    pass
                injected.set()

    def set_encoder(job_id, pid, part_path=None):
        orig_encoder(job_id, pid, part_path)
        if pid and injected.is_set() and not second.is_set():
            time.sleep(0.2)
            seen.append((runner.job(job_id)["status"], _proc_state(pid)))
            second.set()

    monkeypatch.setattr(runner, "set_phase", set_phase)
    monkeypatch.setattr(runner, "set_encoder", set_encoder)
    r = client.post("/api/v1/compress/test", json={"candidate_ids": [cid]})
    assert r.status_code == 202 and not r.json()["refused"], r.text
    jid = int(r.headers["X-Job-Id"]) if "X-Job-Id" in r.headers else r.json()["job"]["id"]
    assert injected.wait(60), "the second sample never began"
    second.wait(5)
    client.post(f"/api/v1/jobs/{jid}/stop", json={"confirm": True})
    cu.wait_for(lambda: client.get(f"/api/v1/jobs/{jid}").json()["status"] in ("stopped", "done", "failed"), 60)
    bad = [s for s in seen if s[0] == "paused" and s[1] not in ("T", "t")]
    assert not bad, f"a sample encoded while the job said paused: {bad}"


# --- A-I6: POST /compress/pause answers 409 during a check, and pauses only part of the request ---------------


def test_compress_pause_during_a_check_keeps_phase_9s_answer(client, admin):
    """Phase 9's POST /compress/pause answered 200 and paused after the file. compress/service.py:1382 now
    calls runner.pause, which raises during a check; the route answers 409 (compress_routes.py:296), and
    with no kind the image queue is never paused (video comes first in KINDS)."""
    from mediamaster.compress.service import get_service

    svc = get_service()
    job = runner.open_external("compress_video", "Compressing 1 video", [(None, "/nowhere/a.mkv", 10)], begin=True)
    q = svc.queues["video"]
    before = q.job_id
    q.job_id = job["id"]
    runner.set_phase(job["id"], "checking", "Checking the new file. Pause is available after the check.")
    try:
        r = client.post("/api/v1/compress/pause")
        image_paused = bool(svc.queues["image"].paused)
    finally:
        q.job_id = before
        runner.close_external(job["id"], "stopped")
        client.post("/api/v1/compress/resume")
    assert r.status_code == 200, r.text
    assert image_paused, "the image queue was not paused"


# --- A-I7: some 202 answers carry the job only in a header -------------------------------------------------


def test_compress_scan_202_carries_the_job_in_its_body(client, admin, tmp_path):
    """Plan §3.9: a 202 answer carries `job`. POST /compress/scan and /compress/test keep their old body and
    put the job id only in X-Job-Id (compress_routes.py:69, :137, :209). Recorded as an open question by
    the Part 2 fix pass; this test is for whichever answer the plan owner chooses."""
    import compress_util as cu
    from mediamaster.compress.service import get_service

    cu.library(client, tmp_path)
    r = client.post("/api/v1/compress/scan", json={"kind": "video"})
    try:
        assert r.status_code == 202, r.text
        assert isinstance(r.json().get("job"), dict), r.json()
    finally:
        cu.wait_for(lambda: not get_service().scan_lock.locked(), 30)


# --- A-B1 (part that holds here): the compress queue never asks the path claims -----------------------------


def test_compress_does_not_offer_a_file_a_paused_sort_claims(client, admin, tmp_path, compress_media):
    """A sort paused part way keeps its claims (plan §3.4) and has released its folder lock. A compress of a
    file it claims must be refused with "In use by a running job: ...". compress/service.py has no
    claimed_by call (neither when queueing nor in the swap's locked section, :1023). With preview mode on,
    the preview already lists the file as a step that would be swapped."""
    import compress_util as cu

    lib = cu.library(client, tmp_path)
    src = compress_media.copy("mkv2", lib["movie"] / "Claimed")
    cu.scan(client)
    cid = cu.cand(client, src.name)["id"]
    gate = threading.Event()

    def body(ctx):
        for item in ctx.items():
            gate.wait(10)
            ctx.done(item)
        return {}

    other = make_file(lib["movie"] / "first.bin", 10, seed=3)
    sort = runner.start("sort", "Sorting 2 files", items=[(None, str(other), 10), (None, str(src), src.stat().st_size)],
                        lock_keys=["lr:1"], run=body)
    runner.pause(sort["id"])
    gate.set()
    assert _wait_for(lambda: _status(sort["id"]) == "paused", 5)
    assert runner.claimed_by(str(src)) == "Sorting 2 files"
    try:
        r = client.post("/api/v1/compress/jobs", json={"kind": "video", "candidate_ids": [cid]})  # preview mode on
    finally:
        runner.stop(sort["id"])
    if r.status_code == 409:
        assert "In use by a running job" in json.dumps(r.json())
    else:
        assert r.json().get("preview") is True, r.text
        # The preview lists the file as a refused step with the claim's words (as it lists a locked file);
        # what must not happen is an ok step for it (the test first asserted that the name is absent).
        steps = [d for d in _dicts(r.json()) if str(d.get("src", "")).endswith(src.name)]
        assert steps, "the claimed file is not in the preview"
        assert all(d.get("will") == "refused" for d in steps), f"the claimed file is offered: {steps}"
        assert any("In use by a running job" in str(d.get("reason")) for d in steps), steps


def _dicts(obj):
    """Every dict inside a JSON value."""
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _dicts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _dicts(v)


# --- A-M1: the pause of an encoder waits on /proc while holding the runner lock ------------------------------


@POSIX_SUSPEND
def test_runner_lock_is_free_while_pause_waits_for_the_encoder(xdb, monkeypatch):
    """_pause_external (runner.py:653-655) calls _wait_stopped, which polls /proc for up to 1 s, with the
    runner lock held, so claimed_by, start and dispatch block meanwhile."""
    blocked: list[bool] = []

    def waiting(pid, timeout=1.0):
        t = threading.Thread(target=runner.claimed_by, args=("/nowhere",), daemon=True)
        t.start()
        t.join(0.5)
        blocked.append(t.is_alive())  # the thread ends once the lock is free

    monkeypatch.setattr(runner_mod, "_wait_stopped", waiting)
    job = runner.open_external("compress_video", "Compressing 1 video", [(None, str(xdb / "a.mkv"), 10)])
    runner.start_external(job["id"])
    proc = _sleeper()
    try:
        runner.set_encoder(job["id"], proc.pid, str(xdb / "a.mkv.part"))
        runner.pause(job["id"])
        assert blocked == [False], "claimed_by waited for the pause's /proc poll"
    finally:
        proc.kill()
        proc.wait()
        runner.close_external(job["id"], "stopped")


# --- A-M2: the compress queue is registered as a reader --------------------------------------------------------


def test_compress_queue_is_visible_to_a_filter_on_kinds_that_change_files():
    """kinds.py registers compress_video with writer=False; recovery and the claims special-case it
    (recovery.py:103, runner.py:1145). Code that filters on spec.writer misses the queue that swaps files."""
    spec = K.kind("compress_video")
    assert spec.writer or getattr(spec, "claims", False) or getattr(spec, "changes_files", False)


# --- A-M4: runner.start has no wait= parameter -----------------------------------------------------------------


def test_runner_start_takes_wait():
    """The prompt's signature is start(kind, title, who, items, params, lock_keys, wait=False)."""
    assert "wait" in inspect.signature(runner.start).parameters


# --- A-M3 / B-M5: speech after a restart is left queued with nothing to start it -----------------------------


def test_speech_after_a_restart_is_not_left_queued(xdb):
    """recovery.py:111-112 sets speech back to `queued` with no control and no resumer, so it never starts
    and runner.wait on it runs to its timeout."""
    jid = _insert_job("speech", "running")
    recovery.recover_on_boot()
    row = runner.wait(jid, timeout=0.5)
    assert row["status"] != "queued", "speech waits in the queue with nothing to start it"


# --- B-M3: a writer without a resumer comes back paused, and Resume cannot continue it -------------------------


def test_maintenance_after_a_restart_follows_its_restart_policy(xdb):
    """maintenance is a writer with restart policy `stopped`; recovery.py:103 tests spec.writer first and
    pauses it."""
    jid = _insert_job("maintenance", "running")
    recovery.recover_on_boot()
    assert _status(jid) == "stopped"


def test_delete_paused_by_a_restart_can_be_resumed_or_says_it_stopped(xdb):
    """Only sort and sort_auto register a resumer (organize/apply.py:465). Part 3's delete, rename and
    rename_pattern jobs come back `paused` after a restart, with the words "Resume continues", and Resume
    then answers "This job cannot continue after a restart"."""
    f = make_file(xdb / "lib" / "Movies" / "a.mkv", 10, seed=1)
    jid = _insert_job("delete", "running", [str(f)], title="Moving 1 item to quarantine")
    recovery.recover_on_boot()
    if _status(jid) == "stopped":
        return
    runner.resume(jid)  # raises JobConflict today


# --- B-M2: the job object's seq is overwritten by the bus seq in a job event ----------------------------------


def test_job_event_and_job_object_agree_on_seq(xdb):
    """runner.py:257 puts the job's own `seq` (never written: always 0) in the job object; events.py:53 sets
    the bus seq on every dict event under the same name. GET /jobs/{id} says 0 where the event says 1234."""
    from mediamaster import events

    job = runner.start("scan", "seq", items=None, run=lambda ctx: {}, reader_key="lr:30")
    runner.wait(job["id"], timeout=5)
    row = runner.job(job["id"])
    sub = events._Subscriber()
    events.bus._subscribers.add(sub)
    try:
        events.bus._deliver("job", row)
        _event, data = sub.queue.get_nowait()
    finally:
        events.bus._subscribers.discard(sub)
    assert "seq" not in row or data.get("seq") == row["seq"], (row.get("seq"), data.get("seq"))


# --- B-M4: the scan walks its folder a second time to reconcile sizes ------------------------------------------


def test_scan_lists_its_folder_once(client, admin, tmp_path, monkeypatch):
    """pipeline/scan.py:273 calls sizes.reconcile_folder, which walks the whole folder again (sizes.py:186)
    after the scan's own walk: twice the I/O, with no checkpoint."""
    from mediamaster.models import WatchRule
    from mediamaster.pipeline import scan as scanmod

    lib = tmp_path / "Movies"
    make_file(lib / "Film (2020)" / "Film (2020).mkv", 3000, seed=1)
    rid = client.post("/api/v1/watch-rules", json={"path": str(lib), "stability_seconds": 0}).json()["id"]
    with new_session() as db:
        root = LibraryRoot(category="movie", path=str(lib), organize_in_place=True, deletions_allowed=False)
        db.add(root)
        db.commit()
        db.get(WatchRule, rid).library_id = root.id
        db.commit()
    real = os.scandir
    listed: list[str] = []

    def counting(path="."):
        if os.path.normpath(os.fspath(path)) == os.path.normpath(str(lib)):
            listed.append(os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", counting)
    scanmod.scan_rule(new_session, rid, title_index=lambda _s: False)
    assert len(listed) == 1, f"the folder was listed {len(listed)} times"


def test_walk_sink_lists_every_regular_file_the_walk_stats(tmp_path):
    """The walk's sink holds (path, size) of every regular file in the folder, hidden files included, and no
    symlink, so the folder's figures need no second walk (B-M4). A hidden folder makes the sink incomplete,
    and the scan then walks the folder itself."""
    from mediamaster.pipeline.discover import RuleSpec, WalkSink, walk_rule

    make_file(tmp_path / "Film (2020)" / "Film (2020).mkv", 300, seed=1)
    make_file(tmp_path / ".hidden.part", 40, seed=2)
    make_file(tmp_path / "notes.txt", 50, seed=3)
    (tmp_path / "link.txt").symlink_to(tmp_path / "notes.txt")
    sink = WalkSink()
    list(walk_rule(RuleSpec(path=tmp_path, stability_seconds=0), time.time(), sink))
    want = sorted(
        (os.path.join(dp, n), os.path.getsize(os.path.join(dp, n)))
        for dp, _d, fs in os.walk(tmp_path) for n in fs if not os.path.islink(os.path.join(dp, n))
    )
    assert sorted(sink.files) == want
    assert sink.complete

    make_file(tmp_path / ".cache" / "x.bin", 10, seed=4)
    sink = WalkSink()
    list(walk_rule(RuleSpec(path=tmp_path, stability_seconds=0), time.time(), sink))
    assert not sink.complete


# --- A-I8 / B-I4 (the part with a product effect): a stop of an encode starts a 5 s Timer ---------------------


def test_stop_of_an_encode_starts_no_timer():
    """CompressService._terminate (compress/service.py:265) starts a threading.Timer on every stop, so a
    thread lives 5 s after each Stop; test_no_timer_while_idle does not cover this source."""
    from mediamaster.compress.service import CompressService

    proc = _sleeper()
    try:
        CompressService._terminate(proc)
        timers = [t for t in threading.enumerate() if isinstance(t, threading.Timer) and t.is_alive()]
    finally:
        proc.kill()
        proc.wait()
        for t in threading.enumerate():
            if isinstance(t, threading.Timer):
                t.cancel()
    assert not timers, "a Timer thread outlives the stop"


# --- speech after a restart continues by its setting (plan §3.8): an end-to-end check of the state ---------

def test_speech_continues_after_a_restart_by_its_setting(xdb):
    """A speech pass cut off by a restart is stopped with the words that say detection starts again by its
    setting, and a new pass (what the speech worker starts when its setting is on) is then started and runs
    to its end. The detector itself is not needed: the pass's body waits for its own end (SpeechPassJob)."""
    from mediamaster.speech.worker import SpeechPassJob

    jid = _insert_job("speech", "running")
    recovery.recover_on_boot()
    row = runner.job(jid)
    assert row["status"] == "stopped", row
    assert "by its setting" in (row["reason"] or ""), row["reason"]
    pas = SpeechPassJob("you")
    assert pas.job is not None, "no new pass started after the restart"
    pas.finish(0)
    end = runner.wait(pas.job["id"], timeout=10)
    assert end["status"] == "done", end
