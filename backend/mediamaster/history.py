"""History (Phase 8): every change the app makes, the revert window, preview tokens and
the quarantine's per-file retention.

- Every batch the app runs gets exactly one `change_set` row: created before its first
  journal row (`Change.journal`), finished after its last (`Change.finish`).
- Preview mode: an action's plan step returns `Step`s; in preview they are answered as they
  are, and the real run must present the token of the same list (`check_token`).
- The journal is permanent. A change has seven days of rollback from completion.
- Quarantine retention: a quarantined file is purged only when its change is outside the
  window **and** older than `duplicate_trash_days`, through the executor's single deleter.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from mediamaster.events import bus
from mediamaster.filemgr.identity import AUTO, journal_fields
from mediamaster.models import ChangeSet, JournalOp, LibraryRoot, WatchRule, iso_utc, utcnow
from mediamaster.settings_store import ROLLBACK_DAYS, get_setting, set_setting

log = logging.getLogger(__name__)

KINDS = ("sort", "sort_auto", "duplicates", "undo", "revert", "restore", "cleanup", "compress",
         "rename", "remove", "import", "settings", "locks", "connection", "external")
ROLLBACK = timedelta(days=ROLLBACK_DAYS)
WINDOW_KINDS = ("sort", "sort_auto", "duplicates", "undo", "rename", "remove", "restore",
                "import", "settings", "locks", "compress")
REVERTIBLE_KINDS = WINDOW_KINDS
PROTECTED = "Protected for seven days after the change finishes."
EXTERNAL = "Managed externally. Check Sonarr or Radarr for the current status."
# Journal ops that move, link, copy or remove a file (not folders, not NFO files).
# Phase 9: swap_in (the compressed file takes the original's name); a Restore reverses it by
# `aside` (the compressed file set aside in quarantine) and removes it last as `swap_out`.
FILE_OPS = ("move", "copy", "hardlink", "symlink", "quarantine", "delete", "restore",
            "uncopy", "unhardlink", "unsymlink", "swap_in", "swap_out", "aside")
# File ops a revert can reverse.
REVERSIBLE_OPS = ("move", "copy", "hardlink", "symlink", "quarantine", "uncopy", "unhardlink",
                  "unsymlink", "swap_in", "movedir", "setting", "match", "lock")  # restore never (plan §5.5)
TRASH_DIR = ".mediamaster-trash"

STALE = "Something changed since the preview; preview again"
PREVIEW_FIRST = ("Preview mode is on: preview these changes first, then apply them from the "
                 "preview.")
BACKFILLED = "Recorded before history existed"
TOO_OLD = "The seven-day rollback window has ended."
NOT_REVERTIBLE_RESTORE = ("Files brought back from quarantine can't be taken back as one change. To send them "
                          "to quarantine again, delete them. To put a file back where it was before, use "
                          "'Restore this name and place' on an earlier change of that file.")
PERMANENT = "Deleted permanently, can't be restored"
ALREADY = "Already reverted"
NOT_KIND = "This kind of change can't be reverted"
NOTHING = "Nothing was changed"
ORIGINALS_GONE = "The originals were cleared from quarantine, so this can't be restored"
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


def check_removal(db: Session, token: str | None, confirmed: bool) -> None:
    """A saved preference alone never authorizes a permanent deletion."""
    from mediamaster.settings_store import quarantine_enabled

    if not quarantine_enabled(db) and (not confirmed or not token):
        raise StaleToken("Quarantine is off. Review these files and confirm permanent deletion.")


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
           "cleanup": "Clearing old files from quarantine", "compress": "Compressing files",
           "rename": "Renaming files", "remove": "Moving files to quarantine", "import": "Importing a backup"}


def counts_of(rows, kind: str) -> dict:
    """Counts for one batch from its journal rows (op, status)."""
    n = dict(moved=0, copied=0, linked=0, quarantined=0, deleted=0, restored=0, put_back=0,
             folders_made=0, folders_removed=0, failed=0, refused=0, folders_renamed=0)
    if kind == "compress":
        n["compressed"] = 0  # Phase 9: done swap_in rows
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
        elif op == "movedir":
            n["folders_renamed"] += 1
        elif op in ("setting", "lock", "match", "connection", "external"):
            n[op] = n.get(op, 0) + 1
        elif op == "swap_in" and "compressed" in n:
            n["compressed"] += 1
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


def record(db: Session, kind: str, title: str, ops: list[JournalOp]) -> None:
    """Commit a database edit and its history together. File changes use Change instead."""
    if not ops:
        db.commit()
        return
    now, batch = utcnow(), uuid.uuid4().hex
    for j in ops:
        j.batch, j.status, j.created_at = batch, "done", now
    counts = counts_of(((j.op, j.status) for j in ops), kind)
    row = ChangeSet(batch=batch, kind=kind, trigger="user", title=title, status="done",
                    counts=json.dumps({k: v for k, v in counts.items() if v}),
                    created_at=now, finished_at=now)
    db.add(row)
    db.add_all(ops)
    db.commit()
    _publish(row)


def save_settings(db: Session, values: dict, title: str = "Updated settings") -> None:
    """Only called with the public settings allowlist. Never store credentials in History."""
    from mediamaster.backup.rules import setting_text

    ops = []
    for key, value in values.items():
        before = setting_text(key, get_setting(db, key))
        set_setting(db, key, value)
        db.flush()
        after = setting_text(key, get_setting(db, key))
        if before != after and key not in ("history_keep", "dry_run"):
            ops.append(JournalOp(op="setting", src=before, dst=after))
    if len(ops) == 1 and title == "Updated settings":
        label = ops[0].src.partition("\t")[0].replace("_", " ")
        title = f"Updated {label}"
        if label == "quarantine enabled":
            title = "Turned quarantine on" if get_setting(db, "quarantine_enabled") else "Turned quarantine off"
    record(db, "settings", title, ops)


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
                status: str = "pending", error: str | None = None, unit: int | None = None,
                uid: object = AUTO) -> JournalOp:
        """Write one journal row (committed: journaled before it runs, SPEC §13 rule 5).
        `unit` (Phase 9) is the compress job the row belongs to. The identity (Phase 10 part 3,
        plan §5.2) is recorded here: `uid` is given by the caller only when it is not the file
        at `src` (the compress original's `orig-` uid); otherwise it is worked out from the row
        reversed, the copy's new uid, or the media_file row at `src`. Never from `fid`."""
        self.ensure()
        if mtime is None and op in ("move", "rollback"):
            try:  # a moved file's own mtime, when the caller gave none (P3-M1, plan §5.2)
                st = os.lstat(src)
                mtime = st.st_mtime
                size = st.st_size if size is None and stat.S_ISREG(st.st_mode) else size
            except OSError:
                pass
        reversed_row = self.db.get(JournalOp, undoes) if undoes is not None else None
        ident = journal_fields(self.db, op, src, dst, undoes_row=reversed_row, uid=uid,
                               size=size, mtime=mtime, fp=None, hash_=hash)
        j = JournalOp(batch=self.batch, media_file_id=fid, op=op, src=src, dst=dst, size=size,
                      mtime=mtime, status=status, error=error, created_at=utcnow(),
                      hash=hash if hash is not None else ident["fingerprint"],
                      undoes=undoes, unit=unit, **ident)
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
    if kind == "compress":
        from mediamaster.compress.swap import run_title

        return run_title(db, batch)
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


def _utc(when: datetime) -> datetime:
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def rollback_until(cs: ChangeSet) -> datetime:
    return _utc(cs.finished_at or cs.created_at) + ROLLBACK


def protected_until(db: Session, j: JournalOp) -> datetime | None:
    """A running batch has no deadline yet. No deletion until the last step has finished."""
    return protection_deadline(j, change_of(db, j.batch))


def protection_deadline(j: JournalOp, cs: ChangeSet | None) -> datetime | None:
    if cs is not None and cs.status == "running":
        return None
    until = _utc(j.created_at) + ROLLBACK
    return max(until, rollback_until(cs)) if cs else until


def protected(db: Session, j: JournalOp, now: datetime) -> bool:
    until = protected_until(db, j)
    return until is None or until > _utc(now)


def _within(now: datetime):
    cutoff = _utc(now) - ROLLBACK
    return or_(and_(ChangeSet.finished_at.is_not(None), ChangeSet.finished_at > cutoff),
               and_(ChangeSet.finished_at.is_(None), ChangeSet.created_at > cutoff))


def past_protection(now: datetime):
    """SQL counterpart of protection_deadline for queries already joined to ChangeSet."""
    return and_(ChangeSet.status != "running", ~_within(now),
                JournalOp.created_at <= _utc(now) - ROLLBACK)


def _has_op(*conds):
    return exists().where(JournalOp.batch == ChangeSet.batch, *conds)


def _restore_only():
    return and_(ChangeSet.kind == "restore",
                _has_op(JournalOp.op.in_(("restore", "aside", "swap_out"))))


def window_ids(db: Session, now: datetime | None = None) -> set[int]:
    """For bulk callers. Individual reads and list pages need no global set of IDs."""
    return set(db.scalars(select(ChangeSet.id).where(
        ChangeSet.kind.in_(WINDOW_KINDS), _within(now or utcnow()), ~_restore_only())))


def _can_revert(now: datetime):
    # Filter before paging, including live originals and the same exceptions as why_not.
    return and_(_within(now), ChangeSet.kind.in_(WINDOW_KINDS), ~_restore_only(),
                ChangeSet.reverted_at.is_(None), ChangeSet.backfilled.is_(False),
                ChangeSet.status.in_(("done", "partial")),
                or_(ChangeSet.kind != "compress",
                    _has_op(JournalOp.op == "quarantine", JournalOp.status == "done")),
                or_(ChangeSet.kind.not_in(("duplicates", "remove")),
                    func.coalesce(func.json_extract(ChangeSet.counts, "$.deleted"), 0) == 0,
                    func.coalesce(func.json_extract(ChangeSet.counts, "$.quarantined"), 0) > 0))


def _restore_why_not(cs: ChangeSet) -> str | None:
    """A restore change: made of moves it is revertible (window rules); a restore row (a file
    brought back from quarantine) or an aside / swap_out row is not."""
    from sqlalchemy.orm import object_session

    db = object_session(cs)
    if db is None:
        return NOT_KIND
    ops = set(db.scalars(select(JournalOp.op).where(JournalOp.batch == cs.batch)))
    if ops & {"aside", "swap_out"}:
        return NOT_KIND
    if "restore" in ops:
        return NOT_REVERTIBLE_RESTORE
    return None


def _counts(cs: ChangeSet) -> dict:
    try:
        return json.loads(cs.counts or "{}")
    except ValueError:
        return {}


def is_permanent(cs: ChangeSet) -> bool:
    n = _counts(cs)
    return cs.kind in ("duplicates", "remove") and n.get("deleted", 0) > 0 and n.get("quarantined", 0) == 0


def _compress_why_not(cs: ChangeSet) -> str | None:
    """A compress change also needs at least one original still in quarantine."""
    from sqlalchemy.orm import object_session

    if cs.reverted_at is not None:
        return ALREADY
    db = object_session(cs)
    if db is None:
        return NOTHING
    statuses = set(db.scalars(select(JournalOp.status).where(JournalOp.batch == cs.batch,
                                                             JournalOp.op == "quarantine")))
    if "done" in statuses:
        return None
    if not statuses:
        return NOTHING
    if statuses & {"purged", "kept"}:
        return ORIGINALS_GONE
    return ALREADY


def why_not(cs: ChangeSet, window: set[int] | None = None, *, now: datetime | None = None,
            ops: set[tuple[str, str]] | None = None) -> str | None:
    """None when a change can be rolled back, otherwise the reason shown in History."""
    if cs.kind == "external":
        return EXTERNAL
    if cs.kind == "connection":
        return "Connection details are private. To change this connection, open Settings."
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
    if cs.kind == "restore":
        if ops is None:
            reason = _restore_why_not(cs)
            if reason:
                return reason
        else:
            names = {op for op, _ in ops}
            if names & {"aside", "swap_out"}:
                return NOT_KIND
            if "restore" in names:
                return NOT_REVERTIBLE_RESTORE
    if cs.kind == "compress":
        if ops is None:
            reason = _compress_why_not(cs)
            if reason:
                return reason
        else:
            statuses = {s for op, s in ops if op == "quarantine"}
            if "done" not in statuses:
                return NOTHING if not statuses else ORIGINALS_GONE if statuses & {"purged", "kept"} else ALREADY
    if (cs.id not in window if window is not None else rollback_until(cs) <= _utc(now or utcnow())):
        return TOO_OLD
    return None


def refusal_words(db: Session, reason: str) -> str:
    return {
        TOO_OLD: TOO_OLD,
        BACKFILLED: "This change was recorded before history existed, so it can't be reverted.",
        PERMANENT: "These files were deleted permanently, so they can't be restored.",
        ALREADY: "This change was already reverted.",
        NOT_KIND: "Reverts, restores and quarantine cleanups can't be reverted.",
        NOT_REVERTIBLE_RESTORE: NOT_REVERTIBLE_RESTORE,
        NOTHING: "This change did not change any file, so there is nothing to revert.",
        ORIGINALS_GONE: ORIGINALS_GONE,
    }.get(reason, reason)


def change_of(db: Session, batch: str) -> ChangeSet | None:
    return db.scalar(select(ChangeSet).where(ChangeSet.batch == batch))


def kind_of_batch(db: Session, batch: str) -> str:
    cs = change_of(db, batch)
    if cs is not None:
        return cs.kind
    return "duplicates" if batch.startswith("dup-") else "sort"


def guard(db: Session, cs: ChangeSet | None, ops: list[JournalOp] | None = None) -> None:
    """History's rules for reverting (part of) a change: the kind, backfilled, already reverted
    and the revert window. Raises HistoryRefused. There is no overlap refusal (plan §5.5): a
    file moved since is followed by its chain. Used by History and by the older Undo endpoints."""
    if cs is None:
        raise HistoryRefused(refusal_words(db, BACKFILLED), why_not=BACKFILLED)
    wn = why_not(cs)
    if wn is not None:
        raise HistoryRefused(refusal_words(db, wn), why_not=wn)


def mark_reverted(db: Session, batches, by: int | None) -> None:
    """A change none of whose files is still in effect is reverted (by change `by`)."""
    now = utcnow()
    for b in batches:
        cs = change_of(db, b)
        if cs is None:
            continue
        live = db.scalar(select(func.count()).select_from(JournalOp).where(
            JournalOp.batch == b, JournalOp.status == "done", JournalOp.op.in_(REVERSIBLE_OPS)))
        if not live and cs.reverted_at is None:
            cs.reverted_at, cs.reverted_by = now, by


# --- serialization for the API --------------------------------------------------------------


def _iso(d: datetime | None) -> str | None:
    return iso_utc(d)


def _counts_now(cs: ChangeSet) -> dict:
    """The change's counts; while it is still running, what is done so far, read from its rows
    (second review, B2: a compress run said 0 until it ended)."""
    if cs.status == "running":
        from sqlalchemy.orm import object_session

        db = object_session(cs)
        if db is not None:
            rows = db.execute(select(JournalOp.op, JournalOp.status).where(JournalOp.batch == cs.batch)).all()
            return counts_of(rows, cs.kind)
    return _counts(cs)


def change_json(cs: ChangeSet, window: set[int] | None = None, *, now=None, ops=None) -> dict:
    wn = why_not(cs, window, now=now, ops=ops)
    superseded = superseded_of(cs) if ops is None else any(status == "superseded" for _, status in ops)
    return {"id": cs.id, "batch": cs.batch, "kind": cs.kind, "trigger": cs.trigger,
            "title": cs.title, "counts": _counts_now(cs), "status": cs.status,
            "created_at": _iso(cs.created_at), "finished_at": _iso(cs.finished_at),
            "reverted_at": _iso(cs.reverted_at), "reverted_by": cs.reverted_by,
            "backfilled": cs.backfilled, "revertible": wn is None, "why_not": wn,
            "permanent": is_permanent(cs), "superseded": superseded,
            "rollback_until": _iso(rollback_until(cs)) if wn is None else None,
            "revert_label": "Restore" if cs.kind in ("duplicates", "compress") else "Revert"}


def list_changes(db: Session, *, kind: str | None = None, revertible: bool | None = None,
                 q: str | None = None, limit: int = 50, offset: int = 0, file: str | None = None,
                 folder: str | None = None) -> dict:
    """`file` (a uid, or several uids separated by commas: a change's files) lists every change of those
    files, oldest first, through their renames and moves (the rows carry the uid); `folder` lists the
    changes that touched a file under that folder (plan §7.4)."""
    now = utcnow()
    conds = []
    if file:
        uids = [u for u in file.split(",") if u][:200]
        conds.append(ChangeSet.batch.in_(select(JournalOp.batch).where(JournalOp.uid.in_(uids))))
    if folder:
        f = folder.rstrip("/") or "/"

        def under_f(col):
            return or_(col == f, col.startswith(f.rstrip("/") + "/", autoescape=True))

        conds.append(ChangeSet.batch.in_(select(JournalOp.batch).where(or_(under_f(JournalOp.src),
                                                                            under_f(JournalOp.dst)))))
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
        can = _can_revert(now)
        conds.append(can if revertible else ~can)
    total = db.scalar(select(func.count()).select_from(ChangeSet).where(*conds)) or 0
    rows = list(db.scalars(select(ChangeSet).where(*conds)
                          .order_by(ChangeSet.id.asc() if file else ChangeSet.id.desc())
                          .limit(limit).offset(offset)))
    # Fetch flags for the visible page in one query, including for large compression jobs.
    flags = {c.batch: set() for c in rows}
    if rows:
        for batch, op, status in db.execute(select(JournalOp.batch, JournalOp.op, JournalOp.status)
                .where(JournalOp.batch.in_(flags.keys()), or_(JournalOp.status == "superseded",
                       JournalOp.op.in_(("quarantine", "restore", "aside", "swap_out")))).distinct()):
            flags[batch].add((op, status))
    return {"items": [change_json(c, now=now, ops=flags[c.batch]) for c in rows], "total": total,
            "limit": limit, "offset": offset, "rollback_days": ROLLBACK_DAYS}


def superseded_of(cs: ChangeSet) -> bool:
    """plan §5.5: a change one of whose rows a later restore superseded (its file was restored past it)."""
    from sqlalchemy.orm import object_session

    db = object_session(cs)
    if db is None:
        return False
    return bool(db.scalar(select(func.count()).select_from(JournalOp).where(
        JournalOp.batch == cs.batch, JournalOp.status == "superseded")))


def now_at_of(db: Session, j: JournalOp) -> str | None:
    """plan §7.4: where a file step's file is now, when that differs from where the change left it. The
    chain of the file's rows gives it; None when it is where the change left it, or the chain has ended."""
    from mediamaster.restore import follow

    if j.uid is None or j.op not in follow.STEP_OPS or j.status not in ("done", "undone", "superseded"):
        return None
    place = follow.chain(db, j)
    if place.ended is not None or place.path == j.dst:
        return None
    return place.path


def op_json(j: JournalOp, can: bool, kind: str, now_at: str | None = None,
            superseded: bool | None = None) -> dict:
    action = None
    if can:
        action = "Restore this file" if (j.op == "quarantine" or kind == "compress") else (
            "Sort this file again" if j.undoes else "Put this file back")
        if j.op in ("setting", "lock", "match"):
            action = "Revert this " + j.op
    out = {"id": j.id, "op": j.op, "src": j.src, "dst": j.dst, "size": j.size, "status": j.status,
           "error": j.error, "file_id": j.media_file_id, "at": _iso(j.created_at), "uid": j.uid,
           "name": Path(j.src or j.dst).name, "can_revert": can, "action": action}
    if now_at is not None:
        out["now_at"] = now_at
    if superseded is not None:
        out["superseded"] = superseded
    return out


def change_detail(db: Session, cs: ChangeSet, limit: int = 100, offset: int = 0) -> dict:
    out = change_json(cs)
    conds = [JournalOp.batch == cs.batch]
    total = db.scalar(select(func.count()).select_from(JournalOp).where(*conds)) or 0
    ok = out["revertible"]
    ops = db.scalars(select(JournalOp).where(*conds).order_by(JournalOp.id).limit(limit).offset(offset))
    out["ops"] = [op_json(j, ok and j.status == "done" and j.op in REVERSIBLE_OPS, cs.kind,
                          now_at=now_at_of(db, j), superseded=j.status == "superseded") for j in ops]
    out["ops_total"] = total
    out["ops_limit"], out["ops_offset"] = limit, offset
    return out


# --- quarantine -------------------------------------------------------------------------------


def trash_bases(db: Session) -> list[Path]:
    """The quarantine folders: one `.mediamaster-trash` next to each library folder and each New files
    folder (a watch rule with no library, Phase 10 part 3)."""
    roots = [r.path for r in db.scalars(select(LibraryRoot))]
    roots += [w.path for w in db.scalars(select(WatchRule).where(WatchRule.library_id.is_(None)))]
    return sorted({Path(p).resolve().parent / TRASH_DIR for p in roots})


def quarantine_summary(db: Session) -> dict:
    """Aggregate only active quarantine rows, independent of the size of the archive."""
    by_kind = {False: {"files": 0, "bytes": 0}, True: {"files": 0, "bytes": 0}}
    compressed = func.coalesce(ChangeSet.kind == "compress", False)
    for kind, files, size in db.execute(select(compressed, func.count(), func.sum(JournalOp.size))
            .select_from(JournalOp).outerjoin(ChangeSet, ChangeSet.batch == JournalOp.batch)
            .where(JournalOp.op == "quarantine", JournalOp.status == "done").group_by(compressed)):
        by_kind[kind] = {"files": files, "bytes": int(size or 0)}
    return {**by_kind[False], "folders": [str(p) for p in trash_bases(db)],
            "rollback_days": ROLLBACK_DAYS, "days": int(get_setting(db, "duplicate_trash_days") or ROLLBACK_DAYS),
            "on": True, "compress": by_kind[True]}


def _purge_candidates(db: Session, now: datetime) -> list[JournalOp]:
    days = int(get_setting(db, "duplicate_trash_days") or ROLLBACK_DAYS)
    cutoff = now - timedelta(days=days)
    # Exclude active batches and compression originals before loading any journal rows.
    held = exists().where(ChangeSet.batch == JournalOp.batch, or_(
        ChangeSet.kind == "compress", ChangeSet.status == "running", _within(now)))
    return list(db.scalars(select(JournalOp).where(
        JournalOp.op == "quarantine", JournalOp.status == "done",
        JournalOp.created_at < cutoff, ~held).order_by(JournalOp.id)))


def purge_quarantine(db: Session, *, preview: bool | None = None, token: str | None = None,
                     now: datetime | None = None, trigger: str = "user", ctx=None, checked: bool = False,
                     plan_only: bool = False, ids: list[int] | None = None) -> dict:
    """Quarantine cleanup (C3): per file, driven by the journal. Removal goes through the
    executor's single deleter; each removal is journaled as `delete` in one `cleanup`
    change. Empty quarantine folders are removed afterwards. `ids`: the rows of a job's plan
    (plan §3.8); `ctx`: the job context; `checked`: the job's start has checked the token."""
    now = now or utcnow()
    cands = rows_by_id(db, ids) if ids is not None else _purge_candidates(db, now)

    def recheck(j: JournalOp) -> str | None:
        """C-M2: the window and the day limit are checked again for each row at run time (§3.8)."""
        if db.scalar(select(ChangeSet.id).where(ChangeSet.batch == j.batch, ChangeSet.kind == "compress")):
            return "Compression originals have separate retention rules."
        return _phase8_problem(db, j, now)

    return purge_rows(db, cands, preview=preview, token=token, trigger=trigger,
                      preview_title=f"Clear {_plural(len(cands), 'file', 'files')} from quarantine",
                      ctx=ctx, checked=checked, plan_only=plan_only, recheck=recheck, now=now)


def _phase8_problem(db: Session, j: JournalOp, now: datetime) -> str | None:
    """Why a Phase 8 quarantine row may not be cleared now (the rule of `_purge_candidates`), or None."""
    days = int(get_setting(db, "duplicate_trash_days") or ROLLBACK_DAYS)
    when = j.created_at
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=now.tzinfo)
    if when is None or when >= now - timedelta(days=days):
        return "not older than the day limit"
    if protected(db, j, now):
        return PROTECTED
    return None


