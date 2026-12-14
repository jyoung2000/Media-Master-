"""CompressService (plan §1.4 – §1.8, §3.1): one video worker thread, an image pool of two
threads, the Test queue, pause / resume / cancel, the run window, the free-space guard,
startup recovery and SSE.

- Video: one job at a time, one ffmpeg subprocess at low CPU and IO priority. Tests (sample
  encodes) run on the same thread, before the next job, never beside a running encode.
  `?wait=true` requests run the same steps in the request thread under the same lock.
- Images: two threads, one image job each; separate from the video queue.
- Idle: three threads sleeping on events; the only timer is the run-window wake-up.
- One History change per uninterrupted run of a queue, created at its first swap and
  finished when that queue goes idle for any reason (drained, paused, cancelled, window
  closed, disk full). Jobs that fail write no journal row (nothing changed on disk).
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from mediamaster.activity import keys as akeys
from mediamaster.filemgr.locks import is_locked
from mediamaster.activity import kinds as AK
from mediamaster.activity.runner import UNFINISHED, JobConflict, runner
from mediamaster.compress import (
    ACTIVE,
    IMAGE_EXTS,
    PART_SUFFIX,
    codec_of,
    commands,
    human,
    images,
    keep_days,
    min_saving,
    picture,
    plural,
    preset_of,
    probe,
    quality,
    scan as scanmod,
    swap,
    verify,
)
from mediamaster.duplicates import executor
from mediamaster.events import bus
from mediamaster.history import Change
from mediamaster.models import ChangeSet, CompressCandidate, CompressJob, JournalOp, Job, iso_utc, utcnow
from mediamaster.organize import libraries
from mediamaster.settings_store import get_setting

log = logging.getLogger(__name__)

KINDS = ("video", "image")
RESTART_WORDS = "Paused after a restart; press Resume."
SCAN_BUSY = "A scan is already running."
REDETECT_BUSY = "Wait until the current file is finished, then detect again."
NO_AV1 = "AV1 is not available with this ffmpeg"
CHANGED = "The file changed while it was being compressed; scan again"
CHANGED_QUEUED = "The file changed since it was queued; scan again."
CANCELLED = "Cancelled; the original was left as it was."
STOPPED = "mediaMaster stopped while this file was being compressed; it is queued again."
UNCLEAR_SWAP = ("mediaMaster stopped during the swap and it is not clear what happened, so nothing was "
                "touched. Check the file and its original in quarantine.")
UNCLEAR_NOW = ("The swap stopped with an error and it is not clear what happened, so nothing more was touched. "
               "Check the file; its original is in quarantine.")
STUCK_WORDS = ("A file could not be finished after an error. Restart mediaMaster to settle it; its original is "
               "safe in quarantine.")


def preview_words(n: int) -> str:
    """Why a queue waits while preview mode is on (COMPRESS_PROMPT §5.7, the safer reading)."""
    files = plural(n, "queued file waits", "queued files wait")
    return (f"Preview mode is on, so {files} for your say-so. Press Resume to let "
            f"{'it' if n == 1 else 'them'} run, or Cancel.")


class Busy(Exception):
    pass


class _Run:
    """One uninterrupted run of a queue (one History change, created at its first swap)."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.batch = uuid.uuid4().hex
        self.change_id: int | None = None
        self.cleanup_batch: str | None = None
        self.cleanup_id: int | None = None
        self.lock = threading.Lock()


class _Queue:
    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.paused: str | None = None  # user | disk_full | restart | preview
        self.words: str | None = None
        # Jobs the user said yes to while preview mode is on: queued by the preview's Apply,
        # or already queued when the user pressed Resume with preview mode on. Only these start
        # (and are swapped) while preview mode is on. Cleared when preview mode is switched on
        # (second review: a Resume with preview mode off, or an earlier spell of preview mode,
        # is no say-so for later). In memory: after a restart the queue comes back paused.
        self.approved: set[int] = set()
        self.busy = 0
        self.current: list[int] = []
        self.run: _Run | None = None
        self.run_done = 0
        self.run_failed = 0
        # The activity job of this queue's run (plan §3.8, compress_video): open while the run lasts,
        # paused by the queue's own pauses; stop_asked is set by a Stop of that job.
        self.job_id: int | None = None
        self.stop_asked = False


# --- JSON shapes (plan §5) -----------------------------------------------------------------


def _iso(d: datetime | None) -> str | None:
    return iso_utc(d)


def job_json(j: CompressJob, op_status: str | None = None) -> dict:
    saved = pct = None
    if j.status in ("done", "restored") and j.out_bytes is not None and j.src_bytes:
        saved = j.src_bytes - j.out_bytes
        pct = round(100 * saved / j.src_bytes)
    original = None
    if j.status == "restored":
        original = "restored"
    elif j.purged_at:
        original = "purged"
    elif op_status == "done" and j.status in ("done", "failed"):
        original = "quarantined"  # also a failed swap or restore whose original waits in quarantine
    return {"id": j.id, "kind": j.kind, "candidate_id": j.candidate_id, "path": j.path, "name": Path(j.path).name,
            "out_path": j.out_path, "status": j.status, "encoder": j.encoder, "preset": j.preset,
            "src_codec": j.src_codec, "src_bytes": j.src_bytes, "out_bytes": j.out_bytes, "saved_bytes": saved,
            "saved_pct": pct, "progress": 1 if j.status in ("done", "restored") else j.progress,
            "fps": j.fps, "eta_seconds": None if j.eta_seconds is None else int(j.eta_seconds),
            "created_at": _iso(j.created_at), "started_at": _iso(j.started_at), "finished_at": _iso(j.finished_at),
            "error": j.error, "change_id": j.change_id, "op_id": j.op_id, "original": original,
            "quality": _quality_json(j.quality)}


def _quality_json(text: str | None) -> dict | None:
    """The measured picture check of a video job (plan §5.7), null until it ran."""
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def jobs_json(db: Session, jobs: list[CompressJob]) -> list[dict]:
    ops = [j.op_id for j in jobs if j.op_id]
    st = dict(db.execute(select(JournalOp.id, JournalOp.status).where(JournalOp.id.in_(ops))).all()) if ops else {}
    return [job_json(j, st.get(j.op_id)) for j in jobs]


def candidate_json(c: CompressCandidate, preset: str, job: dict | None) -> dict:
    from mediamaster.media import resolution_label

    p = Path(c.path)
    out_ext = swap.out_ext_of(c)
    est = scanmod.est_saving(c, preset)
    quiet = c.state in ("ready", "queued", "running", "done")
    return {"id": c.id, "kind": c.kind, "path": c.path, "name": p.name, "out_name": p.stem + out_ext,
            "container_changes": out_ext.lower() != p.suffix.lower(), "size": c.size, "codec": c.codec,
            "width": c.width, "height": c.height, "resolution": resolution_label(c.width, c.height),
            "duration": c.duration, "bitrate": c.bitrate, "state": c.state,
            "reason_code": None if quiet else c.reason_code, "reason": None if quiet else c.reason,
            "est_saving_bytes": est, "est_saving_pct": round(100 * est / c.size) if est and c.size else None,
            "test": swap.test_json(c), "job": job}


# --- the service ------------------------------------------------------------------------------


