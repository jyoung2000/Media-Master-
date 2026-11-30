"""The scan merge (Phase 10 part 3, plan §5.1): a file moved outside the app, or between two watched
folders, keeps its row, uid, lock and history. Also the uid a new row takes when a copy, hard link
or symlink sort made its file (plan §5.2, "a copy's uid").

Nothing is walked here. The candidates are the rows this scan created (N: first_seen_at equal to
the scan's start) and the rows marked gone (G). N and G are one file only when the proof holds
(equal size, and equal mtime or equal fingerprint) and the key is unique: exactly one G and exactly
one N carry it. A G whose latest step is a done quarantine or delete never takes another file's
identity (a removed duplicate has the keeper's size and fingerprint).
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint as _fp
from mediamaster.duplicates.hashing import stat_key
from mediamaster.models import JournalOp, Lock, MediaFile, ParsedNameRow, WatchRule, utcnow

COPY_OPS = ("copy", "hardlink", "symlink")
STEP_OPS = ("move", "quarantine", "restore", "rollback", "swap_in", "aside", "delete", "movedir",
            "copy", "hardlink", "symlink", "uncopy", "unhardlink", "unsymlink")
GONE_OPS = ("quarantine", "delete")
GONE_STATUS = ("done", "kept", "purged")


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
    """Fix pass F: a fresh row is live, has no journal row of its own and no lock of its own."""
    return m.gone_at is None and not _has_history(db, m.uid) and not _has_lock(db, m.path)


def _still_at(m: MediaFile) -> bool:
    """One lstat of the row's own path: is the file of this row still there?"""
    try:
        st = os.lstat(m.path)
    except OSError:
        return False
    return st.st_dev == m.dev and st.st_ino == m.inode


def _fp_same(a: MediaFile, b: MediaFile) -> bool:
    """Equal fingerprints when both rows have one; a missing fingerprint proves nothing either way."""
    if a.fingerprint and b.fingerprint:
        return a.fingerprint == b.fingerprint
    return True


def _same_file(a: MediaFile, b: MediaFile) -> bool:
    """Rule 1A's content test: the same size, and the same mtime or the same fingerprint (§5.3 step 2). An inode
    reused after a delete, with other bytes, has another mtime and fingerprint, so it never proves anything."""
    if a.size != b.size or not _fp_same(a, b):
        return False
    if abs(a.mtime - b.mtime) < 1e-3:
        return True
    return bool(a.fingerprint and b.fingerprint)


def _identity_rows(db: Session, m: MediaFile) -> list[MediaFile]:
    """Every other row of another uid with the same dev, inode and size (index ix_media_file_dev_inode)."""
    return list(db.scalars(select(MediaFile).where(
        MediaFile.dev == m.dev, MediaFile.inode == m.inode, MediaFile.size == m.size,
        MediaFile.id != m.id, MediaFile.uid != m.uid)))


def _eligible_gone(db: Session, g: MediaFile) -> bool:
    """A row whose file is no longer at its path: gone, or live but its file has left it (a scan that
    does not walk the row's folder cannot mark it gone). Gone for good never takes another file's identity."""
    return (g.gone_at is not None or not _still_at(g)) and not _gone_for_good(db, g.uid)


def _pair_ok(db: Session, n: MediaFile, g: MediaFile) -> bool:
    """Rule 1A (review 4 fix pass F): n and g prove each other only when each is the other's only partner.
    n is a fresh row with another uid; g is a row whose file has left its place. Hard links with two
    partners on either side are never merged."""
    if n.uid == g.uid or not _fresh(db, n) or not _eligible_gone(db, g) or not _same_file(n, g):
        return False
    ns = [m for m in _identity_rows(db, g) if _same_file(m, g) and _fresh(db, m)]
    gs = [x for x in _identity_rows(db, n) if _same_file(x, n) and _eligible_gone(db, x)]
    if len(ns) == 1 and ns[0].id == n.id and len(gs) == 1 and gs[0].id == g.id:
        _merge(db, n, g)
        return True
    return False


