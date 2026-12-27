"""Journal deletions and quarantine files unless a permanent removal was explicitly confirmed."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.filemgr.locks import is_locked
from mediamaster.filemgr.rename import sidecars_of
from mediamaster.history import Step
from mediamaster.models import LibraryRoot, MediaFile, WatchRule, utcnow


class _WatchRoot:
    """A LibraryRoot-like object for a New files folder (plan §8.3: `.path` is the folder)."""

    def __init__(self, path: str) -> None:
        self.path = path


def root_of(db: Session, path: str) -> LibraryRoot | _WatchRoot | None:
    """The library folder or New files folder that holds this path."""
    best = None
    for r in db.scalars(select(LibraryRoot)):
        if Path(path).is_relative_to(r.path) and (best is None or len(r.path) > len(best.path)):
            best = r
    for w in db.scalars(select(WatchRule).where(WatchRule.library_id.is_(None))):
        if Path(path).is_relative_to(w.path) and (best is None or len(w.path) > len(best.path)):
            best = _WatchRoot(w.path)
    return best


@dataclass
class Item:
    media: MediaFile
    root: object
    sidecars: list[MediaFile] = field(default_factory=list)
    reason: str | None = None


def plan_items(db: Session, ids: list[int], check_running=None) -> list[Item]:
    """Each file of the selection, with its refusal if it has one. Changes nothing."""
    from mediamaster.organize import libraries

    allowed = libraries.allowed_roots(db)
    out: list[Item] = []
    seen: set[int] = set()
    for mid in ids:
        m = db.get(MediaFile, mid)
        if m is None or mid in seen or m.role != "video" or m.gone_at is not None:
            continue
        seen.add(mid)
        it = Item(media=m, root=root_of(db, m.path))
        p = Path(m.path)
        if it.root is None or not libraries.is_allowed(p, allowed):
            it.reason = "This file is outside your folders."
        elif is_locked(m.path, db) is not None:
            it.reason = "Locked: unlock it first."
        elif not p.is_file():
            it.reason = "The file is no longer there; scan again."
        elif check_running is not None and check_running(m.path):
            it.reason = f"In use by a running job: {check_running(m.path)}. Wait or stop it."
        else:
            it.sidecars = [sc for sc in sidecars_of(db, m) if os.path.lexists(sc.path)]
            locked = [sc for sc in it.sidecars if is_locked(sc.path, db) is not None]
            if locked:
                it.reason = "Locked: unlock it first."
        out.append(it)
    return out


def steps_of(items: list[Item], *, trash: bool = True) -> list[Step]:
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    from mediamaster.duplicates import executor

    op = "quarantine" if trash else "delete"
    steps: list[Step] = []
    for it in items:
        if it.reason is not None:
            steps.append(Step(op, it.media.path, "", it.media.size, "refused", it.reason))
            continue
        for m in [it.media, *it.sidecars]:
            dst = str(executor._trash_target(Path(m.path), it.root, today)) if trash else ""
            steps.append(Step(op, m.path, dst, m.size))
    return steps


def run_items(ch, items: list[Item], ctx=None, *, trash: bool = True, on_item=None) -> tuple[int, list[dict]]:
    """Remove each accepted file and its sidecars under the approved policy. Journaled before each move, the
    size and mtime re-checked right before it (the token does not cover them). Returns the count
    moved and the refusals found while running. `on_item(path, state, reason)` hears each file as it
    starts ("running") and as it ends ("done" or "refused"), so a job's bar moves file by file."""
    from mediamaster.duplicates import executor
    from mediamaster.organize.apply import _remove_empty_dirs

    db = ch.db
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    moved = 0
    refused: list[dict] = []

    def tell(path: str, state: str, reason: str | None = None) -> None:
        if on_item is not None:
            on_item(path, state, reason)

    def refuse(item_path: str, path: str, reason: str) -> None:
        refused.append({"path": path, "reason": reason})
        tell(item_path, "refused", reason)

    for it in items:
        if it.reason is not None:
            refuse(it.media.path, it.media.path, it.reason)
            continue
        m = it.media
        tell(m.path, "running")
        try:
            st = os.lstat(m.path)
            if st.st_size != m.size or abs(st.st_mtime - m.mtime) >= 1e-3:
                refuse(m.path, m.path, "This file changed since the dialog opened, so it was left in place.")
                continue
            if is_locked(m.path, db) is not None or any(is_locked(sc.path, db) is not None for sc in it.sidecars):
                refuse(m.path, m.path, "Locked since the preview, so it was left in place.")
                continue
        except OSError:
            refuse(m.path, m.path, "The file is no longer there; scan again.")
            continue
        try:
            dev_src = st.st_dev
            qroot = Path(it.root.path).resolve().parent
            if trash and os.stat(qroot).st_dev != dev_src:
                refuse(m.path, m.path, "The quarantine folder is on another drive, so it was left in place.")
                continue
        except OSError:
            pass
        for mm in [m, *it.sidecars]:
            target = executor._trash_target(Path(mm.path), it.root, today) if trash else None
            j = ch.journal(mm.id, "quarantine" if trash else "delete", mm.path,
                           str(target or ""), mm.size, mm.mtime)
            try:
                if not trash:
                    executor.check_permanent(db, Path(mm.path), it.root, mm.size, mm.mtime)
                executor._dispose(Path(mm.path), it.root, trash, today, target=target)
            except (OSError, executor.Refused, executor.RemovalRefused) as exc:
                j.status, j.error = "failed", str(exc)
                db.commit()
                refuse(m.path, mm.path, f"It could not be removed ({exc}).")
                break
            j.status = "done"
            mm.gone_at = utcnow()
            mm.state_reason = "Moved to quarantine." if trash else "Deleted permanently."
            db.commit()
            if mm is m:
                moved += 1
        else:
            if ctx is not None:
                ctx.current(m.path)
            _remove_empty_dirs(ch, m.id, Path(m.path).parent, [Path(it.root.path)])
            tell(m.path, "done")
    return moved, refused


def title_for(n: int, *, trash: bool = True) -> str:
    if not trash:
        return f"Deleted {n} file{'s' if n != 1 else ''} permanently"
    return f"Moved {n} file{'s' if n != 1 else ''} to quarantine"


def refusal_words(items: list[Item]) -> list[str]:
    return [f"{Path(it.media.path).name}: {it.reason}" for it in items if it.reason]


__all__ = ["Item", "plan_items", "steps_of", "run_items", "title_for", "root_of"]