def rows_by_id(db: Session, ids: list[int]) -> list[JournalOp]:
    """The journal rows of a job's plan, in the plan's order (ids as the plan listed them)."""
    if not ids:
        return []
    rows = {}
    for start in range(0, len(ids), 500):
        rows.update({j.id: j for j in db.scalars(select(JournalOp).where(
            JournalOp.id.in_(ids[start:start + 500])))})
    return [rows[i] for i in ids if i in rows]


def _job_items(cands: list[JournalOp]) -> list[tuple[int | None, str, int]]:
    return [(j.media_file_id, j.dst, int(j.size or 0)) for j in cands]


def start_purge_job(db: Session, plan_fn, body_fn, *, token: str | None, who: str, trigger: str,
                    title: str) -> dict:
    """A purge as a `quarantine_clear` job (plan §3.8). The plan is built and its token checked now
    (`plan_fn(db)` returns `{"steps", "cands"}`); the job's items are the rows due; its body is
    `body_fn(session, ctx, ids)`, which runs the purge again on those rows, checkpointing before each
    row, and re-checks each row when it runs (purge_rows: the copy, the replacement)."""
    from mediamaster.activity.keys import keys_for
    from mediamaster.activity.runner import runner
    from mediamaster.db import new_session

    planned = plan_fn(db)
    check_token(db, planned.get("steps", []), token)  # an automatic purge with nothing due has no plan
    cands = planned.get("cands", [])
    ids = [j.id for j in cands]
    keys = keys_for(db, [j.dst for j in cands])

    def run(ctx):
        with new_session() as sdb:
            return body_fn(sdb, ctx, ids)

    return runner.start("quarantine_clear", title, who, items=_job_items(cands), lock_keys=keys, run=run)


