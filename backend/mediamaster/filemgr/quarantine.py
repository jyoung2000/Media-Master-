"""The quarantine list (Phase 10 part 3, plan §8.4). Recorded items come from the journal (`quarantine`
rows still on disk in the app's quarantine folders). Files in a `.mediamaster-trash` folder with no
journal row are listed read-only, with "No record of where this came from".

The unrecorded listing walks only the `.mediamaster-trash` folders (history.trash_bases), never a
library folder: those are the app's own quarantine folders, one level under each library's parent.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediamaster import history
from mediamaster.models import ChangeSet, JournalOp, iso_utc
from mediamaster.settings_store import get_setting

WHY = ("duplicate", "deleted", "compressed_original")


def _why_of(db: Session, j: JournalOp, kinds: dict[str, str]) -> str:
    if j.unit is not None:
        return "compressed_original"
    kind = kinds.get(j.batch)
    if kind is None:
        cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == j.batch))
        kind = cs.kind if cs is not None else ""
        kinds[j.batch] = kind
    return "deleted" if kind == "remove" else "duplicate"


def _kept_words(db: Session, j: JournalOp, window: set[int], n_keep: int, days: int) -> tuple[str, str | None]:
    """(kept, purge_after iso). `kept` is the plain-words state of the row (plan §8.4)."""
    created = j.created_at if j.created_at is None or j.created_at.tzinfo else j.created_at.replace(tzinfo=UTC)
    purge_at = created + timedelta(days=days) if created else None
    cs = history.change_of(db, j.batch)
    if cs is not None and cs.id in window and not cs.backfilled:
        return f"Kept while it's among your last {n_keep} changes", iso_utc(purge_at)
    if purge_at is None:
        return "", None
    return f"Leaves quarantine on {purge_at.strftime('%Y-%m-%d')}", iso_utc(purge_at)


def _why_sql():
    """The `why` of a recorded row in SQL, the same rule as _why_of (P3-I9)."""
    from sqlalchemy import case

    kind = select(ChangeSet.kind).where(ChangeSet.batch == JournalOp.batch).limit(1).scalar_subquery()
    return case((JournalOp.unit.isnot(None), "compressed_original"), (kind == "remove", "deleted"),
                 else_="duplicate")


def list_items(db: Session, *, why: str | None = None, q: str | None = None, limit: int = 50,
               offset: int = 0) -> dict:
    """GET /quarantine: one page of recorded items, then the unrecorded files (read-only). The filters
    (`why`, `q`) and the order are in the SQL of the recorded rows, which are paged in SQL; only the rows of
    the page are checked on disk (P3-I9). The unrecorded files are the trash folders' files that no
    recorded row names, in path order, so the page is stable."""
    days = int(get_setting(db, "duplicate_trash_days") or 30)
    n_keep = history.keep(db)
    window = history.window_ids(db)
    needle = (q or "").strip().casefold()
    base = [JournalOp.op == "quarantine", JournalOp.status.in_(("done", "kept")), JournalOp.dst != ""]
    conds = list(base)
    if needle:
        conds.append(func.lower(JournalOp.src).contains(needle))
    if why:
        conds.append(_why_sql() == why)
    rec_total = int(db.scalar(select(func.count()).select_from(JournalOp).where(*conds)) or 0)
    rows = list(db.scalars(select(JournalOp).where(*conds).order_by(JournalOp.id.desc())
                           .offset(max(offset, 0)).limit(limit))) if offset < rec_total else []
    kinds: dict[str, str] = {}
    items = []
    for j in rows:
        if not os.path.lexists(j.dst):  # only the rows of the page are checked on disk
            continue
        w = _why_of(db, j, kinds)
        kept, purge = _kept_words(db, j, window, n_keep, days)
        try:
            size = os.lstat(j.dst).st_size
        except OSError:
            size = j.size
        items.append({"op_id": j.id, "name": Path(j.src).name, "original_path": j.src, "quarantine_path": j.dst,
                      "size": size, "removed_at": iso_utc(j.created_at), "why": w, "purge_after": purge,
                      "kept": kept, "recorded": True})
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
        unrec.sort()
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
