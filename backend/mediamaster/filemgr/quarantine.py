"""The quarantine list (Phase 10 part 3, plan §8.4). Recorded items come from the journal (`quarantine`
rows still on disk in the app's quarantine folders). Files in a `.mediamaster-trash` folder with no
journal row are listed read-only, with "No record of where this came from".

The unrecorded listing walks only the `.mediamaster-trash` folders (history.trash_bases), never a
library folder: those are the app's own quarantine folders, one level under each library's parent.
"""

from __future__ import annotations

import os
from datetime import UTC, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediamaster import history
from mediamaster.models import ChangeSet, JournalOp, iso_utc
from mediamaster.settings_store import get_setting

WHY = ("duplicate", "deleted", "compressed_original")


def _kept_words(j: JournalOp, days: int, until) -> tuple[str, str | None]:
    if until is None:
        return "Protected while this change is running", None
    if days < 0:
        return "Kept until manually cleared", None
    created = j.created_at if j.created_at.tzinfo else j.created_at.replace(tzinfo=UTC)
    purge = iso_utc(max(until, created + timedelta(days=days)))
    return f"Eligible for cleanup on {purge[:10]}", purge


def _why_sql():
    """The `why` of a recorded row in SQL, the same rule as _why_of (P3-I9)."""
    from sqlalchemy import case

    kind = select(ChangeSet.kind).where(ChangeSet.batch == JournalOp.batch).limit(1).scalar_subquery()
    return case((JournalOp.unit.isnot(None), "compressed_original"), (kind == "remove", "deleted"),
                 else_="duplicate")


def list_items(db: Session, *, why: str | None = None, q: str | None = None, limit: int = 50,
               offset: int = 0, order: str | None = None, direction: str = "asc") -> dict:
    """GET /quarantine: one page of recorded items, then the unrecorded files (read-only). The filters
    (`why`, `q`) and the order are in the SQL of the recorded rows, which are paged in SQL; only the rows of
    the page are checked on disk (P3-I9). The unrecorded files are the trash folders' files that no
    recorded row names, in path order, so the page is stable."""
    from mediamaster.compress import keep_days
    from mediamaster.filemgr.listing import basename_expr

    original_days = keep_days(db)
    days = int(get_setting(db, "duplicate_trash_days") or history.ROLLBACK_DAYS)
    needle = (q or "").strip().casefold()
    base = [JournalOp.op == "quarantine", JournalOp.status.in_(("done", "kept")), JournalOp.dst != ""]
    conds = list(base)
    if needle:
        conds.append(func.lower(JournalOp.src).contains(needle, autoescape=True))
    if why:
        conds.append(_why_sql() == why)
    rec_total = int(db.scalar(select(func.count()).select_from(JournalOp).where(*conds)) or 0)
    by = {"name": func.lower(basename_expr(JournalOp.src)), "size": JournalOp.size,
          "changed": JournalOp.created_at}.get(order)
    sort = JournalOp.id.desc() if by is None else by.desc() if direction == "desc" else by
    rows = list(db.scalars(select(JournalOp).where(*conds).order_by(sort, JournalOp.id.desc())
                           .offset(max(offset, 0)).limit(limit))) if offset < rec_total else []
    batches = {cs.batch: cs for cs in db.scalars(select(ChangeSet).where(
        ChangeSet.batch.in_({j.batch for j in rows})))} if rows else {}
    items = []
    for j in rows:
        if not os.path.lexists(j.dst):  # only the rows of the page are checked on disk
            continue
        cs = batches.get(j.batch)
        w = ("compressed_original" if j.unit is not None else
             "deleted" if cs and cs.kind == "remove" else "duplicate")
        until = history.protection_deadline(j, cs)
        kept, purge = _kept_words(j, original_days if w == "compressed_original" else days, until)
        try:
            size = os.lstat(j.dst).st_size
        except OSError:
            size = j.size
        items.append({"op_id": j.id, "name": Path(j.src).name, "original_path": j.src, "quarantine_path": j.dst,
                      "size": size, "removed_at": iso_utc(j.created_at), "why": w, "purge_after": purge,
                      "kept": kept, "recorded": True, "protected_until": iso_utc(until)})
    total = rec_total
    if why in (None, ""):
        recorded_paths = set(db.scalars(select(JournalOp.dst).where(*base)))
        unrec = []
        for root in history.trash_bases(db):
            for p in _walk_trash(root):
                if p in recorded_paths:
                    continue
                if needle and needle not in Path(p).name.casefold():
                    continue
                unrec.append(p)
        def loose_key(p):
            if order == "name":
                return Path(p).name.casefold(), p
            if order == "size":
                try:
                    return os.lstat(p).st_size, p
                except OSError:
                    return -1, p
            return p

        unrec.sort(key=loose_key, reverse=direction == "desc")
        total = rec_total + len(unrec)
        room = max(limit - len(rows), 0) if offset < rec_total else limit
        un_offset = 0 if offset < rec_total else offset - rec_total
        for p in unrec[un_offset: un_offset + room]:
            try:
                size = os.lstat(p).st_size
            except OSError:
                continue
            items.append({"op_id": None, "name": Path(p).name, "original_path": None,
                          "quarantine_path": p, "size": size, "removed_at": None, "why": None,
                          "purge_after": None, "kept": "No record of where this came from",
                          "recorded": False})
    return {"items": items, "total": total, "limit": limit, "offset": offset, "recorded_total": rec_total}


