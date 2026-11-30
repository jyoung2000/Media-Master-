"""Phase 10 fix: shutdown while a request waits for a job (found on Jalon's PC).

A request (or the watcher) that waits for a job must return when the app shuts down, whatever state
the job is left in. Before the fix a waiter could block for ever: a job that a request queued while the
runner was closing was never dispatched, and a body that did not checkpoint held shutdown up.

Every test runs under faulthandler.dump_traceback_later, so a hang prints the stacks and the test
fails instead of stalling the suite. Waits in the tests are bounded, so a failure is an assertion.
"""

from __future__ import annotations

import faulthandler
import threading
import time

import pytest

from p10_fixtures import settle_job_runner

from mediamaster.activity.runner import runner
from mediamaster.db import dispose_db, init_db

HANG_DUMP_S = 60  # a hang prints every thread's stack after this long


@pytest.fixture(autouse=True)
def _hang_dump():
    faulthandler.dump_traceback_later(HANG_DUMP_S, exit=False)
    yield
    faulthandler.cancel_dump_traceback_later()


@pytest.fixture
def activity_db(tmp_path):
    init_db(tmp_path / "shutdown_wait.db")
    yield tmp_path
    settle_job_runner(timeout=10)
    dispose_db()


def _wait_for(pred, timeout: float = 10.0, step: float = 0.02) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def _in_thread(fn):
    """Run fn in a thread; returns (thread, box) where box gets 'value', 'error' and 'at' (monotonic)."""
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 - the test reads it
            box["error"] = exc
        finally:
            box["at"] = time.monotonic()

    t = threading.Thread(target=run, name="test-waiter", daemon=True)
    t.start()
    return t, box


THREADS: list[threading.Thread] = []  # the job threads of the gated bodies, joined by _release


def _gated_body(gate: threading.Event, entered: threading.Event):
    """A body that blocks on a gate and never checkpoints: the case the shutdown has to cope with."""

    def body(_ctx):
        THREADS.append(threading.current_thread())
        entered.set()
        gate.wait(60)
        return None

    return body


def _release(gate: threading.Event) -> None:
    """Open the gate and wait until every gated body has ended, so no job thread outlives its test."""
    gate.set()
    while THREADS:
        THREADS.pop().join(5)


def _status(jid: int) -> str:
    return runner._row(jid)["status"]


def test_waiter_returns_when_shutdown_stops_a_gated_reader(activity_db):
    gate, entered = threading.Event(), threading.Event()
    try:
        job = runner.start("probe", "gated reader", "you", items=None, run=_gated_body(gate, entered))
        assert entered.wait(10), "the body did not start"
        waiter, box = _in_thread(lambda: runner.wait(job["id"]))
        time.sleep(0.2)
        assert "value" not in box
        t_close = time.monotonic()
        # the body never returns: the join gives up after 1 s, the waiter must not wait for that
        runner.shutdown(timeout=1.0)
        waiter.join(5)
        assert not waiter.is_alive(), "the waiter is still blocked after shutdown"
        assert box["at"] - t_close < 0.5, box["at"] - t_close
        assert box["value"]["status"] == "stopped", box["value"]
    finally:
        _release(gate)


def test_waiter_returns_when_shutdown_pauses_a_gated_writer(activity_db):
    gate, entered = threading.Event(), threading.Event()
    try:
        job = runner.start("sort", "gated writer", "you", items=None,
                           lock_keys=[str(activity_db / "folder")], run=_gated_body(gate, entered))
        assert entered.wait(10), "the body did not start"
        waiter, box = _in_thread(lambda: runner.wait(job["id"]))
        time.sleep(0.2)
        assert "value" not in box
        t_close = time.monotonic()
        runner.shutdown(timeout=1.0)
        waiter.join(5)
        assert not waiter.is_alive(), "the waiter is still blocked after shutdown"
        assert box["at"] - t_close < 0.5, box["at"] - t_close
        # a writer ends paused with its items pending, so the next start-up can resume it (P2-I4)
        assert box["value"]["status"] == "paused", box["value"]
    finally:
        _release(gate)


