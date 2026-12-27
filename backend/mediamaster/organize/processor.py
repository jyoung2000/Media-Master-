"""Runs the organize steps after a scan: identify → plan → apply when preview is off.

Event driven: a finished scan (or an API action) kicks it; repeated kicks while it runs
coalesce into one more pass. No polling, no timers (SPEC §3.1 CPU idle near zero).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

from mediamaster.events import bus
from mediamaster.organize.apply import apply_plans
from mediamaster.organize.pipeline import identify_pending
from mediamaster.organize.plan import plan_pending
from mediamaster.settings_store import get_setting
from mediamaster.sources.base import Category
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.config_store import get_order

log = logging.getLogger(__name__)


def providers_factory(session_factory: Callable[[], Session], scheduler) -> Callable[[str], list]:
    from mediamaster.sources.registry import build_provider

    def providers_for(category: str) -> list:
        with session_factory() as db:
            order = get_order(db)[category]
        out = []
        for sid, enabled in order:
            sdef = SOURCES.get(sid)
            if not enabled or sdef is None or not sdef.built or Category(category) not in sdef.categories:
                continue
            try:
                out.append(build_provider(sid, scheduler))
            except Exception:  # noqa: BLE001 - a source that cannot be built is skipped
                continue
        return out

    def checkers_for(category: str) -> list:
        """Sources switched off for the category that can still answer (no key needed, or a key is
        saved): they only check how a show's seasons are numbered."""
        from mediamaster.sources.config_store import get_credentials

        with session_factory() as db:
            order = get_order(db)[category]
            out = []
            for sid, enabled in order:
                sdef = SOURCES.get(sid)
                if enabled or sdef is None or not sdef.built or Category(category) not in sdef.categories:
                    continue
                if sdef.requires and not get_credentials(db, sid):
                    continue
                try:
                    out.append(build_provider(sid, scheduler))
                except Exception:  # noqa: BLE001 - a source that cannot be built is skipped
                    continue
        return out

    providers_for.checkers = checkers_for  # type: ignore[attr-defined]
    return providers_for


# Fingerprinting reads from disk. Bound each pass to avoid delaying other jobs.
DUP_BATCH = 50


def _incremental_duplicates(db: Session) -> int:
    """SPEC §8.2: when a plan hits an existing destination (a second copy), group it with
    the copies of the same item. Only those files are read (fingerprints), nothing else."""
    from sqlalchemy import select

    from mediamaster.duplicates.scan import scan
    from mediamaster.models import DuplicateGroup, DuplicateMember, PlanRow

    grouped = select(DuplicateMember.media_file_id).join(
        DuplicateGroup, DuplicateGroup.id == DuplicateMember.group_id).where(
        DuplicateGroup.status.in_(("open", "approved", "stale", "dismissed")))
    ids = list(db.scalars(select(PlanRow.media_file_id).where(
        PlanRow.status == "duplicate", PlanRow.media_file_id.not_in(grouped)).limit(DUP_BATCH)))
    if not ids:
        return 0
    return scan(db, file_ids=ids)["groups"]


def _scope_ids(db: Session, scan_rules: set[int] | None):
    """A background Other scan must never release plans in other libraries."""
    if not scan_rules:
        return None
    from sqlalchemy import select
    from mediamaster.models import LibraryRoot, MediaFile, WatchRule

    sources = db.execute(select(WatchRule.id, LibraryRoot.category, LibraryRoot.organize_in_place)
                         .outerjoin(LibraryRoot, WatchRule.library_id == LibraryRoot.id)
                         .where(WatchRule.id.in_(scan_rules))).all()
    if any(category != "other" for _, category, _ in sources):
        return None
    allowed = [rid for rid, _, enabled in sources if enabled]
    return list(db.scalars(select(MediaFile.id).where(MediaFile.watch_rule_id.in_(allowed),
                                                     MediaFile.state == "planned",
                                                     MediaFile.gone_at.is_(None))))


