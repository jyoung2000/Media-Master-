"""The file list, one query for the list API and for the selection resolver (Phase 10 part 3, plan
§8.5, §8.6). A view query with filters and exceptions resolves to the same ids as listing that view,
because both are built here.

Filters: `status`, `kind` (video | image), `library` (a library_root id), `locked` (true | false),
`compress` (can_shrink | queued | compressed | skipped). Order: name, size, changed, status, saving,
with `dir` asc or desc. Images are reached only in the compress views (`view=compress`).
"""

from __future__ import annotations

import re

from sqlalchemy import and_, case, exists, func, literal, or_, select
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
    """The candidate follows extension changes and its indexed jobs follow it."""
    return (select(CompressJob.id).where(CompressJob.candidate_id == CompressCandidate.id,
                                         or_(CompressJob.path == CompressCandidate.path,
                                             CompressJob.out_path == CompressCandidate.path))
            .order_by(CompressJob.id.desc()).limit(1).correlate(CompressCandidate).scalar_subquery())


def _lock_on(path_col):
    """A lock on the path itself, or on a folder above it."""
    file_lock = exists().where(Lock.path == path_col, Lock.kind == "file").correlate(path_col.class_)
    folder_lock = exists().where(
        Lock.kind == "folder",
        func.substr(path_col, 1, func.length(Lock.path) + 1) == Lock.path + "/").correlate(path_col.class_)
    return or_(file_lock, folder_lock)


def case_state():
    return case(
        (CompressCandidate.state.in_(("queued", "running")), literal("queued")),
        (CompressCandidate.state == "done", literal("compressed")),
        (CompressCandidate.state == "skipped", literal("skipped")),
        (CompressCandidate.state == "ready", literal("can_shrink")),
        else_=literal("skipped"),
    )


def filter_conds(db: Session, filters: dict, shown) -> list:
    conds: list = []
    if filters.get("kind") == "image":
        # This query only resolves media IDs. Standalone pictures have candidate IDs.
        conds.append(literal(False))
    st = filters.get("status")
    if st:
        conds.append(V.STATUS == st)
    lib = filters.get("library")
    if lib not in (None, "", "all"):
        # One library folder id, or several ("3,5,7": a library's folders, UI_SPEC v4 §2.1).
        ids = {int(x) for x in str(lib).split(",") if x.strip().isdigit()}
        roots = list(db.scalars(select(LibraryRoot).where(LibraryRoot.id.in_(ids))))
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
                          CompressCandidate.gone.is_(False), case_state() == state).correlate(MediaFile)


def basename_expr(path=MediaFile.path):
    """The file name of MediaFile.path (SQLite: the text after the last slash)."""
    return func.media_basename(path)


def saving_expr(path):
    saving = (select(case((CompressJob.status == "done", CompressJob.src_bytes - CompressJob.out_bytes)))
              .select_from(CompressCandidate).join(CompressJob, CompressJob.id == _latest_job())
              .where(CompressCandidate.path == path).limit(1).correlate(MediaFile).scalar_subquery())
    return func.coalesce(saving, -1)


def _order_expr(order: str, shown):
    if order == "name":
        return basename_expr(shown)
    if order == "size":
        return MediaFile.size
    if order == "changed":
        return MediaFile.mtime
    if order == "status":
        return V.STATUS
    if order == "saving":
        return saving_expr(MediaFile.path)
    return shown


GROUP_KEY = re.compile(r"^[igf]\d+$")  # a series group key of list_groups: i (identity), g (series), f (file)


