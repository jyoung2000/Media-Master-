"""Phase 10 part 2: the real ffmpeg tests of the activity model (moved out of test_p10_activity.py for the
suite time, docs/audits/2026-11-30-phase10-part2-review.md "Suite time"). Pause, Stop and the check of a compressed
file, driven through the compress queue with generated media. Run by `tools/check_phase10.sh 2`, not by the
general pytest calls of check_phase0.sh and check_phase2.sh."""

from __future__ import annotations

import re
import signal
import threading
import time

import pytest

from mediamaster.activity.runner import runner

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


def _proc_state(pid: int) -> str:
    with open(f"/proc/{pid}/stat", "rb") as fh:
        return fh.read().rsplit(b")", 1)[1].split()[0].decode()


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="POSIX only: an encoder is suspended with SIGSTOP")
def test_pause_suspends_the_encoder_and_resume_continues(client, admin, tmp_path, compress_media, realtime_encode):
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
    # Resume lets the encode go on: progress moves past the frozen value. Then Stop (the rest of the
    # encode is not needed for the test, and encoding it to the end cost about 15 s).
    cu.wait_for(lambda: (cu.job(client, cjid)["progress"] or 0) > (frozen or 0), 60)
    assert client.post(f"/api/v1/jobs/{jid}/stop", json={"confirm": True}).status_code == 202
    cu.wait_for(lambda: client.get(f"/api/v1/jobs/{jid}").json()["status"] == "stopped", 60)
    assert proc.poll() is not None  # the encoder is gone
    assert not list(src.parent.glob("*.mm-compress.part"))


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="POSIX only: an encoder is suspended with SIGSTOP")
def test_stop_of_a_paused_encode_leaves_the_original(client, admin, tmp_path, compress_media, realtime_encode):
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
