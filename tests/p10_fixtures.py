"""Phase 10 part 2 fixtures: generated files in tmp_path (Linux). Byte-identical files come from a
seed, so a test can compare trees by sha256 before and after a job."""

from __future__ import annotations

import hashlib
import os
import random
import threading
from pathlib import Path

import pytest


def settle_job_runner(timeout: float = 10.0) -> None:
    """Shut the job runner down and join every job thread (named job-<id>), then reopen it. A job thread
    that outlives a test writes into the next test's database (job ids restart at 1 there), so this fails
    the test loudly when one is still alive after the shutdown. Call it before a test's database is made
    and again when the test ends."""
    from mediamaster.activity.runner import runner

    runner.shutdown(timeout=timeout)
    runner.reopen()
    alive = [t.name for t in threading.enumerate() if t.name.startswith("job-") and t.is_alive()]
    if alive:
        pytest.fail(f"job thread(s) still alive after the runner shutdown: {alive}; "
                    "they would write into another test's database")


def make_file(path: Path, size: int, seed: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    path.write_bytes(bytes(rng.getrandbits(8) for _ in range(min(size, 4096))) + b"\0" * max(0, size - 4096))
    return path


def tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for dirpath, _d, names in os.walk(root):
        for n in names:
            p = Path(dirpath) / n
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return dict(sorted(out.items()))
