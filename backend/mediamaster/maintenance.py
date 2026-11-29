"""Nightly maintenance (SPEC §3.1 retention): one sleeping task, no polling.

Prunes journal and deletion-audit rows older than 180 days (journal rows of files still in
quarantine are kept, so the quarantine can always be cleared or restored), History rows whose
journal is gone, finished jobs older than 14 days and expired sessions, then runs an
incremental vacuum. Phase 8: while preview mode is off it also clears quarantined files that
are outside the revert window and past `duplicate_trash_days`, as a `cleanup` change. Runs at about 03:30 local time;
the last run is kept in the setting table so a restart does not run it twice.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, text
from sqlalchemy.orm import Session

from mediamaster.models import ChangeSet, DeletionAudit, Job, JournalOp, UserSession, utcnow
from mediamaster.settings_store import get_setting, set_setting

log = logging.getLogger("mediamaster.maintenance")

JOURNAL_DAYS = 180
AUDIT_DAYS = 180
JOB_DAYS = 14
RUN_AT = (3, 30)


def prune(db: Session, now: datetime | None = None) -> dict:
    now = now or utcnow()
    out = {
        "journal": db.execute(delete(JournalOp).where(
            JournalOp.created_at < now - timedelta(days=JOURNAL_DAYS),
            or_(JournalOp.op != "quarantine", JournalOp.status != "done"))).rowcount,
        "changes": db.execute(delete(ChangeSet).where(
            ChangeSet.created_at < now - timedelta(days=JOURNAL_DAYS),
            ChangeSet.batch.not_in(select(JournalOp.batch).distinct()))).rowcount,
        "audit": db.execute(delete(DeletionAudit).where(
            DeletionAudit.at < now - timedelta(days=AUDIT_DAYS))).rowcount,
        "jobs": db.execute(delete(Job).where(Job.status != "running",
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
                with self._sf() as db:
                    out = prune(db)
                    if get_setting(db, "dry_run") is False:
                        from mediamaster.history import purge_quarantine

                        out["quarantine"] = purge_quarantine(db, preview=False, trigger="maintenance")
                    return out

            try:
                log.info("maintenance: %s", await asyncio.to_thread(_once))
            except Exception:  # noqa: BLE001 - try again tomorrow
                log.exception("maintenance failed")
