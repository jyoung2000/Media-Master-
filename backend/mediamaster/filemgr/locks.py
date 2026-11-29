"""The lock hook (Phase 10 part 2, prompt §F). Every planner imports `is_locked`; it returns None
until Part 3 keeps the lock table. The signature does not change."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LockInfo:
    kind: str  # "file" or "folder"
    by_folder: str | None  # the locked folder that holds the path, when the lock is inherited


def is_locked(path: str) -> LockInfo | None:
    """The lock on `path`, if any. Part 2: nothing is locked yet."""
    del path
    return None