def start_quarantine_job(db: Session, *, token: str | None = None, now: datetime | None = None,
                         trigger: str = "user", who: str = "you") -> dict:
    """Quarantine cleanup as a job: the rows due at the plan, each one cleared when it runs."""
    now = now or utcnow()
    return start_purge_job(
        db,
        lambda d: purge_quarantine(d, plan_only=True, now=now),
        lambda d, ctx, ids: purge_quarantine(d, preview=False, trigger=trigger, now=now, ctx=ctx,
                                             checked=True, ids=ids),
        token=token, who=who, trigger=trigger,
        title=f"Clearing {len(_purge_candidates(db, now))} files from quarantine")


def _mark(ctx, j: JournalOp, state: str, reason: str | None = None) -> None:
    """The job item of a purge row (keyed by its quarantine path) follows the row's outcome."""
    if ctx is not None:
        from mediamaster.activity.runner import runner

        runner.mark_item(ctx.job_id, j.dst, state, reason)


GONE_WORDS = "The quarantine copy is already gone."


def purge_rows(db: Session, cands: list[JournalOp], *, preview: bool | None, token: str | None,
               trigger: str, preview_title: str, title=None, extra: dict | None = None,
               ch: Change | None = None, after=None, hold: dict[int, str] | None = None,
               recheck=None, ctx=None, checked: bool = False, plan_only: bool = False, now: datetime | None = None) -> dict:
    """The shared purge loop (Phase 8's cleanup, Phase 9's compress originals): per quarantine
    row, only while the file there is still the app's copy; journal `delete` in a `cleanup`
    change, then `executor.purge_quarantined`. `title(n)` names the change; `ch` joins an
    existing cleanup change (left open); `after(row)` runs after each removal. `hold` (Phase 9
    fix pass): row id → why it must stay; listed as refused in the preview and left exactly
    as it is by the run (still restorable, tried again later).

    Phase 9 second review: the checks above are only the preview's. Each removal takes
    `executor.QUARANTINE_LOCK` and, under it, reads the row again from the database (a Restore
    may have taken the file back meanwhile) and asks `recheck(row)` (the compress purge rule:
    the compressed file provably in place); a row that no longer qualifies is left as it is."""
    from mediamaster.duplicates import executor

    from mediamaster.filemgr.locks import is_locked

    now = now or utcnow()
    hold = dict(hold or {})
    batches = {c.batch: c for c in db.scalars(select(ChangeSet).where(
        ChangeSet.batch.in_({j.batch for j in cands})))} if cands else {}
    for j in cands:  # rule L1: a lock that covers the quarantined file keeps it (it stays restorable, tried again)
        until = protection_deadline(j, batches.get(j.batch))
        if until is None or until > _utc(now):
            hold[j.id] = PROTECTED
            continue
        info = is_locked(j.dst, db) if j.dst else None
        if info is not None and j.id not in hold:
            hold[j.id] = info.words
    steps = []
    backfilled = {c.batch for c in batches.values() if c.backfilled}
    for j in cands:
        if j.id in hold:
            why = hold[j.id]
        elif not os.path.lexists(j.dst):
            why = GONE_WORDS
        else:  # only while the file there is still the app's copy (size, mtime, hash)
            why = executor.quarantine_copy_problem(j.dst, j.size, j.mtime, j.hash,
                                                   full_hash_ok=j.batch in backfilled)
        steps.append(Step("delete", j.dst, "", j.size, "refused" if why else "ok", why))
    if plan_only:  # a job's plan: the rows and their steps; nothing runs and no token is asked for
        return {"steps": steps, "cands": cands}
    preview = wants_preview(db, preview)
    if preview:
        return preview_payload(steps, title=preview_title, **(extra or {}))
    if not checked:  # a job checked its token when it started (start_purge_job)
        check_token(db, steps, token)
    own = ch is None
    if own:
        ch = Change(db, uuid.uuid4().hex, "cleanup", trigger)
    done = failed = freed = 0
    for j, s in zip(cands, steps):
        if ctx is not None:
            ctx.checkpoint()  # Pause and Stop act between rows (plan §3.8)
        if s.will != "ok":
            if j.id in hold:
                _mark(ctx, j, "refused", hold[j.id])
                continue
            if s.reason == GONE_WORDS:
                j.status, j.error = "purged", s.reason
                _mark(ctx, j, "skipped", s.reason)
            else:  # something else sits at the quarantine path: reported, left alone, not retried
                ch.journal(j.media_file_id, "delete", j.dst, "", j.size, j.mtime, hash=j.hash, uid=j.uid,
                           status="refused", error=s.reason, unit=j.unit)
                j.status, j.error = "kept", s.reason
                _mark(ctx, j, "refused", s.reason)
            db.commit()
            continue
        db.commit()  # no write transaction is held while waiting for the lock
        with executor.QUARANTINE_LOCK:
            db.expire_all()  # read the row (and the job) as they are now, not as at the preview
            info = is_locked(j.dst, db) if j.dst else None
            if info is not None:  # locked since the preview: left exactly as it is
                db.commit()
                _mark(ctx, j, "refused", info.words)
                continue
            if j.status != "done" or protected(db, j, now) or (recheck is not None and recheck(j) is not None):
                db.commit()
                _mark(ctx, j, "skipped", "Restored or replaced since the preview, so it was left in place.")
                continue  # restored or no longer provably replaced meanwhile: left as it is
            d = ch.journal(j.media_file_id, "delete", j.dst, "", j.size, j.mtime, hash=j.hash, unit=j.unit,
                           uid=j.uid)
            try:
                executor.purge_quarantined(j.dst, j.size, j.mtime, j.hash,
                                           full_hash_ok=j.batch in backfilled)
            except (OSError, executor.RemovalRefused) as exc:
                d.status, d.error = "failed", str(exc)
                db.commit()
                failed += 1
                _mark(ctx, j, "failed", str(exc))
                continue
            d.status = "done"
            j.status = "purged"
            db.commit()
        done += 1
        _mark(ctx, j, "done")
        freed += j.size or 0
        if after is not None:
            after(j)
    row = None
    if own:
        if done:
            for base in trash_bases(db):
                _remove_empty_quarantine(ch, base)
        row = ch.finish(title(done) if callable(title) else title)
    if done:
        log.info("quarantine: cleared %d files", done)
    return {"preview": False, "deleted": done, "failed": failed, "bytes": freed,
            "change_id": row.id if row else ch.id}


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


