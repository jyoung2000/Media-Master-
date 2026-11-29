"""History (Phase 8): every change the app makes, the revert window, preview tokens and
the quarantine's per-file retention.

- Every batch the app runs gets exactly one `change_set` row: created before its first
  journal row (`Change.journal`), finished after its last (`Change.finish`).
- Preview mode: an action's plan step returns `Step`s; in preview they are answered as they
  are, and the real run must present the token of the same list (`check_token`).
- The revert window: the most recent `history_keep` changes of kind sort | sort_auto |
  duplicates | undo can be reverted while they are done or partial, not reverted and not
  backfilled. The revert itself lives in organize.apply (it extends Undo).
- Quarantine retention: a quarantined file is purged only when its change is outside the
  window **and** older than `duplicate_trash_days`, through the executor's single deleter.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from mediamaster.events import bus
from mediamaster.models import ChangeSet, JournalOp, LibraryRoot, utcnow
from mediamaster.settings_store import get_setting

log = logging.getLogger(__name__)

KINDS = ("sort", "sort_auto", "duplicates", "undo", "revert", "restore", "cleanup")
REVERTIBLE_KINDS = ("sort", "sort_auto", "duplicates", "undo")
# Journal ops that move, link, copy or remove a file (not folders, not NFO files).
FILE_OPS = ("move", "copy", "hardlink", "symlink", "quarantine", "delete", "restore",
            "uncopy", "unhardlink", "unsymlink")
# File ops a revert can reverse.
REVERSIBLE_OPS = ("move", "copy", "hardlink", "symlink", "quarantine", "uncopy", "unhardlink",
                  "unsymlink")
TRASH_DIR = ".mediamaster-trash"

STALE = "Something changed since the preview; preview again"
PREVIEW_FIRST = ("Preview mode is on: preview these changes first, then apply them from the "
                 "preview.")
BACKFILLED = "Recorded before history existed"
TOO_OLD = "Too old to revert"
PERMANENT = "Deleted permanently, can't be restored"
ALREADY = "Already reverted"
NOT_KIND = "This kind of change can't be reverted"
NOTHING = "Nothing was changed"
PREVIEW_LIMIT = 1000


class StaleToken(Exception):
    """The preview token does not match the operations built now (or is missing)."""


class HistoryRefused(Exception):
    """A revert that cannot run at all (window, kind, overlap). 409 with these words."""

    def __init__(self, message: str, **extra) -> None:
        super().__init__(message)
        self.extra = extra


# --- preview steps and tokens ------------------------------------------------------------


@dataclass
class Step:
    """One operation an action would run, in the preview's words."""

    op: str  # move | copy | hardlink | symlink | quarantine | delete | restore | putback
    src: str
    dst: str
    size: int | None = None
    will: str = "ok"  # ok | refused
    reason: str | None = None

    def public(self) -> dict:
        return {"op": self.op, "src": self.src, "dst": self.dst, "size": self.size,
                "will": self.will, "reason": self.reason}


def token_of(steps: list[Step]) -> str:
    h = hashlib.sha256()
    for s in steps:
        h.update(json.dumps([s.op, s.src, s.dst, s.size, s.will], separators=(",", ":")).encode())
        h.update(b"\n")
    return h.hexdigest()


def wants_preview(db: Session, preview: bool | None) -> bool:
    """None means: follow the preview mode setting."""
    return bool(get_setting(db, "dry_run")) if preview is None else bool(preview)


def check_token(db: Session, steps: list[Step], token: str | None) -> None:
    """Before a real run: the token must match the list built now. While preview mode is on
    a token is required (the explicit say-so from the preview dialog)."""
    if token is not None:
        if token != token_of(steps):
            raise StaleToken(STALE)
    elif get_setting(db, "dry_run"):
        raise StaleToken(PREVIEW_FIRST)


def preview_payload(steps: list[Step], **extra) -> dict:
    ok = sum(1 for s in steps if s.will == "ok")
    return {"preview": True, "ops": [s.public() for s in steps[:PREVIEW_LIMIT]],
            "total_ops": len(steps), "count": ok, "refused_count": len(steps) - ok,
            "preview_token": token_of(steps), **extra}


# --- recording ------------------------------------------------------------------------------


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


