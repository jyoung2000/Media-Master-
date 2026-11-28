"""Metadata sources: catalogue, scheduler, clients (SPEC §5)."""

from __future__ import annotations

from mediamaster.sources.scheduler import Scheduler

_scheduler: Scheduler | None = None


def set_scheduler(s: Scheduler | None) -> None:
    global _scheduler
    _scheduler = s


def get_scheduler() -> Scheduler:
    assert _scheduler is not None, "source scheduler not started"
    return _scheduler