# --- crash recovery ---------------------------------------------------------------------------
#
# Every step is journaled `pending` before it runs and set to `done` after (SPEC §13 rule 5);
# a reversal sets the row it reverses to `undoing` first. If the app stops between the two,
# the rows stay `pending` / `undoing` and the change stays `running`. At startup the disk
# says what really happened; each row is set to that, and the change is finished with
# recomputed counts. When the disk does not say it clearly, the row is marked failed with
# the reason and no file is touched.

NOT_RUN = "mediaMaster stopped before this step ran; nothing was changed."
BOTH = ("mediaMaster stopped during this step and a file is now at both the old and the new "
        "place, so both were left alone.")
NEITHER = ("mediaMaster stopped during this step and the file is at neither the old nor the "
           "new place, so nothing was touched.")
UNCLEAR = ("mediaMaster stopped during this step and it is not clear whether it ran, so "
           "nothing was touched.")
INTERRUPTED_TITLE = " (mediaMaster stopped partway)"


def _on(p: str | None) -> bool:
    return bool(p) and os.path.lexists(p)


def _same_size(a: str, b: str) -> bool:
    try:
        return os.stat(a).st_size == os.stat(b).st_size
    except OSError:
        return False


def _settle_pending(j: JournalOp) -> tuple[str, str | None]:
    """(status, error) for a row left `pending`, read from the disk. Changes nothing."""
    op, src, dst = j.op, j.src, j.dst
    if op == "aside" and not dst:
        return "done", None  # Phase 9: the compressed file was already gone; nothing was set aside
    if op in ("move", "movedir", "quarantine", "restore", "rollback", "swap_in", "aside"):
        at_src, at_dst = _on(src), _on(dst)
        if at_dst and not at_src:
            return "done", None
        if at_src and not at_dst:
            return "failed", NOT_RUN
        return "failed", BOTH if at_src else NEITHER
    if op in ("copy", "hardlink", "symlink"):
        if not _on(dst):
            return "failed", NOT_RUN
        if os.path.islink(dst):
            return ("done", None) if os.readlink(dst) == src else ("failed", UNCLEAR)
        if _on(src) and _same_size(src, dst):
            return "done", None
        return "failed", UNCLEAR
    if op in ("setting", "match", "lock"):  # Phase 10 part 4: done when the database shows dst (plan §6.8)
        from sqlalchemy.orm import object_session

        from mediamaster.backup import rules as R

        db = object_session(j)
        folder = j.uid is None and op == "lock"
        if db is not None and R.applied_now(db, op, src, dst, j.media_file_id, folder):
            return "done", None
        return "failed", NOT_RUN
    if op in ("delete", "unnfo", "swap_out"):  # Phase 9: swap_out removes the file set aside (src)
        return ("failed", NOT_RUN) if _on(src) else ("done", None)
    if op in ("uncopy", "unhardlink", "unsymlink"):
        return ("failed", NOT_RUN) if _on(dst) else ("done", None)
    if op == "mkdir":
        return ("done", None) if os.path.isdir(dst) else ("failed", NOT_RUN)
    if op == "rmdir":
        return ("failed", NOT_RUN) if _on(src) else ("done", None)
    if op == "nfo":
        if not _on(dst):
            return "failed", NOT_RUN
        try:
            from mediamaster.organize.nfo import MARKER

            with open(dst, encoding="utf-8", errors="replace") as fh:
                ours = MARKER in fh.read(1 << 20)
        except OSError:
            ours = False
        return ("done", None) if ours else ("failed", UNCLEAR)
    return "failed", UNCLEAR


