"""Nightly maintenance. Journal and deletion history are permanent.
Finished jobs, expired sessions and eligible quarantine files have separate lifetimes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, text
from sqlalchemy.orm import Session

from mediamaster.models import Job, UserSession, utcnow
from mediamaster.settings_store import get_setting, set_setting

log = logging.getLogger("mediamaster.maintenance")

JOB_DAYS = 14
RUN_AT = (3, 30)


def prune(db: Session, now: datetime | None = None) -> dict:
    now = now or utcnow()
    out = {
        "journal": 0,
        "changes": 0,
        "audit": 0,
        # Phase 10: finished jobs only. An unfinished job (paused, queued, running) is never pruned.
        "jobs": db.execute(delete(Job).where(Job.status.in_(("done", "stopped", "failed")),
                                             Job.created_at < now - timedelta(days=JOB_DAYS))).rowcount,
        "sessions": db.execute(delete(UserSession).where(UserSession.expires_at < now)).rowcount,
    }
    set_setting(db, "maintenance_last", time.time())
    db.commit()
    try:
        db.execute(text("PRAGMA incremental_vacuum"))
        db.commit()
    except Exception:  # noqa: BLE001 - vacuum is best effort
        db.rollback()
    return out


def nightly(db: Session, now: datetime | None = None) -> dict:
    """The nightly run: prune, then (only while preview mode is off) Phase 8's quarantine
    cleanup and Phase 9's purge of compress originals older than
    compress_keep_originals_days (both through the executor's single deleter)."""
    out = prune(db, now)
    if get_setting(db, "dry_run") is False:
        # Phase 10: the two clearings are quarantine_clear jobs of the nightly run (plan §3.8).
        from mediamaster.activity.runner import runner
        from mediamaster.compress.swap import start_purge_originals_job
        from mediamaster.history import start_quarantine_job

        job = start_quarantine_job(db, now=now, trigger="maintenance", who="nightly")
        out["quarantine"] = runner.wait(job["id"]).get("result")
        job = start_purge_originals_job(db, token=None, now=now, trigger="maintenance", automatic=True,
                                        who="nightly")
        out["compress"] = runner.wait(job["id"]).get("result")
    return out


def start_maintenance_job(who: str = "nightly") -> dict:
    """The nightly maintenance as a job (plan §3.8, maintenance): not pausable, no Stop."""
    from mediamaster.activity.runner import runner
    from mediamaster.db import new_session

    def body(ctx):
        with new_session() as db:
            return nightly(db)

    return runner.start("maintenance", "Cleaning up finished jobs and old quarantine files", who, items=None, run=body)


def seconds_until_next(now: datetime, last: float, at: tuple[int, int] = RUN_AT) -> float:
    target = now.replace(hour=at[0], minute=at[1], second=0, microsecond=0)
    if target <= now or (last and now.timestamp() - last < 20 * 3600):
        target += timedelta(days=1)
    return max((target - now).total_seconds(), 60.0)


class MaintenanceTimer:
    def __init__(self, session_factory) -> None:
        self._sf = session_factory
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def _run(self) -> None:
        while True:
            def _last() -> float:
                with self._sf() as db:
                    return float(get_setting(db, "maintenance_last") or 0)

            last = await asyncio.to_thread(_last)
            await asyncio.sleep(seconds_until_next(datetime.now(), last))

            def _once() -> dict:
                from mediamaster.activity.runner import runner

                job = start_maintenance_job()
                return runner.wait(job["id"]).get("result") or {}

            try:
                log.info("maintenance: %s", await asyncio.to_thread(_once))
            except Exception:  # noqa: BLE001 - try again tomorrow
                log.exception("maintenance failed")
