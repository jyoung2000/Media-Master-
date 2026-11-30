"""The file list, one query for the list API and for the selection resolver (Phase 10 part 3, plan
§8.5, §8.6). A view query with filters and exceptions resolves to the same ids as listing that view,
because both are built here.

Filters: `status`, `kind` (video | image), `library` (a library_root id), `locked` (true | false),
`compress` (can_shrink | queued | compressed | skipped). Order: name, size, changed, status, saving,
with `dir` asc or desc. Images are reached only in the compress views (`view=compress`).
"""

from __future__ import annotations

from sqlalchemy import and_, exists, func, literal, or_, select
from sqlalchemy.orm import Session

from mediamaster.models import (
    CompressCandidate,
    CompressJob,
    Identity,
    LibraryRoot,
    Lock,
    Match,
    MediaFile,
    PlanRow,
)
from mediamaster.organize import views as V

ORDERS = ("name", "size", "changed", "status", "saving")
COMPRESS_STATES = ("can_shrink", "queued", "compressed", "skipped")
FILTERS = ("status", "kind", "library", "locked", "compress")


def _latest_job():
    """One row per path: the newest compress job of that path (a subquery, one row per path)."""
    sub = (select(CompressJob.path.label("path"), func.max(CompressJob.id).label("id"))
           .group_by(CompressJob.path).subquery())
    return sub


def _lock_on(path_col):
    """A lock on the path itself, or on a folder above it."""
    file_lock = exists().where(Lock.path == path_col, Lock.kind == "file").correlate(MediaFile)
    folder_lock = exists().where(
        Lock.kind == "folder",
        func.substr(path_col, 1, func.length(Lock.path) + 1) == Lock.path + "/").correlate(MediaFile)
    return or_(file_lock, folder_lock)


def case_state():
    from sqlalchemy import case

    return case(
        (CompressCandidate.state.in_(("queued", "running")), literal("queued")),
        (CompressCandidate.state == "done", literal("compressed")),
        (CompressCandidate.state == "skipped", literal("skipped")),
        (CompressCandidate.state == "ready", literal("can_shrink")),
        else_=literal("skipped"),
    )


def filter_conds(db: Session, filters: dict, shown) -> list:
    conds: list = []
    st = filters.get("status")
    if st:
        conds.append(V.STATUS == st)
    lib = filters.get("library")
    if lib not in (None, "", "all"):
        # One library folder id, or several ("3,5,7": a library's folders, UI_SPEC v4 §2.1).
        roots = [r for r in (db.get(LibraryRoot, int(x)) for x in str(lib).split(",") if x.strip().isdigit()) if r]
        if not roots:
            conds.append(literal(False))
        else:
            conds.append(or_(*[V.in_folder(r.path.rstrip("/") + "/") for r in roots]))
    locked = filters.get("locked")
    if locked in ("true", True):
        conds.append(_lock_on(MediaFile.path))
    elif locked in ("false", False):
        conds.append(~_lock_on(MediaFile.path))
    comp = filters.get("compress")
    if comp:
        conds.append(_comp_state_cond(comp))
    return conds


def _comp_state_cond(state: str):
    return exists().where(CompressCandidate.path == MediaFile.path, CompressCandidate.kind == "video",
                          case_state() == state).correlate(MediaFile)


def basename_expr():
    """The file name of MediaFile.path (SQLite: the text after the last slash)."""
    return func.substr(MediaFile.path, func.length(func.rtrim(MediaFile.path, func.replace(MediaFile.path, "/", ""))) + 1)


def _order_expr(order: str, shown):
    if order == "name":
        return basename_expr()
    if order == "size":
        return MediaFile.size
    if order == "changed":
        return MediaFile.mtime
    if order == "status":
        return V.STATUS
    if order == "saving":
        return func.coalesce(CompressJob.src_bytes - CompressJob.out_bytes, -1)
    return shown