def _follow(db: Session, j: JournalOp, kind: str) -> None:
    """Database rows follow a step that turned out to have run (best effort)."""
    from mediamaster.models import DuplicateGroup, DuplicateMember, MediaFile

    now = utcnow()
    if j.op in ("quarantine", "delete") and kind == "duplicates":
        m = db.scalar(select(MediaFile).where(MediaFile.path == j.src))
        if m is not None:
            m.gone_at, m.state_reason = now, "Deleted as a duplicate."
        for mem in db.scalars(select(DuplicateMember).where(DuplicateMember.path == j.src)):
            mem.result = "trashed" if j.op == "quarantine" else "deleted"
            g = db.get(DuplicateGroup, mem.group_id)
            if g is not None and g.status == "approved":
                g.status, g.updated_at = "stale", now
                g.reason = "mediaMaster stopped while removing these copies; check the group again."
        return
    if j.op == "delete" and kind == "cleanup":
        for q in db.scalars(select(JournalOp).where(JournalOp.op == "quarantine", JournalOp.dst == j.src,
                                                    JournalOp.status == "done")):
            q.status = "purged"
        return
    if j.op == "quarantine" and kind == "remove":  # Phase 10 part 3: a menu Delete that stopped after the move
        m = db.scalar(select(MediaFile).where(MediaFile.path == j.src))
        if m is not None and m.gone_at is None:
            m.gone_at, m.state_reason = now, "Moved to quarantine."
        return
    if j.op == "movedir":  # a folder rename: every row and lock below the old path follows it
        from mediamaster.filemgr.rename import move_rows

        move_rows(db, j.src, j.dst)
        return
    if j.op == "restore":
        m = db.scalar(select(MediaFile).where(MediaFile.path == j.dst))
        if m is not None:
            m.gone_at = None
        return
    if j.op in ("move", "rollback"):
        for m in db.scalars(select(MediaFile).where(MediaFile.path == j.src)):
            m.path = j.dst
            if m.unit_path == j.src:
                m.unit_path = j.dst
    if j.media_file_id is None or j.op not in ("move", "copy", "hardlink", "symlink"):
        return
    m = db.get(MediaFile, j.media_file_id)
    if m is None:
        return
    from mediamaster.models import PlanRow

    plan = db.scalar(select(PlanRow).where(PlanRow.media_file_id == m.id))
    main = plan is not None and j.undoes is None and j.src == plan.src
    if kind in ("sort", "sort_auto") and main:
        from mediamaster.organize.apply import _settle_sorted

        plan.status, plan.reason = "applied", None
        _settle_sorted(db, m, j.dst if j.op == "move" else None)
    elif kind in ("undo", "revert") and j.undoes is not None and plan is not None and m.path == j.dst \
            and j.dst == plan.src:
        why = "Put back by Undo; it stays here until you sort it."
        plan.status, plan.reason = "held", why
        m.state, m.state_reason = "planned", why


