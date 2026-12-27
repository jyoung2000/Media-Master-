"""Read models for the Browse screen (UI_SPEC §2) and the summary (SPEC §11.2).

Everything is filtered, grouped and paginated in SQL; no endpoint returns an unbounded list.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath

from sqlalchemy import and_, case, exists, func, literal, or_, select, union
from sqlalchemy.orm import Session, aliased

from mediamaster.pipeline.media_types import EXTRA_REASON
from mediamaster.models import (
    DuplicateGroup,
    DuplicateMember,
    Identity,
    LibraryRoot,
    Match,
    MediaFile,
    ParsedNameRow,
    PlanRow,
    SeriesGroup,
    SuspiciousFile,
    WatchRule,
)

WAITING = ("discovered", "parsed", "classified")
READY = ("matched", "planned")

# A file in an open (or approved, not yet executed) duplicate group shows Duplicate.
IN_DUP_GROUP = MediaFile.id.in_(
    select(DuplicateMember.media_file_id).join(DuplicateGroup, DuplicateGroup.id == DuplicateMember.group_id)
    .where(DuplicateGroup.status.in_(("open", "approved"))))

# UI status per file (UI_SPEC §2 "Statuses"): word + color, never color alone.
LEFT_ALONE = and_(MediaFile.state == "skipped", func.coalesce(MediaFile.state_reason, "").in_(
    ("You chose to leave it where it is.", EXTRA_REASON)))
STATUS = case(
    (IN_DUP_GROUP, literal("duplicate")),
    (MediaFile.state == "applied", literal("sorted")),
    (MediaFile.state.in_(READY), literal("ready")),
    (MediaFile.state.in_(WAITING), literal("waiting")),
    (MediaFile.state == "needs_review", literal("needs_you")),
    (MediaFile.duplicate_of.is_not(None), literal("duplicate")),
    (PlanRow.status == "duplicate", literal("duplicate")),
    (LEFT_ALONE, literal("left_alone")),
    else_=literal("problem"),
)

VIEWS = {
    "all": None,
    "left": MediaFile.state.in_(READY + WAITING),
    "needs_you": MediaFile.state == "needs_review",
    "sorted": MediaFile.state == "applied",
    "duplicates": or_(IN_DUP_GROUP, MediaFile.duplicate_of.is_not(None), PlanRow.status == "duplicate"),
    "problems": and_(~LEFT_ALONE, MediaFile.state.in_(("failed", "skipped")), ~IN_DUP_GROUP,
                     MediaFile.duplicate_of.is_(None),
                     or_(PlanRow.status.is_(None), PlanRow.status != "duplicate")),
}


# A sorted file whose library copy is a hard link, copy or symlink (the default for New files)
# lives in two places: the original stays, and the copy sits at the plan's destination. It is
# counted and listed under both folders (audit I1).
LINKED = and_(PlanRow.status == "applied", PlanRow.dst != MediaFile.path)

# A library scan finds that copy as a file of its own. Until grouping marks it as a link row
# (role "link"), it is the same file again and must not count as one more file to sort.
_Mirror = aliased(PlanRow)
NOT_A_MIRROR = ~exists().where(_Mirror.dst == MediaFile.path, _Mirror.status == "applied",
                               _Mirror.media_file_id != MediaFile.id)


def _under(path_col, prefix: str):
    from mediamaster.filemgr.locks import path_under

    return path_under(path_col, prefix)


def in_folder(prefix: str):
    """The file sits under ``prefix`` itself, or its sorted link / copy does."""
    return or_(_under(MediaFile.path, prefix), and_(LINKED, _under(PlanRow.dst, prefix)))


def _range(col, prefix: str):
    """``col`` starts with ``prefix``, as a range the column's index answers (SQLite cannot use an
    index for substr(); this made every folder of many files a full scan, 0.4 s each)."""
    return and_(col >= prefix, col < prefix[:-1] + chr(ord(prefix[-1]) + 1))


def in_folder_fast(prefix: str):
    """`in_folder`, first narrowed through the path indexes to the files under the folder (or whose
    library copy is). Same rows; a show or season folder answers in milliseconds."""
    ids = union(select(MediaFile.id).where(_range(MediaFile.path, prefix)),
                select(PlanRow.media_file_id).where(PlanRow.status == "applied", _range(PlanRow.dst, prefix)))
    return and_(MediaFile.id.in_(ids), in_folder(prefix))


def path_in(prefix: str):
    """The path to show inside the folder ``prefix``: the file's own, else its library copy."""
    return case((_under(MediaFile.path, prefix), MediaFile.path), else_=PlanRow.dst)


