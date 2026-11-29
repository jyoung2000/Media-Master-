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
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update

from mediamaster.activity import kinds as K
from mediamaster.db import new_session
from mediamaster.events import bus
from mediamaster.models import Job, JobItem

log = logging.getLogger(__name__)

PROCESSED = ("done", "refused", "failed", "skipped")
UNFINISHED = ("queued", "counting", "running", "pausing", "paused", "stopping")
ACTIVE = ("counting", "running", "pausing", "stopping")
TERMINAL = ("done", "stopped", "failed")
PUBLISH_EVERY = 1.0  # seconds: progress is sent at most once a second per job (plan §3.7)
FINISHED_KEEP_DAYS = 14


class Stopped(Exception):
    """Raised inside a job body at a safe point when Stop was requested."""


class JobConflict(Exception):
    """A pause, resume or stop that does not apply now. `detail` is the words for the user."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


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
        self._c.result = value


class JobRunner:
    def __init__(self) -> None:
        self._mu = threading.RLock()
        self._state_cv = threading.Condition(self._mu)
        self._conds: dict[str, threading.Condition] = {}
        self._owner: dict[str, int] = {}  # writer key -> job id holding it
        self._readers: set[tuple[str, str]] = set()  # (kind, key) of running readers
        self._queue: list[int] = []  # job ids waiting for their locks, in order
        self._ctls: dict[int, Ctl] = {}
        self._claims: dict[str, int] = {}  # realpath -> job id that claims it
        self._claim_titles: dict[int, str] = {}
        # Bodies that continue a job after a restart (kind -> callable(ctx)); filled by the kinds
        # that have one. A paused job with no resumer cannot be resumed, and says so.
        self.resumers: dict[str, Callable[[JobContext], Any]] = {}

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
        elif job.total_known and job.status != "counting":
            if total_bytes > 0:
                frac = (done_bytes + (job.pos_bytes or 0)) / total_bytes
            else:
                frac = done_items / total_items if total_items else 1.0
            share, shares_before = self._phase_share(job, ctl)
            pct = shares_before + share * frac if spec else frac * 100
            percent = min(99.0, round(pct, 1))
        can_pause = bool(spec and spec.pausable and job.status in ("counting", "running") and ctl is not None)
        pause_words = None if spec is None else spec.pause_words
        stop_words = None if spec is None else spec.stop_words
        return {
            "id": job.id, "kind": job.kind, "status": job.status, "title": job.title or job.detail,
            "who": job.who, "phase": job.phase, "current_path": job.current_path,
            "total_known": bool(job.total_known), "total_items": total_items, "done_items": done_items,
            "total_bytes": total_bytes, "done_bytes": done_bytes, "pos_bytes": job.pos_bytes or 0,
            "seen_items": job.seen_items or 0, "files_left": files_left, "bytes_left": bytes_left,
            "percent": percent, "rate_bps": job.rate_bps, "eta_seconds": job.eta_seconds,
            "can_pause": can_pause,
            "can_stop": bool(spec and spec.stoppable and job.status not in TERMINAL),
            "pause_words": pause_words, "stop_words": stop_words,
            "stop_asks": bool(spec and spec.stop_asks and ctl is not None and ctl.discarding),
            "reason": job.reason, "queue_pos": job.queue_pos, "change_batch": job.change_batch,
            "result": json.loads(job.result) if job.result else None, "seq": job.seq or 0,
            "created_at": _iso(job.created_at), "started_at": _iso(job.started_at),
            "finished_at": _iso(job.finished_at),
        }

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
        with new_session() as db:
            job = db.get(Job, job_id)
            if job is None:
                return
            d = self._job_dict(db, job)
        bus.publish("job", d)

    def _notify(self) -> None:
        self._state_cv.notify_all()

    # --- start ----------------------------------------------------------------------------

    def start(self, kind: str, title: str, who: str = "you", *, items: list[tuple[int | None, str, int]] | None = None,
              params: dict[str, Any] | None = None, lock_keys: list[str] | tuple[str, ...] = (),
              run: Callable[[JobContext], Any] | None = None, reader_key: str | None = None,
              busy: str = "queue", change_batch: str | None = None) -> dict[str, Any]:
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
                    self._claims[c] = job_id
                self._claim_titles[job_id] = title
            self._queue.append(job_id)
            self._dispatch()
            self._positions()
        self._publish(job_id)
        return self._row(job_id) or {}

    def wait(self, job_id: int, timeout: float | None = None) -> dict[str, Any]:
        """Block until the job is terminal, paused, or queued behind a paused job (compat rule,
        plan §3.9). Returns the job object."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._mu:
            while not self._settled(job_id):
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    break
                self._state_cv.wait(timeout=0.5 if remaining is None else min(0.5, remaining))
        return self._row(job_id) or {}

    def _settled(self, job_id: int) -> bool:
        row = self._row(job_id)
        if row is None:
            return True
        st = row["status"]
        if st in TERMINAL or st == "paused":
            return True
        if st == "queued":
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
        for jid in list(self._queue):
            ctl = self._ctls.get(jid)
            if ctl is None:
                self._queue.remove(jid)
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
            if ctl.stop_req:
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
            if self._known(ctl.job_id):
                self._persist(ctl.job_id, status="running")
                self._publish(ctl.job_id)
            result = ctl.run(ctx)
        except Stopped:
            status = "stopped"
        except Exception as exc:  # noqa: BLE001 - the job fails, the app keeps running
            log.exception("job %s (%s) failed", ctl.job_id, ctl.kind)
            status, reason = "failed", str(exc)[:500] or exc.__class__.__name__
        finally:
            self._finish(ctl, status, reason, result)

    def _finish(self, ctl: Ctl, status: str, reason: str | None, result: Any) -> None:
        with self._mu:
            if not ctl.writer and ctl.reader_key is not None:
                self._readers.discard((ctl.kind, ctl.reader_key))
            pending_left = 0
            with new_session() as db:
                left = list(db.scalars(select(JobItem.id).where(JobItem.job_id == ctl.job_id,
                                                               JobItem.state == "pending")))
                pending_left = len(left)
                if pending_left and status != "done":
                    db.execute(update(JobItem).where(JobItem.id.in_(left)).values(state="stopped"))
                # an item that was running when the job ended did not finish: it is not done
                db.execute(update(JobItem).where(JobItem.job_id == ctl.job_id, JobItem.state == "running")
                           .values(state="failed" if status == "failed" else "stopped"))
                if status == "done" and pending_left:
                    status = "stopped"
                db.commit()
            self._release_keys(ctl)
            for c in ctl.claims:
                if self._claims.get(c) == ctl.job_id:
                    del self._claims[c]
            self._claim_titles.pop(ctl.job_id, None)
            self._ctls.pop(ctl.job_id, None)
            self._persist(ctl.job_id, status=status, finished_at=_now(), reason=reason,
                          result=json.dumps(_plain(result), separators=(",", ":")) if result is not None else None,
                          current_path=None, phase=None, pos_bytes=0, can_pause=False, can_stop=False,
                          queue_pos=None)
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
        if ctl.pending:
            pending, ctl.pending = ctl.pending, {}
            self._persist(ctl.job_id, **pending)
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
        self._publish(ctl.job_id)

    # --- pause, resume, stop --------------------------------------------------------------

    def pause(self, job_id: int) -> dict[str, Any]:
        with self._mu:
            row = self._row(job_id)
            if row is None:
                raise JobConflict("Job not found")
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
            ctl.pause_req = True
            self._persist(job_id, status="pausing")
            self._notify()
        self._publish(job_id)
        return self._row(job_id) or {}

    def resume(self, job_id: int) -> dict[str, Any]:
        with self._mu:
            row = self._row(job_id)
            if row is None:
                raise JobConflict("Job not found")
            ctl = self._ctls.get(job_id)
            if row["status"] == "pausing" and ctl is not None:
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
        self._publish(job_id)
        return self._row(job_id) or {}

    def stop(self, job_id: int, confirm: bool = False) -> dict[str, Any]:
        with self._mu:
            row = self._row(job_id)
            if row is None:
                raise JobConflict("Job not found")
            if row["status"] in TERMINAL:
                raise JobConflict("This job has already finished.")
            ctl = self._ctls.get(job_id)
            spec = K.kind(row["kind"])
            if row["status"] == "queued" or ctl is None:
                self._stop_without_thread(job_id)
                self._notify()
            else:
                if spec.stop_asks and ctl.discarding and not confirm:
                    raise NeedsConfirm(
                        f"Stop now? The file in progress is left as it was, and "
                        f"{row['files_left'] or 0} waiting files leave the queue. Files that are already "
                        "done stay done.")
                ctl.stop_req = True
                if ctl.paused:
                    ctl.resume.set()
                self._persist(job_id, status="stopping")
                self._notify()
        self._publish(job_id)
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
            for c in ctl.claims:
                if self._claims.get(c) == job_id:
                    del self._claims[c]
            ctl.done_ev.set()
        self._claim_titles.pop(job_id, None)
        self._persist(job_id, status="stopped", finished_at=_now(), queue_pos=None, can_pause=False,
                      can_stop=False, reason="Stopped.")
        self._positions()
        self._dispatch()

    # --- claims ---------------------------------------------------------------------------

    def claimed_by(self, path: str, asking_job_id: int | None = None) -> str | None:
        """The title of another job that claims `path`, or a path below it when it is a folder."""
        real = _real(path)
        with self._mu:
            for claimed, jid in self._claims.items():
                if jid == asking_job_id:
                    continue
                if claimed == real or claimed.startswith(real.rstrip(os.sep) + os.sep) or \
                        real.startswith(claimed.rstrip(os.sep) + os.sep):
                    return self._claim_titles.get(jid, "another job")
        return None

    def claim(self, job_id: int, paths: list[str]) -> None:
        with self._mu:
            for p in paths:
                self._claims[_real(p)] = job_id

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

    def shutdown(self, timeout: float = 20.0) -> None:
        """Stop every job and wait for its thread (app shutdown). A job that is stopped leaves its
        items as they are; its partial output is handled by its own stop rules."""
        with self._mu:
            ctls = list(self._ctls.values())
            for jid in list(self._queue):
                self._stop_without_thread(jid)
            for ctl in ctls:
                if ctl.thread is not None:
                    ctl.stop_req = True
                    ctl.resume.set()
                    self._notify()
        deadline = time.monotonic() + timeout
        for ctl in ctls:
            if ctl.thread is not None and ctl.thread is not threading.current_thread():
                ctl.thread.join(max(0.0, deadline - time.monotonic()))
        with self._mu:
            for ctl in ctls:
                if ctl.thread is not None and not ctl.thread.is_alive():
                    self._ctls.pop(ctl.job_id, None)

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
            for j in writers:
                paths = sorted({_real(p) for p in db.scalars(
                    select(JobItem.path).where(JobItem.job_id == j.id, JobItem.state == "pending"))})
                with self._mu:
                    for p in paths:
                        self._claims[p] = j.id
                    self._claim_titles[j.id] = j.title or j.detail or "a job"

    def snapshot(self) -> dict[str, Any]:
        from mediamaster import sizes

        with new_session() as db:
            cutoff = _now() - timedelta(days=FINISHED_KEEP_DAYS)
            jobs = db.scalars(select(Job).order_by(Job.id)).all()
            rows = [self._job_dict(db, j) for j in jobs if j.status in UNFINISHED or
                    (j.status in TERMINAL and (j.finished_at is None or _aware(j.finished_at) >= cutoff))]
            sizes_rows = sizes.snapshot(db)
        current = next((j for j in rows if j["status"] in ACTIVE), None) or \
            next((j for j in rows if j["status"] == "paused"), None)
        queued = sorted((j for j in rows if j["status"] == "queued"), key=lambda j: j["queue_pos"] or 0)
        running = [j for j in rows if j["status"] in ACTIVE or j["status"] == "paused"]
        finished = sorted((j for j in rows if j["status"] in TERMINAL), key=lambda j: j["id"], reverse=True)[:20]
        return {"epoch": bus.epoch, "seq": bus.seq, "current": current, "queued": queued,
                "running": running, "finished_recent": finished, "sizes": {"rows": sizes_rows}}


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return _aware(value).isoformat(timespec="seconds")


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _plain(value: Any) -> Any:
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


runner = JobRunner()
