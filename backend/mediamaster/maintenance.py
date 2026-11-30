"""Nightly maintenance (SPEC §3.1 retention): one sleeping task, no polling.

Prunes whole History changes older than 180 days, with all their journal rows, never part
of one: a change that can still be reverted, that is still running, or whose quarantined
files still exist is kept whole (so the quarantine can always be cleared or restored). Also
deletion-audit rows older than 180 days, finished jobs older than 14 days and expired
sessions, then runs an incremental vacuum. Phase 8: while preview mode is off it also clears quarantined files that
are outside the revert window and past `duplicate_trash_days`, as a `cleanup` change. Runs at about 03:30 local time;
the last run is kept in the setting table so a restart does not run it twice.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, text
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
    batches = prunable_batches(db, now - timedelta(days=JOURNAL_DAYS))
    n_journal = n_changes = 0
    for i in range(0, len(batches), 500):
        chunk = batches[i:i + 500]
        n_journal += db.execute(delete(JournalOp).where(JournalOp.batch.in_(chunk))).rowcount
        n_changes += db.execute(delete(ChangeSet).where(ChangeSet.batch.in_(chunk))).rowcount
    out = {
        "journal": n_journal,
        "changes": n_changes,
        "audit": db.execute(delete(DeletionAudit).where(
            DeletionAudit.at < now - timedelta(days=AUDIT_DAYS))).rowcount,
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


def _quarantine_left(db: Session, batch: str) -> bool:
    """A file of this batch still sits in quarantine (it can be restored or cleared)."""
    for dst in db.scalars(select(JournalOp.dst).where(
            JournalOp.batch == batch, JournalOp.op == "quarantine",
            JournalOp.status.in_(("done", "pending", "undoing")))):
        if dst and os.path.lexists(dst):
            return True
    return False


def prunable_batches(db: Session, cutoff: datetime) -> list[str]:
    """Batches whose whole change may go: every row older than the cutoff, the change not
    running, not revertible now, and none of its files still in quarantine."""
    from mediamaster.history import why_not, window_ids

    window = window_ids(db)
    newest = dict(db.execute(select(JournalOp.batch, func.max(JournalOp.created_at))
                             .group_by(JournalOp.batch)).all())

    def old(when) -> bool:
        if when is None:
            return True
        if when.tzinfo is None and cutoff.tzinfo is not None:
            when = when.replace(tzinfo=cutoff.tzinfo)
        return when < cutoff

    out: list[str] = []
    known: set[str] = set()
    for cs in db.scalars(select(ChangeSet)):
        known.add(cs.batch)
        if cs.created_at is None or not old(cs.created_at) or not old(newest.get(cs.batch)):
            continue
        if cs.status == "running" or why_not(cs, window) is None:
            continue  # still running or still revertible: kept whole
        if _quarantine_left(db, cs.batch):
            continue
        out.append(cs.batch)
    for batch, when in newest.items():  # journal rows with no change (older installs)
        if batch not in known and old(when) and not _quarantine_left(db, batch):
            out.append(batch)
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

    return runner.start("maintenance", "Tidying old history", who, items=None, run=body)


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