# Films and episodes are the Files views. Music and photos are deduplicated too (SPEC §8.1), so a
# standalone one that is in a duplicate group is listed in the Duplicates view (and counted in it),
# where the user compares the copies; the other views stay films and episodes.
MAIN_ROW = MediaFile.role == "video"
DEDUPED_SOLO = and_(MediaFile.role.in_(("other", "sidecar", "extra")),
                    MediaFile.parent_id.is_(None), IN_DUP_GROUP)


def _base(view: str, q: str | None, *, include_solo: bool = False):
    main = or_(MAIN_ROW, DEDUPED_SOLO) if include_solo or view == "duplicates" else MAIN_ROW
    from mediamaster.dataset_safety import roots

    conds = [main, MediaFile.gone_at.is_(None), NOT_A_MIRROR]
    for root in roots():
        prefix = str(root)
        conds.append(~or_(MediaFile.path == prefix, _under(MediaFile.path, prefix + "/")))
    if VIEWS.get(view) is not None:
        conds.append(VIEWS[view])
    if q:
        titles = select(Identity.id).where(Identity.title.contains(q.strip(), autoescape=True))
        matches = select(Match.media_file_id).where(Match.identity_id.in_(titles))
        conds.append(or_(MediaFile.path.contains(q.strip(), autoescape=True), MediaFile.id.in_(matches)))
    return conds


def raw_scope(db: Session, path, folder: str | None, library: str | None):
    """Physical path scope for non-video records (no plan destination)."""
    terms = []
    if folder:
        terms.append(_range(path, folder.rstrip("/") + "/"))
    if library and library != "all":
        ids = [int(x) for x in library.split(",") if x.strip().isdigit() and len(x) < 19]
        paths = db.scalars(select(LibraryRoot.path).where(LibraryRoot.id.in_(ids)))
        terms.append(or_(literal(False), *(_range(path, p.rstrip("/") + "/") for p in paths)))
    return terms


def view_counts(db: Session, folder: str | None, library: str | None) -> dict:
    """Recursive sidebar counts. A video can belong to several views at once."""
    from mediamaster.filemgr import listing as L
    from mediamaster.models import CompressCandidate

    scope = L.filter_conds(db, {"library": library}, MediaFile.path)
    if folder:
        scope.append(in_folder_fast(folder.rstrip("/") + "/"))
    flags = {"total": MAIN_ROW, **{k: and_(MAIN_ROW, v) for k, v in VIEWS.items()
                                    if k not in ("all", "duplicates")}}
    flags["duplicates"] = VIEWS["duplicates"]
    flags["locked"] = and_(MAIN_ROW, L._lock_on(MediaFile.path))
    flags["compress"] = and_(MAIN_ROW, exists().where(
        CompressCandidate.path == MediaFile.path, CompressCandidate.kind == "video",
        CompressCandidate.gone.is_(False)).correlate(MediaFile))
    # The duplicate base also admits standalone audio and images, but only for that badge.
    columns = [func.count().filter(expr).label(key) for key, expr in flags.items()]
    stmt = (select(*columns).select_from(MediaFile)
            .outerjoin(PlanRow, PlanRow.media_file_id == MediaFile.id)
            .where(*_base("all", None, include_solo=True), *scope))
    result = dict(db.execute(stmt).mappings().one())
    # The picture view is global even when video counts are scoped.
    result["pictures"] = db.scalar(select(func.count()).where(
        CompressCandidate.kind == "image", CompressCandidate.gone.is_(False)))
    result["suspicious"] = db.scalar(select(func.count()).select_from(SuspiciousFile).where(
        SuspiciousFile.status == "open", *raw_scope(db, SuspiciousFile.path, folder, library)))
    return result


def _joined(stmt):
    return (stmt.select_from(MediaFile)
            .outerjoin(Match, Match.media_file_id == MediaFile.id)
            .outerjoin(Identity, Identity.id == Match.identity_id)
            .outerjoin(PlanRow, PlanRow.media_file_id == MediaFile.id)
            .outerjoin(SeriesGroup, SeriesGroup.id == MediaFile.group_id)
            .outerjoin(ParsedNameRow, ParsedNameRow.media_file_id == MediaFile.id))


