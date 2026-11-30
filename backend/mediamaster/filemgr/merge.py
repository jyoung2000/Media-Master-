"""The scan merge (Phase 10 part 3, plan §5.1; fix pass G rules I1 and L2): a file moved outside the app, or
between two watched folders on one filesystem, keeps its row, uid, lock and history. Also the uid a new row takes
when a copy, hard link or symlink sort made its file (plan §5.2, "a copy's uid").

Fix pass G (review 5) removed the content-only merge: content alone never identifies a file. Now:

- I1 (`merge_moved`): a row this scan created (n) takes the uid of a row g of another uid with the same
  (dev, inode) only when g's own file is no longer at g's path, the file now at n's path has g's size and mtime,
  and, when g has a valid stored fingerprint, the fingerprint of n's file computed now equals it. Exactly one such g,
  and n is the only row this scan created with that inode. Other live rows with that inode (hard links whose files
  are still at their paths) do not count. Nothing is walked: one indexed lookup per created row.
- L2 (`lock_may_be_copies`): when a locked file's row is gone, every fresh live row of the scanned folder with the
  same size and the same fingerprint gets a lock of its own, with a note. A user's Unlock of such a lock is
  remembered, so no later scan adds it again.

A G whose latest step is a done quarantine or delete never takes another file's identity (a removed duplicate has
the keeper's size and fingerprint).
"""

from __future__ import annotations

import os
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint as _fp
from mediamaster.duplicates.hashing import stat_key
from mediamaster.models import JournalOp, Lock, LockDismissed, MediaFile, ParsedNameRow, utcnow

COPY_OPS = ("copy", "hardlink", "symlink")
STEP_OPS = ("move", "quarantine", "restore", "rollback", "swap_in", "aside", "delete", "movedir",
            "copy", "hardlink", "symlink", "uncopy", "unhardlink", "unsymlink")
GONE_OPS = ("quarantine", "delete")
GONE_STATUS = ("done", "kept", "purged")
MTIME_TOLERANCE = 1e-3


def copy_uids_for(db: Session, paths: list[str]) -> dict[str, str]:
    """For each path, the uid of its done copy, hard link or symlink row (the newest one)."""
    out: dict[str, str] = {}
    if not paths:
        return out
    rows = db.execute(
        select(JournalOp.dst, JournalOp.uid, JournalOp.id)
        .where(JournalOp.dst.in_(paths), JournalOp.op.in_(COPY_OPS), JournalOp.status == "done",
               JournalOp.uid.is_not(None))
        .order_by(JournalOp.id)
    ).all()
    for dst, uid, _id in rows:
        out[dst] = uid  # the newest wins
    return out


def adoptable_uid(db: Session, path: str, copy_uid: str | None) -> tuple[str | None, MediaFile | None]:
    """The uid a new row at `path` takes from its copy row, and a gone row to revive at this path
    (the only row with that uid, gone, not in quarantine or deleted; plan §5.2). (None, None): the
    row gets a new uid."""
    if copy_uid is None:
        return None, None
    holder = db.scalar(select(MediaFile).where(MediaFile.uid == copy_uid))
    if holder is None:
        return copy_uid, None
    if holder.gone_at is not None and holder.path != path and not _gone_for_good(db, holder.uid):
        return copy_uid, holder
    return None, None


def _latest_step(db: Session, uid: str) -> JournalOp | None:
    return db.scalar(
        select(JournalOp).where(JournalOp.uid == uid, JournalOp.op.in_(STEP_OPS),
                                JournalOp.status.in_(("done", "undone", "superseded", "kept", "purged")))
        .order_by(JournalOp.id.desc()).limit(1))


def gone_for_good(db: Session, uid: str | None) -> bool:
    """True when the file of this uid is in quarantine or deleted, and its latest step says so."""
    return _gone_for_good(db, uid)


def _gone_for_good(db: Session, uid: str | None) -> bool:
    if not uid:
        return False
    j = _latest_step(db, uid)
    return j is not None and j.op in GONE_OPS and j.status in GONE_STATUS


