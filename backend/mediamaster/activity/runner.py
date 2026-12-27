"""The job runner (Phase 10 part 2, plan §3.2 to §3.5): one registry for every piece of work that
can take longer than about two seconds.

- A job is a `job` row and its `job_item` rows. It runs its body on its own thread, which reports
  through a JobContext: `items()` yields the pending items and checkpoints between them, `done()`
  records an item's result, `seen()` counts an open-ended walk.
- Writer jobs take a writer lock per folder key (`lr:<id>`, `wr:<id>`) in sorted order, and claim
  their paths until they end. Reader jobs take none; at most one per kind per key.
- Pause and Stop set flags that the next checkpoint reads. A paused writer releases its locks and
  keeps its claims; Resume waits for the locks again.
- Lock order: writer keys in sorted order, then the quarantine lock (never the other way round).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import OperationalError

from mediamaster.activity import kinds as K
from mediamaster.db import new_session
from mediamaster.events import bus
from mediamaster.models import Job, JobItem, iso_utc

log = logging.getLogger(__name__)

PROCESSED = ("done", "refused", "failed", "skipped")
UNFINISHED = ("queued", "counting", "running", "pausing", "paused", "stopping")
ACTIVE = ("counting", "running", "pausing", "stopping")
TERMINAL = ("done", "stopped", "failed")
PUBLISH_EVERY = 1.0  # seconds: progress is sent at most once a second per job (plan §3.7)
FINISHED_KEEP_DAYS = 14
SWAP_OWNER = -1  # the writer key holder of a compress swap (a locked section, not a job)
PAUSED_BY_YOU = "Paused by you."
WINDOWS_PAUSE_WORDS = "Pausing after this file, which can take up to an hour."
_SUSPEND = hasattr(signal, "SIGSTOP") and hasattr(signal, "SIGCONT")  # POSIX: an encoder can be suspended



def _with_retry(fn, tries: int = 6):
    """Run a short write again when SQLite says the database is locked (a long scan transaction)."""
    import time as _time


    for n in range(tries):
        try:
            return fn()
        except OperationalError as exc:
            if "locked" not in str(exc) or n == tries - 1:
                raise
            _time.sleep(0.5 * (n + 1))
    return None

class Stopped(Exception):
    """Raised inside a job body at a safe point when Stop was requested."""


class JobConflict(Exception):
    """A pause, resume or stop that does not apply now. `detail` is the words for the user."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class JobNotFound(JobConflict):
    """There is no job with that id: the routes answer 404 (P2-M9)."""


class NeedsConfirm(JobConflict):
    def __init__(self, question: str) -> None:
        super().__init__("needs_confirm")
        self.question = question


class JobBusy(Exception):
    """A reader of this kind already runs on this folder."""


def _now() -> datetime:
    return datetime.now(UTC)


def _real(path: str) -> str:
    return os.path.realpath(path)


@dataclass
class Ctl:
    """The in-memory side of a job: flags, its thread and its locks. Lost on restart."""

    job_id: int
    kind: str
    writer: bool
    keys: list[str]
    run: Callable[[JobContext], Any] | None
    claims: list[str] = field(default_factory=list)
    reader_key: str | None = None
    resume: threading.Event = field(default_factory=threading.Event)
    done_ev: threading.Event = field(default_factory=threading.Event)
    pause_req: bool = False
    stop_req: bool = False
    shutting: bool = False  # the app is closing: a writer ends `paused` for the next start-up (P2-I4)
    detached: bool = False  # final shutdown reached its join deadline and persisted the restart state
    paused: bool = False
    pause_reason: str | None = None
    discarding: bool = False
    holds: bool = False
    thread: threading.Thread | None = None
    last_pub: float = 0.0
    phase: str | None = None
    phase_frac: float = 0.0
    result: Any = None
    started_mono: float | None = None
    seen: int = 0
    pending: dict[str, Any] = field(default_factory=dict)
    # External jobs (the owner drives them on its own thread; see open_external)
    external: bool = False
    ext_pause: Callable[[int], None] | None = None
    ext_resume: Callable[[int], None] | None = None
    ext_stop: Callable[[int], None] | None = None
    checking: bool = False  # the new file is being checked: Pause is not offered (plan §3.4)
    check_words: str | None = None
    encoder_pid: int | None = None  # the recorded encoder of the current encode or sample
    suspended: bool = False
    pause_started: float | None = None
    user_stop: bool = False  # the user asked Stop (not the shutdown): a stop pending at shutdown stays a stop (P3-M2)
    stop_wait_pid: int | None = None  # a pid just sent SIGSTOP: pause() waits for it outside the lock (A-M1)
    paused_total: float = 0.0
    discarding: bool = False


class JobContext:
    """What a job body uses to report and to stop at a safe point."""

    def __init__(self, runner: JobRunner, ctl: Ctl) -> None:
        self._r = runner
        self._c = ctl

    @property
    def job_id(self) -> int:
        return self._c.job_id

    @property
    def discarding(self) -> bool:
        return self._c.discarding

    @discarding.setter
    def discarding(self, value: bool) -> None:
        self._c.discarding = value

    def items(self) -> Iterator[dict[str, Any]]:
        """The pending items, in plan order. Checkpoints before each one."""
        for row in self._r.pending_items(self.job_id):
            self.checkpoint(item=row)
            yield row

    def checkpoint(self, item: dict[str, Any] | None = None, bytes_done: int | None = None) -> None:
        self._r.checkpoint(self._c, item=item, bytes_done=bytes_done)

    def current(self, path: str | None) -> None:
        self._r.progress(self._c, current_path=path)

    def pos(self, bytes_done: int) -> None:
        self._r.progress(self._c, pos_bytes=int(bytes_done))

    def phase(self, name: str, frac: float = 0.0) -> None:
        self._c.phase, self._c.phase_frac = name, frac
        self._r.progress(self._c, phase=name, force=True)

    def seen(self, n: int) -> None:
        self._c.seen = n
        self._r.progress(self._c, seen_items=int(n))

    def done(self, item: dict[str, Any], state: str = "done", reason: str | None = None,
             outcome: str | None = None) -> None:
        self._r.finish_item(self._c, item, state, reason, outcome)

    def set_result(self, value: Any) -> None:
        """The job's result. It is kept even when the job is stopped part way (P2-M8)."""
        self._c.result = value

    def set_batch(self, batch: str) -> None:
        """The History change batch the job writes (plan §3.1: change_batch)."""
        self._r.set_change_batch(self._c.job_id, batch)