def test_waiter_of_a_queued_job_returns_when_shutdown_drops_it(activity_db):
    gate, entered = threading.Event(), threading.Event()
    try:
        runner.start("scan", "first", "you", items=None, reader_key="same", run=_gated_body(gate, entered))
        assert entered.wait(10)
        second = runner.start("scan", "second", "you", items=None, reader_key="same",
                              run=lambda _ctx: None)
        assert _status(second["id"]) == "queued"
        waiter, box = _in_thread(lambda: runner.wait(second["id"]))
        time.sleep(0.2)
        assert "value" not in box
        t_close = time.monotonic()
        runner.shutdown(timeout=1.0)
        waiter.join(5)
        assert not waiter.is_alive(), "the waiter of the queued job is still blocked after shutdown"
        assert box["at"] - t_close < 2.0, box["at"] - t_close
        assert box["value"]["status"] == "queued", box["value"]  # nothing ran it; the next start-up decides
    finally:
        _release(gate)


def test_waiter_returns_when_the_control_block_is_gone(activity_db):
    gate, entered = threading.Event(), threading.Event()
    try:
        job = runner.start("probe", "no control block", "you", items=None, run=_gated_body(gate, entered))
        assert entered.wait(10)
        waiter, box = _in_thread(lambda: runner.wait(job["id"]))
        time.sleep(0.2)
        assert "value" not in box
        with runner._mu:  # the control block is removed while the job is still running
            runner._ctls.pop(job["id"], None)
            runner._notify()
        waiter.join(2.0)
        assert not waiter.is_alive(), "a waiter of a job without a control block stays blocked"
    finally:
        _release(gate)


def test_request_that_arrives_during_shutdown_does_not_wait_for_ever(activity_db):
    """The hang seen on the PC: a job started while the runner closes is queued, nothing dispatches it,
    and its waiter waited for ever once shutdown had reopened the runner."""
    gate, entered = threading.Event(), threading.Event()
    try:
        runner.start("probe", "blocks the shutdown", "you", items=None, run=_gated_body(gate, entered))
        assert entered.wait(10)
        closer, _ = _in_thread(lambda: runner.shutdown(timeout=3.0))
        assert _wait_for(lambda: runner._closing, 5.0)
        t_arrive = time.monotonic()
        late, box = _in_thread(lambda: runner.start("scan", "arrives while closing", "you", items=None,
                                                    reader_key="late", run=lambda _ctx: None, wait=True))
        late.join(5)
        assert not late.is_alive(), "a request that arrives during shutdown waits for ever"
        assert box["at"] - t_arrive < 2.0, box["at"] - t_arrive
        assert box["value"]["status"] in ("queued", "stopped", "paused"), box["value"]
        closer.join(10)
        assert not closer.is_alive()
    finally:
        _release(gate)


def test_runner_works_again_after_shutdown(activity_db):
    """The app's shutdown leaves the runner reusable (the tests and a restart in one process)."""
    gate, entered = threading.Event(), threading.Event()
    try:
        runner.start("probe", "blocked", "you", items=None, run=_gated_body(gate, entered))
        assert entered.wait(10)
        runner.shutdown(timeout=0.5)
    finally:
        _release(gate)
    done = runner.start("probe", "after", "you", items=None, run=lambda _ctx: {"ok": True}, wait=True)
    assert done["status"] == "done", done


def test_checkpointing_body_stops_on_shutdown_with_a_waiter(activity_db):
    """A slowed body that checkpoints (a monkeypatched sleep per step) ends at once on shutdown."""

    def slow(ctx):
        for _ in range(10_000):
            ctx.checkpoint()
            time.sleep(0.01)
        return None

    job = runner.start("probe", "slow", "you", items=None, run=slow)
    waiter, box = _in_thread(lambda: runner.wait(job["id"]))
    time.sleep(0.1)
    t_close = time.monotonic()
    runner.shutdown(timeout=5.0)
    waiter.join(5)
    assert not waiter.is_alive()
    assert box["at"] - t_close < 2.0, box["at"] - t_close
    assert box["value"]["status"] == "stopped", box["value"]



# --- the app: closing the TestClient with a request that waits for a scan ----------------------

