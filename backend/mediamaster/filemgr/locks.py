"""Locks (Phase 10 part 3, plan §8.1; fix pass G rule L1). `is_locked(path)` is the one function every planner and
executor calls, when it plans and again when it runs. It is true when:
(a) the path has a file lock, or a folder lock is an ancestor of it; or
(b) the file now at the path has the (dev, inode) stored on some file lock: a locked file moved, renamed or swapped
    by hand is still locked before any scan sees it (one lstat and one indexed lookup; skipped when no file lock exists).
The answer names the lock's own path ("Locked as {path}. Unlock it first.").

A lock changes no file and is not a History change, so it needs no preview (plan §8.1).
"""

from __future__ import annotations

import os
import stat as stat_mod
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint
from mediamaster.duplicates.hashing import stat_key
from mediamaster.models import Lock, LockDismissed, MediaFile, utcnow


@dataclass(frozen=True)
class LockInfo:
    kind: str  # "file" or "folder"
    path: str  # the locked path (the file, or the folder that holds the path)
    by_folder: str | None  # the locking folder's name when the lock is inherited, else None
    note: str | None = None  # the lock's note (a "may be the locked file" lock says so, rule L2)

    @property
    def words(self) -> str:
        return f"Locked as {self.path}. Unlock it first."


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


def file_locks_exist(db: Session) -> bool:
    """True when any file lock exists (one query). A loop over many paths asks once and passes the answer on."""
    return db.scalar(select(Lock.id).where(Lock.kind == "file").limit(1)) is not None


def is_locked(path: str, db: Session | None = None, *, file_locks: bool | None = None) -> LockInfo | None:
    """The lock that covers `path`, if any: its own file lock first, then the nearest folder lock. `file_locks` (fix
    pass H, R6-M3): the caller's `file_locks_exist(db)` answer, for a loop; None asks the database."""
    p = str(path)
    if db is None:
        from mediamaster.db import new_session

        with new_session() as own:
            return is_locked(p, own, file_locks=file_locks)
    rows = {r.path: r for r in db.scalars(select(Lock).where(Lock.path.in_(_ancestors(p))))}
    own = rows.get(p)
    if own is not None and own.kind == "file":
        return LockInfo(kind="file", path=p, by_folder=None, note=own.note)
    for anc in _ancestors(p)[1:]:
        r = rows.get(anc)
        if r is not None and r.kind == "folder":
            return LockInfo(kind="folder", path=anc, by_folder=os.path.basename(anc.rstrip("/")) or anc)
    if own is not None:  # a folder lock on the path itself
        return LockInfo(kind="folder", path=p, by_folder=None)
    by_inode = _lock_by_inode(db, p, file_locks)  # rule L1 (b): the file now at this path is a locked file
    if by_inode is not None:
        return LockInfo(kind="file", path=by_inode.path, by_folder=None, note=by_inode.note)
    return None


class LockSnapshot:
    """Every lock, read once, for a planning loop over thousands of paths (a sort preview of a whole
    library). Same answers as `is_locked`. A run still asks `is_locked` live for each file before it
    touches it, so a lock placed after the snapshot is never missed by a real change."""

    def __init__(self, db: Session) -> None:
        rows = list(db.scalars(select(Lock)))
        self._by_path = {r.path: r for r in rows}
        self._by_inode = {}
        for r in sorted(rows, key=lambda r: r.id):
            if r.kind == "file" and r.dev is not None and r.inode is not None:
                self._by_inode.setdefault((r.dev, r.inode), r)

    def __bool__(self) -> bool:
        return bool(self._by_path)

    def check_folder(self, path: str) -> str | None:
        for ancestor in _ancestors(path):
            lock = self._by_path.get(ancestor)
            if lock and lock.kind == "folder":
                return ancestor
        return None

    def check(self, path: str) -> LockInfo | None:
        if not self._by_path:
            return None
        p = str(path)
        anc = _ancestors(p)
        own = self._by_path.get(p)
        if own is not None and own.kind == "file":
            return LockInfo(kind="file", path=p, by_folder=None, note=own.note)
        for a in anc[1:]:
            r = self._by_path.get(a)
            if r is not None and r.kind == "folder":
                return LockInfo(kind="folder", path=a, by_folder=os.path.basename(a.rstrip("/")) or a)
        if own is not None:
            return LockInfo(kind="folder", path=p, by_folder=None)
        if self._by_inode:
            try:
                st = os.lstat(p)
            except OSError:
                return None
            r = self._by_inode.get((st.st_dev, st.st_ino))
            if r is not None:
                return LockInfo(kind="file", path=r.path, by_folder=None, note=r.note)
        return None


def _lock_by_inode(db: Session, path: str, file_locks: bool | None = None) -> Lock | None:
    """The file lock whose stored (dev, inode) is the file now at `path` (one lstat, one indexed lookup)."""
    if file_locks is False or (file_locks is None and not file_locks_exist(db)):
        return None
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return db.scalar(select(Lock).where(Lock.kind == "file", Lock.dev == st.st_dev, Lock.inode == st.st_ino)
                     .order_by(Lock.id).limit(1))


def _file_stat(path: str):
    try:
        return os.lstat(path)
    except OSError:
        return None


def _fingerprint_of(path: str, st):
    """The fingerprint of a regular file with its key (fix pass G: a locked row always has a valid one, so rule L2 can
    find a copy of it on another filesystem), or (None, None)."""
    if st is None or not os.path.isfile(path) or os.path.islink(path):
        return None, None
    try:
        return fingerprint(path), stat_key(st)
    except OSError:
        return None, None