def listing_stmt(db: Session, view: str, q: str | None, *, folder: str | None = None,
                 filters: dict | None = None, group: str | list[str] | None = None,
                 order: str | None = None, direction: str = "asc", recursive: bool = False,
                 exclude_groups: list[str] | None = None, for_sort: bool = False):
    """The conditions and the joined select for a view. Returns (stmt, conds, shown). A folder
    lists its own files and subfolders' files are not in it, unless `recursive` (a selection:
    a folder means everything under it, plan §8.5). `group` is one group key or several (the files
    of any of them); `exclude_groups` leaves those groups' files out."""
    filters = filters or {}
    compress_view = view == "compress"
    conds = V._base("all" if compress_view else view, q)
    if compress_view:
        conds.append(exists().where(CompressCandidate.path == MediaFile.path,
                                    CompressCandidate.kind == "video", CompressCandidate.gone.is_(False)).correlate(MediaFile))
    if group:
        keys = [group] if isinstance(group, str) else list(group)
        conds.append(or_(*[V._group_filter(k) for k in keys]))
    if exclude_groups:
        # coalesce: a file with no identity or series makes the group test NULL, and NULL is not "not in"
        conds.append(func.coalesce(or_(*[V._group_filter(k) for k in exclude_groups]), 0) == 0)
    shown = MediaFile.path
    if folder is not None:
        prefix = folder.rstrip("/") + "/"
        shown = V.path_in(prefix)
        rest = func.substr(shown, len(prefix) + 1)
        # A library root holds nearly every file: there the index pre-filter only adds work.
        roots = {r.rstrip("/") + "/" for r in V._root_parents(db)}
        conds.append(V.in_folder(prefix) if prefix in roots else V.in_folder_fast(prefix))
        if not recursive:
            conds.append(func.instr(rest, "/") == 0)
    conds += filter_conds(db, filters, shown)
    if for_sort:
        return V._joined(select(MediaFile.id)).where(*conds), conds, shown
    # Count, sort and resolve selections with narrow rows. Only the page being
    # returned needs the full media, identity, plan, candidate and latest job.
    stmt = select(MediaFile.id)
    if group or exclude_groups:
        stmt = (stmt.outerjoin(Match, Match.media_file_id == MediaFile.id)
                .outerjoin(Identity, Identity.id == Match.identity_id))
        from mediamaster.models import SeriesGroup

        stmt = stmt.outerjoin(SeriesGroup, SeriesGroup.id == MediaFile.group_id)
    if (folder is not None or view in ("duplicates", "problems") or filters.get("status")
            or filters.get("library") or order == "status"):
        stmt = stmt.outerjoin(PlanRow, PlanRow.media_file_id == MediaFile.id)
    return stmt.where(*conds), conds, shown


def page_rows(stmt, order: str | None, direction: str, shown, limit: int, offset: int, *, with_total=False):
    key = _order_expr(order or "path", shown).label("sort_key")
    # Count the same filtered IDs as the page in one snapshot. Only IDs
    # and sort keys enter the window, never the full media metadata.
    if with_total:
        stmt = stmt.add_columns(func.count().over().label("total"))
    page = (stmt.add_columns(key).order_by(key.desc() if direction == "desc" else key, MediaFile.id)
            .limit(limit).offset(offset).subquery())
    rows = (select(MediaFile, V.STATUS, PlanRow, Match, Identity, shown.label("shown_path"),
                   CompressCandidate, CompressJob)
            .select_from(page).join(MediaFile, MediaFile.id == page.c.id)
            .outerjoin(Match, Match.media_file_id == MediaFile.id)
            .outerjoin(Identity, Identity.id == Match.identity_id)
            .outerjoin(PlanRow, PlanRow.media_file_id == MediaFile.id)
            .outerjoin(CompressCandidate, and_(CompressCandidate.path == MediaFile.path,
                                               CompressCandidate.kind == "video", CompressCandidate.gone.is_(False)))
            .outerjoin(CompressJob, CompressJob.id == _latest_job())
            .order_by(page.c.sort_key.desc() if direction == "desc" else page.c.sort_key, page.c.id))
    return rows.add_columns(page.c.total) if with_total else rows


