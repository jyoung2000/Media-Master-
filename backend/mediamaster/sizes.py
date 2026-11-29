"""Live folder sizes (Phase 10 part 2, plan §4). The only module that writes `size_total`.

Totals are running sums, kept in the same transaction as the change that causes them:

- a journal row (`JournalOp`) that becomes `done` adds or removes its bytes, in the same flush
  (a `before_flush` hook on every Session). Rows written but not yet done change nothing, and a
  failed move leaves the totals alone (plan §4: "not when the row is written").
- a scan calls `reconcile_folder`, which sets the folder's figures from what the walk saw
  (tracked files, and the untracked files as "other") and sets `checked_at`.
- `library` and `all` are sums of the folder rows, updated with each folder change.
- quarantine: a `quarantine` row that is `done` is in quarantine (as `history.quarantine_summary`
  counts it); a `restore` or a `delete` row that is `done` takes one out.

Reading sizes lists no directory: `snapshot` reads the table only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session, attributes

from mediamaster.models import JournalOp, LibraryRoot, MediaFile, SizeTotal, WatchRule, iso_utc

FOLDER, LIBRARY, QUARANTINE, ALL = "folder", "library", "quarantine", "all"
_INFO = "_size_changes"
_ROWS = "_size_rows"


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Root:
    key: str  # lr:<id> for a library folder, wr:<id> for a New files folder
    category: str  # movie | tv | anime | new
    path: str
    library: bool


def roots(db: Session) -> list[Root]:
    """Every folder mediaMaster looks at. A library folder's own scan rule is the same folder and
    is not listed twice."""
    out: list[Root] = []
    for r in db.scalars(select(LibraryRoot)):
        out.append(Root(f"lr:{r.id}", r.category, os.path.normpath(r.path), True))
    for w in db.scalars(select(WatchRule)):
        if w.library_id is None:
            out.append(Root(f"wr:{w.id}", "new", os.path.normpath(w.path), False))
    return out


def root_for(rs: list[Root], path: str) -> Root | None:
    """The folder a path is in: the longest matching folder; a library folder wins a tie."""
    p = os.path.normpath(path)
    best: Root | None = None
    for r in rs:
        if p == r.path or p.startswith(r.path.rstrip(os.sep) + os.sep):
            if best is None or (len(r.path), r.library) > (len(best.path), best.library):
                best = r
    return best


def _row(db: Session, scope: str, key: str) -> SizeTotal:
    """The row for (scope, key), created once per transaction. A row added during a flush is not
    yet visible to `get`, so the rows of the open transaction are kept in session.info."""
    rows = db.info.setdefault(_ROWS, {})
    row = rows.get((scope, key))
    if row is None:
        row = db.get(SizeTotal, (scope, key))
        if row is None:
            row = SizeTotal(scope=scope, key=key, files=0, bytes=0, other_files=0, other_bytes=0)
            db.add(row)
        rows[(scope, key)] = row
    return row


def _changed(db: Session, row: SizeTotal) -> None:
    row.updated_at = _now()
    db.info.setdefault(_INFO, {})[(row.scope, row.key)] = row


def _bump(db: Session, scope: str, key: str, dfiles: int, dbytes: int) -> None:
    row = _row(db, scope, key)
    row.files += dfiles
    row.bytes += dbytes
    _changed(db, row)


def _delta_folder(db: Session, rs: list[Root], path: str, dfiles: int, dbytes: int) -> None:
    r = root_for(rs, path)
    if r is None:
        return
    _bump(db, FOLDER, r.key, dfiles, dbytes)
    _bump(db, LIBRARY, r.category, dfiles, dbytes)
    _bump(db, ALL, "", dfiles, dbytes)


def add(db: Session, path: str, size: int, rs: list[Root] | None = None) -> None:
    _delta_folder(db, roots(db) if rs is None else rs, path, 1, int(size or 0))


def remove(db: Session, path: str, size: int, rs: list[Root] | None = None) -> None:
    _delta_folder(db, roots(db) if rs is None else rs, path, -1, -int(size or 0))


def move(db: Session, src: str, dst: str, size: int, rs: list[Root] | None = None) -> None:
    rs = roots(db) if rs is None else rs
    remove(db, src, size, rs)
    add(db, dst, size, rs)


def quarantine_add(db: Session, size: int) -> None:
    _bump(db, QUARANTINE, "", 1, int(size or 0))


def quarantine_remove(db: Session, size: int) -> None:
    _bump(db, QUARANTINE, "", -1, -int(size or 0))


def reconcile(db: Session, key: str, walk: list[tuple[str, int, bool]]) -> dict[str, Any]:
    """Set one folder's figures from a walk: (path, size, tracked) for every regular file under it.
    Tracked files are the ones with a live media_file row. Returns the difference it corrected."""
    rs = roots(db)
    row = _row(db, FOLDER, key)
    before = (row.files, row.bytes)
    tracked = [(p, s) for p, s, t in walk if t]
    other = [(p, s) for p, s, t in walk if not t]
    row.files = len(tracked)
    row.bytes = sum(s for _p, s in tracked)
    row.other_files = len(other)
    row.other_bytes = sum(s for _p, s in other)
    row.checked_at = _now()
    _changed(db, row)
    category = next((r.category for r in rs if r.key == key), None)
    if category is not None:
        _recompute(db, rs, category)
    diff = {"files": row.files - before[0], "bytes": row.bytes - before[1]}
    if diff["files"] or diff["bytes"]:
        db.info.setdefault("size_corrections", []).append({"key": key, **diff})
    return diff


def _recompute(db: Session, rs: list[Root], category: str) -> None:
    keys = {r.key for r in rs}
    cats = {r.key: r.category for r in rs}
    files = bytes_ = 0
    lfiles = lbytes = 0
    for row in db.scalars(select(SizeTotal).where(SizeTotal.scope == FOLDER)):
        if row.key not in keys:
            continue
        files += row.files
        bytes_ += row.bytes
        if cats.get(row.key) == category:
            lfiles += row.files
            lbytes += row.bytes
    lib = _row(db, LIBRARY, category)
    lib.files, lib.bytes = lfiles, lbytes
    _changed(db, lib)
    al = _row(db, ALL, "")
    al.files, al.bytes = files, bytes_
    _changed(db, al)


def reconcile_folder(db: Session, folder: str) -> dict[str, Any] | None:
    """Scan's reconciliation for one folder: walks it (stats only, lists the folder) and compares
    with the live media rows under it. Called by the scan after it has committed its rows."""
    rs = roots(db)
    r = root_for(rs, folder)
    if r is None or r.path != os.path.normpath(folder):
        return None
    prefix = r.path.rstrip(os.sep) + os.sep
    live = set(db.scalars(select(MediaFile.path).where(MediaFile.path.startswith(prefix),
                                                       MediaFile.gone_at.is_(None))))
    walk: list[tuple[str, int, bool]] = []
    for dirpath, _dirs, files in os.walk(r.path):
        for name in files:
            full = os.path.join(dirpath, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not os.path.isfile(full) or os.path.islink(full):
                continue
            walk.append((full, st.st_size, full in live))
    return reconcile(db, r.key, walk)


_IN = ("quarantine", "aside")
_OUT = ("restore", "rollback", "delete", "swap_out")


def recount_quarantine(db: Session) -> None:
    """Set the quarantine figure from the journal, with the same rules as the hook: a quarantine or
    aside row that was ever done is in quarantine (a restore later changes its status, not the
    fact that it was done); a restore, rollback, delete or swap_out that is done takes one out."""
    from sqlalchemy import func

    files = bytes_ = 0
    for op, statuses, sign in ((_IN, ("done", "undone", "purged", "kept"), 1),
                               (_OUT, ("done",), -1)):
        f, b = db.execute(select(func.count(), func.coalesce(func.sum(JournalOp.size), 0)).where(
            JournalOp.op.in_(op), JournalOp.status.in_(statuses))).one()
        files += sign * (f or 0)
        bytes_ += sign * int(b or 0)
    row = _row(db, QUARANTINE, "")
    row.files, row.bytes = int(files), int(bytes_)
    _changed(db, row)


def snapshot(db: Session) -> list[dict[str, Any]]:
    out = []
    for row in db.scalars(select(SizeTotal).order_by(SizeTotal.scope, SizeTotal.key)):
        out.append(row_dict(row))
    return out


def row_dict(row: SizeTotal) -> dict[str, Any]:
    return {"scope": row.scope, "key": row.key, "files": row.files, "bytes": row.bytes,
            "other_files": row.other_files, "other_bytes": row.other_bytes,
            "checked_at": iso_utc(row.checked_at)}


# --- the hook: journal rows that become done --------------------------------------------------

_ADD_OPS = ("copy", "hardlink", "symlink", "nfo")
_REMOVE_OPS = ("uncopy", "unhardlink", "unsymlink", "unnfo")


def _entered_done(obj: JournalOp) -> bool:
    """True when the row is done now and was not done before (committed value)."""
    if obj.status != "done":
        return False
    hist = attributes.get_history(obj, "status")
    if hist.added and hist.added[0] == "done":
        return not hist.deleted or hist.deleted[0] != "done"
    return False


def _apply_row(db: Session, rs: list[Root], j: JournalOp) -> None:
    size = j.size
    op, src, dst = j.op, j.src or "", j.dst or ""
    if op in ("move", "rename"):
        if size is None:
            size = _stat_size(src) or _stat_size(dst)
        move(db, src, dst, size or 0, rs)
    elif op in _ADD_OPS:
        if size is None:
            size = _stat_size(dst)
        if dst:
            add(db, dst, size or 0, rs)
    elif op in _REMOVE_OPS:
        at = src if op == "unnfo" else dst
        if size is None:
            size = _stat_size(at)
        remove(db, at, size or 0, rs)
    elif op == "quarantine":
        size = size if size is not None else _stat_size(dst)
        remove(db, src, size or 0, rs)
        quarantine_add(db, size or 0)
    elif op == "aside":  # Phase 9: the compressed file set aside in quarantine (src is in a folder)
        size = size if size is not None else _stat_size(dst)
        remove(db, src, size or 0, rs)
        quarantine_add(db, size or 0)
    elif op in ("restore", "rollback"):  # out of quarantine, to the original's place (dst)
        quarantine_remove(db, size or 0)
        if dst:
            add(db, dst, size or 0, rs)
    elif op in ("delete", "swap_out"):  # removed from quarantine for good (src is in quarantine)
        quarantine_remove(db, size or 0)
    elif op == "swap_in":  # Phase 9: the compressed .part renamed into place; the .part was not counted
        size = size if size is not None else _stat_size(dst)
        add(db, dst, size or 0, rs)


def _stat_size(p: str) -> int | None:
    try:
        return os.stat(p).st_size
    except (OSError, TypeError):
        return None


def _before_flush(session: Session, _ctx, _instances) -> None:
    rows: list[JournalOp] = []
    with session.no_autoflush:
        for obj in session.new:
            if isinstance(obj, JournalOp) and obj.status == "done":
                rows.append(obj)
        for obj in session.dirty:
            if isinstance(obj, JournalOp) and _entered_done(obj) and obj not in rows:
                rows.append(obj)
        if not rows:
            return
        rs = roots(session)
        for j in rows:
            _apply_row(session, rs, j)


def _after_commit(session: Session) -> None:
    changed = session.info.pop(_INFO, None)
    session.info.pop("size_corrections", None)
    session.info.pop(_ROWS, None)
    if not changed:
        return
    from mediamaster.events import bus

    bus.publish("sizes", {"rows": [row_dict(r) for r in changed.values()]})


def _after_rollback(session: Session) -> None:
    session.info.pop(_INFO, None)
    session.info.pop(_ROWS, None)
    session.info.pop("size_corrections", None)


event.listen(Session, "before_flush", _before_flush)
event.listen(Session, "after_commit", _after_commit)
event.listen(Session, "after_rollback", _after_rollback)