def _app_client(config_dir, monkeypatch):
    from fastapi.testclient import TestClient

    from mediamaster.app import create_app
    from mediamaster.config import get_settings

    monkeypatch.setenv("MEDIAMASTER_WATCH_ENABLED", "false")  # no rescan timers: only the test's scans
    get_settings.cache_clear()
    client = TestClient(create_app())
    client.__enter__()
    r = client.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 201, r.text
    return client


def _slow_scan(monkeypatch):
    """The watcher's scan, slowed down: one checkpoint and a 20 ms sleep per step, until it is stopped."""
    import mediamaster.watcher as watcher

    def slow_scan_rule(_sf, _rule_id, *, threshold, ctx, confirm_empty=False):  # the real signature (R6-I4)
        while True:
            ctx.checkpoint()
            time.sleep(0.02)

    monkeypatch.setattr(watcher, "scan_rule", slow_scan_rule)


def _folder_rule(client, tmp_path) -> tuple[int, int]:
    from test_watch_on import _folders

    r = client.put("/api/v1/libraries", json=_folders(tmp_path))
    assert r.status_code == 200, r.text
    lib = next(x for x in r.json()["libraries"] if x.get("scan_rule_id"))
    return lib["id"], lib["scan_rule_id"]


def test_closing_the_client_ends_a_request_that_waits_for_a_scan(config_dir, tmp_path, monkeypatch):
    from mediamaster.activity.runner import runner as activity_runner

    _slow_scan(monkeypatch)
    client = _app_client(config_dir, monkeypatch)
    lib_id, rule_id = _folder_rule(client, tmp_path)
    answer: dict = {}

    def request_wait() -> None:  # a worker thread of the app waits in runner.wait for the scan
        # the library folder is empty: the scan asks first (R6-I4), and the user confirms it here
        answer["r"] = client.post(f"/api/v1/libraries/{lib_id}/scan?wait=true&confirm_empty=true")

    t = threading.Thread(target=request_wait, daemon=True)
    t.start()
    assert _wait_for(lambda: activity_runner.running_reader("scan", f"wr:{rule_id}") is not None, 15)
    t_close = time.monotonic()
    client.__exit__(None, None, None)  # the app's lifespan shutdown
    assert time.monotonic() - t_close < 5.0, "closing the client took too long"
    t.join(5)
    assert not t.is_alive(), "the request that waits for the scan is still blocked"
    assert answer["r"].status_code < 500, answer["r"].text
    activity_runner.reopen()
    dispose_db()


def test_a_scan_requested_while_the_app_closes_does_not_hang(config_dir, tmp_path, monkeypatch):
    """A blocking body holds the shutdown; a scan asked for meanwhile waits and must return, not hang
    once the shutdown has reopened the runner (the PC trace: a worker thread in Runner.wait)."""
    from mediamaster.activity.runner import runner as activity_runner

    _slow_scan(monkeypatch)
    client = _app_client(config_dir, monkeypatch)
    _lib_id, rule_id = _folder_rule(client, tmp_path)
    real_shutdown = activity_runner.shutdown
    monkeypatch.setattr(activity_runner, "shutdown",
                        lambda timeout=20.0, final=False: real_shutdown(timeout=1.0, final=final))
    gate, entered = threading.Event(), threading.Event()
    blocker = activity_runner.start("probe", "blocks the close", "you", items=None,
                                    run=_gated_body(gate, entered))
    try:
        assert entered.wait(10)
        svc = client.app.state.watch_service
        late: dict = {}

        def scan_while_closing() -> None:
            assert _wait_for(lambda: activity_runner._closing, 15)
            late["stats"] = svc.scan_now(rule_id)  # the worker's wait, as the watcher's scan does it

        t = threading.Thread(target=scan_while_closing, daemon=True)
        t.start()
        t_close = time.monotonic()
        client.__exit__(None, None, None)
        assert time.monotonic() - t_close < 5.0, "closing the client took too long"
        t.join(5)
        assert not t.is_alive(), "a scan asked for while the app closes waits for ever"
        assert "stats" in late
    finally:
        _release(gate)
        activity_runner.reopen()
        dispose_db()