def summary_counts(db: Session) -> dict:
    from mediamaster.filemgr import listing as L
    from mediamaster.models import CompressCandidate

    # Sidebar badges use the same visibility rules as the list. Count them
    # with the status groups instead of fetching three one-item pages.
    videos = exists().where(CompressCandidate.path == MediaFile.path, CompressCandidate.kind == "video",
                            CompressCandidate.gone.is_(False)).correlate(MediaFile)
    stmt = (select(STATUS.label("s"), func.count(), func.count().filter(L._lock_on(MediaFile.path)),
                   func.count().filter(videos)).select_from(MediaFile)
            .outerjoin(PlanRow, PlanRow.media_file_id == MediaFile.id)
            .where(*_base("all", None)).group_by("s"))
    groups = db.execute(stmt).all()
    counts = {status: count for status, count, _, _ in groups}
    # The music and photos in a duplicate group: counted with the duplicates, which is the one
    # view that lists them (the total stays the number of films and episodes).
    solo_dups = db.scalar(select(func.count(MediaFile.id))
                          .where(DEDUPED_SOLO, MediaFile.gone_at.is_(None), NOT_A_MIRROR)) or 0
    out = {
        "total": sum(counts.values()),
        "locked": sum(row[2] for row in groups),
        "compress": sum(row[3] for row in groups),
        "pictures": db.scalar(select(func.count()).where(
            CompressCandidate.kind == "image", CompressCandidate.gone.is_(False))),
        "sorted": counts.get("sorted", 0),
        "waiting": counts.get("waiting", 0),
        "ready": counts.get("ready", 0),
        "needs_you": counts.get("needs_you", 0),
        "duplicates": counts.get("duplicate", 0) + solo_dups,
        "problems": counts.get("problem", 0),
        "skipped": db.scalar(select(func.count()).select_from(MediaFile).where(
            MediaFile.role == "video", MediaFile.gone_at.is_(None),
            MediaFile.state == "skipped")) or 0,
    }
    out["left"] = out["ready"] + out["waiting"]
    out["suspicious"] = db.scalar(select(func.count()).select_from(SuspiciousFile)
                                  .where(SuspiciousFile.status == "open")) or 0
    out["folders"] = folder_counts(db)
    return out


def folder_counts(db: Session) -> list[dict]:
    from mediamaster.organize.libraries import LABELS

    folders = []
    rows = list(db.scalars(select(LibraryRoot).order_by(LibraryRoot.id)))
    new = db.scalar(select(WatchRule).where(WatchRule.library_id.is_(None)).order_by(WatchRule.id))
    if new is not None:
        folders.append(("new", new.path))
    seen = set()
    extra = []
    for r in sorted(rows, key=lambda r: (not r.new_titles, r.id)):
        if r.category not in seen and r.new_titles:
            seen.add(r.category)
            folders.append((r.category, r.path))
        else:
            extra.append((r.category, r.path))  # the other folders and routing-rule folders (SPEC §6.3)
    folders += extra
    out = []
    # Overlapping libraries and copies can count towards multiple roots. Count
    # each root independently in a single scan, bounding SQLite's column count.
    for start in range(0, len(folders), 64):
        page = folders[start:start + 64]
        columns = []
        for _, path in page:
            inside = in_folder(path.rstrip("/") + "/")
            columns.extend((func.count().filter(inside),
                            func.count().filter(inside, MediaFile.state == "applied")))
        counts = db.execute(select(*columns).select_from(MediaFile)
                            .outerjoin(PlanRow, PlanRow.media_file_id == MediaFile.id)
                            .where(MAIN_ROW, MediaFile.gone_at.is_(None), NOT_A_MIRROR)).one()
        for i, (key, path) in enumerate(page):
            total, done = counts[2 * i:2 * i + 2]
            is_extra = (key, path) in extra and key != "other"
            out.append({"key": key, "label": PurePosixPath(path).name if is_extra else LABELS[key],
                        "path": path, "total": total, "sorted": done, "extra": is_extra})
    return out


def _group_key_sql():
    from sqlalchemy import String, cast

    return case(
        (Identity.id.is_not(None), literal("i") + cast(Identity.id, String)),
        (SeriesGroup.id.is_not(None), literal("g") + cast(SeriesGroup.id, String)),
        else_=literal("f") + cast(MediaFile.id, String),
    )