WORKING = {"sort": "Sorting files", "sort_auto": "Sorting new files", "duplicates": "Removing duplicates",
           "undo": "Putting files back", "revert": "Reverting a change", "restore": "Restoring files",
           "cleanup": "Clearing old files from quarantine"}


def counts_of(rows, kind: str) -> dict:
    """Counts for one batch from its journal rows (op, status)."""
    n = dict(moved=0, copied=0, linked=0, quarantined=0, deleted=0, restored=0, put_back=0,
             folders_made=0, folders_removed=0, failed=0, refused=0)
    back = kind in ("undo", "revert", "restore")
    for op, status in rows:
        if status == "failed":
            n["failed"] += 1
            continue
        if status == "refused":
            n["refused"] += 1
            continue
        if status not in ("done", "undone", "undoing", "purged", "kept"):
            continue
        if op == "move":
            n["put_back" if back else "moved"] += 1
        elif op in ("uncopy", "unhardlink", "unsymlink"):
            n["put_back"] += 1
        elif op == "copy":
            n["copied"] += 1
        elif op in ("hardlink", "symlink"):
            n["linked"] += 1
        elif op == "quarantine":
            n["quarantined"] += 1
        elif op == "delete":
            n["deleted"] += 1
        elif op == "restore":
            n["restored"] += 1
        elif op == "mkdir":
            n["folders_made"] += 1
        elif op == "rmdir":
            n["folders_removed"] += 1
    return n


def status_of(n: dict) -> str:
    bad = n.get("failed", 0) + n.get("refused", 0)
    good = sum(v for k, v in n.items() if k not in ("failed", "refused", "folders_made", "folders_removed"))
    if bad and good:
        return "partial"
    if bad:
        return "failed"
    return "done"


def _publish(row: ChangeSet) -> None:
    bus.publish("history", {"id": row.id, "kind": row.kind, "status": row.status})


class Change:
    """Records one batch as one change_set row."""

    def __init__(self, db: Session, batch: str, kind: str, trigger: str = "user",
                 title: str | None = None) -> None:
        assert kind in KINDS, kind
        self.db, self.batch, self.kind, self.trigger, self.title = db, batch, kind, trigger, title
        self.id: int | None = None

    def ensure(self) -> int:
        if self.id is None:
            row = ChangeSet(batch=self.batch, kind=self.kind, trigger=self.trigger,
                            title=self.title or WORKING[self.kind], counts="{}", status="running",
                            created_at=utcnow())
            self.db.add(row)
            self.db.commit()
            self.id = row.id
            _publish(row)
        return self.id

    def journal(self, fid: int | None, op: str, src: str, dst: str, size: int | None = None,
                mtime: float | None = None, *, hash: str | None = None, undoes: int | None = None,
                status: str = "pending", error: str | None = None) -> JournalOp:
        """Write one journal row (committed: journaled before it runs, SPEC §13 rule 5)."""
        self.ensure()
        j = JournalOp(batch=self.batch, media_file_id=fid, op=op, src=src, dst=dst, size=size,
                      mtime=mtime, status=status, error=error, created_at=utcnow(), hash=hash,
                      undoes=undoes)
        self.db.add(j)
        self.db.commit()
        return j

    def finish(self, title: str | None = None, status: str | None = None) -> ChangeSet | None:
        if self.id is None:
            return None
        db = self.db
        rows = db.execute(select(JournalOp.op, JournalOp.status).where(JournalOp.batch == self.batch)).all()
        n = counts_of(rows, self.kind)
        row = db.get(ChangeSet, self.id)
        row.counts = json.dumps(n)
        row.status = status or status_of(n)
        row.finished_at = utcnow()
        row.title = title or self.title or default_title(db, self.batch, self.kind, n)
        db.commit()
        _publish(row)
        return row