def video_page(db: Session, stmt, order, direction, shown, limit: int, offset: int):
    rows = db.execute(page_rows(stmt, order, direction, shown, limit, offset, with_total=True)).all()
    if rows:
        return rows[0][-1], [row[:-1] for row in rows]
    if offset or not limit:
        return db.scalar(select(func.count()).select_from(stmt.subquery())) or 0, []
    return 0, []


def compress_out(c: CompressCandidate | None, j: CompressJob | None) -> dict | None:
    from mediamaster.compress.service import _quality_json

    if c is None:
        return None
    saving = None
    if j is not None and j.status == "done" and j.src_bytes and j.out_bytes is not None:
        saving = j.src_bytes - j.out_bytes
    state = "queued" if c.state in ("queued", "running") else "compressed" if c.state == "done" else (
        "can_shrink" if c.state == "ready" else "skipped")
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
        "job": {"id": j.id, "status": j.status, "quality": _quality_json(j.quality)} if j is not None else None,
    }


def picture_selection(selection: dict) -> bool:
    return "candidate_ids" in selection or (selection.get("view") == "compress"
        and (selection.get("filters") or {}).get("kind") == "image")


def pictures(db: Session, selection: dict):
    """Select only live image candidates, never fall back to a video view."""
    c = CompressCandidate
    if "candidate_ids" in selection:
        return select(c).where(c.kind == "image", c.gone.is_(False),
                               c.id.in_([int(i) for i in selection["candidate_ids"]]))
    conds, _ = V.image_conditions(db, selection.get("q"), selection.get("filters") or {})
    skip = [int(i) for i in selection.get("except_candidates", [])]
    return select(c).where(*conds, c.id.not_in(skip))


def resolve(db: Session, selection: dict, limit: int = 50000) -> list[int]:
    """The media ids a selection names, in list order (plan §8.5). `ids` is an explicit list (up to
    500, in the order given). `groups` (series group keys of GET /browse/groups, UI_SPEC v4 §2.4) names
    every file of those groups in the view; a group row in a selection stands for all its files. With
    `ids` alone the answer is those ids. Otherwise the view, its q and filters, less `except` (media ids)
    and `except_groups` (group keys)."""
    if picture_selection(selection) or selection.get("view") == "quarantine":
        return []
    ids = [int(i) for i in (selection.get("ids") or [])]
    if "ids" in selection and not ids and not selection.get("groups"):
        return []
    groups = [str(g) for g in (selection.get("groups") or [])]
    except_groups = [str(g) for g in (selection.get("except_groups") or [])]
    if len(ids) > 500:
        raise ValueError("Select up to 500 items at once, or use the whole view.")
    for g in groups + except_groups:
        if not GROUP_KEY.match(g):
            raise ValueError(f"Not a group key: {g}")
    out: list[int] = []
    if ids:
        found = set(db.scalars(select(MediaFile.id).where(MediaFile.id.in_(ids))))
        out = [i for i in ids if i in found]
        if not groups:
            return out
    seen = set(out)
    view = selection.get("view") or "all"
    if groups or not ids:
        stmt, _conds, shown = listing_stmt(db, view, selection.get("q"), folder=selection.get("folder"),
                                           filters=selection.get("filters") or {}, recursive=True,
                                           group=groups or None, exclude_groups=except_groups or None)
        if selection.get("folder") and selection.get("except_folders"):
            prefix = selection["folder"].rstrip("/") + "/"
            rest = func.substr(shown, len(prefix) + 1)
            child = func.substr(rest, 1, func.instr(rest, "/") - 1)
            excluded = [p[len(prefix):] for p in selection["except_folders"] if p.startswith(prefix)]
            stmt = stmt.where(or_(func.instr(rest, "/") == 0, child.not_in(excluded)))
        stmt = stmt.order_by(shown, MediaFile.id)
        skip = {int(i) for i in (selection.get("except") or [])}
        for mid in db.scalars(stmt.limit(limit + len(skip) + 1)):
            if mid not in skip and mid not in seen:
                out.append(mid)
                seen.add(mid)
            if len(out) >= limit:
                break
    return out
