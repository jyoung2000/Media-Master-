"""The one selection resolver (Phase 10 part 3, plan §8.5). `resolve` is in filemgr/listing.py,
beside the list query, so a view with its filters and exceptions gives the ids its listing gives.
`summary` is POST /selection/summary: the counts the pane and the bar show."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.filemgr import listing
from mediamaster.filemgr.locks import LockSnapshot
from mediamaster.models import MediaFile, PlanRow

resolve = listing.resolve


def summary(db: Session, selection: dict) -> dict:
    from mediamaster.organize.views import STATUS

    locks = LockSnapshot(db)
    files = bytes_ = locked = 0
    by_status: Counter = Counter()
    folders: set[str] = set()

    def add(path, size, status):
        nonlocal files, bytes_, locked
        files += 1
        bytes_ += size or 0
        by_status[status or "problem"] += 1
        folders.add(str(Path(path).parent))
        if locks.check(path) is not None:
            locked += 1

    if listing.picture_selection(selection):
        for c in db.scalars(listing.pictures(db, selection)):
            add(c.path, c.size, "ready" if c.state == "ready" else "problem")
    else:
        ids = resolve(db, selection)
        for k in range(0, len(ids), 500):
            stmt = (select(MediaFile.path, MediaFile.size, STATUS)
                    .outerjoin(PlanRow, PlanRow.media_file_id == MediaFile.id)
                    .where(MediaFile.id.in_(ids[k:k + 500])))
            for path, size, status in db.execute(stmt):
                add(path, size, status)
    return {"files": files, "bytes": int(bytes_), "by_status": dict(by_status), "locked": locked,
            "folders": len(folders)}