def merge_moved(db: Session, scan_start: datetime, gone_ids: list[int] | tuple[int, ...] = ()) -> int:
    """Rule 1A (plan §5.1, review 4 fix pass F): the same inode, at any time and in any scan order. Each row
    this scan created (first_seen_at equal to the scan's start) and each row it marked gone is tried against
    the rows with the same dev, inode and size. A pair is merged only when it is the only pair on both sides.
    first_seen_at and last_seen_at play no part. Returns the merges."""
    merged = 0
    created = list(db.scalars(select(MediaFile.id).where(MediaFile.first_seen_at == scan_start)))
    for n_id in created:
        n = db.get(MediaFile, n_id)
        if n is None or n.gone_at is not None:
            continue
        for g in _identity_rows(db, n):
            if _pair_ok(db, n, g):
                merged += 1
                break
    for g_id in gone_ids:
        g = db.get(MediaFile, g_id)
        if g is None or g.gone_at is None:
            continue
        for n in _identity_rows(db, g):
            if n.gone_at is None and _pair_ok(db, n, g):
                merged += 1
                break
        db.flush()
    db.flush()
    return merged


def _merge(db: Session, n: MediaFile, g: MediaFile) -> None:
    """G takes N's place: N's children move to G, N's row goes, G takes N's path and stat, and the
    lock on G's old path moves with the file. G keeps its uid, match, lock and history."""
    old_path = g.path
    new_path = n.path
    fp = n.fingerprint or g.fingerprint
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
    g.fingerprint = fp
    g.watch_rule_id, g.unit_path, g.unit_kind, g.role = watch_rule_id, unit_path, unit_kind, role
    g.gone_at = None
    g.last_seen_at = last_seen
    # first_seen_at is the time the row was inserted and never changes (R2-B1): a merged row is proven to
    # be the same identity it had before, so it is never a restore candidate for another uid (§5.3 step 3)
    db.flush()
    for lk in db.scalars(select(Lock).where(Lock.path == new_path)).all():
        db.delete(lk)  # n is fresh (no lock of its own), so this only clears a lock that is about to be replaced
    db.flush()
    for lk in db.scalars(select(Lock).where(Lock.path == old_path)).all():
        lk.path = new_path
        lk.dev, lk.inode = g.dev, g.inode
    db.flush()


FP_BUDGET = 20  # fix pass F: missing fingerprints computed per scan by the weak proof; the rest wait for the next scan
WEAK_DAYS = 30  # fix pass F: only gone rows from the last 30 days are merge candidates


def _ts(d: datetime) -> float:
    return (d if d.tzinfo else d.replace(tzinfo=UTC)).timestamp()


def _lock_note(path: str) -> str:
    return f"This may be the locked file {path}. Unlock it if it is not."


def _weak_sets(db: Session, g: MediaFile, budget: list[int]) -> tuple[list[MediaFile], list[MediaFile]] | None:
    """Rule 1B's two sets. G: the gone rows with the same content as g, g included (a gone row without a
    stored fingerprint counts as the same content, since it cannot be shown to differ). C: the live rows of
    another uid with the same content (fresh or not). A live row without a fingerprint gets one computed here
    while the budget lasts; None when a fingerprint is needed and the budget is spent (decided next scan)."""
    gone_same = db.scalars(select(MediaFile).where(MediaFile.size == g.size, MediaFile.gone_at.is_not(None),
                                                   MediaFile.uid != g.uid)).all()
    G = [g] + [x for x in gone_same if _fp_same(x, g)]
    C: list[MediaFile] = []
    for x in db.scalars(select(MediaFile).where(MediaFile.size == g.size, MediaFile.gone_at.is_(None),
                                                MediaFile.uid != g.uid)).all():
        if g.fingerprint:
            if x.fingerprint is None:
                if budget[0] <= 0:
                    return None
                budget[0] -= 1
                try:
                    x.fingerprint = _fp(x.path)
                    x.fingerprint_key = stat_key(os.stat(x.path)) if x.fingerprint else None
                except OSError:
                    x.fingerprint = None
                if x.fingerprint is None:
                    return None  # unreadable: nothing can be shown either way
                db.flush()
            if x.fingerprint != g.fingerprint:
                continue
        C.append(x)
    return G, C


