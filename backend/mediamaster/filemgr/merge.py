"""The scan merge (Phase 10 part 3, plan §5.1; fix pass G rules I1 and L2): a file moved outside the app, or
between two watched folders on one filesystem, keeps its row, uid, lock and history. Also the uid a new row takes
when a copy, hard link or symlink sort made its file (plan §5.2, "a copy's uid").

Fix pass G (review 5) removed the content-only merge: content alone never identifies a file. Now:

- I1 (`merge_moved`): a row this scan created (n) takes the uid of a row g of another uid with the same
  (dev, inode) only when g's own file is no longer at g's path, the file now at n's path has g's size and mtime,
  and, when g has a valid stored fingerprint, the fingerprint of n's file computed now equals it. Exactly one such g,
  and n is the only row this scan created with that inode. Other live rows with that inode (hard links whose files
  are still at their paths) do not count. Nothing is walked: one indexed lookup per created row.
- L2 (`lock_may_be_copies`, fix pass H: every enabled folder, at the end of every scan): when a locked file's row is gone, every fresh live row with the
  same size and the same fingerprint gets a lock of its own, with a note. A user's Unlock of such a lock is
  remembered, so no later scan adds it again.

A G whose latest step is a done quarantine or delete never takes another file's identity (a removed duplicate has
the keeper's size and fingerprint).
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint as _fp
from mediamaster.duplicates.hashing import stat_key
from mediamaster.models import JournalOp, Lock, LockDismissed, MediaFile, ParsedNameRow, WatchRule, utcnow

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


def _merge_still_valid(db: Session, n: MediaFile, g: MediaFile) -> bool:
    """Fix pass H (R5-M7): the decision made on earlier reads still holds on the rows as they are now: n is a live row
    of this scan's creation, g is still gone-or-moved with the same size and mtime, and g has not taken another
    identity meanwhile (its own file is not at its path, and it is not the same row as n)."""
    db.refresh(n)
    db.refresh(g)
    if n.gone_at is not None or g.id == n.id or g.uid == n.uid:
        return False
    if g.size != n.size or abs(g.mtime - n.mtime) >= MTIME_TOLERANCE:
        return False
    return _eligible_gone(db, g)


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


CHUNK = 500  # ids or paths per IN list (fix pass H, R6-M3)

# Fix pass H (R5-M7): two watch folders scanned in parallel both decide, on reads that may be old, that one gone row
# takes its new row. The merge pass and each merge write run under this lock, and each merge re-reads its two rows and
# checks the decision again before it writes (`_merge_still_valid`), so the second decision sees the first one.
MERGE_LOCK = threading.RLock()


def _chunks(seq: list) -> list[list]:
    return [seq[k:k + CHUNK] for k in range(0, len(seq), CHUNK)]


def _journal_fp(db: Session, uid: str) -> str | None:
    """The fingerprint the newest step of this uid recorded (every move the app makes records one)."""
    return db.scalar(select(JournalOp.fingerprint).where(
        JournalOp.uid == uid, JournalOp.op.in_(STEP_OPS), JournalOp.fingerprint.is_not(None))
        .order_by(JournalOp.id.desc()).limit(1))


def proof_fingerprint(db: Session, m: MediaFile) -> str | None:
    """Fix pass H (R6-M2): the fingerprint that proves m's identity: its row's valid stored one, else the one its
    newest journal row recorded, else None."""
    if fp_valid(m):
        return m.fingerprint
    return _journal_fp(db, m.uid) if m.uid else None


def _candidates(db: Session, rows: list[MediaFile]) -> dict[tuple, list[MediaFile]]:
    """The rows that share a (dev, inode) with one of `rows`: one query per chunk, none when no inode is known."""
    inodes = sorted({r.inode for r in rows if r.inode is not None})
    out: dict[tuple, list[MediaFile]] = {}
    for part in _chunks(inodes):
        for g in db.scalars(select(MediaFile).where(MediaFile.inode.in_(part))):
            out.setdefault((g.dev, g.inode), []).append(g)
    return out


def _pair_for(db: Session, n: MediaFile, scan_start: datetime, cands: list[MediaFile]) -> MediaFile | None:
    """I1: the one gone-or-moved row g that n's file is, or None. `cands` are the rows with n's (dev, inode). The
    fingerprint that proves g is its row's valid one or the one of its newest journal row (R6-M2). With none, g
    may still merge when it has no lock and no journal history: then only dev, inode, size and mtime prove it. A
    row with a lock or history and no fingerprint never merges (L1 still protects a locked file by inode)."""
    if n.uid is None:
        return None
    proving: list[MediaFile] = []
    now_fp: str | None = None
    now_done = False
    for g in cands:
        if g.id == n.id or g.uid == n.uid or g.size != n.size or abs(g.mtime - n.mtime) >= MTIME_TOLERANCE:
            continue
        if not _eligible_gone(db, g):
            continue
        gfp = proof_fingerprint(db, g)
        if gfp is None:
            if _has_lock(db, g.path) or _has_history(db, g.uid):
                continue
        else:
            if not now_done:
                now_fp, now_done = fp_now(n.path), True
            if now_fp is None or now_fp != gfp:
                continue
        proving.append(g)
    if len(proving) != 1 or not _fresh(db, n):
        return None
    twins = db.scalar(select(func.count()).select_from(MediaFile).where(
        MediaFile.first_seen_at == scan_start, MediaFile.dev == n.dev, MediaFile.inode == n.inode))
    return proving[0] if twins == 1 else None


def merge_moved(db: Session, scan_start: datetime) -> int:
    """I1 (see `_merge_moved`); the pass runs under MERGE_LOCK so two scans of this process cannot interleave it (R5-M7)."""
    with MERGE_LOCK:
        return _merge_moved(db, scan_start)


def _merge_moved(db: Session, scan_start: datetime) -> int:
    """I1 (fix pass G, batched in fix pass H): each row this scan created (first_seen_at equal to the scan's start)
    takes the place of the one row of another uid whose file it is (see `_pair_for`). Rows are read in chunks and
    their candidates by one inode query per chunk, so a scan of 50,000 new files costs about 200 queries here, not
    four per file. Nothing is walked. Returns the merges."""
    merged = 0
    ids = list(db.scalars(select(MediaFile.id).where(MediaFile.first_seen_at == scan_start).order_by(MediaFile.id)))
    for part in _chunks(ids):
        rows = list(db.scalars(select(MediaFile).where(MediaFile.id.in_(part)).order_by(MediaFile.id)))
        cands = _candidates(db, rows)
        for n in rows:
            if n.gone_at is not None or (n.dev, n.inode) not in cands:
                continue
            if not any(g.id != n.id for g in cands[(n.dev, n.inode)]):
                continue
            g = _pair_for(db, n, scan_start, cands[(n.dev, n.inode)])
            if g is not None and _merge_still_valid(db, n, g):
                _merge(db, n, g)
                merged += 1
                db.flush()
                # the merge changed g's identity: read the candidates again for the rows still to come
                rest = [r for r in rows if r.id > n.id and r.gone_at is None]
                cands = _candidates(db, rest) if rest else {}
    db.flush()
    return merged


def copy_back_proof(db: Session, row: MediaFile, path: str) -> tuple[str, str] | None:
    """Rule L1 (fix pass H, R6-M1): a locked row's lock follows a new inode at its path only when the content is the
    same: the fingerprint computed now equals the row's valid stored one. Size and mtime alone prove nothing. Returns
    (fingerprint, stat key) to store on the row, or None."""
    if not fp_valid(row) or db.scalar(select(Lock.id).where(Lock.path == path, Lock.kind == "file").limit(1)) is None:
        return None
    now = fp_now(path)
    if now is None or now != row.fingerprint:
        return None
    try:
        return now, stat_key(os.lstat(path))
    except OSError:
        return None


def _dismissed_set(db: Session, locked_uid: str) -> set[str]:
    return set(db.scalars(select(LockDismissed.copy_uid).where(LockDismissed.locked_uid == locked_uid)))


def lock_may_be_copies(db: Session, rule_id: int) -> int:
    """L2 under MERGE_LOCK (R5-M7: the same pass must not interleave with a merge of another scan)."""
    with MERGE_LOCK:
        return _lock_may_be_copies(db, rule_id)


def _lock_may_be_copies(db: Session, rule_id: int) -> int:
    """L2, at the end of every completed scan (fix pass H, R6-I1). Three steps:

    1. A locked row of the scanned folder without a valid stored fingerprint gets one, computed once, while its file
       is at its path (R6-M5: locks made before fix pass G carry none).
    2. For each file lock whose row is gone (one query), every fresh live row of ANY enabled watch folder with the
       same size whose fingerprint, computed now (or the one stored, when it is valid), equals the locked row's valid
       fingerprint, gets a lock of its own with a note. A copy's fingerprint computed now is stored on the copy, so a
       later scan reads it once (R6-M3). The rows are checked in one pass per lock, not one query each.
    3. Rows already holding a lock or history, and copies the user unlocked (LockDismissed), are skipped.

    A zero-byte file is never a copy of another (every empty file has the same content). Returns the locks added."""
    # 1. (R6-M5)
    for lk, m in db.execute(select(Lock, MediaFile).join(MediaFile, MediaFile.path == Lock.path).where(
            Lock.kind == "file", MediaFile.gone_at.is_(None), MediaFile.watch_rule_id == rule_id)).all():
        if m.size and not fp_valid(m) and not os.path.islink(m.path):
            try:
                st = os.lstat(m.path)
            except OSError:
                continue
            fp = fp_now(m.path) if os.path.isfile(m.path) else None
            if fp is not None:
                m.fingerprint, m.fingerprint_key = fp, stat_key(st)
    # 2.
    rules = set(db.scalars(select(WatchRule.id).where(WatchRule.enabled.is_(True)))) | {rule_id}
    pairs = db.execute(select(Lock, MediaFile).join(MediaFile, MediaFile.path == Lock.path).where(
        Lock.kind == "file", MediaFile.gone_at.is_not(None))).all()
    added = 0
    for lk, g in pairs:
        if g.uid is None or g.size == 0 or not fp_valid(g):
            continue
        cands = list(db.scalars(select(MediaFile).where(
            MediaFile.size == g.size, MediaFile.gone_at.is_(None), MediaFile.watch_rule_id.in_(rules),
            MediaFile.uid != g.uid).order_by(MediaFile.id)))
        if not cands:
            continue
        busy: set[str] = set()
        locked_paths: set[str] = set()
        for part in _chunks([c.uid for c in cands if c.uid]):
            busy |= set(db.scalars(select(JournalOp.uid).where(JournalOp.uid.in_(part)).distinct()))
        for part in _chunks([c.path for c in cands]):
            locked_paths |= set(db.scalars(select(Lock.path).where(Lock.path.in_(part))))
        dismissed = _dismissed_set(db, g.uid)
        for x in cands:
            if x.uid in busy or x.path in locked_paths or x.uid in dismissed:
                continue
            if fp_valid(x):
                now = x.fingerprint  # computed once for this stat (a valid stored one)
                try:
                    st = os.lstat(x.path)
                except OSError:
                    continue
            else:
                now = fp_now(x.path)
                try:
                    st = os.lstat(x.path)
                except OSError:
                    continue
                if now is None:
                    continue
                x.fingerprint, x.fingerprint_key = now, stat_key(st)
            if now != g.fingerprint:
                continue
            db.add(Lock(path=x.path, kind="file", dev=st.st_dev, inode=st.st_ino, uid=x.uid,
                        may_be_of=g.uid, note=_lock_note(g.path), created_at=utcnow()))
            locked_paths.add(x.path)
            db.flush()
            added += 1
    db.flush()
    return added


@dataclass(frozen=True)
class MissingLock:
    """A file lock whose own file is not at its path, as plain values (a scan keeps it after the session expires)."""
    path: str
    dev: int | None
    inode: int | None
    uid: str | None
    size: int
    fingerprint: str


def missing_locked_files(db: Session) -> list[MissingLock]:
    """Fix pass I (R7-I1): the file locks whose own file is not at the lock's path (gone, or another inode there),
    each with its row's valid fingerprint. One query, and one lstat per such lock. Empty when no file lock exists.
    A scan asks once (`_Batch` caches the answer), so a lock whose file was moved by hand to another disk is still
    known while the destination's new files are created."""
    out: list[MissingLock] = []
    for lk, m in db.execute(select(Lock, MediaFile).join(MediaFile, MediaFile.path == Lock.path).where(
            Lock.kind == "file")).all():
        if not fp_valid(m):
            continue
        try:
            st = os.lstat(lk.path)
            here = (st.st_dev, st.st_ino) == (lk.dev, lk.inode) and lk.dev is not None
        except OSError:
            here = False
        if not here:
            out.append(MissingLock(lk.path, lk.dev, lk.inode, m.uid, m.size, m.fingerprint))
    return out


def lock_new_copies(db: Session, created: list[MediaFile], missing: list[MissingLock]) -> int:
    """Fix pass I (R7-I1, rule L2 at the creation of a row): a new or changed row whose file has the size of a
    missing locked file, and whose fingerprint, computed now, equals that row's valid fingerprint, gets the lock
    "This may be the locked file ..." in the same transaction that creates it. A row on the locked file's (dev,
    inode) is left to rule L1 and to the merge. Returns the locks added."""
    if not created or not missing:
        return 0
    by_size: dict[int, list[MissingLock]] = {}
    for ml in missing:
        if ml.size:
            by_size.setdefault(ml.size, []).append(ml)
    added = 0
    for row in created:
        pairs = by_size.get(row.size or 0)
        if not pairs or row.gone_at is not None or row.uid is None or row.path is None:
            continue
        try:
            st = os.lstat(row.path)
        except OSError:
            continue
        if not os.path.isfile(row.path) or os.path.islink(row.path):
            continue
        now = None
        for ml in pairs:
            if ml.uid == row.uid or ml.path == row.path or (st.st_dev, st.st_ino) == (ml.dev, ml.inode):
                continue
            if _dismissed(db, ml.uid, row.uid):
                continue
            if now is None:
                now = fp_now(row.path)
                if now is None:
                    break
                row.fingerprint, row.fingerprint_key = now, stat_key(st)
            if now != ml.fingerprint:
                continue
            if _has_lock(db, row.path):
                break  # A replaced or revived destination can already carry its own lock.
            db.add(Lock(path=row.path, kind="file", dev=st.st_dev, inode=st.st_ino, uid=row.uid,
                        may_be_of=ml.uid, note=_lock_note(ml.path), created_at=utcnow()))
            db.flush()
            added += 1
            break
    return added


def _dismissed(db: Session, locked_uid: str | None, copy_uid: str) -> bool:
    if locked_uid is None:
        return False
    return db.scalar(select(LockDismissed.id).where(LockDismissed.locked_uid == locked_uid,
                                                   LockDismissed.copy_uid == copy_uid).limit(1)) is not None


def mark_removed_path(db: Session, path: str) -> None:
    """Fix pass I (R7-I2): a file the app removed itself (an Undo or a restore of a copy, hard link or symlink it made)
    leaves no live row at its path. The row is marked gone in the caller's transaction, the one that marks the
    journal row done, so no scan of the folder sees a live row for a file the app took away."""
    for r in db.scalars(select(MediaFile).where(MediaFile.path == path, MediaFile.gone_at.is_(None))):
        r.gone_at = utcnow()


def revive_path(db: Session, path: str, uid: str | None) -> None:
    """Fix pass I (R7-I2): a copy the app made again (a rollback) is live at its path again: the row its Undo marked
    gone comes back (the row of this uid, or any gone row at the path when the journal names no uid)."""
    q = select(MediaFile).where(MediaFile.path == path, MediaFile.gone_at.is_not(None))
    if uid:
        q = q.where(MediaFile.uid == uid)
    for r in db.scalars(q):
        r.gone_at = None
