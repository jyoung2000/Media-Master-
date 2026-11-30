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
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, aliased, attributes

from mediamaster.models import JournalOp, LibraryRoot, MediaFile, SizeTotal, WatchRule, iso_utc

FOLDER, LIBRARY, QUARANTINE, ALL = "folder", "library", "quarantine", "all"
_INFO = "_size_changes"
_ROWS = "_size_rows"
_REVIVED = "_mm_revived"  # set on a journal row that was brought back to done (see mark_revived)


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
    """The row for (scope, key), created when missing (an INSERT that does nothing when the row is there,
    so no change is pending in the session). Figures are changed only with `_set` (one SQL statement)."""
    rows = db.info.setdefault(_ROWS, {})
    row = rows.get((scope, key))
    if row is None:
        row = db.get(SizeTotal, (scope, key))
        if row is None:
            db.execute(sqlite_insert(SizeTotal).values(scope=scope, key=key, files=0, bytes=0, other_files=0,
                                                       other_bytes=0, updated_at=_now())
                       .on_conflict_do_nothing(index_elements=["scope", "key"]))
            row = db.get(SizeTotal, (scope, key))
        rows[(scope, key)] = row
    return row


def _set(db: Session, scope: str, key: str, **values: Any) -> None:
    """Change a row in one UPDATE statement. The figures are computed by the database (P2-I2): a change
    adds to what is committed at that moment, so another session's commit is never written over. The
    cached object is reloaded in the same transaction, so the after-commit event reads its figures."""
    row = _row(db, scope, key)
    db.execute(update(SizeTotal).where(SizeTotal.scope == scope, SizeTotal.key == key)
               .values(updated_at=_now(), **values).execution_options(synchronize_session=False))
    db.refresh(row)
    db.info.setdefault(_INFO, {})[(scope, key)] = row


def _bump(db: Session, scope: str, key: str, dfiles: int, dbytes: int) -> None:
    _set(db, scope, key, files=SizeTotal.files + dfiles, bytes=SizeTotal.bytes + dbytes)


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


def mark_revived(obj: JournalOp) -> None:
    """A row brought back to done by a reversal of its reversal (P2-I3). Its step is already counted:
    the row that reversed it was counted when it was done, so the revival itself moves nothing."""
    setattr(obj, _REVIVED, True)


def reconcile(db: Session, key: str, walk: list[tuple[str, int, bool]]) -> dict[str, Any]:
    """Set one folder's figures from a walk: (path, size, tracked) for every regular file under it.
    Tracked files are the ones with a live media_file row. Returns the difference it corrected."""
    rs = roots(db)
    row = _row(db, FOLDER, key)
    before = (row.files, row.bytes)
    tracked = [(p, s) for p, s, t in walk if t]
    other = [(p, s) for p, s, t in walk if not t]
    _set(db, FOLDER, key, files=len(tracked), bytes=sum(s for _p, s in tracked), other_files=len(other),
         other_bytes=sum(s for _p, s in other), checked_at=_now())
    category = next((r.category for r in rs if r.key == key), None)
    if category is not None:
        _recompute(db, rs, category)
    diff = {"files": row.files - before[0], "bytes": row.bytes - before[1]}
    if diff["files"] or diff["bytes"]:
        db.info.setdefault("size_corrections", []).append({"key": key, **diff})
    return diff


def _recompute(db: Session, rs: list[Root], category: str) -> None:
    """The library row of a category and the `all` row are sums of the folder rows, set in SQL in the same
    transaction (P2-I2: a sum read in Python could miss a change committed meanwhile)."""
    folder_keys = [r.key for r in rs]
    cat_keys = [r.key for r in rs if r.category == category]
    f = aliased(SizeTotal)

    def total(keys: list[str], column):
        if not keys:
            return 0
        return func.coalesce(select(func.sum(column)).where(f.scope == FOLDER, f.key.in_(keys))
                             .scalar_subquery(), 0)

    _set(db, LIBRARY, category, files=total(cat_keys, f.files), bytes=total(cat_keys, f.bytes))
    _set(db, ALL, "", files=total(folder_keys, f.files), bytes=total(folder_keys, f.bytes))


