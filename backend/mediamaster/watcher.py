"""Watch-rule scheduler (SPEC §4.1): rescan each enabled rule on its interval.

One asyncio task per enabled rule sleeps until the next scan is due; there
is no polling loop and no busy timer (SPEC §3.1). Scans run in a worker
thread, one at a time per rule. When a scan leaves files waiting for the
stability window, the next scan is brought forward to just after it.

Filesystem events (``watchfiles``) are not wired yet: see session-notes.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.events import bus
from mediamaster.models import LibraryRoot, WatchRule
from mediamaster.settings_store import get_setting
from mediamaster.pipeline.scan import ScanBusy, ScanStats, is_scanning, scan_rule

log = logging.getLogger(__name__)


class WatchService:
    def __init__(self, session_factory: Callable[[], Session], *, timers: bool, threshold: int) -> None:
        self._sf = session_factory
        self._timers = timers
        self._threshold = threshold
        self._tasks: dict[int, asyncio.Task] = {}
        self._manual: set[asyncio.Task] = set()
        # The loop the service was started on. The folder and watch-rule endpoints are
        # plain ``def`` (FastAPI runs them in a worker thread), so ``reload`` and
        # ``scan_background`` hand their work to this loop (audit B1).
        self._loop: asyncio.AbstractEventLoop | None = None
        # Called (from the scan thread) after every finished scan; Phase 3 hooks the
        # organize processor here.
        self.on_scanned: Callable[[int], None] | None = None

    # --- lifecycle -------------------------------------------------------

    async def start(self, *, defer_initial: bool = False) -> None:
        self._loop = asyncio.get_running_loop()
        with self._sf() as db:
            ids = self._scheduled(db)
        for rid in ids:
            self._spawn(rid, defer_initial=defer_initial)

    def _scheduled(self, db: Session) -> list[int]:
        rules = select(WatchRule.id).where(WatchRule.enabled.is_(True))
        if not self._timers:
            # A dedicated Other timer can be enabled independently. Keep all
            # other startup scans and scheduled jobs off on manual servers.
            if get_setting(db, "other_auto_scan") is not True:
                return []
            rules = rules.join(LibraryRoot, WatchRule.library_id == LibraryRoot.id).where(
                LibraryRoot.category == "other", LibraryRoot.organize_in_place.is_(True))
        return list(db.scalars(rules))

    async def stop(self) -> None:
        tasks = [*self._tasks.values(), *self._manual]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._manual.clear()

    def _on_loop(self, fn: Callable[..., None], *args) -> None:
        """Run ``fn`` on the service's event loop, from that loop or from any thread."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        loop = self._loop
        if running is not None and (loop is None or running is loop):
            fn(*args)
            return
        if loop is None or loop.is_closed():
            log.warning("watch service is not running; %s skipped", getattr(fn, "__name__", fn))
            return
        loop.call_soon_threadsafe(fn, *args)

    def reload(self, rule_id: int) -> None:
        """Restart the timer of one rule after it was created, changed or removed.

        Safe to call from a worker thread (sync endpoints): the timer is restarted on
        the service's loop.
        """
        self._on_loop(self._reload, rule_id)

    def _reload(self, rule_id: int) -> None:
        t = self._tasks.pop(rule_id, None)
        if t is not None:
            t.cancel()
        with self._sf() as db:
            enabled = rule_id in self._scheduled(db)
        if enabled:
            self._spawn(rule_id)

    # --- scanning --------------------------------------------------------

    def start_scan(self, rule_id: int, who: str = "you", confirm_empty: bool = False) -> dict:
        """Start a scan as a job (Phase 10, plan §3.8: a reader on the folder) and return the job at
        once. Raises ScanBusy when the folder is already being scanned, LookupError when the rule
        does not exist."""
        from mediamaster.activity.runner import JobBusy, runner
        from mediamaster.models import WatchRule

        if is_scanning(rule_id):
            raise ScanBusy(f"watch rule {rule_id} is already scanning")
        with self._sf() as db:
            rule = db.get(WatchRule, rule_id)
            if rule is None:
                raise LookupError(f"watch rule {rule_id} not found")
            path = rule.path
        title = f"Scanning {path}"

        def body(ctx) -> dict:
            from mediamaster.activity.runner import Stopped

            bus.publish("scan", {"rule_id": rule_id, "status": "started"})
            try:
                stats = scan_rule(self._sf, rule_id, threshold=self._threshold, ctx=ctx, confirm_empty=confirm_empty)
            except Stopped:
                bus.publish("scan", {"rule_id": rule_id, "status": "stopped"})
                raise
            except Exception as exc:
                bus.publish("scan", {"rule_id": rule_id, "status": "failed"})
                log.exception("scan of watch rule %s failed: %s", rule_id, exc)
                raise
            bus.publish("scan", {"rule_id": rule_id, "status": "finished", **stats.to_dict()})
            if self.on_scanned is not None and (
                    self._timers or who != "automatic" or stats.new or stats.changed or stats.classified):
                self.on_scanned(rule_id)
            log.info("scan of watch rule %s: %s", rule_id, stats.to_dict())
            return stats.to_dict()

        try:
            return runner.start("scan", title, who, items=None, params={"rule_id": rule_id, "path": path},
                                run=body, reader_key=f"wr:{rule_id}", busy="refuse")
        except JobBusy as exc:
            raise ScanBusy(str(exc)) from None

    def scan_now(self, rule_id: int, who: str = "you", confirm_empty: bool = False) -> ScanStats:
        """Run a scan as a job and wait for it (raises ScanBusy / LookupError). A paused scan returns
        what it has counted so far."""
        from mediamaster.activity.runner import runner

        job = self.start_scan(rule_id, who, confirm_empty)
        done = runner.wait(job["id"])
        result = done.get("result") or {}
        return ScanStats(**{k: v for k, v in result.items() if k in ScanStats.__dataclass_fields__})

    def scan_background(self, rule_id: int, who: str = "you", confirm_empty: bool = False) -> dict:
        """Start a scan and answer with its job at once (the route answers 202)."""
        return self.start_scan(rule_id, who, confirm_empty)

    async def _scan_quiet(self, rule_id: int, who: str = "you") -> ScanStats | None:
        """The timer's scan: starts the job and waits for it without holding a worker thread (P2-M5)."""
        from mediamaster.activity.runner import runner

        try:
            job = self.start_scan(rule_id, who)
        except (ScanBusy, LookupError):
            return None
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict] = loop.create_future()

        def settled(row: dict) -> None:
            loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(row))

        runner.on_settled(job["id"], settled)
        try:
            row = await fut
        except Exception:
            return None
        result = row.get("result") or {}
        return ScanStats(**{k: v for k, v in result.items() if k in ScanStats.__dataclass_fields__})

    def _spawn(self, rule_id: int, *, defer_initial: bool = False) -> None:
        self._tasks[rule_id] = asyncio.get_running_loop().create_task(self._rule_loop(rule_id, defer_initial))

    async def _rule_loop(self, rule_id: int, defer_initial: bool = False) -> None:
        if defer_initial:
            with self._sf() as db:
                rule = db.get(WatchRule, rule_id)
                if rule is None or not rule.enabled:
                    return
                delay = max(60, rule.rescan_minutes * 60)
            log.info("Startup scan deferred for watch rule %s; regular timer remains enabled", rule_id)
            await asyncio.sleep(delay)
        while True:
            stats = await self._scan_quiet(rule_id, "automatic")
            with self._sf() as db:
                rule = db.get(WatchRule, rule_id)
                if rule is None or not rule.enabled:
                    return
                delay = max(60, rule.rescan_minutes * 60)
                if stats is not None and stats.waiting:
                    delay = min(delay, rule.stability_seconds + 5)
            await asyncio.sleep(delay)