def _group_title_sql():
    """The title a group is sorted and shown by. A file with no identity or parsed title is titled by
    its file name: the full path would sort every such file before the letters (a "/" comes first)."""
    from sqlalchemy import String, cast

    from mediamaster.filemgr.listing import basename_expr

    ident_title = Identity.title + case((Identity.year.is_not(None),
                                         literal(" (") + cast(Identity.year, String) + literal(")")),
                                        else_=literal(""))
    return func.coalesce(ident_title, SeriesGroup.title, ParsedNameRow.title, basename_expr())


def list_groups(db: Session, view: str, q: str | None, limit: int, offset: int,
                filters: dict | None = None, order: str = "name", direction: str = "asc") -> dict:
    """One row per series group (UI_SPEC v4 §2.4, status views): `total` is the number of groups and
    `files` the number of files in them, both under the view, q and filters."""
    from mediamaster.filemgr import listing as L

    gk, gt = _group_key_sql().label("gk"), _group_title_sql().label("gt")
    conds = _base(view, q) + L.filter_conds(db, filters or {}, MediaFile.path)
    stmt = _joined(select(gk, func.min(gt), func.count(),
                          func.sum(case((MediaFile.state == "applied", 1), else_=0)),
                          func.min(MediaFile.id))
                   .where(*conds).group_by(gk))
    # Window aggregates reuse the grouped rows. A page beyond the end still
    # needs totals, but no titles or other details.
    page = stmt.add_columns(func.count().over(), func.sum(func.count()).over())
    # Group size/saving are totals, changed is the newest member and status
    # uses the first status alphabetically. The group key breaks ties across pages.
    sort = func.lower(func.min(gt))
    if order == "size":
        sort = func.sum(MediaFile.size)
    elif order == "changed":
        sort = func.max(MediaFile.mtime)
    elif order == "status":
        sort = func.min(STATUS)
    elif order == "saving":
        sort = func.sum(func.max(0, L._order_expr("saving", MediaFile.path)))
    rows = db.execute(page.order_by(sort.desc() if direction == "desc" else sort, gk)
                      .limit(limit).offset(offset)).all()
    total, files = rows[0][-2:] if rows else (0, 0)
    if not rows and offset:
        counts = stmt.with_only_columns(func.count().label("n")).subquery()
        total, files = db.execute(select(func.count(), func.coalesce(func.sum(counts.c.n), 0))).one()
    items = [{"key": k, "title": _title(t), "count": c, "sorted": s or 0, "first_id": fid, "file": None}
             for k, t, c, s, fid, _, _ in rows]
    # A one-file group (a movie) is shown as its file row, not as a title row.
    singles = {it["first_id"]: it for it in items if it["count"] == 1}
    if singles:
        stmt = select(MediaFile.id).where(MediaFile.id.in_(singles.keys()))
        rows = db.execute(L.page_rows(stmt, "path", "asc", MediaFile.path, len(singles), 0))
        for item in _video_items(db, rows):
            singles[item["id"]]["file"] = item
    return {"items": items, "total": total, "files": files, "limit": limit, "offset": offset}


def _title(t: str | None) -> str:
    if t and t.startswith("/"):
        return PurePosixPath(t).name
    return t or ""


def _group_filter(key: str):
    kind, num = key[0], int(key[1:])
    if kind == "i":
        return Identity.id == num
    if kind == "g":
        return and_(Identity.id.is_(None), SeriesGroup.id == num)
    return MediaFile.id == num


def list_files(db: Session, view: str, q: str | None, limit: int, offset: int,
               group: str | None = None, folder: str | None = None, filters: dict | None = None,
               order: str | None = None, direction: str = "asc") -> dict:
    """One page of a view. Ordering and filters are on the server (Phase 10 part 3, plan §8.6); the
    query is the one the selection resolver uses (filemgr/listing.py), so they agree."""
    from mediamaster.filemgr import listing as L

    if view == "compress" and (filters or {}).get("kind") == "image":
        return _image_page(db, q, limit, offset, order, direction, filters)
    stmt, _, shown = L.listing_stmt(db, view, q, folder=folder, filters=filters, group=group, order=order)
    total, rows = L.video_page(db, stmt, order, direction, shown, limit, offset)
    if not rows:
        return {"items": [], "total": total, "limit": limit, "offset": offset}
    return {"items": _video_items(db, rows), "total": total, "limit": limit, "offset": offset}


