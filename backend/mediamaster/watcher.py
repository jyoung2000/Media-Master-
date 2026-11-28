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
from mediamaster.models import WatchRule
from mediamaster.pipeline.scan import ScanBusy, ScanStats, scan_rule

log = logging.getLogger(__name__)


class WatchService:
    def __init__(self, session_factory: Callable[[], Session], *, timers: bool, threshold: int) -> None:
        self._sf = session_factory
        self._timers = timers
        self._threshold = threshold
        self._tasks: dict[int, asyncio.Task] = {}
        self._manual: set[asyncio.Task] = set()
        # Called (from the scan thread) after every finished scan; Phase 3 hooks the
        # organize processor here.
        self.on_scanned: Callable[[int], None] | None = None

    # --- lifecycle -------------------------------------------------------

    async def start(self) -> None:
        if not self._timers:
            return
        with self._sf() as db:
            ids = list(db.scalars(select(WatchRule.id).where(WatchRule.enabled.is_(True))))
        for rid in ids:
            self._spawn(rid)

    async def stop(self) -> None:
        tasks = [*self._tasks.values(), *self._manual]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._manual.clear()

    def reload(self, rule_id: int) -> None:
        """Restart the timer of one rule after it was created, changed or removed."""
        t = self._tasks.pop(rule_id, None)
        if t is not None:
            t.cancel()
        if not self._timers:
            return
        with self._sf() as db:
            rule = db.get(WatchRule, rule_id)
            enabled = rule is not None and rule.enabled
        if enabled:
            self._spawn(rule_id)

    # --- scanning --------------------------------------------------------

    def scan_now(self, rule_id: int) -> ScanStats:
        """Run a scan in the calling thread (raises ScanBusy / LookupError)."""
        bus.publish("scan", {"rule_id": rule_id, "status": "started"})
        try:
            stats = scan_rule(self._sf, rule_id, threshold=self._threshold)
        except ScanBusy:
            raise
        except Exception as exc:
            bus.publish("scan", {"rule_id": rule_id, "status": "failed"})
            log.exception("scan of watch rule %s failed: %s", rule_id, exc)
            raise
        bus.publish("scan", {"rule_id": rule_id, "status": "finished", **stats.to_dict()})
        if self.on_scanned is not None:
            self.on_scanned(rule_id)
        log.info("scan of watch rule %s: %s", rule_id, stats.to_dict())
        return stats

    def scan_background(self, rule_id: int) -> None:
        task = asyncio.get_running_loop().create_task(self._scan_quiet(rule_id))
        self._manual.add(task)
        task.add_done_callback(self._manual.discard)

    async def _scan_quiet(self, rule_id: int) -> ScanStats | None:
        try:
            return await asyncio.to_thread(self.scan_now, rule_id)
        except (ScanBusy, LookupError):
            return None
        except Exception:
            return None

    def _spawn(self, rule_id: int) -> None:
        self._tasks[rule_id] = asyncio.get_running_loop().create_task(self._rule_loop(rule_id))

    async def _rule_loop(self, rule_id: int) -> None:
        while True:
            stats = await self._scan_quiet(rule_id)
            with self._sf() as db:
                rule = db.get(WatchRule, rule_id)
                if rule is None or not rule.enabled:
                    return
                delay = max(60, rule.rescan_minutes * 60)
                if stats is not None and stats.waiting:
                    delay = min(delay, rule.stability_seconds + 5)
            await asyncio.sleep(delay)