def _walk_trash(base: Path):
    """Files under one `.mediamaster-trash` folder. Only quarantine folders are walked (never a
    library): `base` is the trash folder itself, from history.trash_bases."""
    if not base.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for n in filenames:
            yield os.path.join(dirpath, n)


def summary_by_why(db: Session) -> dict:
    total = db.scalar(select(func.count()).select_from(JournalOp).where(
        JournalOp.op == "quarantine", JournalOp.status.in_(("done", "kept")))) or 0
    return {"recorded": total}


CONFIRM_FIRST = "Confirm first: preview these files, then delete them."
NOT_IN_QUARANTINE = "Not in quarantine, so it was left alone."
HAS_RECORD = "This file has a record in quarantine; choose it from the quarantine list."


def force_delete(db: Session, op_ids: list[int], paths: list[str], *, preview: bool,
                 token: str | None) -> dict:
    """Force delete (right-click in Quarantine): remove the chosen quarantined files for good, now,
    after the rollback deadline. `op_ids` are recorded quarantine rows; `paths` are unrecorded files inside a
    `.mediamaster-trash` folder. Always previews first, whatever the preview mode setting: a real run
    needs the token of a preview of the same files (the confirm dialog's say-so). Every removal goes
    through the executor's single deleter, journaled first, in one `cleanup` change. A compress original
    whose compressed file is not provably in place is kept (it is the only copy)."""
    import uuid

    from mediamaster.compress.swap import _mark_purged, replacement_problem
    from mediamaster.duplicates import executor

    ids = sorted({int(i) for i in op_ids})
    rows = [j for j in history.rows_by_id(db, ids) if j.op == "quarantine" and j.status == "done"]
    compress = set(db.scalars(select(ChangeSet.batch).where(
        ChangeSet.kind == "compress", ChangeSet.batch.in_({j.batch for j in rows})))) if rows else set()

    def recheck(j: JournalOp) -> str | None:
        return replacement_problem(db, j) if j.batch in compress else None

    hold = {j.id: why for j in rows if (why := recheck(j)) is not None}
    planned = history.purge_rows(db, rows, preview=None, token=None, trigger="user", preview_title="",
                                 hold=hold, plan_only=True)
    steps: list[history.Step] = list(planned["steps"])

    bases = history.trash_bases(db)
    recorded = set(db.scalars(select(JournalOp.dst).where(
        JournalOp.op == "quarantine", JournalOp.status.in_(("done", "kept"))))) if paths else set()
    for raw in dict.fromkeys(paths):
        p = Path(raw)
        rp = executor._real_location(p) if p.is_absolute() else None
        if rp is None or not any(rp.is_relative_to(b) and rp != b for b in bases):
            why = NOT_IN_QUARANTINE
        elif raw in recorded or str(rp) in recorded:
            why = HAS_RECORD
        else:
            why = "No quarantine record. The rollback deadline cannot be verified."
        steps.append(history.Step("delete", raw, "", None, "refused", why))

    if not steps:
        raise ValueError("Choose files in quarantine to delete.")
    ok = sum(1 for s in steps if s.will == "ok")
    if preview:
        return history.preview_payload(steps, title=f"Delete {ok} {'file' if ok == 1 else 'files'} permanently")
    if token is None:
        raise history.StaleToken(CONFIRM_FIRST)
    if token != history.token_of(steps):
        raise history.StaleToken(history.STALE)

    ch = history.Change(db, uuid.uuid4().hex, "cleanup", "user")
    out = history.purge_rows(db, planned["cands"], preview=False, token=None, trigger="user", preview_title="",
                             ch=ch, after=_mark_purged(db), hold=hold, recheck=recheck, checked=True)
    done, failed, freed = out["deleted"], out["failed"], out["bytes"]
    if done:
        for base in history.trash_bases(db):
            history._remove_empty_quarantine(ch, base)
    row = ch.finish(f"Deleted {done} {'file' if done == 1 else 'files'} from quarantine permanently")
    return {"preview": False, "deleted": done, "failed": failed, "refused": len(steps) - ok, "bytes": freed,
            "change_id": row.id if row else None}