def _finish_case_rename(db: Session, j: JournalOp) -> bool:
    """A case-only rename stopped between its two steps (plan §8.2): the file is still at the hidden
    name, so the second step is run now (never overwriting) and the rows follow it. True if handled."""
    from mediamaster.filemgr.rename import HIDDEN_SUFFIX
    from mediamaster.models import Lock, MediaFile
    from mediamaster.organize.apply import rename_noreplace

    if j.op != "move" or j.undoes is not None or not j.src.endswith(HIDDEN_SUFFIX):
        return False
    if not _on(j.src):
        return False  # the hidden file is not there: the ordinary settling decides (a target taken is handled below)
    orig = str(Path(j.src).with_name(Path(j.src).name[1:-len(HIDDEN_SUFFIX)]))
    try:
        rename_noreplace(Path(j.src), Path(j.dst))
    except OSError as exc:
        # The second step cannot finish (its target is taken now). Prompt §F: the hidden file goes back to
        # the original name when that is free, and both rows are failed with the words (P3-I4). The rows
        # and locks still name the original, because the first step's rows are only moved on success.
        j.status, j.error = "failed", str(exc)
        if not os.path.lexists(orig):
            try:
                rename_noreplace(Path(j.src), Path(orig))
            except OSError:
                return True  # the file stays at its hidden name, and the row says where
            words = (f"The new name was taken before the rename finished, so the file was put back as "
                     f"{Path(orig).name}.")
            j.error = words
            first = db.scalars(select(JournalOp).where(JournalOp.batch == j.batch, JournalOp.op == "move",
                                                       JournalOp.dst == j.src)).first()
            if first is not None:
                first.status, first.error = "failed", words
        return True
    j.status = "done"
    for m in db.scalars(select(MediaFile).where(MediaFile.path.in_([orig, j.src]))):
        m.path = j.dst
    for lk in db.scalars(select(Lock).where(Lock.path.in_([orig, j.src]))):
        lk.path = j.dst
    return True


