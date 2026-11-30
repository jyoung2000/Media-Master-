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

from collections import defaultdict
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint as _fp
from mediamaster.filemgr.identity import proves
from mediamaster.models import JournalOp, Lock, MediaFile, ParsedNameRow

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


def _excluded(db: Session, uids: list[str]) -> set[str]:
    out: set[str] = set()
    for u in uids:
        if _gone_for_good(db, u):
            out.add(u)
    return out


def merge_moved(db: Session, scan_start: datetime) -> int:
    """Merge the new rows into the gone rows they prove to be. Returns the merges.

    The new rows (N) are the rows this scan created and every live row without journal history that was
    first seen at or after the earliest `last_seen_at` of a gone row (R3-I1). A file moved by hand between
    two watched folders is then merged whichever folder is scanned first: its new row may come from the
    earlier scan. The same uniqueness rule decides: one G and one N prove each other, anything else is not
    merged."""
    gs = db.scalars(select(MediaFile).where(MediaFile.gone_at.is_not(None),
                                            MediaFile.first_seen_at != scan_start)).all()
    if not gs:
        return 0
    cutoff = min((g.last_seen_at for g in gs if g.last_seen_at is not None), default=scan_start)
    with_history = select(JournalOp.uid).where(JournalOp.uid.is_not(None)).distinct()
    ns = list(db.scalars(select(MediaFile).where(MediaFile.first_seen_at == scan_start)).all())
    seen_ids = {n.id for n in ns}
    for n in db.scalars(select(MediaFile).where(MediaFile.gone_at.is_(None), MediaFile.first_seen_at >= cutoff,
                                                MediaFile.uid.not_in(with_history))).all():
        if n.id not in seen_ids:
            ns.append(n)
            seen_ids.add(n.id)
    if not ns:
        return 0
    excluded = _excluded(db, [g.uid for g in gs])
    by_size: dict[int, list[MediaFile]] = defaultdict(list)
    for g in gs:
        if g.uid not in excluded:
            by_size[g.size].append(g)
    if not by_size:
        return 0
    n_fp: dict[int, str | None] = {}

    def fp_of(n: MediaFile) -> str | None:
        if n.id not in n_fp:
            try:
                n_fp[n.id] = _fp(n.path)
            except OSError:
                n_fp[n.id] = None
        return n_fp[n.id]

    # pairs: for each N, the G rows it proves; for each G, the N rows that prove it
    n_to_g: dict[int, list[MediaFile]] = {}
    g_to_n: dict[int, list[MediaFile]] = defaultdict(list)
    for n in ns:
        cands = by_size.get(n.size)
        if not cands:
            continue
        hits = []
        for g in cands:
            same_mtime = g.mtime is not None and abs(g.mtime - n.mtime) < 1e-3
            if same_mtime or (g.fingerprint and proves(n.size, n.mtime, fp_of(n), g.size, g.mtime, g.fingerprint)):
                hits.append(g)
        if hits:
            n_to_g[n.id] = hits
            for g in hits:
                g_to_n[g.id].append(n)
    merged = 0
    for n in ns:
        hits = n_to_g.get(n.id, [])
        if len(hits) != 1:
            continue
        g = hits[0]
        if len(g_to_n[g.id]) != 1:
            continue
        _merge(db, n, g)
        merged += 1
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
    for lk in db.scalars(select(Lock).where(Lock.path == old_path)).all():
        lk.path = new_path
        lk.dev, lk.inode = g.dev, g.inode
    db.flush()