class CompressService:
    def __init__(self, session_factory, settings=None) -> None:
        self._sf = session_factory
        self.settings = settings
        self.queues = {k: _Queue(k) for k in KINDS}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.clock = datetime.now  # wall-clock time for the run window (tests inject one)
        self.video_lock = threading.Lock()  # one video job or test at a time
        self._procs: dict[str, subprocess.Popen | None] = {}
        self._cancel: set[int] = set()
        self._tests: deque = deque()  # (candidate id, preset, codec, activity job id)
        self._tests_lock = threading.Lock()
        self._tests_begun: set[int] = set()  # test jobs already begun
        self._test_paused: set[int] = set()
        self._test_stop: set[int] = set()
        self._test_now: int | None = None  # the test job whose sample is encoding now
        self._act_of: dict[int, int] = {}  # compress job id -> its activity job (compress_video)
        self._jobs_lock = threading.RLock()  # the activity jobs of the queues (lock order: here, then runner)
        self.scan_lock = threading.Lock()
        self.scan_state: dict = {"scanning": False, "kind": None, "started_at": None, "finished_at": None,
                                 "seen": 0, "leftover_parts": 0}
        self._last_pub: dict[int, float] = {}

    # --- lifecycle ---------------------------------------------------------------------

    def start(self, probe_at_start: bool = False) -> None:
        with self._sf() as db:
            last = get_setting(db, "compress_last_scan")
            if isinstance(last, dict):
                self.scan_state.update({k: last.get(k) for k in self.scan_state if k != "scanning"})
            for kind in KINDS:  # every mode: a queue with waiting files comes back paused (plan §3.8)
                queued = db.scalar(select(func.count()).select_from(CompressJob).where(
                    CompressJob.kind == kind, CompressJob.status == "queued")) or 0
                if queued:
                    self.queues[kind].paused, self.queues[kind].words = "restart", RESTART_WORDS
            self._load_act_of(db)
        runner.external_resumers["compress_video"] = self._reopen_video
        self._threads = [threading.Thread(target=self._worker, args=("video",), name="compress-video", daemon=True)]
        self._threads += [threading.Thread(target=self._worker, args=("image",), name=f"compress-image-{i}",
                                           daemon=True) for i in range(2)]
        for t in self._threads:
            t.start()
        if probe_at_start:
            threading.Thread(target=self._probe_bg, name="compress-probe", daemon=True).start()

    def _probe_bg(self) -> None:
        try:
            with self._sf() as db:  # at every start: hardware may have been added or removed
                probe.capabilities(db, force=True)
        except Exception:  # noqa: BLE001 - the probe is best effort; Re-detect retries
            log.exception("compress probe failed")

    def stop(self) -> None:
        self._stop.set()
        for q in self.queues.values():
            q.event.set()
        for p in list(self._procs.values()):
            self._terminate(p)  # a suspended encoder gets SIGCONT first
        for t in self._threads:
            t.join(timeout=15)

    @staticmethod
    def _terminate(proc: subprocess.Popen | None) -> None:
        """End an encoder or a sample: SIGCONT (a suspended process does not act on SIGTERM), SIGTERM, and
        SIGKILL after a few seconds if it has not ended (plan §3.4)."""
        if proc is None or proc.poll() is not None:
            return
        if hasattr(signal, "SIGCONT"):
            try:
                os.kill(proc.pid, signal.SIGCONT)
            except OSError:
                pass
        proc.terminate()
        try:  # the caller waits for the encoder's end; no timer thread outlives the stop (A-I8)
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    def _load_act_of(self, db: Session) -> None:
        """After a restart: the queued compress jobs of each unfinished activity job (its params)."""
        with self._jobs_lock:
            for j in db.scalars(select(Job).where(Job.kind == "compress_video", Job.status.in_(UNFINISHED))):
                for cid in json.loads(j.params or "{}").get("compress_job_ids", []):
                    self._act_of[cid] = j.id

    def kick(self, kind: str | None = None) -> None:
        for k in ([kind] if kind else KINDS):
            self.queues[k].event.set()

    def current_process(self, kind: str) -> subprocess.Popen | None:
        p = self._procs.get(kind)
        return p if p is not None and p.poll() is None else None

    def video_busy(self) -> bool:
        return self.video_lock.locked() and (self.queues["video"].busy > 0 or self._procs.get("video") is not None)

    # --- the run window ------------------------------------------------------------------

    def _window(self, db: Session) -> dict:
        w = get_setting(db, "compress_window") or {}
        return w if isinstance(w, dict) else {}

    def window_open(self, db: Session) -> bool:
        w = self._window(db)
        if w.get("always", True):
            return True
        now = self.clock().strftime("%H:%M")
        start, end = w.get("start", "01:00"), w.get("end", "06:00")
        if start == end:
            return True
        if start < end:
            return start <= now < end
        return now >= start or now < end  # crosses midnight

    def _seconds_until_open(self, db: Session) -> float | None:
        if self.window_open(db):
            return None
        w = self._window(db)
        now = self.clock()
        h, m = (int(x) for x in str(w.get("start", "01:00")).split(":"))
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if t <= now:
            t += timedelta(days=1)
        return max(1.0, min(3600.0, (t - now).total_seconds()))

    # --- workers -------------------------------------------------------------------------

    def _worker(self, kind: str) -> None:
        q = self.queues[kind]
        while not self._stop.is_set():
            q.event.clear()
            try:
                ran = self.step(kind)
            except Exception:  # noqa: BLE001 - the queue stays alive
                log.exception("compress %s worker", kind)
                ran = False
                time.sleep(1)
            if ran or self._stop.is_set():
                continue
            timeout = None
            try:
                with self._sf() as db:
                    if db.scalar(select(func.count()).select_from(CompressJob).where(
                            CompressJob.kind == kind, CompressJob.status == "queued")):
                        timeout = self._seconds_until_open(db)
                        if q.paused == "preview":
                            timeout = 5.0  # goes on by itself once preview mode is off
            except Exception:  # noqa: BLE001
                timeout = 60
            q.event.wait(timeout)

    def step(self, kind: str, only: list[int] | None = None) -> bool:
        """Run the next runnable job (or, for video, a waiting Test). False when there is
        nothing to do now (drained, paused, window closed, disk full)."""
        if kind == "video":
            with self.video_lock:
                if only is None and self._run_one_test():
                    return True
                return self._step(kind, only)
        return self._step(kind, only)

    def _step(self, kind: str, only: list[int] | None) -> bool:
        q = self.queues[kind]
        if self._stop.is_set():
            return False
        if q.paused and q.paused != "preview":
            self._end_run(kind)
            return False
        with self._sf() as db:
            preview = bool(get_setting(db, "dry_run"))
            if q.paused == "preview" and not preview:
                q.paused = q.words = None  # preview mode is off again: the queue goes on
                self._publish_queue(db, kind)
            if not self.window_open(db):
                self._end_run(kind)
                self._publish_queue(db, kind)
                return False
            base = select(CompressJob).where(CompressJob.kind == kind, CompressJob.status == "queued")
            if only is not None:
                base = base.where(CompressJob.id.in_(only))
            sel = base.where(CompressJob.id.in_(list(q.approved) or [-1])) if preview else base
            job = db.scalar(sel.order_by(CompressJob.id).limit(1))
            if job is None:
                waiting = db.scalar(select(func.count()).select_from(base.subquery())) if preview else 0
                if waiting:  # queued without the user's say-so while preview mode is on
                    q.paused, q.words = "preview", preview_words(waiting)
                    self._publish_queue(db, kind)
                elif q.paused == "preview":  # nothing waits any more (cancelled)
                    q.paused = q.words = None
                    self._publish_queue(db, kind)
                self._end_run(kind)
                return False
            if q.paused == "preview":
                q.paused = q.words = None
            try:
                free = shutil.disk_usage(Path(job.path).parent).free
            except OSError:
                free = None
            if free is not None and free < (job.src_bytes or 0):
                q.paused = "disk_full"
                q.words = (f"Not enough free space on this drive for the next file (needs {human(job.src_bytes)}, "
                           f"{human(free)} free). Free some space or purge originals, then press Resume.")
                self._end_run(kind)
                self._publish_queue(db, kind)
                return False
            claimed = db.execute(update(CompressJob).where(CompressJob.id == job.id, CompressJob.status == "queued")
                                 .values(status="running", started_at=utcnow(), error=None)).rowcount
            db.commit()
            if not claimed:
                return True
            cand = db.get(CompressCandidate, job.candidate_id)
            if cand is not None:
                cand.state = "running"
                db.commit()
            jid, jpath = job.id, job.path
        self._begin_item(kind, jid, jpath)  # its activity job is the queue's run (plan §3.8)
        with q.lock:
            if q.run is None:
                q.run = _Run(kind)
                q.run_done = q.run_failed = 0
            q.busy += 1
            q.current.append(jid)
        try:
            if kind == "video":
                self._run_video(jid)
            else:
                self._run_image(jid)
        except Exception as exc:  # noqa: BLE001 - one file never stops the queue
            log.exception("compress job %s", jid)
            with self._sf() as db:
                job = db.get(CompressJob, jid)
                if job is not None and job.status in ACTIVE and job.status != "swapping":
                    self._finish(db, job, db.get(CompressCandidate, job.candidate_id), "failed",
                                 f"Something went wrong: {exc}")
        finally:
            with q.lock:
                q.busy -= 1
                if jid in q.current:
                    q.current.remove(jid)
            self._cancel.discard(jid)
            with self._sf() as db:
                j = db.get(CompressJob, jid)
                if j is None or j.status != "queued":
                    q.approved.discard(jid)
            self._item_settled(jid)
        return True

    # --- activity jobs (plan §3.8): one job per queue run; the runner keeps its items, claims and
    # pause/stop state; this service runs the work and reports each item -----------------------

    def _hooks(self, kind: str) -> dict:
        """What the runner calls when the job is paused, resumed or stopped (outside its lock)."""
        return {"pause": lambda jid: self._queue_paused(kind),
                "resume": lambda jid: self._resume_queue(kind),
                "stop": lambda jid: self._stop_queue_job(kind, jid)}

    @staticmethod
    def _check_words(duration: float | None) -> str:
        """The pause words during the check: the gate's limit, in whole minutes (plan §3.4)."""
        limit = 600 + 4 * max(duration or 0.0, 1.0)  # the same limit as quality.measure's timeout
        return AK.CHECKING_PAUSE_WORDS.format(minutes=max(1, math.ceil(limit / 60)))

    def _open_queue_job(self, kind: str, job_ids: list[int]) -> dict:
        """The activity job for compress (video) or image jobs queued together (their paths are claimed
        until each swap ends). Images are `optimize_images` jobs (plan §3.8), videos `compress_video`."""
        with self._sf() as db:
            rows = list(db.scalars(select(CompressJob).where(CompressJob.id.in_(job_ids)).order_by(CompressJob.id)))
            items = [(None, j.path, j.src_bytes or 0) for j in rows]
            claims = [p for j in rows for p in (j.path, j.out_path) if p]
            ids = [j.id for j in rows]
        n = len(ids)
        if kind == "video":
            name, title = "compress_video", f"Compressing {n} video" + ("" if n == 1 else "s")
        else:
            name, title = "optimize_images", f"Optimizing {n} images (lossless)"
        with self._jobs_lock:
            job = runner.open_external(name, title, items, params={"compress_job_ids": ids},
                                       claims=claims, hooks=self._hooks(kind))
            for cid in ids:
                self._act_of[cid] = job["id"]
        return job

    def _open_video_job(self, job_ids: list[int]) -> dict:
        return self._open_queue_job("video", job_ids)

    def open_video_job(self, job_ids: list[int]) -> dict | None:
        return self._open_video_job(job_ids) if job_ids else None

    def open_queue_job(self, kind: str, job_ids: list[int]) -> dict | None:
        return self._open_queue_job(kind, job_ids) if job_ids else None

    def _make_current(self, kind: str, owner: int) -> None:
        """Make `owner` the queue's current job. The previous one is closed when its items are all
        processed, else it waits in the queue behind (plan §3.3 rule 3)."""
        q = self.queues[kind]
        if q.job_id == owner:
            return
        if q.job_id is not None:
            if runner.pending_count(q.job_id) == 0:
                self._close_run_job(kind)
            else:
                runner.requeue_external(q.job_id)
                q.job_id = None
        runner.start_external(owner, self._hooks(kind))
        q.job_id = owner

    def _begin_item(self, kind: str, jid: int, path: str) -> None:
        with self._jobs_lock:
            owner = self._act_of.get(jid)
            if owner is None:  # queued before this run without an activity job (rows from an older run)
                owner = self._open_queue_job(kind, [jid])["id"]
            self._make_current(kind, owner)
            runner.mark_item(owner, path, "running")

    def _item_settled(self, jid: int) -> None:
        """A queue item ended (or went back to the queue): its item state, its claims."""
        with self._jobs_lock:
            owner = self._act_of.get(jid)
            if owner is None:
                return
            with self._sf() as db:
                job = db.get(CompressJob, jid)
                if job is None:
                    return
                st, path, out, part, err = job.status, job.path, job.out_path, job.part_path, job.error
            if st == "queued":
                runner.mark_item(owner, path, "pending")
                return
            state = {"done": "done", "cancelled": "stopped", "skipped": "skipped",
                     "not_worth_it": "skipped"}.get(st, "failed")
            runner.mark_item(owner, path, state, err)
            runner.release(owner, [p for p in (path, out, part) if p])
            self._act_of.pop(jid, None)

    def _close_run_job(self, kind: str) -> None:
        q = self.queues[kind]
        jid = q.job_id
        if jid is None:
            return
        stopped = q.stop_asked or runner.stopped_count(jid) > 0
        runner.close_external(jid, "stopped" if stopped else "done")
        q.job_id, q.stop_asked = None, False

    def _settle_job(self, kind: str) -> None:
        """The queue is idle: the run's job is closed when nothing of it waits, else paused with the reason."""
        q = self.queues[kind]
        if q.job_id is None or q.busy > 0:
            return
        with self._jobs_lock:
            jid = q.job_id
            if jid is None or q.busy > 0:
                return
            if q.stop_asked or runner.pending_count(jid) == 0:
                self._close_run_job(kind)
                return
            with self._sf() as db:
                if q.words:
                    reason = q.words
                elif q.paused:
                    reason = "Paused by you." if q.paused == "user" else "Waiting for you."
                else:
                    reason = f"Waits until {self._window(db).get('start', '01:00')}"
            runner.external_paused(jid, reason)

    def _queue_paused(self, kind: str) -> None:
        """The job's Pause: the queue starts no further file (the one in progress is suspended)."""
        q = self.queues[kind]
        q.paused, q.words = "user", None
        with self._sf() as db:
            self._publish_queue(db, kind)

    def _resume_queue(self, kind: str) -> None:
        """Resume of the queue: with preview mode on, the files already queued are the say-so (plan §3.4)."""
        with self._sf() as db:
            if get_setting(db, "dry_run"):
                self.queues[kind].approved.update(db.scalars(select(CompressJob.id).where(
                    CompressJob.kind == kind, CompressJob.status == "queued")))
        q = self.queues[kind]
        q.paused, q.words = None, None
        self.kick(kind)
        with self._sf() as db:
            self._publish_queue(db, kind)

    def _reopen_video(self, jid: int) -> None:
        """Resume of a run paused by a restart: its owner re-attaches, then the queue goes on."""
        with self._jobs_lock:
            self._make_current("video", jid)
        self._resume_queue("video")

    def _stop_queue_job(self, kind: str, jid: int) -> None:
        """Stop of a queue run's job: its queued files leave the queue (Ready again), the encode in progress
        is ended (SIGCONT, SIGTERM, SIGKILL later), and the job closes once the queue is idle."""
        q = self.queues[kind]
        with self._jobs_lock:
            if q.job_id == jid:
                q.stop_asked = True
            ids = [cid for cid, owner in self._act_of.items() if owner == jid]
            self._cancel_rows(kind, ids)
            if q.job_id == jid and q.busy == 0:
                self._settle_job(kind)

    def _test_hooks(self) -> dict:
        return {"pause": lambda jid: self._test_paused.add(jid),
                "resume": self._resume_test_job,
                "stop": self._stop_test_job}

    def _resume_test_job(self, jid: int) -> None:
        self._test_paused.discard(jid)
        self.kick("video")

    def _stop_test_job(self, jid: int) -> None:
        with self._tests_lock:
            self._tests = deque(e for e in self._tests if e[3] != jid)
            self._test_stop.add(jid)
            running = self._test_now == jid
        if running:
            self._terminate(self._procs.get("video"))  # its sample ends; _run_one_test closes the job
        else:
            self._close_test_job(jid)

    def _close_test_job(self, jid: int) -> None:
        with self._tests_lock:
            if any(e[3] == jid for e in self._tests):
                return
        runner.close_external(jid, "stopped" if jid in self._test_stop else "done")
        self._test_stop.discard(jid)
        self._test_paused.discard(jid)
        self._tests_begun.discard(jid)

    def _open_test_job(self, ids: list[int]) -> dict | None:
        with self._sf() as db:
            rows = [c for c in (db.get(CompressCandidate, cid) for cid in ids) if c is not None]
            items = [(None, c.path, c.size) for c in rows]
            cids = [c.id for c in rows]
        if not items:
            return None
        n = len(items)
        title = f"Testing compression of {n} video" + ("" if n == 1 else "s")
        return runner.open_external("compress_test", title, items, params={"candidate_ids": cids},
                                    hooks=self._test_hooks())

    def approve(self, kind: str, job_ids: list[int]) -> None:
        """The preview's Apply queued these jobs: they may run while preview mode is on."""
        self.queues[kind].approved.update(job_ids)

    def preview_switched_on(self) -> None:
        """Settings switched preview mode on: every earlier say-so ends. Queued files wait for
        a new one (an Apply from the preview, or Resume); the queue says why it waits."""
        for k in KINDS:
            self.queues[k].approved.clear()
        self.kick()

    def run_now(self, kind: str, job_ids: list[int]) -> None:
        """?wait=true: run these jobs in the calling thread until none can run now."""
        while self.step(kind, only=job_ids):
            pass

    def _end_run(self, kind: str) -> None:
        q = self.queues[kind]
        with q.lock:
            if q.busy > 0:
                return
            run, q.run = q.run, None
        if run is not None:
            with self._sf() as db:
                if run.change_id is not None:
                    ch = Change(db, run.batch, "compress")
                    ch.id = run.change_id
                    ch.finish(swap.run_title(db, run.batch))
                if run.cleanup_id is not None:
                    from mediamaster.history import _remove_empty_quarantine, trash_bases

                    cl = Change(db, run.cleanup_batch, "cleanup")
                    cl.id = run.cleanup_id
                    for base in trash_bases(db):
                        _remove_empty_quarantine(cl, base)
                    n = db.scalar(select(func.count()).select_from(JournalOp).where(
                        JournalOp.batch == run.cleanup_batch, JournalOp.op == "delete",
                        JournalOp.status == "done")) or 0
                    cl.finish(swap.purge_title(n))
                self._publish_queue(db, kind)
        self._settle_job(kind)  # the run's activity job: closed when drained, else paused with the reason

    def _change(self, db: Session, kind: str) -> Change:
        """The run's change, made at its first swap."""
        run = self.queues[kind].run
        if run is None:  # a job run outside step() (should not happen)
            run = self.queues[kind].run = _Run(kind)
        with run.lock:
            if run.change_id is not None:
                cs = db.get(ChangeSet, run.change_id)
                if cs is not None and cs.reverted_at is None and cs.status == "running":
                    ch = Change(db, run.batch, "compress")
                    ch.id = run.change_id
                    return ch
                run.batch, run.change_id = uuid.uuid4().hex, None  # restored meanwhile: a new change
            title = "Compressing videos" if kind == "video" else "Optimizing images"
            ch = Change(db, run.batch, "compress", "user", title)
            ch.ensure()
            run.change_id = ch.id
            return ch

    def _cleanup_change(self, db: Session, kind: str) -> Change:
        run = self.queues[kind].run
        with run.lock:
            if run.cleanup_id is None:
                run.cleanup_batch = uuid.uuid4().hex
                ch = Change(db, run.cleanup_batch, "cleanup", "user")
                ch.ensure()
                run.cleanup_id = ch.id
            ch = Change(db, run.cleanup_batch, "cleanup", "user")
            ch.id = run.cleanup_id
            return ch

    # --- one job ---------------------------------------------------------------------------

    def _precheck(self, db: Session, job: CompressJob) -> str | None:
        allowed = libraries.allowed_roots(db)
        src = Path(job.path)
        for p in (src, Path(job.out_path)):
            if not libraries.is_allowed(p, allowed):
                return "This file is outside your folders."
        try:
            st = os.lstat(src)
        except OSError:
            return "The file is no longer there; scan again."
        if os.path.islink(src):
            return scanmod.WORDS["link"]
        if not src.is_file():
            return "This is not a regular file."
        if st.st_nlink > 1:
            return scanmod.WORDS["hardlink"]
        if st.st_size != job.src_bytes or abs(st.st_mtime - (job.src_mtime or 0)) >= 1e-3:
            return CHANGED_QUEUED
        if is_locked(job.path, db) is not None:  # a lock added since the queueing: no encode spent on it (P3-I8)
            return "Locked: unlock it first."
        holder = runner.claimed_by(job.path, self._act_of.get(job.id))  # a running job's claim (A-B1)
        if holder:
            return f"In use by a running job: {holder}."
        return None

    def _unchanged(self, job: CompressJob) -> bool:
        try:
            st = os.lstat(job.path)
        except OSError:
            return False
        return st.st_size == job.src_bytes and abs(st.st_mtime - (job.src_mtime or 0)) < 1e-3

    @staticmethod
    def _signature(path: str) -> tuple | None:
        """The source as the job started on it: device, inode, size, mtime, ctime (any write,
        and putting the mtime back, changes the ctime) and the fingerprint. Compared right
        before the swap, so a rewrite that keeps the size and restores the mtime is caught."""
        from mediamaster.duplicates.hashing import fingerprint

        try:
            st = os.lstat(path)
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, fingerprint(path))
        except OSError:
            return None

    def _create_part(self, db: Session, job: CompressJob, data: bytes | None = None) -> str | None:
        """Record the .part path first (journal before write), then create it with O_EXCL."""
        part = Path(job.out_path + PART_SUFFIX)
        taken = f"A file named {part.name} is already there, so nothing was touched."
        if os.path.lexists(part):
            return taken
        job.part_path = str(part)
        db.commit()
        owner = self._act_of.get(job.id)
        if owner is not None:  # the part is claimed until the item ends (plan §3.4)
            runner.claim(owner, [str(part)])
        try:
            fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            job.part_path = None
            db.commit()
            return taken
        except OSError as exc:
            job.part_path = None
            db.commit()
            return f"The new file could not be created ({exc.strerror or exc})."
        with os.fdopen(fd, "wb") as fh:
            if data is not None:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
        return None

    def _discard_part(self, db: Session, job: CompressJob) -> None:
        if not job.part_path:
            return
        try:  # under QUARANTINE_LOCK, only while it is not the only copy (swap.part_removable)
            if not swap.discard_part(db, job, libraries.allowed_roots(db)):
                log.warning("compress: .part of job %s kept: its original is not provably safe", job.id)
                return
        except (executor.RemovalRefused, OSError) as exc:
            log.warning("compress: .part of job %s left in place: %s", job.id, exc)
        job.part_path = None
        db.commit()

    def _finish(self, db: Session, job: CompressJob, cand: CompressCandidate | None, status: str, error: str,
                *, remember: bool = False, code: str | None = None) -> None:
        """A job that ends without a swap: its .part goes, the original is untouched."""
        self._discard_part(db, job)
        job.status, job.error, job.finished_at, job.eta_seconds = status, error, utcnow(), None
        if status == "queued":
            job.finished_at = job.started_at = job.progress = job.fps = None
        if cand is not None:
            if remember and status in ("failed", "not_worth_it", "skipped"):
                try:
                    st = os.lstat(job.path)
                    size, mtime = st.st_size, st.st_mtime
                except OSError:
                    size, mtime = job.src_bytes, job.src_mtime
                if size == cand.size and abs(mtime - cand.mtime) < 1e-3:
                    cand.last_status = status
                    cand.last_size, cand.last_mtime, cand.last_error = size, mtime, error
                    if status == "skipped":
                        cand.reason_code, cand.reason = code, error
                    v, rc, reason = scanmod.remembered(db, cand)
                    cand.verdict, cand.reason_code, cand.reason = v, rc, reason
            cand.state = "queued" if status == "queued" else scanmod.state_of(cand)
        if status == "failed":
            self.queues[job.kind].run_failed += 1
        db.commit()
        self._publish_job(db, job, force=True)

    def _codec_for(self, job: CompressJob) -> str:
        codec = job.codec or "hevc"
        return "hevc" if Path(job.out_path).suffix.lower() == ".mov" else codec  # MOV is always HEVC

    def _run_video(self, jid: int) -> None:
        from mediamaster.media import tool

        with self._sf() as db:
            job = db.get(CompressJob, jid)
            cand = db.get(CompressCandidate, job.candidate_id)
            self._publish_job(db, job, force=True)
            caps = probe.capabilities(db)
            codec = self._codec_for(job)
            vv = probe.video_variant(caps, codec)
            if vv is None:
                why = probe.NO_ENCODER_409 if codec == "hevc" else f"{NO_AV1}."
                return self._finish(db, job, cand, "failed", why)
            variant, encoder = vv
            job.encoder, job.codec = encoder, codec
            db.commit()
            why = self._precheck(db, job)
            if why:
                return self._finish(db, job, cand, "skipped", why)
            sig = self._signature(job.path)
            ffmpeg, ffprobe = tool("ffmpeg"), tool("ffprobe")
            if not ffmpeg or not ffprobe:
                return self._finish(db, job, cand, "failed", probe.NO_FFMPEG)
            src_info, src_frame = self._source_picture(ffprobe, job.path)
            if not src_info:
                return self._finish(db, job, cand, "failed", "ffprobe could not read this file.", remember=True)
            if verify.video_count(src_info) > 1:  # cover art or a second video track (scanned before that rule)
                return self._finish(db, job, cand, "skipped", scanmod.WORDS["extra_video"], remember=True,
                                    code="extra_video")
            # What this encoder can't keep (scanned before the rule, or another encoder since).
            facts = scanmod.facts_of(src_info, job.src_bytes or 0)
            sv = verify.first_video(src_info) or {}
            # Re-check the decoded frame too. Stream headers alone can omit
            # the transfer function, and a candidate may predate the HDR guard.
            if (src_frame.get("color_transfer") in scanmod.HDR_TRC
                    or facts.get("color_transfer") in scanmod.HDR_TRC or facts.get("dovi")):
                return self._finish(db, job, cand, "skipped", scanmod.WORDS["hdr"], remember=True, code="hdr")
            if src_frame.get("pix_fmt"):
                facts["chroma"] = picture.chroma_of(src_frame["pix_fmt"])
                facts["depth"] = picture.depth_of(src_frame["pix_fmt"], sv.get("bits_per_raw_sample"))
            skip = picture.format_skip(facts, commands.VARIANTS[variant][2])
            if skip:
                return self._finish(db, job, cand, "skipped", skip[1], remember=True, code=skip[0])
            why = self._create_part(db, job)
            if why:
                return self._finish(db, job, cand, "failed", why)
            streams = src_info.get("streams") or []
            rate = self._constant_rate(ffprobe, job.path, sv) if commands.constant_rate_output(
                Path(job.out_path).suffix) else None
            argv = commands.encode_argv(
                ffmpeg, job.path, job.part_path, src_ext=Path(job.path).suffix.lower(),
                out_ext=Path(job.out_path).suffix.lower(),
                video_args=probe.encoder_args(variant, commands.quality(encoder, job.preset or "transparent"),
                                               fps=picture.encoder_fps(sv)),
                codec=codec, audio=[s for s in streams if s.get("codec_type") == "audio"],
                subs=[s for s in streams if s.get("codec_type") == "subtitle"], timing=probe.timing_of(caps),
                colour=picture.colour_of(sv, src_frame), full=picture.full_range(sv, src_frame), rate=rate)
            duration = verify.duration_of(src_info)
            rc = self._encode(db, job, argv, duration)
            if self._stop.is_set():
                return self._finish(db, job, cand, "queued", None)
            if jid in self._cancel:
                return self._finish(db, job, cand, "cancelled", CANCELLED)
            if rc != 0:
                return self._finish(db, job, cand, "failed", "ffmpeg stopped with an error.", remember=True)
            job.status, job.progress, job.eta_seconds = "verifying", 1.0, 0
            db.commit()
            self._publish_job(db, job, force=True)
            try:
                fd = os.open(job.part_path, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                out_bytes = os.lstat(job.part_path).st_size
            except OSError as exc:
                return self._finish(db, job, cand, "failed", f"The new file could not be read ({exc}).")
            legacy = Path(job.path).suffix.lower() in commands.LEGACY_EXTS
            scores: dict = {}
            res = verify.verify_video(ffmpeg, ffprobe, job.path, job.part_path, src_info=src_info, codec=codec,
                                      verify_hashes=bool(get_setting(db, "compress_verify_hashes")),
                                      min_saving=min_saving(db, "video"), src_bytes=job.src_bytes or 0,
                                      out_bytes=out_bytes, src_frame=src_frame, scores=scores,
                                      compare=lambda fmt, rng: self._compare(
                                          ffmpeg, job.path, job.part_path, fmt=fmt, rng=rng, caps=caps, name=f"job-{jid}",
                                          src_input=["-fflags", "+genpts"] if legacy else [], duration=duration))
            if self._stop.is_set():  # the comparison was stopped: not a verdict
                return self._finish(db, job, cand, "queued", None)
            if jid in self._cancel:
                return self._finish(db, job, cand, "cancelled", CANCELLED)
            job.quality = json.dumps(scores) if scores else None
            db.commit()
            if res is not None:
                return self._finish(db, job, cand, res[0], res[1], remember=True)
            self._swap_and_finish(db, job, cand, codec, sig)

    def _source_picture(self, ffprobe: str, path: str) -> tuple[dict | None, dict]:
        """The original's ffprobe (streams, format, chapters) and its first decoded frame's
        pixel format and colour tags (what ffmpeg hands the encoder)."""
        rc, out = verify._run(commands.probe_argv(ffprobe, path, chapters=True), 60)
        try:
            info = json.loads(out or b"{}") if rc == 0 else None
        except ValueError:
            info = None
        frame: dict = {}
        if info:
            rc, out = verify._run(commands.first_frame_argv(ffprobe, path), 60)
            try:
                frame = ((json.loads(out or b"{}").get("frames") or [{}])[0]) if rc == 0 else {}
            except (ValueError, AttributeError):
                frame = {}
        return info, frame

    def _constant_rate(self, ffprobe: str, path: str, sv: dict) -> str | None:
        """The source's rate when it is constant: r_frame_rate equals avg_frame_rate and every
        packet timestamp agrees (plan §6.3); else None (the encode keeps passthrough)."""
        rate = picture.constant_rate(sv)
        if not rate:
            return None
        rc, out = verify._run(commands.packet_pts_argv(ffprobe, path), 900)
        ok = rc == 0 and picture.steady(out.decode("ascii", "replace"), sv.get("time_base"), rate)
        return rate if ok else None

    def _check_dir(self) -> Path:
        """The config folder's scratch place for Test samples and VMAF logs (never the media)."""
        base = (self.settings.config_dir if self.settings else Path("/config")) / "compress-test"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _compare(self, ffmpeg: str, src: str, out: str, *, fmt: str, rng: str, caps: dict, name: str,
                 src_input: list[str], duration: float, out_input: list[str] | None = None) -> quality.Measure:
        """One comparison run (compress.quality), registered as the video process so Cancel and
        a stop end it; VMAF's log (only with libvmaf) in the config folder, removed after."""
        base = self._check_dir()
        log_path = base / f"{name}-vmaf.json" if caps.get("vmaf") else None

        def register(p) -> None:
            self._procs["video"] = p

        try:
            return quality.measure(ffmpeg, src, out, fmt=fmt, rng=rng, src_input=src_input, out_input=out_input,
                                   vmaf_log=str(log_path) if log_path else None,
                                   timeout=600 + 4 * max(duration, 1.0), register=register)
        finally:
            if log_path is not None and log_path.exists():
                try:
                    executor.discard_app_file(log_path, base, (".json",))
                except (executor.RemovalRefused, OSError):
                    log.warning("compress: VMAF log %s left in place", log_path)

    def _run_image(self, jid: int) -> None:
        with self._sf() as db:
            job = db.get(CompressJob, jid)
            cand = db.get(CompressCandidate, job.candidate_id)
            ext = Path(job.path).suffix.lower()
            job.encoder = "oxipng" if ext == ".png" else "mozjpeg"
            db.commit()
            self._publish_job(db, job, force=True)
            caps = probe._images()
            if ext not in IMAGE_EXTS or not caps["png" if ext == ".png" else "jpeg"]:
                return self._finish(db, job, cand, "failed", images.TOOLS_MISSING)
            why = self._precheck(db, job)
            if why:
                return self._finish(db, job, cand, "skipped", why)
            sig = self._signature(job.path)
            data = Path(job.path).read_bytes()
            skip = images.inspect(data, ext)
            if skip:
                return self._finish(db, job, cand, "skipped", skip[1], remember=True, code=skip[0])
            try:
                out = images.optimize(data, ext)
            except Exception:  # noqa: BLE001 - the library's own error
                return self._finish(db, job, cand, "failed", "The image tools could not optimize this file.",
                                    remember=True)
            why = images.verify(data, out, ext)
            if why:
                return self._finish(db, job, cand, "failed", why, remember=True)
            why = verify.saving_words(len(data), len(out), min_saving(db, "image"))
            if why:
                return self._finish(db, job, cand, "not_worth_it", why, remember=True)
            if jid in self._cancel:
                return self._finish(db, job, cand, "cancelled", CANCELLED)
            why = self._create_part(db, job, out)
            if why:
                return self._finish(db, job, cand, "failed", why)
            job.progress = 1.0
            self._swap_and_finish(db, job, cand, cand.codec if cand else None, sig)

    def _settle_now(self, db: Session, jid: int) -> str | None:
        """An error after the swap began: settle the job from the disk now (swap.settle), a
        few tries for a database that is busy for a moment. None when even that failed: the
        job stays `swapping` and the startup recovery settles it."""
        for attempt in range(3):
            try:
                db.rollback()
                job = db.get(CompressJob, jid)
                if job.op_id is None:  # nothing was moved
                    return "nothing"
                return swap.settle(db, job)
            except Exception:  # noqa: BLE001
                log.exception("compress: settling job %s after an error (try %d)", jid, attempt + 1)
                time.sleep(1)
        return None

    def _swap_and_finish(self, db: Session, job: CompressJob, cand: CompressCandidate | None, codec: str | None,
                         sig: tuple | None = None) -> None:
        if job.id in self._cancel:
            return self._finish(db, job, cand, "cancelled", CANCELLED)
        owner = self._act_of.get(job.id)
        if owner is not None:
            runner.set_phase(owner, "swapping")
        q = self.queues[job.kind]
        db.commit()  # no write transaction is held while waiting for the folder's lock (as swap.swap does)
        keys = akeys.keys_for(db, [job.path])
        # One locked section (plan §3.4): the writer lock of the file's folder is held from the signature check
        # through the last rename. The signature is compared again inside it, against the one the encode started on.
        verdict, err = "swap", None
        with runner.writer_lock(keys):
            holder = runner.claimed_by(job.path, owner)  # checked again in the locked section (A-B1)
            if not self._unchanged(job) or (sig is not None and self._signature(job.path) != sig):
                verdict = "changed"
            elif holder:
                verdict, err = "claimed", f"In use by a running job: {holder}."
            elif get_setting(db, "dry_run") and job.id not in q.approved:
                # Preview mode was switched on after this file was queued: no swap without the
                # user's say-so. Back to the queue (its .part removed); the queue says why it waits.
                verdict = "preview"
            else:
                ch = self._change(db, job.kind)
                try:
                    swap.swap(db, ch, job)
                except swap.SwapFailed as exc:
                    verdict, err = "failed", str(exc)
                except Exception as exc:  # noqa: BLE001 - never a deletion: settled from the disk
                    verdict, err = "error", exc
        if verdict == "changed":
            return self._finish(db, job, cand, "skipped", CHANGED)
        if verdict == "claimed":
            return self._finish(db, job, cand, "skipped", err)
        if verdict == "preview":
            return self._finish(db, job, cand, "queued", None)
        if verdict == "failed":
            job = db.get(CompressJob, job.id)
            return self._finish(db, job, cand, "failed", err)
        if verdict == "error":
            log.exception("compress: swap of job %s", job.id, exc_info=err)
            jid = job.id
            outcome = self._settle_now(db, jid)
            if outcome is None:
                q.paused, q.words = "restart", STUCK_WORDS
                return
            job = db.get(CompressJob, jid)
            cand = db.get(CompressCandidate, job.candidate_id)
            if outcome == "nothing":
                return self._finish(db, job, cand, "failed", f"The swap could not start ({err}); nothing was moved.")
            if outcome == "back":
                return self._finish(db, job, cand, "failed",
                                    f"The swap could not finish ({err}); the original was put back and nothing "
                                    "was replaced.")
            if outcome == "unclear":
                job.status, job.error, job.finished_at, job.eta_seconds = "failed", UNCLEAR_NOW, utcnow(), None
                if cand is not None:  # second review, defect 4: it stayed "running"
                    cand.state = scanmod.state_of(cand)
                q.run_failed += 1
                db.commit()
                self._publish_job(db, job, force=True)
                return
            # "done": both renames ran; finish as usual
        job.part_path = None
        job.status, job.finished_at, job.progress, job.eta_seconds = "done", utcnow(), 1.0, 0
        db.commit()
        swap.after_swap(db, job, cand, codec or "")
        self.queues[job.kind].run_done += 1
        self._publish_job(db, job, force=True)
        bus.publish("compress", {"type": "totals"})
        if keep_days(db) == 0 and get_setting(db, "dry_run") is False:
            try:  # keep = 0: the original goes right after the check (never in preview mode)
                swap.purge_originals(db, preview=False, token=None, job_ids=[job.id],
                                     ch=self._cleanup_change(db, job.kind))
            except Exception:  # noqa: BLE001 - the original simply stays in quarantine
                log.exception("compress: purge right after the swap failed")

    # --- ffmpeg --------------------------------------------------------------------------

    def _encode(self, db: Session, job: CompressJob, argv: list[str], duration: float) -> int:
        from mediamaster.media import _low_priority

        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                preexec_fn=_low_priority)
        self._procs[job.kind] = proc
        owner = self._act_of.get(job.id) if job.kind == "video" else None
        if owner is not None:  # the encoder is recorded in the job's params, so a restart can end it (plan §3.4)
            runner.set_encoder(owner, proc.pid, job.part_path)
            runner.set_discarding(owner, False)
        tail = bytearray()

        def drain() -> None:
            for chunk in iter(lambda: proc.stderr.read(4096), b""):
                tail.extend(chunk)
                del tail[:-4096]

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        t0 = time.monotonic()
        # the queue run's paused time so far: only the pause during this encode is taken off (P2-M2)
        paused0 = runner.paused_seconds(owner) if owner is not None else 0.0
        block: list[str] = []
        ended_by_us = False
        rc = -1
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                block.append(line)
                if not line.startswith("progress="):
                    continue
                p = commands.parse_progress("\n".join(block))
                block = []
                # Time the job spent suspended is not part of the encode's clock (plan §3.4)
                paused = (runner.paused_seconds(owner) - paused0) if owner is not None else 0.0
                elapsed = max(1e-3, time.monotonic() - t0 - paused)
                if duration > 0 and "out_time" in p:
                    job.progress = round(min(0.999, p["out_time"] / duration), 4)
                fps = p.get("fps") or 0.0
                if fps <= 0 and p.get("frame"):
                    fps = p["frame"] / elapsed
                job.fps = round(fps, 1) if fps else job.fps
                if job.progress:
                    job.eta_seconds = elapsed * (1 - job.progress) / job.progress
                self._publish_job(db, job)
                if owner is not None:
                    runner.external_progress(owner, pos_bytes=int((job.progress or 0) * (job.src_bytes or 0)))
                    runner.set_discarding(owner, bool(job.progress and job.progress > 0))
                if not ended_by_us and (job.id in self._cancel or self._stop.is_set()):
                    self._terminate(proc)  # SIGCONT first when suspended
                    ended_by_us = True
        finally:
            rc = proc.wait()
            reader.join(timeout=5)
            self._procs[job.kind] = None
            if owner is not None:  # one locked step: the encoder is forgotten and, if it ended cleanly, the check starts
                runner.end_encoder(owner, self._check_words(duration) if rc == 0 else None)
        if rc != 0:
            log.warning("compress: ffmpeg exit %s for job %s: %s", rc, job.id, tail.decode("utf-8", "replace")[-800:])
        return rc

    def _publish_job(self, db: Session, job: CompressJob, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_pub.get(job.id, 0) < 1.0:
            return
        self._last_pub[job.id] = now
        if job.status not in ACTIVE:
            self._last_pub.pop(job.id, None)
        db.commit()
        bus.publish("compress", {"type": "job", **jobs_json(db, [job])[0]})

    def publish_queue(self, kind: str) -> None:
        with self._sf() as db:
            self._publish_queue(db, kind)

    def _publish_queue(self, db: Session, kind: str) -> None:
        q = self.queue_json(db, kind)
        bus.publish("compress", {"type": "queue", "kind": kind, "state": q["state"],
                                 "paused_reason": q["paused_reason"], "queued": q["queued"]})

    # --- tests (samples) ------------------------------------------------------------------------

    def queue_tests(self, ids: list[int], preset: str, codec: str) -> dict | None:
        """Queue the Tests; their activity job (kind compress_test) is returned at once (plan §3.9)."""
        job = self._open_test_job(ids)
        if job is None:
            return None
        with self._tests_lock:
            for cid in ids:
                self._tests.append((cid, preset, codec, job["id"]))
        with self._sf() as db:
            for cid in ids:
                c = db.get(CompressCandidate, cid)
                if c is not None:
                    c.test = json.dumps({"status": "queued", "preset": preset, "codec": codec})
            db.commit()
        self.kick("video")
        return job

    def _run_one_test(self) -> bool:
        with self._tests_lock:
            entry = next((e for e in self._tests if e[3] not in self._test_paused), None)
            if entry is None:
                return False
            self._tests.remove(entry)
        cid, preset, codec, owner = entry
        with self._sf() as db:
            c = db.get(CompressCandidate, cid)
            path = c.path if c is not None else None
        if owner not in self._tests_begun:
            self._tests_begun.add(owner)
            runner.start_external(owner, self._test_hooks())
        self._test_now = owner
        try:
            res = self._test(cid, preset, codec, owner)
        finally:
            self._test_now = None
        if path:
            state = "stopped" if owner in self._test_stop else ("done" if res.get("status") == "done" else "failed")
            runner.mark_item(owner, path, state, res.get("error"))
        self._close_test_job(owner)
        return True

    def run_tests_now(self, ids: list[int], preset: str, codec: str) -> dict:
        """?wait=true: queue the Tests and wait for their job (the worker runs them, as it does for any Test)."""
        job = self.queue_tests(ids, preset, codec)
        if job is None:
            return {"results": [], "job": None}
        row = runner.wait(job["id"])
        with self._sf() as db:
            results = [{"id": cid, "test": swap.test_json(c)} for cid in ids
                       if (c := db.get(CompressCandidate, cid)) is not None]
        return {"results": results, "job": row}

    def _wait_test_resumed(self, owner: int) -> bool:
        """Block while a Test is paused between two samples (A-I5, B-I6): the next sample is not started
        until Resume. False when Stop came meanwhile."""
        while owner in self._test_paused and owner not in self._test_stop and not self._stop.is_set():
            time.sleep(0.2)
        return owner not in self._test_stop

    def _test(self, cid: int, preset: str, codec: str, owner: int | None = None) -> dict:
        """Encode up to three samples into the config folder and compare each with the same
        stretch of the original (plan §6.7): fps, size estimate and the picture scores the
        job's check would measure (`quality`, same shape as a job's). Each sample is removed
        right after its comparison; nothing is written next to the media."""
        from mediamaster.media import _low_priority, tool

        with self._sf() as db:
            c = db.get(CompressCandidate, cid)
            if c is None:
                return {"status": "failed", "error": "There is no such file."}
            base = {"status": "running", "preset": preset, "codec": codec, "fps": None, "est_out_bytes": None,
                    "est_saving_pct": None, "eta_seconds": None, "vmaf": None, "quality": None, "samples": 0,
                    "sample_seconds": None, "error": None, "tested_at": None}

            def save(t: dict) -> dict:
                c.test = json.dumps(t)
                db.commit()
                bus.publish("compress", {"type": "test", "candidate_id": cid, "test": t})
                return t

            caps = probe.capabilities(db)
            vv = probe.video_variant(caps, codec)
            ffmpeg, ffprobe = tool("ffmpeg"), tool("ffprobe")
            if vv is None or not ffmpeg or not ffprobe:
                return save(base | {"status": "failed", "error": probe.NO_ENCODER_409 if codec == "hevc"
                                    else f"{NO_AV1}."})
            dur = c.duration or 0
            if dur <= 0:
                return save(base | {"status": "failed", "error": "This file has no length to test."})
            variant, encoder = vv
            src_info, frame = self._source_picture(ffprobe, c.path)
            sv = verify.first_video(src_info or {}) or {}
            va = probe.encoder_args(variant, commands.quality(encoder, preset), fps=picture.encoder_fps(sv))
            colour, full = picture.colour_of(sv, frame), picture.full_range(sv, frame)
            fmt = {"p010le": "yuv420p10le", "nv12": "yuv420p"}.get(commands.pix_fmt_of(va) or "",
                                                                   commands.pix_fmt_of(va) or "yuv420p10le")
            length = min(20.0, dur / 3)
            starts = [0.0] if dur < 6 else [dur * 0.10, dur * 0.50, dur * 0.85]
            save(base)
            frames = out_bytes = 0
            wall = 0.0
            scores = quality.Measure()
            folder = self._check_dir()
            for n, start in enumerate(starts):
                if owner is not None and not self._wait_test_resumed(owner):
                    return save(base | {"status": "failed", "error": "Stopped."})
                sample = folder / f"test-{c.id}-{n}.mkv"
                argv = commands.sample_argv(ffmpeg, c.path, start, length, va, str(sample),
                                            timing=probe.timing_of(caps), colour=colour, full=full)
                t0 = time.monotonic()
                paused0 = runner.paused_seconds(owner) if owner is not None else 0.0
                try:
                    if owner is not None:
                        runner.set_phase(owner, "encoding")
                    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.PIPE, preexec_fn=_low_priority)
                    self._procs["video"] = proc
                    if owner is not None:  # the recorded encoder: Pause suspends this sample (plan §3.4)
                        runner.set_encoder(owner, proc.pid, str(sample))
                    err = proc.stderr.read()
                    rc = proc.wait()
                    self._procs["video"] = None
                    if owner is not None:  # the encode ends and the check begins in one step (A-I5)
                        runner.end_encoder(owner, self._check_words(length) if rc == 0 else None)
                    paused = (runner.paused_seconds(owner) - paused0) if owner is not None else 0.0
                    wall += time.monotonic() - t0 - paused
                    if rc != 0 or self._stop.is_set() or (owner is not None and owner in self._test_stop):
                        return save(base | {"status": "failed", "error": "ffmpeg stopped with an error."})
                    frames += commands.parse_progress(_last_block(err.decode("utf-8", "replace"))).get("frame", 0)
                    out_bytes += sample.stat().st_size
                    m = self._compare(ffmpeg, c.path, str(sample), fmt=fmt, rng="pc" if full else "tv", caps=caps,
                                      name=f"test-{c.id}-{n}", src_input=commands.sample_input(start, length),
                                      duration=length)
                    if not m.ok:
                        return save(base | {"status": "failed",
                                            "error": "The sample could not be compared with the original."})
                    scores.add(m)
                finally:
                    self._procs["video"] = None
                    if sample.exists():
                        try:
                            executor.discard_app_file(sample, folder, (".mkv",))
                        except (executor.RemovalRefused, OSError):
                            log.warning("compress: Test sample %s left in place", sample)
            fps = frames / wall if wall > 0 else 0.0
            out_vb = out_bytes * 8 / (length * len(starts))
            src_vb = c.bitrate or (c.size * 8 / dur)
            est_out = int(min(c.size, max(0, c.size - (src_vb - out_vb) * dur / 8)))
            try:
                src_fps = float(json.loads(c.facts or "{}").get("fps") or 0) or 24.0
            except ValueError:
                src_fps = 24.0
            q = scores.scores()
            return save(base | {
                "status": "done", "fps": round(fps, 1), "est_out_bytes": est_out,
                "est_saving_pct": int(round(100 * (c.size - est_out) / c.size)) if c.size else 0,
                "eta_seconds": int(dur * src_fps / fps) if fps > 0 else None,
                "vmaf": q["vmaf"], "quality": q, "samples": len(starts),
                "sample_seconds": round(length, 1), "tested_at": iso_utc(utcnow())})

    # --- scan ------------------------------------------------------------------------------

    def _start_scan_job(self, kinds: set[str], label: str) -> dict:
        """Start the scan as a reader job (kind compress_scan): open-ended, checkpointed between files."""
        if not self.scan_lock.acquire(blocking=False):
            raise Busy(SCAN_BUSY)
        st = self.scan_state
        st.update(scanning=True, kind=label, started_at=iso_utc(utcnow()), finished_at=None, seen=0,
                  leftover_parts=0)
        bus.publish("compress", {"type": "scan", "state": "started", "seen": 0, "kind": label})

        def body(ctx) -> dict:
            def tick(seen: int) -> None:
                st["seen"] = seen
                ctx.seen(seen)
                bus.publish("compress", {"type": "scan", "state": "progress", "seen": seen, "kind": label})

            try:
                with self._sf() as db:
                    res = scanmod.scan(db, kinds, on_progress=tick, checkpoint=ctx.checkpoint)
                    st.update(seen=res["seen"], leftover_parts=res["leftover_parts"])
                    from mediamaster.settings_store import set_setting

                    st["finished_at"] = iso_utc(utcnow())
                    set_setting(db, "compress_last_scan", {k: v for k, v in st.items() if k != "scanning"})
                    db.commit()
                return {"seen": st["seen"], "leftover_parts": st["leftover_parts"]}
            finally:
                st.update(scanning=False, finished_at=st["finished_at"] or iso_utc(utcnow()))
                bus.publish("compress", {"type": "scan", "state": "finished", "seen": st["seen"], "kind": label})
                self.scan_lock.release()

        try:
            return runner.start("compress_scan", AK.KINDS["compress_scan"].title, items=None, run=body,
                                reader_key="compress_scan")
        except Exception:
            st["scanning"] = False
            self.scan_lock.release()
            raise

    def scan_now(self, kinds: set[str], label: str) -> dict:
        """?wait=true: the scan's answer after its job ends (or pauses); the job is added to the answer."""
        job = self._start_scan_job(kinds, label)
        row = runner.wait(job["id"])
        with self._sf() as db:
            out = self.scan_json(db)
        out["job"] = row
        return out

    def start_scan(self, kinds: set[str], label: str) -> dict:
        """Answer at once with the job (plan §3.9); the scan runs on the job's thread."""
        return self._start_scan_job(kinds, label)

    def scan_json(self, db: Session) -> dict:
        out = dict(self.scan_state)
        out["scanning"] = bool(out.get("scanning")) or self.scan_lock.locked()
        out |= scanmod.counts(db)
        return out

    # --- queue control ------------------------------------------------------------------------

    def pause(self, kind: str | None) -> None:
        """Pause the queue: through its run's job (plan §3.8). A check in progress refuses with its words."""
        kinds = [kind] if kind else list(KINDS)
        for k in kinds:
            q = self.queues[k]
            if k == "video" and q.job_id is not None:
                try:
                    runner.pause(q.job_id)  # its pause hook sets the queue's pause
                except JobConflict:
                    # A check is running (Pause is not offered during it): the queue pauses after this
                    # file, as Phase 9 answered 200 (A-I6). The other kinds are still paused below.
                    q.paused, q.words = "user", None
            else:
                q.paused, q.words = "user", None
        with self._sf() as db:
            for k in kinds:
                self._publish_queue(db, k)
        self.kick(kind)  # an idle worker ends its run

    def resume(self, kind: str | None) -> None:
        """Resume through the run's job when it is paused; otherwise the queue's own resume. With preview mode
        on, Resume is also the say-so for the files already queued (plan §3.4)."""
        kinds = [kind] if kind else list(KINDS)
        for k in kinds:
            q = self.queues[k]
            if k == "video" and q.job_id is not None:
                try:
                    runner.resume(q.job_id)  # its resume hook runs the queue's resume
                    continue
                except JobConflict:
                    pass  # not paused: the queue's own resume below
            self._resume_queue(k)

    def cancel(self, kind: str | None, job_ids: list[int] | None = None) -> int:
        """Cancel (plan §3.9): the queued files leave the queue and the encode in progress is ended; the
        run's job closes with them. Cancel never asks (as before)."""
        n = self._cancel_rows(kind, job_ids)
        jid = self.queues["video"].job_id
        if (kind in (None, "video")) and job_ids is None and jid is not None:
            try:  # the run's job ends with what is left of it (its queued files are already gone)
                runner.stop(jid, confirm=True)
            except JobConflict:
                pass
        return n

    def _cancel_rows(self, kind: str | None, job_ids: list[int] | None = None) -> int:
        kinds = [kind] if kind else list(KINDS)
        n = 0
        cancelled: list[int] = []
        with self._sf() as db:
            sel = select(CompressJob).where(CompressJob.kind.in_(kinds), CompressJob.status.in_(ACTIVE))
            if job_ids is not None:
                sel = sel.where(CompressJob.id.in_(job_ids))
            for job in list(db.scalars(sel)):
                if job.status == "queued":
                    done = db.execute(update(CompressJob).where(CompressJob.id == job.id,
                                                                CompressJob.status == "queued")
                                      .values(status="cancelled", error=CANCELLED, finished_at=utcnow())).rowcount
                    db.commit()
                    if done:
                        n += 1
                        cancelled.append(job.id)
                        db.refresh(job)
                        cand = db.get(CompressCandidate, job.candidate_id)
                        if cand is not None:
                            cand.state = scanmod.state_of(cand)
                            db.commit()
                        self._publish_job(db, job, force=True)
                elif job.status in ("running", "verifying"):
                    self._cancel.add(job.id)
                    n += 1
                    proc = self._procs.get(job.kind)
                    if proc is not None and proc.poll() is None and job.id in self.queues[job.kind].current:
                        self._terminate(proc)
            for k in kinds:
                self._publish_queue(db, k)
        for jid in cancelled:  # the activity items of these files are stopped, their claims released
            self._item_settled(jid)
        for k in kinds:
            if self.queues[k].paused == "preview":
                self.kick(k)  # its words follow what is still queued
        return n

    # --- status ------------------------------------------------------------------------------

    def queue_json(self, db: Session, kind: str) -> dict:
        q = self.queues[kind]
        queued = db.scalar(select(func.count()).select_from(CompressJob).where(
            CompressJob.kind == kind, CompressJob.status == "queued")) or 0
        cur = None
        if q.current:
            j = db.get(CompressJob, q.current[0])
            if j is not None:
                db.refresh(j)
                cur = jobs_json(db, [j])[0]
        busy = q.busy > 0
        reason = words = None
        if q.paused:
            state, reason, words = ("pausing" if busy else "paused"), q.paused, q.words
        elif busy:
            state = "running"
        elif queued and not self.window_open(db):
            state, reason = "waiting", "window"
            words = f"Waits until {self._window(db).get('start', '01:00')}"
        elif queued:
            state = "running"
        else:
            state = "idle"
        return {"state": state, "paused_reason": reason, "words": words, "queued": queued, "current": cur,
                "run_done": q.run_done, "run_failed": q.run_failed}

    def queues_json(self, db: Session) -> dict:
        return {k: self.queue_json(db, k) for k in KINDS}

    def totals(self, db: Session, kind: str) -> dict:
        done, saved = db.execute(select(func.count(), func.coalesce(func.sum(
            CompressJob.src_bytes - CompressJob.out_bytes), 0)).where(
            CompressJob.kind == kind, CompressJob.status == "done")).one()
        gone_n, gone_b = db.execute(select(func.count(), func.coalesce(func.sum(CompressJob.src_bytes), 0)).where(
            CompressJob.kind == kind, CompressJob.purged_at.is_not(None))).one()
        q = swap.quarantine_totals(db, kind)  # reclaimable (a purge clears them now) and held apart
        return {"done": done or 0, "saved_bytes": int(saved or 0), "reclaimable_files": q["reclaimable_files"],
                "reclaimable_bytes": q["reclaimable_bytes"], "held_files": q["held_files"],
                "held_bytes": q["held_bytes"], "reclaimed_files": gone_n or 0, "reclaimed_bytes": int(gone_b or 0)}

    def status(self, db: Session) -> dict:
        return {"scan": self.scan_json(db), "queues": self.queues_json(db),
                "totals": {k: self.totals(db, k) for k in KINDS}, "keep_originals_days": keep_days(db),
                "next_purge_at": swap.next_purge_at(db)}