def default_title(db: Session, batch: str, kind: str, n: dict) -> str:
    fids = set(db.scalars(select(JournalOp.media_file_id).where(
        JournalOp.batch == batch, JournalOp.status.in_(("done", "undone")),
        JournalOp.op.in_(FILE_OPS))))
    files = len([f for f in fids if f is not None]) or sum(
        n[k] for k in ("moved", "copied", "linked", "put_back", "restored", "quarantined", "deleted"))
    if kind in ("sort", "sort_auto"):
        if not files:
            return "Tried to sort files; none could be sorted"
        return f"Sorted {_plural(files, 'file', 'files')} into {_where(db, batch)}"
    if kind == "undo":
        return f"Put back {_plural(files, 'file', 'files')}"
    if kind == "restore":
        return f"Restored {_plural(files, 'file', 'files')} from quarantine"
    if kind == "cleanup":
        return f"Cleared {_plural(n['deleted'], 'file', 'files')} from quarantine"
    if kind == "duplicates":
        return f"Removed {_plural(files, 'duplicate copy', 'duplicate copies')}"
    return f"Reverted {_plural(files, 'file', 'files')}"


def _where(db: Session, batch: str) -> str:
    roots = list(db.scalars(select(LibraryRoot)))
    names = set()
    for dst in db.scalars(select(JournalOp.dst).where(
            JournalOp.batch == batch, JournalOp.status == "done",
            JournalOp.op.in_(("move", "copy", "hardlink", "symlink")))):
        best = None
        for r in roots:
            if Path(dst).is_relative_to(r.path) and (best is None or len(r.path) > len(best.path)):
                best = r
        names.add(Path(best.path).name if best else "your folders")
    return names.pop() if len(names) == 1 else "your folders"


# --- the revert window ------------------------------------------------------------------------


def keep(db: Session) -> int:
    try:
        return max(1, min(50, int(get_setting(db, "history_keep") or 10)))
    except (TypeError, ValueError):
        return 10


def window_ids(db: Session) -> set[int]:
    return set(db.scalars(select(ChangeSet.id).where(ChangeSet.kind.in_(REVERTIBLE_KINDS))
                          .order_by(ChangeSet.id.desc()).limit(keep(db))))


def _counts(cs: ChangeSet) -> dict:
    try:
        return json.loads(cs.counts or "{}")
    except ValueError:
        return {}


def is_permanent(cs: ChangeSet) -> bool:
    n = _counts(cs)
    return cs.kind == "duplicates" and n.get("deleted", 0) > 0 and n.get("quarantined", 0) == 0


def why_not(cs: ChangeSet, window: set[int]) -> str | None:
    """None when the change can be reverted now; otherwise the reason in plain words."""
    if cs.kind not in REVERTIBLE_KINDS:
        return NOT_KIND
    if cs.backfilled:
        return BACKFILLED
    if cs.reverted_at is not None:
        return ALREADY
    if is_permanent(cs):
        return PERMANENT
    if cs.status not in ("done", "partial"):
        return NOTHING
    if cs.id not in window:
        return TOO_OLD
    return None


def refusal_words(db: Session, reason: str) -> str:
    return {
        TOO_OLD: f"This change is too old to revert: you can revert your last {keep(db)} changes.",
        BACKFILLED: "This change was recorded before history existed, so it can't be reverted.",
        PERMANENT: "These files were deleted permanently, so they can't be restored.",
        ALREADY: "This change was already reverted.",
        NOT_KIND: "Reverts, restores and quarantine cleanups can't be reverted.",
        NOTHING: "This change did not change any file, so there is nothing to revert.",
    }.get(reason, reason)


def change_of(db: Session, batch: str) -> ChangeSet | None:
    return db.scalar(select(ChangeSet).where(ChangeSet.batch == batch))


def kind_of_batch(db: Session, batch: str) -> str:
    cs = change_of(db, batch)
    if cs is not None:
        return cs.kind
    return "duplicates" if batch.startswith("dup-") else "sort"


def touched(db: Session, batch: str, ops: list[JournalOp] | None = None) -> set[str]:
    """Paths of the file ops still in effect (status done) of a batch."""
    if ops is None:
        ops = list(db.scalars(select(JournalOp).where(JournalOp.batch == batch,
                                                      JournalOp.status == "done",
                                                      JournalOp.op.in_(FILE_OPS))))
    out: set[str] = set()
    for j in ops:
        if j.status == "done" and j.op in FILE_OPS:
            out.update(p for p in (j.src, j.dst) if p)
    return out


