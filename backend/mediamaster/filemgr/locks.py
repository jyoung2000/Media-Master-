"""Locks (Phase 10 part 3, plan §8.1). `is_locked(path)` is the one function every planner and
executor calls, when it plans and again when it runs. It is true when the path has a file lock, or
when any folder lock is an ancestor of it. The lookup is by exact path, so it costs the same at
50,000 files as at 50.

A lock changes no file and is not a History change, so it needs no preview (plan §8.1).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from mediamaster.models import Lock, MediaFile, utcnow


@dataclass(frozen=True)
class LockInfo:
    kind: str  # "file" or "folder"
    path: str  # the locked path (the file, or the folder that holds the path)
    by_folder: str | None  # the locking folder's name when the lock is inherited, else None


def _ancestors(path: str) -> list[str]:
    """The path itself and every folder above it, longest first (not the root)."""
    out = [path]
    cur = path
    while True:
        parent = os.path.dirname(cur)
        if parent in ("", cur, "/"):
            break
        out.append(parent)
        cur = parent
    return out


def is_locked(path: str, db: Session | None = None) -> LockInfo | None:
    """The lock that covers `path`, if any: its own file lock first, then the nearest folder lock."""
    p = str(path)
    if db is None:
        from mediamaster.db import new_session

        with new_session() as own:
            return is_locked(p, own)
    rows = {r.path: r for r in db.scalars(select(Lock).where(Lock.path.in_(_ancestors(p))))}
    if not rows:
        return None
    own = rows.get(p)
    if own is not None and own.kind == "file":
        return LockInfo(kind="file", path=p, by_folder=None)
    for anc in _ancestors(p)[1:]:
        r = rows.get(anc)
        if r is not None and r.kind == "folder":
            return LockInfo(kind="folder", path=anc, by_folder=os.path.basename(anc.rstrip("/")) or anc)
    if own is not None:  # a folder lock on the path itself
        return LockInfo(kind="folder", path=p, by_folder=None)
    return None


def set_file_lock(db: Session, path: str, locked: bool) -> None:
    """Lock or unlock one file. A locked file keeps its uid (carried by the media_file row)."""
    if not locked:
        db.execute(delete(Lock).where(Lock.path == path, Lock.kind == "file"))
        return
    if db.scalar(select(Lock.id).where(Lock.path == path)) is not None:
        return
    row = db.scalar(select(MediaFile).where(MediaFile.path == path))
    st = None
    try:
        st = os.lstat(path)
    except OSError:
        pass
    db.add(Lock(path=path, kind="file", dev=st.st_dev if st else None, inode=st.st_ino if st else None,
                uid=row.uid if row else None, created_at=utcnow()))


def set_folder_lock(db: Session, path: str, locked: bool) -> None:
    if not locked:
        db.execute(delete(Lock).where(Lock.path == path, Lock.kind == "folder"))
        return
    if db.scalar(select(Lock.id).where(Lock.path == path)) is not None:
        return
    db.add(Lock(path=path, kind="folder", created_at=utcnow()))


def locks_under(db: Session, path: str) -> list[Lock]:
    """Every lock on `path` or below it (the rename and the delete refuse when any exists)."""
    prefix = path.rstrip("/") + "/"
    return list(db.scalars(select(Lock).where(Lock.path == path)).all()) + [
        lk for lk in db.scalars(select(Lock).where(path_under(Lock.path, prefix)))
        if lk.path != path
    ]


def path_under(column, prefix: str):
    """An exact, case-sensitive "starts with" test for a path column. SQLite's LIKE reads `_` and `%` as
    wildcards and ignores case for ASCII, so a folder `a_b` would take the rows of `aXb` (P3-I1)."""
    from sqlalchemy import func

    return func.substr(column, 1, len(prefix)) == prefix


def _like(prefix: str) -> str:
    esc = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return esc + "%"