def _discard_copy_partial(dst: str) -> None:
    from mediamaster.duplicates.executor import discard_partial

    p = Path(dst)
    try:
        discard_partial(p.with_name(f".{p.name}.mm-partial"))
    except OSError:
        log.warning("could not remove the partial copy of %s", dst)


def recover_interrupted(db: Session) -> dict:
    """At startup: reconcile rows left `pending` / `undoing` and changes left `running`."""
    out = {"rows": 0, "undoing": 0, "changes": 0, "failed": 0}
    kinds: dict[str, str] = {}

    def kind(batch: str) -> str:
        if batch not in kinds:
            cs = change_of(db, batch)
            kinds[batch] = cs.kind if cs else ("duplicates" if batch.startswith("dup-") else "sort")
        return kinds[batch]

    for j in list(db.scalars(select(JournalOp).where(JournalOp.status == "pending").order_by(JournalOp.id))):
        if _finish_case_rename(db, j):
            out["rows"] += 1
            db.commit()
            continue
        st, err = _settle_pending(j)
        j.status, j.error = st, err
        if j.op in ("copy", "hardlink"):  # a copy cut short, or a hard link that fell back to a copy (C-M1),
            _discard_copy_partial(j.dst)  # leaves its `.<name>.mm-partial`: discarded here (plan §3.4)
        if st == "done":
            if kind(j.batch) == "restore" and j.undoes is not None:
                # R2-M5 (plan §5.5): the restore's supersede ran in the transaction that did not commit;
                # the restored row is undone and the file's newer rows superseded, as the restore does
                from mediamaster.restore.follow import _supersede

                start = db.get(JournalOp, j.undoes)
                if start is not None:
                    _supersede(db, start, j.batch)
            if j.op in ("copy", "hardlink", "symlink", "nfo") and j.undoes is None:
                try:
                    lst = os.lstat(j.dst)
                    if j.op == "nfo" or j.size is None:
                        j.size, j.mtime = lst.st_size, lst.st_mtime
                    if j.op == "hardlink" and not os.path.samefile(j.src, j.dst):
                        j.op = "copy"  # the fallback ran
                except OSError:
                    pass
            _follow(db, j, kind(j.batch))
        else:
            out["failed"] += 1
        out["rows"] += 1
        db.commit()
    for j in list(db.scalars(select(JournalOp).where(JournalOp.status == "undoing"))):
        rev = db.scalar(select(JournalOp).where(JournalOp.undoes == j.id).order_by(JournalOp.id.desc()))
        if rev is not None and rev.status in ("done", "kept"):
            j.status, j.undone_at = ("undone" if rev.status == "done" else "kept"), utcnow()
            if j.undoes is not None:  # it reversed a row: that row is in effect again
                orig = db.get(JournalOp, j.undoes)
                if orig is not None and orig.status == "undone":
                    orig.status, orig.undone_at = "done", None
                    oc = change_of(db, orig.batch)
                    if oc is not None and oc.reverted_at is not None:
                        oc.reverted_at, oc.reverted_by = None, None
        else:
            j.status = "done"  # the reversal did not run (or failed): the row is still in effect
        out["undoing"] += 1
        db.commit()
    for cs in list(db.scalars(select(ChangeSet).where(ChangeSet.status == "running"))):
        rows = db.execute(select(JournalOp.op, JournalOp.status).where(JournalOp.batch == cs.batch)).all()
        n = counts_of(rows, cs.kind)
        cs.counts = json.dumps(n)
        cs.status = status_of(n) if rows else "failed"
        cs.finished_at = utcnow()
        cs.title = default_title(db, cs.batch, cs.kind, n) + INTERRUPTED_TITLE
        if cs.kind in ("undo", "revert", "restore"):
            targets = set(db.scalars(select(JournalOp.batch).where(JournalOp.id.in_(
                select(JournalOp.undoes).where(JournalOp.batch == cs.batch, JournalOp.undoes.is_not(None))))))
            mark_reverted(db, targets - {cs.batch}, cs.id)
        db.commit()
        out["changes"] += 1
        _publish(cs)
    if any(out.values()):
        log.warning("recovered after an interrupted run: %s", out)
    return out