def _last_block(text: str) -> str:
    """The last complete `-progress` block of a stderr text."""
    blocks = text.split("progress=")
    return blocks[-2] if len(blocks) >= 2 else text


# --- startup recovery (plan §1.8) -----------------------------------------------------------------


def recover(db: Session, keep_parts: frozenset[str] | set[str] = frozenset()) -> dict:
    """Before Phase 8's recover_interrupted: settle jobs left `swapping` from the disk
    (swap.settle: only renames, nothing deleted), put jobs left `running` / `verifying` back
    in the queue and remove their recorded `.part` (only that path; folders are never swept),
    clear Tests that were running. An unclear swap fails its job and touches nothing; its
    original stays restorable while it is whole in quarantine, and is never purged.
    A job whose part file is in `keep_parts` has an encoder that survived SIGKILL: it is left
    alone (status and part file), so nothing is removed under a process that still writes it."""
    out = {"swapping": 0, "requeued": 0, "tests": 0}
    allowed = libraries.allowed_roots(db)
    requeue: list[CompressJob] = []
    for job in list(db.scalars(select(CompressJob).where(CompressJob.status == "swapping"))):
        out["swapping"] += 1
        outcome = swap.settle(db, job)
        if outcome == "back":
            requeue.append(job)
        elif outcome == "done":
            q, _s = swap._rows_of(db, job)
            cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == q.batch)) if q is not None else None
            job.part_path = None
            job.status, job.finished_at, job.progress = "done", utcnow(), 1.0
            job.change_id = cs.id if cs else job.change_id
            db.commit()
            swap.after_swap(db, job, db.get(CompressCandidate, job.candidate_id), job.codec or "hevc")
        else:
            job.status, job.error, job.finished_at = "failed", UNCLEAR_SWAP, utcnow()
            cand = db.get(CompressCandidate, job.candidate_id)
            if cand is not None:  # second review, defect 4: it stayed "running"
                cand.state = scanmod.state_of(cand)
            db.commit()
    requeue += list(db.scalars(select(CompressJob).where(CompressJob.status.in_(("running", "verifying")))))
    for job in requeue:
        if job.part_path and job.part_path in keep_parts:
            log.error("compress recovery: job %s left alone: its encoder is still alive", job.id)
            continue
        if job.part_path:
            try:  # under QUARANTINE_LOCK, only while it is not the only copy (swap.part_removable)
                if not swap.discard_part(db, job, allowed):
                    log.warning("compress recovery: .part of job %s kept: its original is not provably safe", job.id)
            except (executor.RemovalRefused, OSError) as exc:
                log.warning("compress recovery: .part of job %s left in place: %s", job.id, exc)
        job.part_path = None
        job.status, job.error = "queued", None
        job.progress = job.fps = job.eta_seconds = job.started_at = job.finished_at = None
        cand = db.get(CompressCandidate, job.candidate_id)
        if cand is not None:
            cand.state = "queued"
        out["requeued"] += 1
        db.commit()
    for c in list(db.scalars(select(CompressCandidate).where(CompressCandidate.test.is_not(None)))):
        t = swap.test_json(c) or {}
        if t.get("status") in ("queued", "running"):
            c.test = None
            out["tests"] += 1
    db.commit()
    if any(out.values()):
        log.warning("compress: recovered after a stop: %s", out)
    return out


# --- the process-wide service ---------------------------------------------------------------------

_service: CompressService | None = None


def set_service(s: CompressService | None) -> None:
    global _service
    _service = s


def get_service() -> CompressService:
    if _service is None:
        raise RuntimeError("the compress service is not running")
    return _service


def reconcile(db: Session) -> int:
    """At startup, after Phase 8's recover_interrupted: a done job whose compressed file is,
    by its rows, no longer in place (a Restore that mediaMaster stopped partway) is failed in
    plain words; its original stays in quarantine, restorable, and is never purged."""
    n = swap.reconcile_all(db)
    if n:
        log.warning("compress: %d jobs left partly restored; their originals stay in quarantine", n)
    return n


__all__ = ["Busy", "CompressService", "candidate_json", "codec_of", "get_service", "job_json", "jobs_json",
           "preset_of", "reconcile", "recover", "set_service"]
