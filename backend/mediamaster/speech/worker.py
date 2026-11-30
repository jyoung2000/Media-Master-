"""The one low-priority speech worker (SPEC §7, §3.1).

One asyncio task that sleeps on an event (no polling, CPU idle stays near zero). It wakes
when the user turns detection on, after a scan or a planning pass (`kick()`), or when asked
to run now. While detection is off it does nothing at all. While on, it:

1. makes sure the model is present (downloads it once through the scheduler; after a failed
   download it tries again only a day later, or when the user presses "Download now");
2. pulls video files in batches of 20 whose audio has an untagged or `und` track and that
   have no result for their current probe key; probes a file first when it was never probed
   (headers only, low priority, cached on the row as everywhere else);
3. detects each untagged track, one file at a time, in a worker thread (ffmpeg decoding at
   low CPU and IO priority, onnxruntime on one thread), and stores the result beside the
   real tags (`speech_detection`). The media file is never written;
4. unloads the model when the queue is empty, so its memory goes back.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from sqlalchemy import Integer, String, and_, cast, exists, func, not_, or_, select
from sqlalchemy.orm import Session

from mediamaster.activity.runner import Stopped
from mediamaster.events import bus
from mediamaster.models import MediaFile, SpeechDetection, iso_utc, utcnow
from mediamaster.settings_store import get_setting, set_setting
from mediamaster.speech import MIN_CONFIDENCE, SETTING, packages_missing
from mediamaster.speech import model as model_mod

log = logging.getLogger(__name__)

BATCH = 20
RETRY_DOWNLOAD_SECONDS = 86400.0


def _stat_key():
    """The file's current key as media.probe_key() spells it (dev:ino:size:mtime in ms), from
    the row the scan keeps up to date: a changed file no longer matches its old results."""
    return (cast(MediaFile.dev, String) + ":" + cast(MediaFile.inode, String) + ":"
            + cast(MediaFile.size, String) + ":"
            + cast(cast(MediaFile.mtime * 1000, Integer), String))


def _done():
    return exists().where(and_(SpeechDetection.media_file_id == MediaFile.id,
                               SpeechDetection.probe_key == _stat_key()))


def _candidates_query(after_id: int):
    done = _done()
    return (select(MediaFile.id)
            .where(MediaFile.role == "video", MediaFile.gone_at.is_(None), MediaFile.id > after_id,
                   MediaFile.state != "discovered",  # still being copied: not yet
                   or_(MediaFile.media_info.is_(None),
                       and_(not_(MediaFile.media_info.like('%"audio_untagged": 0,%')),
                            not_(MediaFile.media_info.like('%"error":%')),
                            not_(done))))
            .order_by(MediaFile.id).limit(BATCH))


def pending_count(db: Session) -> int:
    """Files known to have an untagged audio track and no result yet (unprobed files are
    not counted: whether they need detection is not known until they are probed)."""
    done = _done()
    return db.scalar(select(func.count()).select_from(MediaFile).where(
        MediaFile.role == "video", MediaFile.gone_at.is_(None), MediaFile.state != "discovered",
        MediaFile.media_info.is_not(None),
        not_(MediaFile.media_info.like('%"audio_untagged": 0,%')),
        not_(MediaFile.media_info.like('%"error":%')),
        MediaFile.media_info.like('%"audio_untagged": %'),
        not_(done))) or 0


class ModelJob:
    """The speech model download as a speech_model job (plan §3.8): it shows from the start of the
    download to its end. No Pause and no Stop; the job body waits for the download's own call, which
    closes it with the outcome."""

    def __init__(self, who: str) -> None:
        from mediamaster.activity.runner import runner

        self._ev = threading.Event()
        self._box: dict = {}
        self.job = runner.start("speech_model", "Downloading the speech model", who, items=None,
                                run=self._body, reader_key="speech_model")

    def _body(self, ctx):
        self._ev.wait()
        return self._box.get("result")

    def close(self, ok: bool) -> None:
        self._box["result"] = {"ok": ok}
        self._ev.set()


class SpeechPassJob:
    """One pass over the untagged tracks as a speech job (plan §3.8): reader, automatic, open-ended.
    The pass's own loop checkpoints between files through `ctx` (Pause waits in a worker thread, Stop
    raises there); the job body waits for the pass to end. At most one pass job runs at a time."""

    def __init__(self, who: str) -> None:
        from mediamaster.activity.runner import JobBusy, runner

        self._ev = threading.Event()
        self._started = threading.Event()
        self._box: dict = {}
        self.ctx = None
        self.job = None
        try:
            self.job = runner.start("speech", "Detecting spoken language", who, items=None,
                                    run=self._body, reader_key="speech", busy="refuse")
        except JobBusy:
            return
        self._started.wait(5)

    def _body(self, ctx):
        self.ctx = ctx
        self._started.set()
        self._ev.wait()
        if self._box.get("stopped"):
            from mediamaster.activity.runner import Stopped

            raise Stopped()
        return {"processed": self._box.get("processed", 0)}

    def finish(self, processed: int, stopped: bool = False) -> None:
        self._box.update(processed=processed, stopped=stopped)
        self._ev.set()


class SpeechWorker:
    def __init__(self, session_factory: Callable[[], Session], scheduler_getter, settings,
                 detector_factory: Callable[[], object] | None = None) -> None:
        self._sf = session_factory
        self._sched = scheduler_getter
        self._settings = settings
        self._factory = detector_factory
        self._detector = None
        # One dedicated thread loads, runs and unloads the model: memory freed by one file is
        # reused by the next (glibc keeps a separate heap per thread; spreading detections
        # over the shared pool grew the process by ~70 MB per file, measured 2026-11-28).
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speech")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._now: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._force_download = False
        self._delay_next = False
        self.state = "off"  # off | idle | waiting | downloading | working | failed
        self.message = ""
        self.processed = 0
        self.last: dict | None = None

    # --- life cycle ---------------------------------------------------------------------

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._now = asyncio.Event()
        self._task = self._loop.create_task(self._run())
        self.kick(delay=False)  # picks up work left from before a restart (if switched on)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await asyncio.get_running_loop().run_in_executor(self._pool, self._unload)
        self._pool.shutdown(wait=False)

    def kick(self, *, delay: bool = True, force_download: bool = False) -> None:
        """Thread-safe: there may be new work (or the setting changed)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _set() -> None:
            if force_download:
                self._force_download = True
            # an immediate request (setting changed, "run now") wins over a scan's delay
            self._delay_next = delay if not self._wake.is_set() else (self._delay_next and delay)
            if not delay and self._now is not None:
                self._now.set()
            if self._wake is not None:
                self._wake.set()

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _set()
        else:
            loop.call_soon_threadsafe(_set)

    # --- the loop -----------------------------------------------------------------------

    def _enabled(self) -> bool:
        with self._sf() as db:
            return bool(get_setting(db, SETTING))

    async def _run(self) -> None:
        assert self._wake is not None
        while True:
            await self._wake.wait()
            self._wake.clear()
            try:
                if not await asyncio.to_thread(self._enabled):
                    self._delay_next = False
                    self.state, self.message = "off", ""
                    continue
                if self._delay_next and self._settings.speech_start_delay_seconds > 0:
                    self._delay_next = False
                    self.state = "waiting"
                    self._now.clear()
                    try:  # let a scan settle; an immediate request ends the wait
                        await asyncio.wait_for(self._now.wait(),
                                               self._settings.speech_start_delay_seconds)
                    except TimeoutError:
                        pass
                self._delay_next = False
                if not await self._model_ready():
                    continue
                await self._drain()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - logged; the next kick tries again
                log.exception("speech worker pass failed")
                self.state, self.message = "failed", "Spoken-language detection stopped on an error."
            finally:
                if self.state in ("working", "waiting"):
                    self.state = "idle"
                if self._detector is not None:
                    await asyncio.get_running_loop().run_in_executor(self._pool, self._unload)
                self._publish()

    async def _model_ready(self) -> bool:
        missing = packages_missing() if self._factory is None else []
        if missing:
            self.state = "failed"
            self.message = ("The speech packages are not installed in this copy of mediaMaster "
                            f"({', '.join(missing)}); see the README, \"Spoken language\".")
            return False
        if self._factory is not None:  # tests inject a detector: no model files involved
            return True
        models_dir = self._settings.models_dir
        if model_mod.is_ready(models_dir):
            return True
        with self._sf() as db:
            st = get_setting(db, model_mod.STATE_KEY) or {}
        if (st.get("status") == "failed" and not self._force_download
                and time.time() - float(st.get("at") or 0) < RETRY_DOWNLOAD_SECONDS):
            self.state, self.message = "failed", st.get("message", "")
            return False
        forced = self._force_download
        self._force_download = False
        self.state = "downloading"
        self.message = f"Downloading the speech model ({model_mod.size_text()})."
        self._publish()
        job = ModelJob("you" if forced else "automatic")
        try:
            await model_mod.ensure(self._sched(), models_dir, self._settings.speech_model_url)
        except Exception as exc:  # noqa: BLE001 - SourceError, ValueError, OSError
            job.close(False)
            msg = getattr(exc, "message", None) or str(exc) or "The download failed."
            self._save_model_state("failed", f"The speech model could not be downloaded: {msg} "
                                             "It is tried again tomorrow, or press Download now.")
            self.state, self.message = "failed", self._model_message()
            return False
        job.close(True)
        self._save_model_state("ready", "Speech model ready.")
        self.state, self.message = "idle", ""
        return True

    def _save_model_state(self, status: str, message: str) -> None:
        with self._sf() as db:
            set_setting(db, model_mod.STATE_KEY, {"status": status, "message": message,
                                                  "at": time.time()})
            db.commit()

    def _model_message(self) -> str:
        with self._sf() as db:
            return (get_setting(db, model_mod.STATE_KEY) or {}).get("message", "")

    async def _drain(self) -> None:
        after = 0
        skip: set[int] = set()
        pass_job: SpeechPassJob | None = None
        processed = 0
        stopped = False
        try:
            while True:
                if not await asyncio.to_thread(self._enabled):
                    return
                with self._sf() as db:
                    ids = list(db.scalars(_candidates_query(after)))
                if not ids:
                    self.state, self.message = "idle", ""
                    return
                if pass_job is None:
                    pass_job = SpeechPassJob("automatic")
                for fid in ids:
                    after = fid
                    if fid in skip:
                        continue
                    ctx = pass_job.ctx if pass_job is not None else None
                    if ctx is not None:
                        await asyncio.to_thread(ctx.checkpoint)  # Pause waits here; Stop raises here
                        ctx.seen(processed + 1)
                    self.state = "working"
                    done = await asyncio.get_running_loop().run_in_executor(self._pool, self._process, fid)
                    processed += 1
                    if not done:
                        skip.add(fid)
                    await asyncio.sleep(0)
        except Stopped:  # the pass job was stopped: the rows so far are kept, nothing else changes
            stopped = True
            self.state, self.message = "idle", ""
        finally:
            if pass_job is not None and pass_job.job is not None:
                pass_job.finish(processed, stopped=stopped)

    def _load(self):
        if self._detector is None:
            if self._factory is not None:
                self._detector = self._factory()
            else:
                from mediamaster.speech.engine import load_whisper

                self._detector = load_whisper(self._settings.models_dir)
        return self._detector

    def _unload(self) -> None:
        if self._detector is not None:
            det, self._detector = self._detector, None
            try:
                det.close()
            except Exception:  # noqa: BLE001
                pass
            del det
            if self._factory is None:
                from mediamaster.speech.engine import release_memory

                release_memory()

    def _process(self, fid: int) -> bool:
        """Detect one file's untagged tracks. False when it could not be looked at now."""
        from mediamaster import media as media_mod
        from mediamaster.organize.plan import ensure_media

        with self._sf() as db:
            m = db.get(MediaFile, fid)
            if m is None or m.gone_at is not None:
                return False
            info = ensure_media(db, m)
            if info and "error" not in info and "audio_untagged_tracks" not in info:
                # cached before Phase 7: probe once more for the track positions
                info = media_mod.probe_sync(m.path)
                if "error" not in info:
                    m.media_info = json.dumps(info)
            db.commit()
            if not info or "error" in info or not m.probe_key:
                return False
            tracks = info.get("audio_untagged_tracks") or []
            if not tracks:
                return True
            path, key, duration = m.path, m.probe_key, info.get("duration")
        detector = self._load()
        results = []
        for t in tracks:
            try:
                d = detector.detect(path, t, duration)
                ok = d.language is not None and d.confidence >= MIN_CONFIDENCE
                results.append((t, "detected" if ok else "unsure", d.language if ok else None,
                                d.confidence, {"best": d.language, "p_language": d.p_language,
                                               "no_speech": d.no_speech, "windows": d.windows,
                                               "top": d.top}))
            except Exception as exc:  # noqa: BLE001 - one bad file never stops the worker
                log.info("speech detection failed for file %s track %s: %s", fid, t, exc)
                results.append((t, "failed", None, 0.0, {"error": str(exc)[:200]}))
        if self._factory is None:  # hand the window's buffers back before the next file
            from mediamaster.speech.engine import release_memory

            release_memory()
        with self._sf() as db:
            for t, status, lang, conf, detail in results:
                row = db.scalar(select(SpeechDetection).where(
                    SpeechDetection.media_file_id == fid, SpeechDetection.track == t))
                if row is None:
                    row = SpeechDetection(media_file_id=fid, track=t)
                    db.add(row)
                row.probe_key, row.status, row.language = key, status, lang
                row.confidence, row.detail = float(conf), json.dumps(detail)
                row.engine, row.detected_at = getattr(detector, "engine", "unknown"), utcnow()
            db.commit()
        self.processed += 1
        self.last = {"file_id": fid, "at": iso_utc(datetime.now(UTC)),
                     "tracks": [{"track": t, "status": s, "language": lang,
                                 "confidence": round(c, 3)} for t, s, lang, c, _d in results]}
        self._publish()
        return True

    # --- status -------------------------------------------------------------------------

    def _publish(self) -> None:
        try:
            bus.publish("speech", {"state": self.state, "processed": self.processed})
        except Exception:  # noqa: BLE001
            pass

    def status(self, db: Session) -> dict:
        enabled = bool(get_setting(db, SETTING))
        models_dir = self._settings.models_dir
        st = get_setting(db, model_mod.STATE_KEY) or {}
        ready = model_mod.is_ready(models_dir)
        missing = packages_missing()
        counts = dict(db.execute(select(SpeechDetection.status, func.count())
                                 .group_by(SpeechDetection.status)).all())
        state = self.state if enabled else "off"
        message = self.message
        if enabled and missing and self._factory is None:
            state = "failed"
            message = ("The speech packages are not installed in this copy of mediaMaster "
                       f"({', '.join(missing)}); see the README, \"Spoken language\".")
        elif enabled and not ready and state not in ("downloading",) and st.get("status") == "failed":
            state, message = "failed", st.get("message", "")
        return {
            "enabled": enabled,
            "state": state,
            "message": message,
            "packages_installed": not missing,
            "engine": "Whisper tiny (ONNX, runs on this server)",
            "model": {"name": model_mod.WHISPER_TINY.name, "ready": ready,
                      "download_bytes": model_mod.WHISPER_TINY.archive_bytes,
                      "kept_bytes": model_mod.WHISPER_TINY.kept_bytes,
                      "size_text": model_mod.size_text()},
            "min_confidence": MIN_CONFIDENCE,
            "pending": pending_count(db),
            "detected": counts.get("detected", 0),
            "unsure": counts.get("unsure", 0),
            "failed": counts.get("failed", 0),
            "processed_since_start": self.processed,
            "last": self.last,
        }


# Process-wide worker (set by the app), like the scheduler and the notifier.
_worker: SpeechWorker | None = None


def set_worker(w: SpeechWorker | None) -> None:
    global _worker
    _worker = w


def get_worker() -> SpeechWorker | None:
    return _worker


def kick() -> None:
    """Called after scans and planning passes; does nothing while no worker exists."""
    w = _worker
    if w is not None:
        w.kick()
