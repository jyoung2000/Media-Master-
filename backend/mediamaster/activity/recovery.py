"""Start-up recovery for the activity model (Phase 10 part 2, plan §3.4). The four steps run once,
in this order, and nothing else runs before the fourth ends:

1. end_orphan_encoders(): an ffmpeg recorded in a job's params that still runs is killed and waited
   for, so that no encoder outlives the app and recover() never runs beside it;
2. compress.service.recover();
3. history.recover_interrupted() (the plan had these two the other way round; see session-notes
   Deviations: Phase 9's test of an unclear swap at start-up needs the compress recovery first);
4. recover_on_boot(): sets the states of unfinished jobs and rebuilds the path claims.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import select, update

from mediamaster.activity import kinds as K
from mediamaster.activity.runner import runner
from mediamaster.db import new_session
from mediamaster.models import Job, JobItem

log = logging.getLogger(__name__)


def _cmdline(pid: int) -> str | None:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return None


def _alive(pid: int) -> bool:
    """True while the process runs. A zombie (ended, not yet reaped) counts as ended."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            state = fh.read().rsplit(b")", 1)[1].split()[0]
        return state not in (b"Z", b"X")
    except (OSError, IndexError):
        pass
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def end_orphan_encoders(wait_seconds: float = 10.0) -> list[int]:
    """Kill each encoder a job recorded that still runs and names that job's part file. Returns the
    pids it ended. Only on systems with /proc (Linux); elsewhere it does nothing."""
    ended: list[int] = []
    if not os.path.isdir("/proc"):
        return ended
    with new_session() as db:
        jobs = db.scalars(select(Job).where(Job.status.in_(("queued", "counting", "running", "pausing",
                                                           "paused", "stopping")))).all()
        recorded = []
        for j in jobs:
            p = json.loads(j.params) if j.params else {}
            pid, part = p.get("encoder_pid"), p.get("part_path")
            if isinstance(pid, int) and pid > 0:
                recorded.append((pid, part or ""))
    for pid, part in recorded:
        cmd = _cmdline(pid)
        if cmd is None or "ffmpeg" not in cmd or (part and part not in cmd):
            continue
        try:
            os.kill(pid, signal.SIGCONT)  # a stopped process does not act on SIGKILL before it runs
        except OSError:
            pass
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + wait_seconds
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        ended.append(pid)
        log.warning("ended the encoder %s left by the last run", pid)
    return ended


def recover_on_boot() -> dict[str, int]:
    """Set the states of unfinished jobs after a restart, then rebuild the path claims."""
    counts = {"paused": 0, "stopped": 0}
    with new_session() as db:
        for j in db.scalars(select(Job).where(Job.status.in_(("queued", "counting", "running", "pausing",
                                                              "stopping")))).all():
            spec = K.KINDS.get(j.kind)
            if spec is None:
                j.status, j.reason = "stopped", K.RESTART_STOP_REASON
                counts["stopped"] += 1
            elif spec.writer or spec.restart == "paused":  # the compress queue pauses in every mode
                if not spec.writer:
                    # an external job (the compress queue): the item in progress is pending again; its file
                    # is requeued by compress.service.recover()
                    db.execute(update(JobItem).where(JobItem.job_id == j.id, JobItem.state == "running")
                               .values(state="pending"))
                j.status, j.reason = "paused", K.RESTART_REASON
                counts["paused"] += 1
            elif spec.restart == "continue":
                j.status, j.reason = "queued", None  # speech: continues by itself when its setting is on
            else:
                j.status, j.reason = "stopped", K.RESTART_STOP_REASON
                counts["stopped"] += 1
            j.queue_pos = None
            j.finished_at = None if j.status != "stopped" else j.finished_at
            j.current_path = None
            j.can_pause = False
            j.can_stop = False
        for j in db.scalars(select(Job).where(Job.status == "paused")).all():  # paused before the restart too
            spec = K.KINDS.get(j.kind)
            if spec is not None and not spec.writer and spec.restart == "paused":
                db.execute(update(JobItem).where(JobItem.job_id == j.id, JobItem.state == "running")
                           .values(state="pending"))
        db.commit()
    runner.rebuild_claims()
    return counts


def startup(steps: dict[str, Callable[[], Any]] | None = None) -> list[str]:
    """Run the start-up order. `steps` replaces the real steps (tests record the order)."""
    from mediamaster.compress import service as compress_service
    from mediamaster.history import recover_interrupted

    if steps is None:
        steps = {
            "end_orphan_encoders": end_orphan_encoders,
            "history.recover_interrupted": lambda: recover_interrupted_session(recover_interrupted),
            "compress.service.recover": lambda: compress_service_recover(compress_service),
            "activity.recover_on_boot": recover_on_boot,
        }
    order = ["end_orphan_encoders", "compress.service.recover", "history.recover_interrupted",
             "activity.recover_on_boot"]
    ran: list[str] = []
    for name in order:
        steps[name]()
        ran.append(name)
    return ran


def recover_interrupted_session(fn: Callable) -> Any:
    with new_session() as db:
        return fn(db)


def compress_service_recover(mod) -> Any:
    with new_session() as db:
        return mod.recover(db)
