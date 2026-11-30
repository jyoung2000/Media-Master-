"""Phase 10 part 2: the footprint of the activity model (plan §3.10, SPEC §3.1). Idle threads, memory
and timers go back to their idle values after a job; nothing polls while idle."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from p10_fixtures import settle_job_runner
from p10_fixtures import make_file

from mediamaster.activity.runner import runner
from mediamaster.db import dispose_db, init_db


@pytest.fixture
def activity_db(tmp_path):
    init_db(tmp_path / "footprint.db")
    yield tmp_path
    settle_job_runner(timeout=10)
    dispose_db()


def _rss_kib() -> int:
    with open("/proc/self/status", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    pytest.skip("RSS is read from /proc (Linux only)")


def _job_threads() -> list[str]:
    return [t.name for t in threading.enumerate() if t.name.startswith("job-")]


def _wait_for(pred, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def test_idle_threads_and_memory_return(activity_db):
    """Thread count and RSS return to the idle values within two seconds of a job's end."""
    if not os.path.exists("/proc/self/status"):
        pytest.skip("RSS is read from /proc (Linux only)")
    base_threads, base_rss = threading.active_count(), _rss_kib()
    root = activity_db / "m"
    items = [(None, str(make_file(root / f"f{i}.bin", 256 << 10, seed=i)), 256 << 10) for i in range(8)]

    def body(ctx):
        for item in ctx.items():
            with open(item["path"], "rb") as fh:  # a real read of each generated file
                while fh.read(1 << 20):
                    pass
            ctx.done(item)
        return {"read": len(items)}

    job = runner.start("probe", "footprint", "you", items=items, run=body)
    assert runner.wait(job["id"], timeout=30)["status"] == "done"
    assert _wait_for(lambda: threading.active_count() <= base_threads, timeout=2.0)
    # Allocator memory can stay mapped, so the idle RSS is allowed 16 MiB above its starting value.
    assert _wait_for(lambda: _rss_kib() <= base_rss + 16 * 1024, timeout=2.0), (base_rss, _rss_kib())


def test_no_timer_while_idle(activity_db):
    """After a job ends there is no timer, and no job thread, while the app is idle."""
    job = runner.start("scan", "idle", "you", items=None, run=lambda ctx: {}, reader_key="lr:10")
    runner.wait(job["id"], timeout=10)
    time.sleep(1.0)
    assert _job_threads() == []
    assert not [t for t in threading.enumerate() if "Timer" in type(t).__name__]