class JobRunner:
    def __init__(self) -> None:
        self._mu = threading.RLock()
        self._state_cv = threading.Condition(self._mu)
        self._pub_mu = threading.RLock()  # orders the job snapshots on the bus (R3-I2); never held around _mu
        self._revs: dict[int, int] = {}  # job id -> the revision of its last published snapshot
        self._conds: dict[str, threading.Condition] = {}
        self._owner: dict[str, int] = {}  # writer key -> job id holding it
        self._readers: set[tuple[str, str]] = set()  # (kind, key) of running readers
        self._queue: list[int] = []  # job ids waiting for their locks, in order
        self._ctls: dict[int, Ctl] = {}
        self._watchers: dict[int, list[Callable[[dict[str, Any]], None]]] = {}  # see on_settled
        self._closing = False  # set by shutdown(): nothing is dispatched while the app closes
        self._claims: dict[str, set[int]] = {}  # realpath -> the job ids that claim it (P2-I1: a set)
        self._claim_titles: dict[int, str] = {}
        # Bodies that continue a job after a restart (kind -> callable(ctx)); filled by the kinds
        # that have one. A paused job with no resumer cannot be resumed, and says so.
        self.resumers: dict[str, Callable[[JobContext], Any]] = {}
        # External jobs that continue after a restart (kind -> callable(job_id)); the owner re-attaches.
        self.external_resumers: dict[str, Callable[[int], None]] = {}

    # --- helpers --------------------------------------------------------------------------

    def _cond(self, key: str) -> threading.Condition:
        c = self._conds.get(key)
        if c is None:
            c = self._conds[key] = threading.Condition(self._mu)
        return c

    def _persist(self, job_id: int, **fields: Any) -> None:
        fields["updated_at"] = _now()
        with new_session() as db:
            db.execute(update(Job).where(Job.id == job_id).values(**fields))
            db.commit()

    def _row(self, job_id: int) -> dict[str, Any] | None:
        with new_session() as db:
            job = db.get(Job, job_id)
            return None if job is None else self._job_dict(db, job)

    def _job_dict(self, db, job: Job) -> dict[str, Any]:
        spec = K.KINDS.get(job.kind)
        ctl = self._ctls.get(job.id)
        total_items = job.total_items or 0
        done_items = job.done_items or 0
        total_bytes = job.total_bytes or 0
        done_bytes = job.done_bytes or 0
        files_left = max(total_items - done_items, 0) if job.total_known else None
        bytes_left = max(total_bytes - done_bytes, 0) if job.total_known else None
        percent = None
        if job.status == "done":
            percent = 100
        elif job.total_known and job.status != "counting" and (done_items or (job.pos_bytes or 0) > 0):
            # No percentage until something is done or moving: the first item's 0 % is "Counting" (7.1)
            if total_bytes > 0:
                # The phase shares apply inside the item in progress, so a run of several files never goes
                # back when the next file starts (A-I2): done bytes, plus the current item's share of its size.
                cur = self._current_size(db, job.id)
                if cur:
                    share, before = self._phase_share(job, ctl) if spec else (100.0, 0.0)
                    within = min((job.pos_bytes or 0) / cur, 1.0)
                    frac = (done_bytes + cur * (before + share * within) / 100.0) / total_bytes
                else:
                    frac = done_bytes / total_bytes
            else:
                frac = done_items / total_items if total_items else 1.0
            percent = min(99.0, round(frac * 100, 1))
        # The percentage never goes back: a phase change (the check of a compressed video starts again
        # from its own zero) would show 99 then 98 (ui_files.cjs item 7.2). The floor is per job, in memory.
        floor = self.__dict__.setdefault("_pct_floor", {})
        if job.status == "done":
            floor.pop(job.id, None)
        elif percent is not None:
            percent = max(percent, floor.get(job.id, 0.0))
            floor[job.id] = percent
        checking = bool(ctl is not None and ctl.checking)
        can_pause = bool(spec and spec.pausable and job.status in ("counting", "running") and ctl is not None
                         and not checking)
        pause_words = None if spec is None else spec.pause_words
        if checking:
            pause_words = ctl.check_words
        stop_words = None if spec is None else spec.stop_words
        return {
            "id": job.id, "rev": self._revs.get(job.id, 0), "kind": job.kind, "status": job.status,
            "title": job.title or job.detail, "who": job.who, "phase": job.phase, "current_path": job.current_path,
            "total_known": bool(job.total_known), "total_items": total_items, "done_items": done_items,
            "total_bytes": total_bytes, "done_bytes": done_bytes, "pos_bytes": job.pos_bytes or 0,
            "seen_items": job.seen_items or 0, "files_left": files_left, "bytes_left": bytes_left,
            "percent": percent, "rate_bps": job.rate_bps, "eta_seconds": job.eta_seconds,
            "can_pause": can_pause,
            "can_stop": bool(spec and spec.stoppable and job.status not in TERMINAL),
            "pause_words": pause_words, "stop_words": stop_words,
            "stop_asks": bool(spec and spec.stop_asks and ctl is not None and ctl.discarding),
            "reason": job.reason, "queue_pos": job.queue_pos, "change_batch": job.change_batch,
            "result": json.loads(job.result) if job.result else None,
            "created_at": iso_utc(job.created_at), "started_at": iso_utc(job.started_at),
            "finished_at": iso_utc(job.finished_at),
        }

    @staticmethod
    def _current_size(db, job_id: int) -> int | None:
        """The size of the item in progress, or None between items."""
        size = db.scalars(select(JobItem.size).where(JobItem.job_id == job_id, JobItem.state == "running")
                           .order_by(JobItem.seq).limit(1)).first()
        return int(size) if size else None

    @staticmethod
    def _phase_share(job: Job, ctl: Ctl | None) -> tuple[float, float]:
        spec = K.KINDS.get(job.kind)
        if spec is None or not job.phase:
            return 100.0, 0.0
        before = 0.0
        for name, share in spec.phases:
            if name == job.phase:
                return float(share), before
            before += share
        return 100.0, 0.0

    def _publish(self, job_id: int) -> None:
        """Publish the job's snapshot. The read and the publish are one step under `_pub_mu` (R3-I2), so the
        snapshots of one job reach the bus in the order they were read: a later read is never published
        before an earlier one. Each snapshot carries `rev`, the job's revision (per process; the events carry
        the epoch): it rises with every published snapshot, so a client drops an event not above the last one."""
        with self._pub_mu:
            with new_session() as db:
                job = db.get(Job, job_id)
                if job is None:
                    return
                d = self._job_dict(db, job)
            rev = self._revs.get(job_id, 0) + 1
            self._revs[job_id] = rev
            d["rev"] = rev
            bus.publish("job", d)

    def _notify(self) -> None:
        """Wake the threads waiting in wait(), and call the watchers whose job has settled (no polling:
        every state change that can settle a job calls this, under the lock)."""
        self._state_cv.notify_all()
        for jid in [j for j in self._watchers if self._settled(j)]:
            row = self._row(jid) or {}
            for fn in self._watchers.pop(jid, []):
                try:
                    fn(row)
                except Exception:  # noqa: BLE001 - a watcher must not stop the job that settled
                    log.exception("a watcher of job %s failed", jid)

    # --- start ----------------------------------------------------------------------------

    def start(self, kind: str, title: str, who: str = "you", *, items: list[tuple[int | None, str, int]] | None = None,
              params: dict[str, Any] | None = None, lock_keys: list[str] | tuple[str, ...] = (),
              run: Callable[[JobContext], Any] | None = None, reader_key: str | None = None,
              busy: str = "queue", change_batch: str | None = None, wait: bool = False) -> dict[str, Any]:
        """Create the job and its items, and start it as soon as its locks are free. Returns the
        job object. `items` None means open-ended (a walk): the total is never known.
        `busy="refuse"` raises JobBusy instead of waiting when a reader of this kind is running on
        `reader_key`."""
        spec = K.kind(kind)
        keys = sorted(set(lock_keys)) if spec.writer else []
        if not spec.writer and reader_key is not None and busy == "refuse":
            with self._mu:
                if (kind, reader_key) in self._readers or any(
                        c.kind == kind and c.reader_key == reader_key for c in self._ctls.values()):
                    raise JobBusy(f"{kind} is already running on {reader_key}")
        p = dict(params or {})
        if keys:
            p["lock_keys"] = keys
        sizes = [int(s or 0) for _mid, _path, s in (items or [])]
        now = _now()
        with new_session() as db:
            job = Job(kind=kind, status="queued", detail=title, title=title, who=who,
                      params=json.dumps(p, separators=(",", ":")), total_known=items is not None,
                      total_items=len(items or []), total_bytes=sum(sizes), done_items=0, done_bytes=0,
                      can_pause=spec.pausable, can_stop=spec.stoppable, created_at=now, updated_at=now,
                      change_batch=change_batch)
            db.add(job)
            db.flush()
            db.add_all(JobItem(job_id=job.id, seq=i, media_file_id=mid, path=path, size=int(s or 0),
                               state="pending", bytes_done=0)
                       for i, ((mid, path, s)) in enumerate(items or []))
            db.commit()
            job_id = job.id
        ctl = Ctl(job_id=job_id, kind=kind, writer=spec.writer, keys=keys, run=run,
                  reader_key=None if spec.writer else reader_key)
        with self._mu:
            self._ctls[job_id] = ctl
            if spec.writer:
                ctl.claims = sorted({_real(p) for _m, p, _s in (items or [])})
                for c in ctl.claims:
                    self._claims.setdefault(c, set()).add(job_id)
                self._claim_titles[job_id] = title
            self._queue.append(job_id)
            self._dispatch()
            self._positions()
        self._publish(job_id)
        if wait:  # the prompt's wait=True: block until the job is settled, as wait() means it (A-M4)
            return self.wait(job_id)
        return self._row(job_id) or {}

    def running_reader(self, kind: str, reader_key: str) -> dict[str, Any] | None:
        """The job object of the reader of this kind that runs on this key, or None."""
        with self._mu:
            jid = next((c.job_id for c in self._ctls.values() if c.kind == kind and c.reader_key == reader_key),
                       None)
        return None if jid is None else self._row(jid)

    def job(self, job_id: int) -> dict[str, Any] | None:
        """The job object as the API shows it (None when there is no such job)."""
        return self._row(job_id)

    def wait(self, job_id: int, timeout: float | None = None) -> dict[str, Any]:
        """Block until the job is terminal, paused, or queued behind a paused job (compat rule,
        plan §3.9). Returns the job object. Woken by the state changes, never by a timer (P2-M5)."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._mu:
            while not self._settled(job_id):
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    break
                self._state_cv.wait(timeout=remaining)
        return self._row(job_id) or {}

    def on_settled(self, job_id: int, fn: Callable[[dict[str, Any]], None]) -> None:
        """Call fn(job object) once the job is settled (as wait() means it), from the thread that settles it,
        or at once when it already is. For the timer, which must not block a worker thread (P2-M5)."""
        with self._mu:
            if not self._settled(job_id):
                self._watchers.setdefault(job_id, []).append(fn)
                return
        fn(self._row(job_id) or {})

    def _settled(self, job_id: int) -> bool:
        # Phase 10 fix (shutdown while a request waits): once the runner is closing, every job is
        # settled: shutdown() writes the state each live job is left in before it wakes the waiters.
        # A job whose control block is gone has no thread left that could change it.
        if self._closing or job_id not in self._ctls:
            return True
        row = self._row(job_id)
        if row is None:
            return True
        st = row["status"]
        if st in TERMINAL or st == "paused":
            return True
        if st == "queued":
            if job_id not in self._queue:  # dropped by shutdown: nothing will run it, so no waiter waits on it
                return True
            with new_session() as db:
                for jid in self._queue:
                    if jid == job_id:
                        break
                    other = db.get(Job, jid)
                    if other is not None and other.status == "paused":
                        return True
        return False

    # --- dispatch and locks ---------------------------------------------------------------

    def _runnable(self, ctl: Ctl) -> bool:
        if ctl.writer:
            return all(k not in self._owner for k in ctl.keys)
        return ctl.reader_key is None or (ctl.kind, ctl.reader_key) not in self._readers

    def _dispatch(self) -> None:
        """Start every queued job whose locks are free, in queue order (caller holds the lock)."""
        if self._closing:
            return
        for jid in list(self._queue):
            ctl = self._ctls.get(jid)
            if ctl is None:
                self._queue.remove(jid)
                continue
            if ctl.external:  # started by its owner, never by the dispatcher
                continue
            if not self._runnable(ctl):
                continue
            if ctl.writer:
                for k in ctl.keys:
                    self._owner[k] = jid
                ctl.holds = True
            elif ctl.reader_key is not None:
                self._readers.add((ctl.kind, ctl.reader_key))
            self._queue.remove(jid)
            self._launch(ctl)

    def _launch(self, ctl: Ctl) -> None:
        ctl.started_mono = time.monotonic()
        spec = K.kind(ctl.kind)
        # Every job starts "counting"; it becomes "running" when its total is known (plan §3.3).
        self._persist(ctl.job_id, status="counting", started_at=_now(), queue_pos=None,
                      can_pause=spec.pausable, can_stop=spec.stoppable)
        self._publish(ctl.job_id)  # "counting" is published before the thread can change it
        ctl.thread = threading.Thread(target=self._run, args=(ctl,), name=f"job-{ctl.job_id}", daemon=True)
        ctl.thread.start()
        self._notify()

    def _known(self, job_id: int) -> bool:  # the job's total is known (its items were listed)
        with new_session() as db:
            job = db.get(Job, job_id)
            return bool(job and job.total_known)

    def _positions(self) -> None:
        for pos, jid in enumerate(self._queue, start=1):
            self._persist(jid, queue_pos=pos)

    def _acquire_for_resume(self, ctl: Ctl) -> None:
        """Wait (with the lock held) until the writer keys are free, then take them."""
        while not all(k not in self._owner or self._owner[k] == ctl.job_id for k in ctl.keys):
            if ctl.stop_req or self._closing:  # the app closes: the paused job ends as it is
                raise Stopped()
            busy = next(k for k in ctl.keys if k in self._owner and self._owner[k] != ctl.job_id)
            self._cond(busy).wait(timeout=1.0)
        for k in ctl.keys:
            self._owner[k] = ctl.job_id
        ctl.holds = True

    def _release_keys(self, ctl: Ctl) -> None:
        for k in ctl.keys:
            if self._owner.get(k) == ctl.job_id:
                del self._owner[k]
                self._cond(k).notify_all()
        ctl.holds = False

    # --- the thread -----------------------------------------------------------------------

    def _run(self, ctl: Ctl) -> None:
        ctx = JobContext(self, ctl)
        status, reason, result = "done", None, None
        try:
            if ctl.run is None:
                raise RuntimeError("this job has no body")
            # The job stays "counting" until its first item starts (_mark_running): plan §3.3, UI_SPEC §2.2.
            result = ctl.run(ctx)
        except Stopped:
            status, result = "stopped", ctl.result  # what the body reported before it stopped (P2-M8)
        except Exception as exc:  # noqa: BLE001 - the job fails, the app keeps running
            log.exception("job %s (%s) failed", ctl.job_id, ctl.kind)
            status, reason = "failed", str(exc)[:500] or exc.__class__.__name__
        finally:
            self._finish(ctl, status, reason, result)

    @staticmethod
    def _close_items(job_id: int, keep: bool, status: str) -> int:
        with new_session() as db:
            left = list(db.scalars(select(JobItem.id).where(JobItem.job_id == job_id, JobItem.state == "pending")))
            if keep:
                db.execute(update(JobItem).where(JobItem.job_id == job_id, JobItem.state == "running")
                           .values(state="pending"))
            else:
                if left and status != "done":
                    db.execute(update(JobItem).where(JobItem.id.in_(left)).values(state="stopped"))
                # an item that was running when the job ended did not finish: it is not done
                db.execute(update(JobItem).where(JobItem.job_id == job_id, JobItem.state == "running")
                           .values(state="failed" if status == "failed" else "stopped"))
            db.commit()
            return len(left)

    def _finish(self, ctl: Ctl, status: str, reason: str | None, result: Any) -> None:
        with self._mu:
            if not ctl.writer and ctl.reader_key is not None:
                self._readers.discard((ctl.kind, ctl.reader_key))
            if ctl.job_id in self._queue:
                self._queue.remove(ctl.job_id)
            if ctl.detached:
                # The database may already be closed or belong to a later app instance.
                # Shutdown persisted the restart state before it released waiters.
                self._release_keys(ctl)
                self._drop_claims(ctl.job_id, ctl.claims)
                self._claim_titles.pop(ctl.job_id, None)
                self._ctls.pop(ctl.job_id, None)
                ctl.done_ev.set()
                return
            # A writer that the app closes is not stopped: it ends paused with its items still pending,
            # so the next start-up resumes it (plan §3.4). Its item in progress goes back to pending.
            keep = ctl.shutting and ctl.writer and status == "stopped" and not ctl.user_stop
            if keep:
                status, reason = "paused", K.RESTART_REASON
            pending_left = 0
            try:
                pending_left = _with_retry(lambda: self._close_items(ctl.job_id, keep, status))
            except Exception:  # noqa: BLE001 - the job must still let go of its folders (below)
                log.exception("job %s: could not record its items as ended", ctl.job_id)
            if status == "done" and pending_left:
                status = "stopped"
            # Always released, even when the database was busy: a job that kept its keys held every later
            # job on the same folders (a sort of /data/TV) waiting for ever behind a scan that had ended.
            self._release_keys(ctl)
            self._drop_claims(ctl.job_id, ctl.claims)
            self._claim_titles.pop(ctl.job_id, None)
            self._ctls.pop(ctl.job_id, None)
            try:
                _with_retry(lambda: self._persist(
                    ctl.job_id, status=status, finished_at=None if keep else _now(), reason=reason,
                    result=json.dumps(_plain(result), separators=(",", ":")) if result is not None else None,
                    current_path=None, phase=None, pos_bytes=0, can_pause=False, can_stop=False, queue_pos=None))
            except Exception:  # noqa: BLE001 - start-up marks a job left "running" as interrupted
                log.exception("job %s: could not record how it ended", ctl.job_id)
            ctl.result = result
            self._publish(ctl.job_id)  # the final state is published before anyone waiting is woken
            ctl.done_ev.set()
            self._dispatch()
            self._positions()
            self._notify()

    # --- checkpoints, progress, items -----------------------------------------------------

    def checkpoint(self, ctl: Ctl, item: dict[str, Any] | None = None, bytes_done: int | None = None) -> None:
        """Safe point. Raises Stopped when Stop was asked; while paused, blocks until Resume."""
        if ctl.stop_req:
            raise Stopped()
        if ctl.pause_req:
            with self._mu:
                if ctl.stop_req:
                    raise Stopped()
                ctl.pause_req = False
                ctl.paused = True
                ctl.resume.clear()
                reason = ctl.pause_reason
                if ctl.writer:
                    self._release_keys(ctl)
                self._persist(ctl.job_id, status="paused", reason=reason or "Paused by you.",
                              can_pause=False, can_stop=True)
                if ctl.writer:  # the keys are free now: a job queued behind this one starts (B-B1)
                    self._dispatch()
                    self._positions()
                self._notify()
            self._publish(ctl.job_id)
            ctl.resume.wait()
            with self._mu:
                if ctl.stop_req:
                    raise Stopped()
                if ctl.writer:
                    self._persist(ctl.job_id, reason="Waiting for the folder to be free.")
                    self._acquire_for_resume(ctl)
                ctl.paused = False
                ctl.pause_reason = None
                spec = K.kind(ctl.kind)
                self._persist(ctl.job_id, status="running", reason=None, can_pause=spec.pausable,
                              can_stop=spec.stoppable)
                self._notify()
            self._publish(ctl.job_id)
            if ctl.stop_req:
                raise Stopped()
        if item is not None:
            self._mark_running(ctl, item)  # the item starts now: after any pause, and not before a Stop
        if bytes_done is not None:
            self.progress(ctl, pos_bytes=int(bytes_done))

    def _mark_running(self, ctl: Ctl, item: dict[str, Any]) -> None:
        with new_session() as db:
            db.execute(update(JobItem).where(JobItem.id == item["id"]).values(state="running"))
            db.execute(update(Job).where(Job.id == ctl.job_id, Job.status == "counting").values(status="running"))
            db.commit()
        self.progress(ctl, current_path=item.get("path"), pos_bytes=0, force=True)

    def pending_items(self, job_id: int) -> list[dict[str, Any]]:
        with new_session() as db:
            rows = db.scalars(select(JobItem).where(JobItem.job_id == job_id, JobItem.state == "pending")
                              .order_by(JobItem.seq)).all()
            return [{"id": r.id, "seq": r.seq, "media_file_id": r.media_file_id, "path": r.path,
                     "size": r.size} for r in rows]

    def finish_item(self, ctl: Ctl, item: dict[str, Any], state: str, reason: str | None,
                    outcome: str | None) -> None:
        if state not in ("done", "refused", "failed", "skipped", "stopped"):
            raise ValueError(state)
        with new_session() as db:
            db.execute(update(JobItem).where(JobItem.id == item["id"]).values(
                state=state, reason=reason, outcome=outcome, bytes_done=int(item.get("size") or 0)))
            if state in PROCESSED:
                db.execute(update(Job).where(Job.id == ctl.job_id).values(
                    done_items=Job.done_items + 1, done_bytes=Job.done_bytes + int(item.get("size") or 0),
                    pos_bytes=0, updated_at=_now()))
            db.commit()
        self.progress(ctl, force=True)

    def progress(self, ctl: Ctl, force: bool = False, **fields: Any) -> None:
        """Keep progress fields, and store and publish them at most once a second per job."""
        ctl.pending.update(fields)
        now = time.monotonic()
        if not force and now - ctl.last_pub < PUBLISH_EVERY:
            return
        ctl.last_pub = now
        try:
            self._progress_write(ctl, now)
        except OperationalError as exc:
            if "locked" not in str(exc):
                raise
            # Only the progress figures are late: they are kept and written next second. A locked
            # database should not fail an entire scan.
            log.debug("job %s: progress not written (database busy)", ctl.job_id)
            return
        self._publish(ctl.job_id)

    def _progress_write(self, ctl: Ctl, now: float) -> None:
        if ctl.pending:
            pending = dict(ctl.pending)
            self._persist(ctl.job_id, **pending)
            for k, v in pending.items():  # a field set again meanwhile keeps its newer value
                if ctl.pending.get(k) is v:
                    del ctl.pending[k]
        with new_session() as db:
            job = db.get(Job, ctl.job_id)
            if job is None:
                return
            elapsed = (now - ctl.started_mono) if ctl.started_mono else 0.0
            done_b = job.done_bytes or 0
            if elapsed >= 30 and (job.done_items or 0) >= 2 and done_b > 0 and job.total_known:
                rate = done_b / elapsed
                left = max((job.total_bytes or 0) - done_b, 0)
                job.rate_bps, job.eta_seconds = rate, int(left / rate)
            else:
                job.rate_bps, job.eta_seconds = None, None
            db.commit()

    # --- pause, resume, stop --------------------------------------------------------------

    def pause(self, job_id: int) -> dict[str, Any]:
        with self._mu:
            row = self._row(job_id)
            if row is None:
                raise JobNotFound("Job not found")
            spec = K.kind(row["kind"])
            if row["status"] == "queued":
                raise JobConflict("It is waiting its turn. Stop removes it from the queue.")
            if row["status"] in ("pausing", "paused"):
                return row
            if row["status"] not in ("counting", "running"):
                raise JobConflict("Nothing to pause: this job is not running.")
            if not spec.pausable:
                raise JobConflict(spec.pause_words or "This job cannot be paused.")
            ctl = self._ctls.get(job_id)
            if ctl is None:
                raise JobConflict("Nothing to pause: this job is not running.")
            hook = None
            if ctl.external:
                hook = self._pause_external(job_id, ctl)
            else:
                ctl.pause_req = True
                self._persist(job_id, status="pausing")
            wait_pid, ctl.stop_wait_pid = ctl.stop_wait_pid, None
            self._notify()
        if wait_pid:
            _wait_stopped(wait_pid)  # outside the lock: other callers are not held up (A-M1)
        self._publish(job_id)
        if hook is not None:
            hook(job_id)  # the owner's own pause (outside the lock)
        return self._row(job_id) or {}

    def _pause_external(self, job_id: int, ctl: Ctl) -> Callable[[int], None] | None:
        """Pause an external job (caller holds the lock). Checking refuses (plan §3.4). A recorded
        encoder is suspended (POSIX) so the encode stops within a second; elsewhere the job pauses
        after the file in progress."""
        if ctl.checking:
            raise JobConflict(ctl.check_words or "Checking the new file. Pause is available after the check.")
        if ctl.encoder_pid and _SUSPEND:
            if _signal(ctl.encoder_pid, signal.SIGSTOP):
                ctl.suspended, ctl.pause_started = True, time.monotonic()
                # the stop lands in well under a second; "paused" is persisted after it (A-M1: the wait
                # runs outside the runner lock, in pause(), see _wait_suspended)
                ctl.stop_wait_pid = ctl.encoder_pid
            self._persist(job_id, status="paused", reason=PAUSED_BY_YOU, can_pause=False, can_stop=True)
        elif ctl.encoder_pid:  # no suspend here: the file in progress finishes first
            ctl.pause_req = True
            self._persist(job_id, status="pausing", reason=WINDOWS_PAUSE_WORDS)
        else:
            self._persist(job_id, status="paused", reason=PAUSED_BY_YOU, can_pause=False, can_stop=True)
        return ctl.ext_pause

    def resume(self, job_id: int) -> dict[str, Any]:
        hook = reopen = None
        with self._mu:
            row = self._row(job_id)
            if row is None:
                raise JobNotFound("Job not found")
            ctl = self._ctls.get(job_id)
            if ctl is not None and ctl.external and row["status"] in ("pausing", "paused"):
                if ctl.suspended:
                    _signal(ctl.encoder_pid or 0, signal.SIGCONT)
                    ctl.suspended = False
                    ctl.paused_total += time.monotonic() - (ctl.pause_started or time.monotonic())
                    ctl.pause_started = None
                ctl.pause_req = False
                spec = K.kind(ctl.kind)
                self._persist(job_id, status="running", reason=None, can_pause=spec.pausable,
                              can_stop=spec.stoppable)
                hook = ctl.ext_resume
            elif ctl is None and row["status"] == "paused" and row["kind"] in self.external_resumers:
                reopen = self.external_resumers[row["kind"]]  # the owner re-attaches after a restart
            elif row["status"] == "pausing" and ctl is not None:
                ctl.pause_req = False
                self._persist(job_id, status="running")
            elif row["status"] == "paused" and ctl is not None and ctl.paused:
                ctl.resume.set()
                self._persist(job_id, status="running", reason=None)  # the thread re-takes its locks
            elif row["status"] == "paused" and ctl is None:
                # paused by a restart: it has no thread; queue it again for its locks
                body = self.resumers.get(row["kind"])
                if body is None:
                    raise JobConflict("This job cannot continue after a restart. Start it again.")
                spec = K.kind(row["kind"])
                ctl = Ctl(job_id=job_id, kind=row["kind"], writer=spec.writer,
                          keys=list(self._stored_keys(job_id)), run=body)
                if spec.writer:
                    ctl.claims = self._claimed_paths(job_id)
                self._ctls[job_id] = ctl
                self._persist(job_id, status="queued", reason=None)
                self._queue.append(job_id)
                self._dispatch()
                self._positions()
            else:
                raise JobConflict("Not paused.")
            self._notify()
        if hook is not None:
            hook(job_id)
        if reopen is not None:
            reopen(job_id)
        self._publish(job_id)
        return self._row(job_id) or {}

    def stop(self, job_id: int, confirm: bool = False) -> dict[str, Any]:
        hook = None
        with self._mu:
            row = self._row(job_id)
            if row is None:
                raise JobNotFound("Job not found")
            if row["status"] in TERMINAL:
                raise JobConflict("This job has already finished.")
            ctl = self._ctls.get(job_id)
            spec = K.kind(row["kind"])
            if ctl is not None and ctl.external:
                if row["status"] != "queued" and spec.stop_asks and ctl.discarding and not confirm:
                    raise NeedsConfirm(
                        f"Stop now? The file in progress is left as it was, and "
                        f"{row['files_left'] or 0} waiting files leave the queue. Files that are already "
                        "done stay done.")
                ctl.stop_req = True
                ctl.user_stop = True
                if ctl.suspended:  # SIGCONT before SIGTERM: a suspended process does not act on it
                    _signal(ctl.encoder_pid or 0, signal.SIGCONT)
                    ctl.suspended = False
                hook = ctl.ext_stop
                if row["status"] == "queued":
                    self._stop_without_thread(job_id)
                else:
                    self._persist(job_id, status="stopping")
                self._notify()
            elif row["status"] == "queued" or ctl is None:
                self._stop_without_thread(job_id)
                self._notify()
            else:
                if spec.stop_asks and ctl.discarding and not confirm:
                    raise NeedsConfirm(
                        f"Stop now? The file in progress is left as it was, and "
                        f"{row['files_left'] or 0} waiting files leave the queue. Files that are already "
                        "done stay done.")
                ctl.stop_req = True
                ctl.user_stop = True
                if ctl.paused:
                    ctl.resume.set()
                self._persist(job_id, status="stopping")
                self._notify()
        self._publish(job_id)
        if hook is not None:
            hook(job_id)  # the owner stops its own work (outside the lock)
        return self._row(job_id) or {}

    def _stop_without_thread(self, job_id: int) -> None:
        if job_id in self._queue:
            self._queue.remove(job_id)
        ctl = self._ctls.pop(job_id, None)
        with new_session() as db:
            db.execute(update(JobItem).where(JobItem.job_id == job_id, JobItem.state == "pending")
                       .values(state="stopped"))
            db.commit()
        if ctl is not None:
            self._release_keys(ctl)
            ctl.done_ev.set()
        # every claim this job holds, also those of a job a restart paused (it has no control object) (A-I1)
        self._drop_claims(job_id, [p for p, holders in list(self._claims.items()) if job_id in holders])
        self._claim_titles.pop(job_id, None)
        self._persist(job_id, status="stopped", finished_at=_now(), queue_pos=None, can_pause=False,
                      can_stop=False, reason="Stopped.")
        self._positions()
        self._dispatch()

    # --- claims ---------------------------------------------------------------------------

    def claimed_paths(self) -> frozenset[str]:
        """Every path some job claims now, copied under the lock once. For a caller inside a database
        transaction: asking `claimed_by` per file there waits on this lock while `_finish` holds it and
        waits on the database, a deadlock."""
        with self._mu:
            return frozenset(self._claims)

    def claimed_by(self, path: str, asking_job_id: int | None = None) -> str | None:
        """The title of another job that claims `path`, or a path below it when it is a folder."""
        real = _real(path)
        with self._mu:
            for claimed, holders in self._claims.items():
                if not (claimed == real or claimed.startswith(real.rstrip(os.sep) + os.sep) or
                        real.startswith(claimed.rstrip(os.sep) + os.sep)):
                    continue
                for jid in sorted(holders):  # a job's own claim never refuses that job (plan §3.4)
                    if jid != asking_job_id:
                        return self._claim_titles.get(jid, "another job")
        return None

    def _drop_claims(self, job_id: int, paths: list[str]) -> None:
        """Release this job's own claims on these paths. Another job's claim on the same path stays."""
        for c in paths:
            holders = self._claims.get(c)
            if holders is not None:
                holders.discard(job_id)
                if not holders:
                    del self._claims[c]

    def claim(self, job_id: int, paths: list[str]) -> None:
        with self._mu:
            ctl = self._ctls.get(job_id)
            for p in paths:
                real = _real(p)
                self._claims.setdefault(real, set()).add(job_id)
                if ctl is not None and real not in ctl.claims:
                    ctl.claims.append(real)
            if ctl is not None and ctl.external:
                self._update_params(job_id, claims=sorted(ctl.claims))

    def release(self, job_id: int, paths: list[str]) -> None:
        """Release the claims of finished items of a job (the rest end with the job)."""
        with self._mu:
            ctl = self._ctls.get(job_id)
            for p in paths:
                real = _real(p)
                self._drop_claims(job_id, [real])
                if ctl is not None and real in ctl.claims:
                    ctl.claims.remove(real)
            if ctl is not None and ctl.external:
                self._update_params(job_id, claims=sorted(ctl.claims))

    def _claimed_paths(self, job_id: int) -> list[str]:
        with new_session() as db:
            rows = db.scalars(select(JobItem.path).where(JobItem.job_id == job_id,
                                                        JobItem.state == "pending")).all()
        return sorted({_real(p) for p in rows})

    def _stored_keys(self, job_id: int) -> list[str]:
        with new_session() as db:
            job = db.get(Job, job_id)
            p = json.loads(job.params) if job and job.params else {}
        return list(p.get("lock_keys", []))

    @contextmanager
    def folder_edit(self):
        """Serialize the short root edit with job admission/finish, before SQLite writes."""
        with self._mu:
            yield

    def busy_title(self, key: str) -> str | None:
        """The title of a job that is running or queued and holds this folder key (plan §7: removing
        a folder is refused while one does), or None."""
        with self._mu:
            ids = [c.job_id for c in self._ctls.values() if key in c.keys or c.reader_key == key]
        for jid in ids:
            row = self._row(jid)
            if row is not None and row["status"] in UNFINISHED:
                return row.get("title") or row.get("detail") or "a job"
        return None

    def shutdown(self, timeout: float = 20.0, final: bool = False) -> None:
        """App shutdown. Running readers are stopped; running writers end `paused` with their items
        pending, so the next start-up resumes them (P2-I4). Queued jobs stay queued in the database
        (the next start-up pauses or stops them). Nothing is dispatched while the app closes.
        `final` (the app's last call): the runner stays closed, so nothing started after it runs or waits.

        Phase 10 fix (shutdown while a request waits): the state each live job is left in is written
        and every waiter is woken before this method waits for the job threads, so a request that
        waits for a job gets it as it is and returns at once, whatever the body does."""
        with self._mu:
            self._closing = True
            ctls = list(self._ctls.values())
            live = [c for c in ctls if c.thread is not None and not c.external]
            for ctl in live:
                ctl.stop_req = True
                ctl.shutting = True
                ctl.resume.set()  # a paused body wakes, sees the stop and ends
            for jid in list(self._queue):
                self._queue.remove(jid)
                self._ctls.pop(jid, None)
                self._claim_titles.pop(jid, None)
                ctl = next((c for c in ctls if c.job_id == jid), None)
                if ctl is not None:
                    self._drop_claims(jid, ctl.claims)
            for ctl in live:
                if not ctl.thread.is_alive():
                    continue  # its _finish has written its state already
                # The state it is left in, written now; a thread that ends later writes its own
                # final state through _finish (a writer's stop becomes paused there as well).
                row = self._row(ctl.job_id)
                if row is None or row["status"] in TERMINAL:
                    continue
                if ctl.user_stop:  # the user's Stop wins over the restart pause (P3-M2)
                    self._persist(ctl.job_id, status="stopped", reason="Stopped.",
                                  can_pause=False, can_stop=False)
                elif ctl.writer:
                    self._persist(ctl.job_id, status="paused", reason=K.RESTART_REASON,
                                  can_pause=False, can_stop=True)
                else:
                    self._persist(ctl.job_id, status="stopped", reason=K.RESTART_STOP_REASON,
                                  can_pause=False, can_stop=False)
            for c in list(self._conds.values()):  # lock waiters re-check the closing flag now
                c.notify_all()
            self._notify()  # wakes every waiter and calls every on_settled watcher
        deadline = time.monotonic() + timeout
        for ctl in ctls:
            if ctl.thread is not None and ctl.thread is not threading.current_thread():
                ctl.thread.join(max(0.0, deadline - time.monotonic()))
        with self._mu:
            for ctl in ctls:
                if ctl.thread is not None and not ctl.thread.is_alive():
                    self._ctls.pop(ctl.job_id, None)
                elif final and ctl.thread is not None and not ctl.external:
                    ctl.detached = True
            # A job that a request queued while the app closed: nothing dispatches it now, so it is
            # dropped from the queue here, or its waiter would wait for a dispatch that never comes.
            for jid in list(self._queue):
                self._queue.remove(jid)
                ctl = self._ctls.pop(jid, None)
                self._claim_titles.pop(jid, None)
                if ctl is not None:
                    self._drop_claims(jid, ctl.claims)
            self._notify()
            self._closing = final

    def reopen(self) -> None:
        """A new app's start-up: the runner takes work again (the last shutdown of the app before it
        was final, so it stayed closed)."""
        with self._mu:
            self._closing = False

    # --- writer locks taken by an owner (the compress swap) ------------------------------------

    @contextmanager
    def writer_lock(self, keys: list[str] | tuple[str, ...]):
        """Hold the writer locks of these folder keys for a locked section, in sorted key order.
        Waits on each key's condition. No writer lock may be asked for while holding the
        quarantine lock (plan §3.4 lock order)."""
        ks = sorted(set(keys))
        with self._mu:
            for k in ks:
                while k in self._owner:
                    if self._closing:  # the app closes: this writer does not get the folder
                        raise Stopped()
                    self._cond(k).wait(timeout=1.0)
                self._owner[k] = SWAP_OWNER
        try:
            yield
        finally:
            with self._mu:
                for k in ks:
                    if self._owner.get(k) == SWAP_OWNER:
                        del self._owner[k]
                        self._cond(k).notify_all()
                self._dispatch()
                self._positions()
                self._notify()

    # --- external jobs: the owner drives them on a thread it already has (the compress queue, the
    # compress tests). The runner keeps the job, its items, its claims and its pause/stop state;
    # the owner calls mark_item, set_encoder, set_phase and close_external. ---------------------

    @staticmethod
    def _hooks_into(ctl: Ctl, hooks: dict[str, Callable[[int], None]] | None) -> None:
        if hooks:
            ctl.ext_pause = hooks.get("pause", ctl.ext_pause)
            ctl.ext_resume = hooks.get("resume", ctl.ext_resume)
            ctl.ext_stop = hooks.get("stop", ctl.ext_stop)

    def open_external(self, kind: str, title: str, items: list[tuple[int | None, str, int]], *,
                      who: str = "you", params: dict[str, Any] | None = None, claims: list[str] | tuple = (),
                      hooks: dict[str, Callable[[int], None]] | None = None, begin: bool = False) -> dict[str, Any]:
        """Create an external job: queued (begin false, it waits in the queue for its owner) or begun.
        Its items are fixed now; `claims` are held until the job ends or the owner releases them."""
        spec = K.kind(kind)
        now = _now()
        real_claims = sorted({_real(c) for c in claims})
        p = dict(params or {})
        if real_claims:
            p["claims"] = real_claims
        with new_session() as db:
            job = Job(kind=kind, status="running" if begin else "queued", detail=title, title=title, who=who,
                      params=json.dumps(p, separators=(",", ":")), total_known=True, total_items=len(items),
                      total_bytes=sum(int(s or 0) for _m, _p, s in items), done_items=0, done_bytes=0,
                      pos_bytes=0, can_pause=spec.pausable, can_stop=spec.stoppable, created_at=now,
                      updated_at=now, started_at=now if begin else None)
            db.add(job)
            db.flush()
            db.add_all(JobItem(job_id=job.id, seq=i, media_file_id=mid, path=path, size=int(s or 0),
                               state="pending", bytes_done=0) for i, (mid, path, s) in enumerate(items))
            db.commit()
            job_id = job.id
        ctl = Ctl(job_id=job_id, kind=kind, writer=False, keys=[], run=None, external=True)
        self._hooks_into(ctl, hooks)
        ctl.claims = real_claims
        with self._mu:
            self._ctls[job_id] = ctl
            for c in real_claims:
                self._claims.setdefault(c, set()).add(job_id)
            self._claim_titles[job_id] = title
            if begin:
                ctl.started_mono = time.monotonic()
            else:
                self._queue.append(job_id)
            self._positions()
        self._publish(job_id)
        return self._row(job_id) or {}

    def start_external(self, job_id: int, hooks: dict[str, Callable[[int], None]] | None = None) -> None:
        """Begin a queued external job, or a paused one the owner resumes after a restart (its control
        is rebuilt from the database: the claims come from its params)."""
        with self._mu:
            ctl = self._ctls.get(job_id)
            if ctl is None:
                with new_session() as db:
                    job = db.get(Job, job_id)
                    if job is None:
                        return
                    kind, title = job.kind, job.title or job.detail or "a job"
                    claims = json.loads(job.params or "{}").get("claims", []) if job.params else []
                ctl = Ctl(job_id=job_id, kind=kind, writer=False, keys=[], run=None, external=True)
                ctl.claims = sorted(set(claims))
                for c in ctl.claims:
                    self._claims.setdefault(c, set()).add(job_id)
                self._claim_titles[job_id] = title
                self._ctls[job_id] = ctl
            self._hooks_into(ctl, hooks)
            if job_id in self._queue:
                self._queue.remove(job_id)
            first = ctl.started_mono is None
            if first:
                ctl.started_mono = time.monotonic()
            ctl.pause_req = False
            spec = K.kind(ctl.kind)
            fields: dict[str, Any] = {"started_at": _now()} if first else {}
            # A new job waits in "counting" until its first item starts (mark_item), so the bar says Counting first.
            with new_session() as db:
                cur = db.get(Job, job_id)
                new_job = first and cur is not None and cur.status in ("queued", "counting")
            self._persist(job_id, status="counting" if new_job else "running", reason=None, queue_pos=None,
                          can_pause=spec.pausable, can_stop=spec.stoppable, **fields)
            self._positions()
            self._notify()
        self._publish(job_id)

    def requeue_external(self, job_id: int) -> None:
        """Put a begun external job back in the queue behind the one running (its owner's switch)."""
        with self._mu:
            if job_id not in self._ctls or job_id in self._queue:
                return
            self._queue.append(job_id)
            self._persist(job_id, status="queued", reason=None)
            self._positions()
        self._publish(job_id)

    def external_paused(self, job_id: int, reason: str) -> None:
        with self._mu:
            ctl = self._ctls.get(job_id)
            if ctl is None:
                return
            ctl.pause_req = False
            self._persist(job_id, status="paused", reason=reason, can_pause=False, can_stop=True)
            self._notify()
        self._publish(job_id)

    def close_external(self, job_id: int, status: str, reason: str | None = None) -> None:
        with self._mu:
            ctl = self._ctls.get(job_id)
            if ctl is None or not ctl.external:
                return
            self._finish(ctl, status, reason, None)

    def set_phase(self, job_id: int, name: str, check_words: str | None = None) -> None:
        """A phase of the job (encoding, checking, swapping). `checking` is the only phase in which
        Pause is not offered, and the words are the job's pause words meanwhile."""
        with self._mu:
            ctl = self._ctls.get(job_id)
            if ctl is None:
                return
            ctl.phase = name
            ctl.checking = name == "checking"
            ctl.check_words = check_words if ctl.checking else None
            self._persist(job_id, phase=name)
        self._publish(job_id)

    def set_encoder(self, job_id: int, pid: int | None, part_path: str | None = None) -> None:
        """Record (or clear) the encoder of the current encode or sample in the job's params."""
        with self._mu:
            ctl = self._ctls.get(job_id)
            if ctl is not None:
                ctl.encoder_pid = pid
                # An encoder recorded while the job is paused (a Pause taken while the file was being
                # prepared, or between two samples) starts suspended, so the bar and the process agree (B-I2).
                if pid and ctl.external and _SUSPEND and not ctl.suspended and self._is_paused(job_id):
                    if _signal(pid, signal.SIGSTOP):
                        ctl.suspended = True
                        ctl.pause_started = time.monotonic()
            self._update_params(job_id, encoder_pid=pid, part_path=part_path if pid else None,
                                encoder_start=proc_start_ticks(pid) if pid else None)

    def _is_paused(self, job_id: int) -> bool:
        row = self._row(job_id)
        return bool(row and row["status"] in ("paused", "pausing"))

    def end_encoder(self, job_id: int, check_words: str | None = None) -> None:
        """The encode ended. In one locked step the encoder is forgotten and, when the file goes on to
        the check, the job enters `checking` (so a Pause in between cannot be taken for an encode)."""
        with self._mu:
            ctl = self._ctls.get(job_id)
            if ctl is not None:
                if ctl.suspended:
                    _signal(ctl.encoder_pid or 0, signal.SIGCONT)
                    ctl.suspended = False
                    ctl.paused_total += time.monotonic() - (ctl.pause_started or time.monotonic())
                    ctl.pause_started = None
                ctl.encoder_pid = None
                if check_words:
                    ctl.phase, ctl.checking, ctl.check_words = "checking", True, check_words
                    self._persist(job_id, phase="checking")
            self._update_params(job_id, encoder_pid=None, part_path=None, encoder_start=None)
        self._publish(job_id)

    def set_discarding(self, job_id: int, flag: bool) -> None:
        with self._mu:
            ctl = self._ctls.get(job_id)
            if ctl is not None:
                ctl.discarding = flag

    def paused_seconds(self, job_id: int) -> float:
        """Seconds the job spent suspended (subtracted from an encode's elapsed time, plan §3.4)."""
        with self._mu:
            ctl = self._ctls.get(job_id)
            if ctl is None:
                return 0.0
            extra = time.monotonic() - ctl.pause_started if ctl.suspended and ctl.pause_started else 0.0
            return ctl.paused_total + extra

    def external_progress(self, job_id: int, **fields: Any) -> None:
        ctl = self._ctls.get(job_id)
        if ctl is not None:
            self.progress(ctl, **fields)

    def mark_item(self, job_id: int, path: str, state: str, reason: str | None = None) -> None:
        """An item of an external job: running, back to pending, or finished (done, refused, failed,
        skipped, stopped). Finished counts move only forward (plan §3.3)."""
        with new_session() as db:
            item = db.scalar(select(JobItem).where(JobItem.job_id == job_id, JobItem.path == path,
                                                   JobItem.state.in_(("pending", "running")))
                             .order_by(JobItem.seq).limit(1))
            if item is None:
                return
            size = int(item.size or 0)
            if state in ("pending", "running"):
                item.state = state
                if state == "running":  # the first item starts: the job leaves "counting" (plan §3.3)
                    db.execute(update(Job).where(Job.id == job_id, Job.status == "counting").values(status="running"))
            else:
                item.state, item.reason, item.bytes_done = state, reason, size
                if state in PROCESSED:
                    db.execute(update(Job).where(Job.id == job_id).values(
                        done_items=Job.done_items + 1, done_bytes=Job.done_bytes + size, pos_bytes=0,
                        updated_at=_now()))
            db.commit()
        ctl = self._ctls.get(job_id)
        if ctl is not None and state not in ("pending", "running"):
            ctl.checking, ctl.check_words = False, None
        if ctl is not None:
            self.progress(ctl, force=True, current_path=path if state == "running" else None)
        else:
            self._publish(job_id)

    def pending_count(self, job_id: int) -> int:
        with new_session() as db:
            return db.scalar(select(func.count()).select_from(JobItem).where(
                JobItem.job_id == job_id, JobItem.state == "pending")) or 0

    def stopped_count(self, job_id: int) -> int:
        with new_session() as db:
            return db.scalar(select(func.count()).select_from(JobItem).where(
                JobItem.job_id == job_id, JobItem.state == "stopped")) or 0

    def set_change_batch(self, job_id: int, batch: str) -> None:
        self._persist(job_id, change_batch=batch)
        self._publish(job_id)

    def set_params(self, job_id: int, **fields: Any) -> None:
        """Merge fields into a job's params (None removes a field). Used for the encoder pid."""
        with self._mu:
            self._update_params(job_id, **fields)

    def _update_params(self, job_id: int, **fields: Any) -> None:
        with new_session() as db:
            job = db.get(Job, job_id)
            if job is None:
                return
            p = json.loads(job.params) if job.params else {}
            for k, v in fields.items():
                if v is None:
                    p.pop(k, None)
                else:
                    p[k] = v
            job.params = json.dumps(p, separators=(",", ":"))
            db.commit()

    # --- recovery and snapshots ----------------------------------------------------------

    def rebuild_claims(self) -> None:
        """Rebuild the path claims from the pending items of unfinished writer jobs (plan §3.4).
        Called once at start-up, before any job resumes."""
        with self._mu:
            self._claims.clear()
            self._claim_titles.clear()
        with new_session() as db:
            jobs = db.scalars(select(Job).where(Job.status.in_(UNFINISHED))).all()
            writers = [j for j in jobs if K.KINDS.get(j.kind) and K.KINDS[j.kind].writer]
            for j in jobs:  # external jobs (the compress queue) keep their claims in their params
                if K.KINDS.get(j.kind) and K.KINDS[j.kind].changes_files and not K.KINDS[j.kind].writer and j.params:
                    claims = json.loads(j.params).get("claims") or []
                    with self._mu:
                        for c in claims:
                            self._claims.setdefault(c, set()).add(j.id)
                        if claims:
                            self._claim_titles[j.id] = j.title or j.detail or "a job"
            for j in writers:
                paths = sorted({_real(p) for p in db.scalars(
                    select(JobItem.path).where(JobItem.job_id == j.id, JobItem.state == "pending"))})
                with self._mu:
                    for p in paths:
                        self._claims.setdefault(p, set()).add(j.id)
                    self._claim_titles[j.id] = j.title or j.detail or "a job"

    def snapshot(self) -> dict[str, Any]:
        """The picture for GET /activity. `seq` is read first: every event numbered at or below it was
        published after its change was written, so the rows read after it already contain that change
        (P2-M3). Only unfinished jobs and the last 20 finished ones are read (P2-M6)."""
        from mediamaster import sizes

        seq = bus.seq
        with new_session() as db:
            cutoff = _now() - timedelta(days=FINISHED_KEEP_DAYS)
            unfinished = db.scalars(select(Job).where(Job.status.in_(UNFINISHED)).order_by(Job.id)).all()
            finished = db.scalars(select(Job).where(
                Job.status.in_(TERMINAL), or_(Job.finished_at.is_(None), Job.finished_at >= cutoff))
                .order_by(Job.finished_at.desc(), Job.id.desc()).limit(20)).all()  # by finish time (P3-M4)
            rows = [self._job_dict(db, j) for j in unfinished]
            finished_recent = [self._job_dict(db, j) for j in finished]
            sizes_rows = sizes.snapshot(db)
        current = next((j for j in rows if j["status"] in ACTIVE), None) or \
            next((j for j in rows if j["status"] == "paused"), None)
        queued = sorted((j for j in rows if j["status"] == "queued"), key=lambda j: j["queue_pos"] or 0)
        running = [j for j in rows if j["status"] in ACTIVE or j["status"] == "paused"]
        return {"epoch": bus.epoch, "seq": seq, "current": current, "queued": queued,
                "running": running, "finished_recent": finished_recent, "sizes": {"rows": sizes_rows}}


def _signal(pid: int, sig: int) -> bool:
    """Send a signal to one process. Never to pid 0 or below (that would reach a whole group)."""
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, sig)
        return True
    except OSError:
        return False


def _wait_stopped(pid: int, timeout: float = 1.0) -> None:
    """Wait (POSIX, /proc) until the process shows as stopped, so the job's status is not "paused" while the
    encoder still runs. Gives up after `timeout`; no /proc means no wait."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
                state = fh.read().rsplit(")", 1)[1].split()[0]
        except (OSError, IndexError):
            return
        if state in ("T", "t", "Z", "X"):
            return
        time.sleep(0.002)


def proc_start_ticks(pid: int) -> int | None:
    """The start time of a process in clock ticks (/proc/<pid>/stat, field 22), or None without /proc.
    Stored with a recorded encoder, so a reused pid is not taken for the encoder (P2-I6)."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return int(fh.read().rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def _plain(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


runner = JobRunner()