def _video_items(db: Session, rows) -> list[dict]:
    from mediamaster.filemgr import listing as L
    from mediamaster.filemgr.locks import LockSnapshot

    roots = _root_parents(db)
    locks = LockSnapshot(db)
    items = []
    for m, st, plan, mt, ident, sp, cand, job in rows:
        out = row_out(m, st, plan, mt, ident, roots, shown=sp)
        out["kind"] = "video"
        out["compress"] = L.compress_out(cand, job)
        info = locks.check(m.path)
        out["locked"] = info is not None
        out["locked_by"] = info.by_folder if info is not None and info.by_folder else None
        out["uid"] = m.uid
        items.append(out)
    return items


def image_conditions(db: Session, q: str | None, filters: dict):
    """Shared by the picture list and whole-view selection."""
    from mediamaster.filemgr import listing as L
    from mediamaster.models import CompressCandidate as C

    conds = [C.kind == "image", C.gone.is_(False)]
    status = case((C.state == "ready", "ready"), else_="problem")
    if q:
        conds.append(C.path.contains(q.strip(), autoescape=True))
    if filters.get("status"):
        conds.append(status == filters["status"])
    if filters.get("compress"):
        conds.append(L.case_state() == filters["compress"])
    if filters.get("locked") in ("true", "false", True, False):
        locked = L._lock_on(C.path)
        conds.append(locked if filters["locked"] in ("true", True) else ~locked)
    lib = filters.get("library")
    if lib not in (None, "", "all"):
        ids = {int(x) for x in str(lib).split(",") if x.strip().isdigit()}
        roots = list(db.scalars(select(LibraryRoot.path).where(LibraryRoot.id.in_(ids))))
        conds.append(or_(*[_under(C.path, p.rstrip("/") + "/") for p in roots]) if roots else literal(False))
    return conds, status


def _image_page(db: Session, q: str | None, limit: int, offset: int, order: str | None,
                direction: str, filters: dict) -> dict:
    """Pictures to optimize: compress candidates with no media_file row (plan §8.7). Only the
    compress view lists them."""
    from mediamaster.filemgr import listing as L
    from mediamaster.filemgr.locks import LockSnapshot
    from mediamaster.models import CompressCandidate as C, CompressJob

    conds, status = image_conditions(db, q, filters)
    total = db.scalar(select(func.count()).where(*conds)) or 0
    col = {"size": C.size, "changed": C.mtime, "name": L.basename_expr(C.path),
           "saving": func.coalesce(case((CompressJob.status == "done", CompressJob.src_bytes - CompressJob.out_bytes)), -1), "status": status}.get(order, C.path)
    col = col.desc() if direction == "desc" else col.asc()
    rows = db.execute(select(C, CompressJob).outerjoin(CompressJob, CompressJob.id == L._latest_job())
                      .where(*conds).order_by(col, C.id).limit(limit).offset(offset))
    locks = LockSnapshot(db)
    items = []
    for c, job in rows:
        lock = locks.check(c.path)
        items.append({"id": None, "candidate_id": c.id, "kind": "image", "name": PurePosixPath(c.path).name,
                      "sub": c.reason or ("Picture, ready to optimize" if c.state == "ready" else c.state),
                      "status": "ready" if c.state == "ready" else "problem", "size": c.size, "changed": c.mtime,
                      "duration": None, "title": None, "episode": None, "path": c.path,
                      "compress": L.compress_out(c, job), "locked": lock is not None,
                      "locked_by": lock.by_folder if lock else None, "uid": None})
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def folder_view(db: Session, folder: str, view: str, q: str | None, limit: int, offset: int,
                filters: dict | None = None, order: str | None = None, direction: str = "asc") -> dict:
    """Subfolders (with sorted / total) first, then the files directly in the folder. Every view and
    filter applies to both the same way, through the one listing query: a view is a filter on the
    open folder."""
    from mediamaster.filemgr import listing as L

    prefix = folder.rstrip("/") + "/"
    if offset:
        return {"path": folder, "folders": [], "files": list_files(
            db, view, q, limit, offset, folder=folder, filters=filters, order=order, direction=direction)}
    from mediamaster.filemgr.locks import LockSnapshot

    locks = LockSnapshot(db)
    stmt, _conds, shown = L.listing_stmt(db, view, q, folder=folder, filters=filters, recursive=True)
    rest = func.substr(shown, len(prefix) + 1)
    name = func.substr(rest, 1, func.instr(rest, "/") - 1).label("name")
    # Keep unknown (not yet probed) videos eligible. Do not probe, stat, or read the
    # filesystem here; the authenticated file endpoint checks access on lazy image load.
    info = MediaFile.media_info
    previewable = case(
        (info.is_(None), True),
        (func.json_valid(info), and_(func.coalesce(func.json_extract(info, "$.has_video"), 1) == 1,
                                     func.json_extract(info, "$.error").is_(None))),
        else_=False,
    )
    poster = func.first_video_id(rest, MediaFile.id).filter(MAIN_ROW, previewable)
    size = func.sum(MediaFile.size)
    changed = func.max(MediaFile.mtime)
    sorted_count = func.count().filter(MediaFile.state == "applied")
    sort = {"size": size, "changed": changed, "status": sorted_count}.get(order, func.lower(name))
    sub = (stmt.with_only_columns(name, poster, func.count(), sorted_count, size, changed)
           .where(func.instr(rest, "/") > 0).group_by(name)
           .order_by(sort.desc() if direction == "desc" else sort, name))
    folders = []
    for n, thumb_id, count, done, total, latest in db.execute(sub):
        path = prefix + n
        lock = locks.check_folder(path)
        folders.append({"name": n, "path": path, "count": count, "sorted": done or 0,
                        "thumb_id": thumb_id, "size": total or 0, "changed": latest,
                        "locked": bool(lock), "locked_by": lock if lock != path else None})
    files = list_files(db, view, q, limit, offset, folder=folder, filters=filters, order=order,
                       direction=direction)
    return {"path": folder, "folders": folders, "files": files}