def _lock_fresh(db: Session, rows: list[MediaFile], g: MediaFile) -> int:
    """A locked file never becomes unlocked because it cannot be told apart: every fresh row that may be it
    gets a lock of its own, with the note the UI shows. Idempotent."""
    n = 0
    for x in rows:
        if not _fresh(db, x):
            continue
        st = None
        try:
            st = os.lstat(x.path)
        except OSError:
            pass
        db.add(Lock(path=x.path, kind="file", dev=st.st_dev if st else None, inode=st.st_ino if st else None,
                    uid=x.uid, note=_lock_note(g.path), created_at=utcnow()))
        n += 1
    db.flush()
    return n


def merge_weak(db: Session, now: datetime | None = None) -> int:
    """Rule 1B (review 4 fix pass F): the same content, a weak proof. For each gone row g of the last 30
    days that is not merged or purged: when the whole library has been scanned since g went gone (every
    enabled watch folder's last *started* scan is at or after g.gone_at), G is exactly {g}, C is exactly one
    row and that row is fresh, g takes that row's place. Zero-byte files never merge this way. Nothing is
    merged while a watch folder is switched off (it may hold the file, review 4 R4-I3). A locked g whose
    file may be one of several copies locks every fresh copy, and the merge waits for that lock to be
    removed. Returns the merges."""
    now = now or datetime.now(UTC)
    rules = list(db.scalars(select(WatchRule)))
    enabled = [r for r in rules if r.enabled]
    stamps = [r.last_scan_started_at for r in enabled]
    whole = None
    if enabled and not any(not r.enabled for r in rules) and all(t is not None for t in stamps):
        whole = min(_ts(t) for t in stamps)
    cutoff = now - timedelta(days=WEAK_DAYS)
    ids = [x.id for x in db.scalars(select(MediaFile).where(
        MediaFile.gone_at.is_not(None), MediaFile.gone_at >= cutoff, MediaFile.size > 0).order_by(MediaFile.id))]
    budget = [FP_BUDGET]
    merged = 0
    for g_id in ids:
        g = db.get(MediaFile, g_id)
        if g is None or g.gone_at is None or _gone_for_good(db, g.uid):
            continue
        locked = db.scalar(select(Lock.id).where(Lock.path == g.path, Lock.kind == "file")) is not None
        scanned = whole is not None and _ts(g.gone_at) <= whole
        if not scanned and not locked:
            continue
        sets = _weak_sets(db, g, budget)
        if sets is None:
            if locked:  # undecided for now: every same-size live row may be the file, so each gets a lock
                rows = [x for x in db.scalars(select(MediaFile).where(
                    MediaFile.size == g.size, MediaFile.gone_at.is_(None), MediaFile.uid != g.uid)).all()]
                _lock_fresh(db, rows, g)
            continue
        G, C = sets
        # the merge needs a positive proof as well (§5.3 step 2: the same mtime, or the same fingerprint): a gone row
        # without a stored fingerprint and a live row of the same size are not enough by size alone
        if scanned and len(G) == 1 and len(C) == 1 and _fresh(db, C[0]) and _same_file(C[0], g):
            _merge(db, C[0], g)
            merged += 1
            continue
        if locked and (len(C) >= 2 or len(G) >= 2 or any(not _fresh(db, x) for x in C)):
            _lock_fresh(db, C, g)
    db.flush()
    return merged
