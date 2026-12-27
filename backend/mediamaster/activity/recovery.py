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
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update

from mediamaster.activity import kinds as K
from mediamaster.activity.runner import proc_start_ticks, runner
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


# The part files of encoders that survived SIGKILL (an encoder in uninterruptible I/O). Compress recovery
# leaves these jobs and files alone; set by end_orphan_encoders, read by compress_service_recover.
SURVIVING_PARTS: set[str] = set()


def end_orphan_encoders(wait_seconds: float = 10.0) -> list[int]:
    """Kill each encoder a job recorded that still runs, is an ffmpeg, names that job's part file and
    started when it was recorded (a reused pid is not the job's). A job with no recorded part file
    kills nothing (plan §3.4, P2-I6). Returns the pids it ended. Only on Linux (/proc).
    An encoder still alive after the wait (an uninterruptible I/O survives SIGKILL) is not returned:
    it is logged, its part file goes into SURVIVING_PARTS, and nothing else is done to it."""
    ended: list[int] = []
    SURVIVING_PARTS.clear()
    if not os.path.isdir("/proc"):
        return ended
    with new_session() as db:
        jobs = db.scalars(select(Job).where(Job.status.in_(("queued", "counting", "running", "pausing",
                                                           "paused", "stopping")))).all()
        recorded = []
        for j in jobs:
            p = json.loads(j.params) if j.params else {}
            pid, part = p.get("encoder_pid"), p.get("part_path")
            if isinstance(pid, int) and pid > 0 and isinstance(part, str) and part:
                recorded.append((pid, part, p.get("encoder_start")))
    for pid, part, started in recorded:
        cmd = _cmdline(pid)
        if cmd is None or "ffmpeg" not in cmd or part not in cmd:
            continue
        if started is not None and proc_start_ticks(pid) != started:
            continue  # the pid now belongs to another process
        try:
            os.kill(pid, signal.SIGCONT)  # a stopped process does not act on SIGKILL before it runs
        except OSError:
            pass
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:  # it ended between the check and the kill (P2-M7)
            continue
        deadline = time.monotonic() + wait_seconds
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        if _alive(pid):
            SURVIVING_PARTS.add(part)
            log.error("the encoder %s left by the last run is still alive after SIGKILL; it is not counted as "
                      "ended, and its part file %s and its job are left alone", pid, part)
            continue
        ended.append(pid)
        log.warning("ended the encoder %s left by the last run", pid)
    return ended


SPEECH_RESTART_REASON = "The app restarted. Detection starts again by its setting."


def _stop_for_restart(db, j: Job, reason: str) -> None:
    """The job does not continue by itself: it is stopped, as a user's Stop would leave it (its files
    done stay done, its pending and interrupted items are stopped)."""
    db.execute(update(JobItem).where(JobItem.job_id == j.id, JobItem.state.in_(("pending", "running")))
               .values(state="stopped"))
    j.status, j.reason = "stopped", reason
    j.finished_at = j.finished_at or datetime.now(UTC)


def recover_on_boot() -> dict[str, int]:
    """Set the states of unfinished jobs after a restart, then rebuild the path claims. The restart
    policy of the kind comes first (B-B3, B-M3): `stopped` stops the job; `continue` (speech) stops it
    too, and the speech worker starts a new pass by its setting; `paused` pauses it only when the kind
    has a resumer (or an owner that re-attaches), so that Resume can continue it. Otherwise it stops."""
    import mediamaster.organize.apply  # noqa: F401 - registers the sort resumers the policy looks at

    counts = {"paused": 0, "stopped": 0}
    with new_session() as db:
        for j in db.scalars(select(Job).where(Job.status.in_(("queued", "counting", "running", "pausing",
                                                              "stopping")))).all():
            spec = K.KINDS.get(j.kind)
            can_resume = j.kind in runner.resumers or j.kind in runner.external_resumers
            if spec is None:
                _stop_for_restart(db, j, K.RESTART_STOP_REASON)
                counts["stopped"] += 1
            elif spec.restart == "stopped":
                _stop_for_restart(db, j, K.RESTART_STOP_REASON)
                counts["stopped"] += 1
            elif spec.restart == "continue":
                _stop_for_restart(db, j, SPEECH_RESTART_REASON)
                counts["stopped"] += 1
            elif can_resume:
                # The item in progress is pending again (P2-I5): its journal row is settled by history
                # recovery, and it checks its identity, target and lock again when it runs. An external
                # job's file is requeued by compress.service.recover().
                db.execute(update(JobItem).where(JobItem.job_id == j.id, JobItem.state == "running")
                           .values(state="pending"))
                j.status, j.reason = "paused", K.RESTART_REASON
                counts["paused"] += 1
            else:  # a paused kind with no resumer yet: Resume could not continue it, so it is stopped
                _stop_for_restart(db, j, K.RESTART_STOP_REASON)
                counts["stopped"] += 1
            j.queue_pos = None
            j.current_path = None
            j.can_pause = False
            j.can_stop = False
        for j in db.scalars(select(Job).where(Job.status == "paused")).all():  # paused before the restart too
            spec = K.KINDS.get(j.kind)
            if spec is not None and spec.restart == "stopped" and j.reason == K.RESTART_REASON:
                # paused by an earlier restart under the old policy (the automatic sort): stopped now,
                # so it no longer holds its files; a user's own Pause is left alone
                _stop_for_restart(db, j, K.RESTART_STOP_REASON)
                counts["stopped"] += 1
                continue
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
        return mod.recover(db, keep_parts=frozenset(SURVIVING_PARTS))