def _root_parents(db: Session) -> list[str]:
    paths = list(db.scalars(select(LibraryRoot.path).union_all(
        select(WatchRule.path).where(WatchRule.library_id.is_(None)))))
    return sorted(paths, key=len, reverse=True)


def short_path(path: str, roots: list[str]) -> str:
    """Path from the chosen folder's own name, e.g. "TV/Show (2019)/Season 01/…"."""
    for r in roots:
        if path == r or path.startswith(r.rstrip("/") + "/"):
            parent = str(PurePosixPath(r).parent)
            return path[len(parent):].lstrip("/") if parent != "/" else path.lstrip("/")
    return path


def episode_label(mt: Match | None) -> str | None:
    if mt is None or mt.season is None:
        return None
    eps = json.loads(mt.episodes or "[]")
    if not eps:
        return None
    tail = f"-E{eps[-1]:02d}" if len(eps) > 1 else ""
    return f"S{mt.season:02d}E{eps[0]:02d}{tail}"


def row_out(m: MediaFile, status: str, plan: PlanRow | None, mt: Match | None,
            ident: Identity | None, roots: list[str], shown: str | None = None) -> dict:
    if plan is not None and plan.status == "held" and plan.reason:
        sub = "On hold: " + plan.reason
    elif status == "ready" and plan is not None and plan.dst:
        sub = "Goes to " + short_path(plan.dst, roots)
    elif status == "ready":
        sub = m.state_reason or "Matched; working out where it goes."
    elif status == "sorted":
        # A hard link, copy or symlink leaves the original in place: show where it went.
        sub = short_path(plan.dst if plan is not None and plan.status == "applied" else m.path, roots)
    elif status == "duplicate":
        lbl = episode_label(mt) or (ident.title if ident else "another file")
        sub = f"Second copy of {lbl}"
        if m.state == "applied" and plan is not None and plan.status == "applied":
            sub = f"Copy of {lbl} in your library; compare the copies"
    elif status == "waiting":
        sub = m.state_reason or "Waiting to be identified."
    else:
        sub = m.state_reason or ("Needs a decision." if status == "needs_you" else "Something went wrong.")
    info = json.loads(m.media_info) if m.media_info else {}
    return {
        "id": m.id,
        "name": PurePosixPath(shown or m.path).name,
        "sub": sub,
        "status": status,
        "size": m.size,
        "changed": m.mtime,  # seconds since the epoch: the Changed column (Phase 10 part 5)
        "duration": info.get("duration"),
        "title": ident.title if ident else None,
        "media_kind": ident.kind if ident else None,
        "episode": episode_label(mt),
        "path": m.path,
    }