def _has_history(db: Session, uid: str) -> bool:
    return db.scalar(select(JournalOp.id).where(JournalOp.uid == uid).limit(1)) is not None


def _has_lock(db: Session, path: str) -> bool:
    return db.scalar(select(Lock.id).where(Lock.path == path).limit(1)) is not None


def _fresh(db: Session, m: MediaFile) -> bool:
    """A fresh row is live, has no journal row of its own and no lock of its own."""
    return m.gone_at is None and not _has_history(db, m.uid) and not _has_lock(db, m.path)


def _still_at(m: MediaFile) -> bool:
    """One lstat of the row's own path: is the file of this row still there?"""
    try:
        st = os.lstat(m.path)
    except OSError:
        return False
    return st.st_dev == m.dev and st.st_ino == m.inode


def fp_valid(m: MediaFile) -> bool:
    """A stored fingerprint is trusted only when its key names this row's own stat (fix pass G, R5-I2): the key is
    dev:inode:size:mtime_ns, and it must match the row's dev, inode, size and mtime. A stale one proves nothing."""
    if not m.fingerprint or not m.fingerprint_key:
        return False
    parts = m.fingerprint_key.split(":")
    if len(parts) != 4:
        return False
    try:
        dev, ino, size, mtime_ns = (int(p) for p in parts)
    except ValueError:
        return False
    return dev == m.dev and ino == m.inode and size == m.size and abs(mtime_ns / 1e9 - m.mtime) < MTIME_TOLERANCE


def fp_now(path: str) -> str | None:
    """The fingerprint of the file at `path` as it is on disk now, or None when it cannot be read."""
    try:
        return _fp(path)
    except OSError:
        return None


def _lock_note(path: str) -> str:
    return f"This may be the locked file {path}. Unlock it if it is not."


def _eligible_gone(db: Session, g: MediaFile) -> bool:
    """I1: g's file is no longer at g's own path: the row is gone, or its lstat fails, or the inode there is another.
    A gone-for-good row never takes another file's identity."""
    return (g.gone_at is not None or not _still_at(g)) and not _gone_for_good(db, g.uid)


def _merge(db: Session, n: MediaFile, g: MediaFile) -> None:
    """G takes N's place: N's children move to G, N's row goes, G takes N's path and stat, and the file lock on
    G's old path moves with the file (L3). G keeps its uid, match, lock and history."""
    old_path = g.path
    new_path = n.path
    fp = n.fingerprint or g.fingerprint
    fp_key = n.fingerprint_key if n.fingerprint else g.fingerprint_key
    watch_rule_id, unit_path, unit_kind, role = n.watch_rule_id, n.unit_path, n.unit_kind, n.role
    last_seen, n_id = n.last_seen_at, n.id
    pn = db.get(ParsedNameRow, n_id)
    if pn is not None:
        db.delete(pn)
    for child in db.scalars(select(MediaFile).where(MediaFile.parent_id == n_id)).all():
        child.parent_id = g.id
        child.parent_uid = g.uid  # the child's parent is G now, so its uid is G's (P3-M7)
    db.delete(n)
    db.flush()
    g.path = new_path
    g.dev, g.inode, g.size, g.mtime = n.dev, n.inode, n.size, n.mtime
    g.fingerprint, g.fingerprint_key = fp, fp_key
    g.watch_rule_id, g.unit_path, g.unit_kind, g.role = watch_rule_id, unit_path, unit_kind, role
    g.gone_at = None
    g.last_seen_at = last_seen
    # first_seen_at is the time the row was inserted and never changes (R2-B1)
    db.flush()
    for lk in db.scalars(select(Lock).where(Lock.path == new_path, Lock.kind == "file")).all():
        db.delete(lk)  # n is fresh (no lock of its own), so this only clears a lock that is about to be replaced
    db.flush()
    for lk in db.scalars(select(Lock).where(Lock.path == old_path, Lock.kind == "file")).all():
        lk.path = new_path  # L3: the lock goes with the uid; nothing else about it changes
        lk.dev, lk.inode = g.dev, g.inode
    db.flush()


