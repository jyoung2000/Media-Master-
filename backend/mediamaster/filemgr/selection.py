"""The one selection resolver (Phase 10 part 3, plan §8.5). `resolve` is in filemgr/listing.py,
beside the list query, so a view with its filters and exceptions gives the ids its listing gives.
`summary` is POST /selection/summary: the counts the pane and the bar show."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.filemgr import listing
from mediamaster.filemgr.locks import is_locked
from mediamaster.models import MediaFile

resolve = listing.resolve


def summary(db: Session, selection: dict) -> dict:
    ids = resolve(db, selection)
    files = bytes_ = locked = 0
    by_status: Counter = Counter()
    folders: set[str] = set()
    if ids:
        from mediamaster.filemgr.locks import file_locks_exist
        from mediamaster.organize.views import STATUS, _joined  # the list's own status words and joins

        # fix pass H (R6-M6): the id lists are read in chunks of 500 (SQLite's variable limit on a 50,000-row "all")
        rows: list = []
        status_of: dict = {}
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            rows += db.execute(select(MediaFile.id, MediaFile.path, MediaFile.size, MediaFile.state)
                               .where(MediaFile.id.in_(part))).all()
            # joined like the list: STATUS reads the plan and match rows, and without the joins the
            # query had no rows to read (an empty dict), so every file counted as Problem
            status_of.update(dict(db.execute(_joined(select(MediaFile.id, STATUS))
                                             .where(MediaFile.id.in_(part))).all()))
        any_file_lock = file_locks_exist(db)  # R6-M3: asked once, not once per file
        for _id, path, size, _state in rows:
            files += 1
            bytes_ += size or 0
            by_status[status_of.get(_id) or "problem"] += 1
            folders.add(str(Path(path).parent))
            if is_locked(path, db, file_locks=any_file_lock) is not None:
                locked += 1
    return {"files": files, "bytes": int(bytes_), "by_status": dict(by_status), "locked": locked,
            "folders": len(folders)}