class Processor:
    def __init__(self, session_factory: Callable[[], Session], scheduler_getter: Callable) -> None:
        self._sf = session_factory
        self._sched = scheduler_getter
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._again = False
        self.last: dict = {}
        self._pending_scope: set[int | None] = set()

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def kick(self, rule_id: int | None = None) -> None:
        """Thread-safe: ask for one more pass."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._start(rule_id)
        else:
            loop.call_soon_threadsafe(self._start, rule_id)

    def _start(self, rule_id: int | None = None) -> None:
        self._pending_scope.add(rule_id)
        if self._task is not None and not self._task.done():
            self._again = True
            return
        self._task = asyncio.get_running_loop().create_task(self._loop_runs())

    async def _loop_runs(self) -> None:
        while True:
            self._again = False
            try:
                scope, self._pending_scope = self._pending_scope, set()
                if scope and None not in scope:
                    await self.run_once(scan_rules=scope)
                else:
                    await self.run_once()
            except Exception:  # noqa: BLE001 - logged; the next kick tries again
                log.exception("organize pass failed")
            if not self._again:
                return

    async def wait_idle(self) -> None:
        while self._task is not None and not self._task.done():
            await asyncio.shield(self._task)

    def _recheck_after_update(self) -> None:
        """Once per recheck version: files waiting in Needs you are classified and identified again
        with this version's rules (organize/recheck.py). Cheap after the first time: one setting read."""
        from mediamaster.anime.resolve import title_index_check
        from mediamaster.organize import recheck

        try:
            with self._sf() as db:
                if (get_setting(db, recheck.VERSION_KEY) or 0) >= recheck.RECHECK_VERSION:
                    return
            index = title_index_check(self._sf)
            with self._sf() as db:
                recheck.reopen_after_update(db, title_index=index)
        except Exception:  # noqa: BLE001 - a failed re-check leaves Needs you as it was
            log.exception("re-checking Needs you failed")

    async def _identify(self) -> dict:
        """The identify half of a pass as an `identify` job (reader, who = automatic): its body runs on
        this loop, and each group is a checkpoint (plan §3.8)."""
        from mediamaster.activity.runner import runner

        loop = asyncio.get_running_loop()
        providers = providers_factory(self._sf, self._sched())

        def body(ctx):
            stats = asyncio.run_coroutine_threadsafe(
                identify_pending(self._sf, providers, ctx=ctx), loop).result()
            return stats.to_dict()

        job = runner.start("identify", "Identifying files", "automatic", items=None, run=body,
                           reader_key="identify")
        done = await asyncio.to_thread(runner.wait, job["id"])
        return done.get("result") or {}

    async def run_once(self, *, scan_rules: set[int] | None = None) -> dict:
        await asyncio.to_thread(self._recheck_after_update)
        ident = await self._identify()

        def _plan_and_apply() -> dict:
            with self._sf() as db:
                planned = plan_pending(db)
                applied = None
                if get_setting(db, "dry_run") is False:
                    # Phase 10: the automatic sort is a job too (who = automatic), so the bar shows it.
                    from mediamaster.activity.runner import runner
                    from mediamaster.organize.apply import plan_sort, start_sort_job

                    to_sort = plan_sort(db, file_ids=_scope_ids(db, scan_rules), include_held=False)
                    if to_sort:
                        job = start_sort_job(db, to_sort, kind="sort_auto", who="automatic", trigger="watcher")
                        applied = runner.wait(job["id"]).get("result") or {}
                    else:
                        applied = apply_plans(db, include_held=False, kind="sort_auto", trigger="watcher",
                                              planned=[]).to_dict()
                # After the sort, not before: grouping second copies reads them from disk, and the
                # sort of every other file waited behind it. Duplicate plans are not
                # sorted, so the order changes nothing else.
                dups = _incremental_duplicates(db)
                return {"planned": planned, "applied": applied, "duplicates": dups}

        rest = await asyncio.to_thread(_plan_and_apply)
        self.last = {"identify": ident, **rest}
        bus.publish("files", {"status": "changed", **self.last})
        return self.last

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