def _pair_for(db: Session, n: MediaFile, scan_start: datetime) -> MediaFile | None:
    """I1: the one gone-or-moved row g that n's file is, or None. Each test is one indexed lookup; a fingerprint is
    read only when that lookup finds another row with a valid fingerprint."""
    if n.uid is None or not _fresh(db, n):
        return None
    proving: list[MediaFile] = []
    now_fp: str | None = None
    now_done = False
    for g in db.scalars(select(MediaFile).where(MediaFile.dev == n.dev, MediaFile.inode == n.inode,
                                                MediaFile.id != n.id, MediaFile.uid != n.uid)):
        if not _eligible_gone(db, g) or g.size != n.size or abs(g.mtime - n.mtime) >= MTIME_TOLERANCE:
            continue
        if fp_valid(g):
            if not now_done:
                now_fp, now_done = fp_now(n.path), True
            if now_fp is None or now_fp != g.fingerprint:
                continue
        proving.append(g)
    if len(proving) != 1:
        return None
    twins = db.scalar(select(func.count()).select_from(MediaFile).where(
        MediaFile.first_seen_at == scan_start, MediaFile.dev == n.dev, MediaFile.inode == n.inode))
    return proving[0] if twins == 1 else None


def merge_moved(db: Session, scan_start: datetime) -> int:
    """I1 (fix pass G): each row this scan created (first_seen_at equal to the scan's start) takes the place of the
    one row of another uid whose file it is (see `_pair_for`). Nothing is walked. Returns the merges."""
    merged = 0
    for n_id in list(db.scalars(select(MediaFile.id).where(MediaFile.first_seen_at == scan_start))):
        n = db.get(MediaFile, n_id)
        if n is None or n.gone_at is not None:
            continue
        g = _pair_for(db, n, scan_start)
        if g is not None:
            _merge(db, n, g)
            merged += 1
            db.flush()
    db.flush()
    return merged


def _dismissed(db: Session, locked_uid: str | None, copy_uid: str | None) -> bool:
    return db.scalar(select(LockDismissed.id).where(LockDismissed.locked_uid == locked_uid,
                                                   LockDismissed.copy_uid == copy_uid).limit(1)) is not None


def lock_may_be_copies(db: Session, rule_id: int) -> int:
    """L2 (fix pass G): at the end of a completed scan of the rule's folder. For each file lock whose row is gone
    (one query), every fresh live row of this folder with the same size and the same fingerprint, computed now,
    gets a lock of its own with the note. A locked row without a valid stored fingerprint proves nothing, so its
    lock adds nothing (R5-M2); a zero-byte file is never a copy of another (every empty file has the same content).
    A copy the user unlocked is remembered (LockDismissed) and is not locked again. Returns the locks added."""
    pairs = db.execute(select(Lock, MediaFile).join(MediaFile, MediaFile.path == Lock.path).where(
        Lock.kind == "file", MediaFile.gone_at.is_not(None))).all()
    added = 0
    for lk, g in pairs:
        if g.uid is None or g.size == 0 or not fp_valid(g):
            continue
        for x in db.scalars(select(MediaFile).where(
                MediaFile.size == g.size, MediaFile.gone_at.is_(None), MediaFile.watch_rule_id == rule_id,
                MediaFile.uid != g.uid).order_by(MediaFile.id)):
            if not _fresh(db, x) or _dismissed(db, g.uid, x.uid):
                continue
            now = fp_now(x.path)
            if now is None or now != g.fingerprint:
                continue
            try:
                st = os.lstat(x.path)
                x.fingerprint, x.fingerprint_key = now, stat_key(st)
            except OSError:
                continue
            db.add(Lock(path=x.path, kind="file", dev=st.st_dev, inode=st.st_ino, uid=x.uid,
                        may_be_of=g.uid, note=_lock_note(g.path), created_at=utcnow()))
            db.flush()
            added += 1
    db.flush()
    return added