def set_file_lock(db: Session, path: str, locked: bool) -> list[str]:
    """Lock or unlock one file. A locked file keeps its uid (carried by the media_file row). Unlocking a "may be the
    locked file" lock (rule L2) remembers the pair, so no scan adds that copy again.

    Unlock (fix pass H, R6-I3) removes every file lock that makes `is_locked(path)` answer for this file: the lock on
    its path and the lock whose stored (dev, inode) is the file now at the path (rule L1, a file moved by hand). It
    returns the paths of the locks it removed, so the answer can name them. A lock found by inode whose own path still
    holds a file is kept and re-pointed to that file (fix pass I, R7-M2): its path stays locked."""
    if not locked:
        found = {lk.id: lk for lk in db.scalars(select(Lock).where(Lock.path == path, Lock.kind == "file")).all()}
        st = _file_stat(path)
        if st is not None:
            for lk in db.scalars(select(Lock).where(Lock.kind == "file", Lock.dev == st.st_dev,
                                                    Lock.inode == st.st_ino)).all():
                if lk.path != path and _file_stat(lk.path) is not None:
                    # fix pass I (R7-M2): the lock's own path still holds a file (another one, the file of this
                    # unlock was moved away from it): that path stays locked, re-pointed to the file there
                    here = _file_stat(lk.path)
                    lk.dev, lk.inode = here.st_dev, here.st_ino
                    continue
                found.setdefault(lk.id, lk)
        for lk in found.values():
            if lk.may_be_of and lk.uid and not _dismissed(db, lk.may_be_of, lk.uid):
                db.add(LockDismissed(locked_uid=lk.may_be_of, copy_uid=lk.uid, created_at=utcnow()))
        removed = sorted(lk.path for lk in found.values())
        if found:
            db.execute(delete(Lock).where(Lock.id.in_(list(found))))
        return removed
    if db.scalar(select(Lock.id).where(Lock.path == path)) is not None:
        return []
    row = db.scalar(select(MediaFile).where(MediaFile.path == path))
    st = _file_stat(path)
    db.add(Lock(path=path, kind="file", dev=st.st_dev if st else None, inode=st.st_ino if st else None,
                uid=row.uid if row else None, created_at=utcnow()))
    if row is not None and st is not None:
        fp, key = _fingerprint_of(path, st)
        if fp is not None:
            row.fingerprint, row.fingerprint_key = fp, key
    return []


def set_folder_lock(db: Session, path: str, locked: bool) -> None:
    if not locked:
        db.execute(delete(Lock).where(Lock.path == path, Lock.kind == "folder"))
        return
    if db.scalar(select(Lock.id).where(Lock.path == path)) is not None:
        return
    db.add(Lock(path=path, kind="folder", created_at=utcnow()))


def _dismissed(db: Session, locked_uid: str, copy_uid: str) -> bool:
    return db.scalar(select(LockDismissed.id).where(LockDismissed.locked_uid == locked_uid,
                                                   LockDismissed.copy_uid == copy_uid).limit(1)) is not None


def refresh_lock_inode(db: Session, path: str, dev: int, inode: int) -> None:
    """A scan found the locked path with a new inode and the same size and mtime (a copy-back by another tool):
    the lock is kept on the path and follows the file's new identity (rule L1)."""
    for lk in db.scalars(select(Lock).where(Lock.path == path, Lock.kind == "file")).all():
        lk.dev, lk.inode = dev, inode


def locks_under(db: Session, path: str) -> list[Lock]:
    """Every lock on `path` or below it (the rename and the delete refuse when any exists)."""
    prefix = path.rstrip("/") + "/"
    return list(db.scalars(select(Lock).where(Lock.path == path)).all()) + [
        lk for lk in db.scalars(select(Lock).where(path_under(Lock.path, prefix)))
        if lk.path != path
    ]


def locked_inside_by_inode(db: Session, folder: str) -> Lock | None:
    """Fix pass H (R6-M4, rule L1 (b)): a file lock whose file (by dev and inode) is now inside `folder` while its
    stored path is not (a file moved in by hand, before any scan). `locks_under` misses it. Only the folder itself is
    read, and only when a file lock lies outside it: one stat per entry, so a folder without such a lock costs one
    query. Returns the lock, or None."""
    prefix = folder.rstrip("/") + "/"
    outside = {(lk.dev, lk.inode): lk for lk in db.scalars(select(Lock).where(
        Lock.kind == "file", Lock.dev.is_not(None), Lock.inode.is_not(None),
        ~path_under(Lock.path, prefix), Lock.path != folder))}
    if not outside:
        return None
    stack = [folder]
    while stack:
        here = stack.pop()
        try:
            with os.scandir(here) as entries:
                for e in entries:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat_mod.S_ISDIR(st.st_mode):
                        stack.append(e.path)
                    elif (st.st_dev, st.st_ino) in outside:
                        return outside[(st.st_dev, st.st_ino)]
        except OSError:
            continue
    return None


def path_under(column, prefix: str):
    """An exact, case-sensitive "starts with" test for a path column. SQLite's LIKE reads `_` and `%` as
    wildcards and ignores case for ASCII, so a folder `a_b` would take the rows of `aXb` (P3-I1)."""
    from sqlalchemy import func

    # SQLite's binary path index can answer a whole subtree as one range.
    # "0" immediately follows "/" and excludes siblings such as /TV2.
    if prefix.endswith("/"):
        return (column >= prefix) & (column < prefix[:-1] + "0")
    return func.substr(column, 1, len(prefix)) == prefix


def _like(prefix: str) -> str:
    esc = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return esc + "%"