def listing_stmt(db: Session, view: str, q: str | None, *, folder: str | None = None,
                 filters: dict | None = None, group: str | None = None,
                 order: str | None = None, direction: str = "asc", recursive: bool = False):
    """The conditions and the joined select for a view. Returns (stmt, conds, shown). A folder
    lists its own files and subfolders' files are not in it, unless `recursive` (a selection:
    a folder means everything under it, plan §8.5)."""
    filters = filters or {}
    compress_view = view == "compress"
    conds = V._base("all" if compress_view else view, q)
    if compress_view:
        conds.append(exists().where(CompressCandidate.path == MediaFile.path,
                                    CompressCandidate.kind == "video").correlate(MediaFile))
    if group:
        conds.append(V._group_filter(group))
    shown = MediaFile.path
    if folder is not None:
        prefix = folder.rstrip("/") + "/"
        shown = V.path_in(prefix)
        rest = func.substr(shown, len(prefix) + 1)
        conds.append(V.in_folder(prefix))
        if not recursive:
            conds.append(func.instr(rest, "/") == 0)
    conds += filter_conds(db, filters, shown)
    latest = _latest_job()
    stmt = (V._joined(select(MediaFile, V.STATUS, PlanRow, Match, Identity, shown_label(shown),
                             CompressCandidate, CompressJob))
            .outerjoin(CompressCandidate, and_(CompressCandidate.path == MediaFile.path,
                                               CompressCandidate.kind == "video"))
            .outerjoin(latest, latest.c.path == MediaFile.path)
            .outerjoin(CompressJob, CompressJob.id == latest.c.id)
            .where(*conds))
    return stmt, conds, shown


def shown_label(shown):
    return shown.label("shown_path")


def ordered(stmt, order: str | None, direction: str, shown):
    expr = _order_expr(order or "path", shown)
    if direction == "desc":
        expr = expr.desc()
    else:
        expr = expr.asc()
    return stmt.order_by(expr, MediaFile.id)


def compress_out(c: CompressCandidate | None, j: CompressJob | None) -> dict | None:
    if c is None:
        return None
    saving = None
    if j is not None and j.status == "done" and j.src_bytes and j.out_bytes is not None:
        saving = j.src_bytes - j.out_bytes
    state = "queued" if c.state in ("queued", "running") else "compressed" if c.state == "done" else (
        "skipped" if c.state == "skipped" else "can_shrink")
    # UI_SPEC v4 §10: the new name when the container changes ("Movie.AVI becomes Movie.mkv").
    from pathlib import PurePath

    from mediamaster.compress.commands import output_ext

    becomes = None
    if c.kind == "video":
        src = PurePath(c.path)
        out_ext = output_ext(src.suffix, c.codec)
        if out_ext and out_ext != src.suffix.lower():
            becomes = src.with_suffix(out_ext).name
    return {
        "state": state,
        "skipped_reason": c.reason if state == "skipped" else None,
        "becomes": becomes,
        "codec": c.codec,
        "width": c.width,
        "height": c.height,
        "resolution": f"{c.width}x{c.height}" if c.width and c.height else None,
        "bitrate": c.bitrate,
        "saving_bytes": saving,
        "test": c.test,
        "job": {"id": j.id, "status": j.status} if j is not None else None,
    }


def resolve(db: Session, selection: dict, limit: int = 50000) -> list[int]:
    """The media ids a selection names, in list order (plan §8.5). `ids` is an explicit list (up to
    500, in the order given); otherwise the view, its q and filters, less `except`."""
    ids = selection.get("ids")
    if ids:
        if len(ids) > 500:
            raise ValueError("Select up to 500 items at once, or use the whole view.")
        found = set(db.scalars(select(MediaFile.id).where(MediaFile.id.in_([int(i) for i in ids]))))
        return [int(i) for i in ids if int(i) in found]
    view = selection.get("view") or "all"
    stmt, _conds, shown = listing_stmt(db, view, selection.get("q"), folder=selection.get("folder"),
                                       filters=selection.get("filters") or {}, recursive=True)
    stmt = ordered(stmt, None, "asc", shown)
    skip = {int(i) for i in (selection.get("except") or [])}
    out = []
    for row in db.execute(stmt.with_only_columns(MediaFile.id, MediaFile.path).limit(limit + len(skip) + 1)).all():
        if row[0] not in skip:
            out.append(row[0])
        if len(out) >= limit:
            break
    return out