def blockers(db: Session, cs: ChangeSet, paths: set[str]) -> list[ChangeSet]:
    """Newer, un-reverted changes that touched any of these paths (newest first)."""
    out = []
    for n in db.scalars(select(ChangeSet).where(ChangeSet.id > cs.id, ChangeSet.reverted_at.is_(None),
                                                ChangeSet.kind.in_(REVERTIBLE_KINDS))
                        .order_by(ChangeSet.id.desc())):
        if touched(db, n.batch) & paths:
            out.append(n)
    return out


def chain_of(db: Session, cs: ChangeSet, paths: set[str]) -> list[ChangeSet]:
    """The change and every newer change that blocks it, directly or through another one,
    newest first ("Revert both")."""
    found = {cs.id: cs}
    todo = [(cs, paths)]
    while todo:
        c, ps = todo.pop()
        for b in blockers(db, c, ps):
            if b.id not in found:
                found[b.id] = b
                todo.append((b, touched(db, b.batch)))
    return sorted(found.values(), key=lambda c: c.id, reverse=True)


# --- serialization for the API --------------------------------------------------------------


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def change_json(cs: ChangeSet, window: set[int]) -> dict:
    wn = why_not(cs, window)
    return {"id": cs.id, "batch": cs.batch, "kind": cs.kind, "trigger": cs.trigger,
            "title": cs.title, "counts": _counts(cs), "status": cs.status,
            "created_at": _iso(cs.created_at), "finished_at": _iso(cs.finished_at),
            "reverted_at": _iso(cs.reverted_at), "reverted_by": cs.reverted_by,
            "backfilled": cs.backfilled, "revertible": wn is None, "why_not": wn,
            "permanent": is_permanent(cs),
            "revert_label": "Restore" if cs.kind == "duplicates" else "Revert"}


def list_changes(db: Session, *, kind: str | None = None, revertible: bool | None = None,
                 q: str | None = None, limit: int = 50, offset: int = 0) -> dict:
    window = window_ids(db)
    conds = []
    if kind:
        kinds = [k for k in kind.split(",") if k in KINDS]
        if "sort" in kinds:
            kinds.append("sort_auto")
        conds.append(ChangeSet.kind.in_(kinds))
    if q:
        sub = select(JournalOp.batch).where(or_(JournalOp.src.contains(q, autoescape=True),
                                                JournalOp.dst.contains(q, autoescape=True)))
        conds.append(or_(ChangeSet.batch.in_(sub), ChangeSet.title.contains(q, autoescape=True)))
    if revertible is not None:
        # The window holds at most 50 rows: decide in Python with the same rule as the rows.
        ids = [c.id for c in db.scalars(select(ChangeSet).where(ChangeSet.id.in_(window), *conds))
               if why_not(c, window) is None]
        conds.append(ChangeSet.id.in_(ids) if revertible else ChangeSet.id.not_in(ids))
    total = db.scalar(select(func.count()).select_from(ChangeSet).where(*conds)) or 0
    rows = db.scalars(select(ChangeSet).where(*conds).order_by(ChangeSet.id.desc())
                      .limit(limit).offset(offset))
    return {"items": [change_json(c, window) for c in rows], "total": total, "limit": limit,
            "offset": offset, "keep": keep(db)}


def op_json(j: JournalOp, can: bool, kind: str) -> dict:
    action = None
    if can:
        action = "Restore this file" if j.op == "quarantine" else (
            "Sort this file again" if j.undoes else "Put this file back")
    return {"id": j.id, "op": j.op, "src": j.src, "dst": j.dst, "size": j.size, "status": j.status,
            "error": j.error, "file_id": j.media_file_id, "at": _iso(j.created_at),
            "name": Path(j.src or j.dst).name, "can_revert": can, "action": action}


def change_detail(db: Session, cs: ChangeSet, limit: int = 100, offset: int = 0) -> dict:
    window = window_ids(db)
    out = change_json(cs, window)
    conds = [JournalOp.batch == cs.batch]
    total = db.scalar(select(func.count()).select_from(JournalOp).where(*conds)) or 0
    ok = out["revertible"]
    ops = db.scalars(select(JournalOp).where(*conds).order_by(JournalOp.id).limit(limit).offset(offset))
    out["ops"] = [op_json(j, ok and j.status == "done" and j.op in REVERSIBLE_OPS, cs.kind) for j in ops]
    out["ops_total"] = total
    out["ops_limit"], out["ops_offset"] = limit, offset
    return out