def reconcile_folder(db: Session, folder: str, listed: list[tuple[str, int]] | None = None) -> dict[str, Any] | None:
    """Scan's reconciliation for one folder: compares its figures with the live media rows under it.
    `listed` is the scan's own walk (path, size) of every regular file (B-M4: the folder is not walked
    twice); without it the folder is walked here (stats only, lists the folder). Called by the scan after
    it has committed its rows."""
    rs = roots(db)
    r = root_for(rs, folder)
    if r is None or r.path != os.path.normpath(folder):
        return None
    prefix = r.path.rstrip(os.sep) + os.sep
    live = set(db.scalars(select(MediaFile.path).where(func.substr(MediaFile.path, 1, len(prefix)) == prefix,
                                                       MediaFile.gone_at.is_(None))))
    if listed is None:
        listed = []
        for dirpath, _dirs, files in os.walk(r.path):
            for name in files:
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if not os.path.isfile(full) or os.path.islink(full):
                    continue
                listed.append((full, st.st_size))
    walk = [(full, size, full in live) for full, size in listed]
    return reconcile(db, r.key, walk)


_IN = ("quarantine", "aside")
_OUT = ("restore", "rollback", "delete", "swap_out")
_TRASH = ".mediamaster-trash"  # history.TRASH_DIR: the quarantine folder next to each root (B-B2)


def in_trash(path: str) -> bool:
    """True when a path is inside a quarantine folder. A `delete` or `rollback` row takes its file out
    of quarantine only when its src is there; otherwise the src is a library file (B-B2)."""
    return _TRASH in re.split(r"[\\/]", path or "")


def _leave(db: Session, rs: list[Root], path: str, size: int) -> None:
    if in_trash(path):
        quarantine_remove(db, size)
    else:
        remove(db, path, size, rs)


def _arrive(db: Session, rs: list[Root], path: str, size: int) -> None:
    if in_trash(path):
        quarantine_add(db, size)
    else:
        add(db, path, size, rs)


def recount_quarantine(db: Session) -> None:
    """Set the quarantine figure from the journal, with the same rules as the hook: a quarantine or
    aside row that was ever done is in quarantine (a restore later changes its status, not the
    fact that it was done); a restore, rollback, delete or swap_out that is done takes one out when
    its src is in a quarantine folder (B-B2)."""
    from sqlalchemy import func, or_

    files = bytes_ = 0
    f, b = db.execute(select(func.count(), func.coalesce(func.sum(JournalOp.size), 0)).where(
        JournalOp.op.in_(_IN), JournalOp.status.in_(("done", "undone", "purged", "kept")))).one()
    files += int(f or 0)
    bytes_ += int(b or 0)
    trash = (JournalOp.src.like(f"%/{_TRASH}/%"), JournalOp.src.like(f"%\\{_TRASH}\\%"),
             JournalOp.src.like(f"{_TRASH}/%"), JournalOp.src.like(f"{_TRASH}\\%"))
    f, b = db.execute(select(func.count(), func.coalesce(func.sum(JournalOp.size), 0)).where(
        JournalOp.op.in_(_OUT), JournalOp.status == "done", or_(*trash))).one()
    files -= int(f or 0)
    bytes_ -= int(b or 0)
    _set(db, QUARANTINE, "", files=int(files), bytes=int(bytes_))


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
    elif op in ("restore", "rollback"):  # a move: out of its src's place, into its dst's place (B-B2)
        _leave(db, rs, src, size or 0)
        if dst:
            _arrive(db, rs, dst, size or 0)
    elif op in ("delete", "swap_out"):  # removed from where it was: quarantine, or a library folder (B-B2)
        _leave(db, rs, src, size or 0)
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
                if obj.__dict__.get(_REVIVED):
                    continue  # brought back by a reversal of its reversal: its step is already counted (P2-I3)
                rows.append(obj)
        for obj in session.dirty:  # the mark is for this flush only
            if isinstance(obj, JournalOp):
                obj.__dict__.pop(_REVIVED, None)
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