# --- quarantine -------------------------------------------------------------------------------


def trash_bases(db: Session) -> list[Path]:
    return sorted({Path(r.path).resolve().parent / TRASH_DIR for r in db.scalars(select(LibraryRoot))})


def quarantine_summary(db: Session) -> dict:
    files, size = db.execute(select(func.count(), func.coalesce(func.sum(JournalOp.size), 0)).where(
        JournalOp.op == "quarantine", JournalOp.status == "done")).one()
    return {"files": files or 0, "bytes": int(size or 0), "folders": [str(p) for p in trash_bases(db)],
            "keep": keep(db), "days": int(get_setting(db, "duplicate_trash_days") or 30),
            "on": bool(get_setting(db, "duplicate_trash"))}


def _purge_candidates(db: Session, now: datetime) -> list[JournalOp]:
    days = int(get_setting(db, "duplicate_trash_days") or 30)
    cutoff = now - timedelta(days=days)
    window = window_ids(db)
    out = []
    changes: dict[str, ChangeSet | None] = {}
    for j in db.scalars(select(JournalOp).where(JournalOp.op == "quarantine", JournalOp.status == "done")
                        .order_by(JournalOp.id)):
        when = j.created_at
        if when is not None and when.tzinfo is None:
            when = when.replace(tzinfo=now.tzinfo)
        if when is None or when >= cutoff:
            continue
        if j.batch not in changes:
            changes[j.batch] = change_of(db, j.batch)
        cs = changes[j.batch]
        if cs is not None and not cs.backfilled and cs.id in window:
            continue  # still revertible: never purged, however old
        out.append(j)
    return out


def purge_quarantine(db: Session, *, preview: bool | None = None, token: str | None = None,
                     now: datetime | None = None, trigger: str = "user") -> dict:
    """Quarantine cleanup (C3): per file, driven by the journal. Removal goes through the
    executor's single deleter; each removal is journaled as `delete` in one `cleanup`
    change. Empty quarantine folders are removed afterwards."""
    from mediamaster.duplicates import executor

    now = now or utcnow()
    cands = _purge_candidates(db, now)
    steps = []
    for j in cands:
        gone = not os.path.lexists(j.dst)
        steps.append(Step("delete", j.dst, "", j.size, "refused" if gone else "ok",
                          "The quarantine copy is already gone." if gone else None))
    preview = wants_preview(db, preview)
    if preview:
        return preview_payload(steps, title=f"Clear {_plural(len(cands), 'file', 'files')} from quarantine")
    check_token(db, steps, token)
    ch = Change(db, uuid.uuid4().hex, "cleanup", trigger)
    done = failed = 0
    for j, s in zip(cands, steps):
        if s.will != "ok":
            j.status, j.error = "purged", s.reason
            db.commit()
            continue
        d = ch.journal(j.media_file_id, "delete", j.dst, "", j.size, j.mtime, hash=j.hash)
        try:
            executor.purge_quarantined(j.dst)
        except (OSError, executor.RemovalRefused) as exc:
            d.status, d.error = "failed", str(exc)
            db.commit()
            failed += 1
            continue
        d.status = "done"
        j.status = "purged"
        db.commit()
        done += 1
    if ch.id is not None:
        for base in trash_bases(db):
            _remove_empty_quarantine(ch, base)
    row = ch.finish()
    if done:
        log.info("quarantine: cleared %d files", done)
    return {"preview": False, "deleted": done, "failed": failed,
            "change_id": row.id if row else None}


def _remove_empty_quarantine(ch: Change, base: Path) -> None:
    if not base.is_dir() or base.is_symlink():
        return
    for dirpath, dirs, files in os.walk(base, topdown=False):
        d = Path(dirpath)
        try:
            if any(d.iterdir()):
                continue
        except OSError:
            continue
        j = ch.journal(None, "rmdir", str(d), "")
        try:
            os.rmdir(d)
            j.status = "done"
        except OSError as exc:
            j.status, j.error = "failed", str(exc)
        ch.db.commit()
