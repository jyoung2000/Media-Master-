"""Phase 5 API (SPEC §8, §10 Duplicates): scan, list, keeper, approve, dismiss, execute, audit."""

from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from mediamaster.auth import AuthDep, DbDep
from mediamaster.duplicates import executor
from mediamaster.events import bus
from mediamaster.models import (
    DeletionAudit,
    DuplicateException,
    DuplicateGroup,
    DuplicateMember,
    LibraryRoot,
    MediaFile,
    PlanRow,
    iso_utc,
    utcnow,
)
from mediamaster.settings_store import get_setting

router = APIRouter(prefix="/api/v1")

StatusFilter = Literal["live", "open", "approved", "stale", "executed", "dismissed", "all"]


def _members(db, gid: int) -> list[DuplicateMember]:
    return list(db.scalars(select(DuplicateMember).where(DuplicateMember.group_id == gid)
                           .order_by(DuplicateMember.rank, DuplicateMember.id)))


def _group_out(db, g: DuplicateGroup, with_members: bool = True, ms=None) -> dict:
    if ms is None:
        ms = _members(db, g.id)
    out = {"id": g.id, "key": g.key, "kind": g.kind, "category": g.category, "label": g.label,
           "status": g.status, "keeper_id": g.keeper_id, "keeper_by": g.keeper_by,
           "reclaimable": g.reclaimable, "resolution_differs": g.resolution_differs,
           "reason": g.reason, "files": len(ms),
           "delete_count": sum(m.action == "delete" for m in ms),
           "updated_at": iso_utc(g.updated_at)}
    if with_members:
        out["members"] = [{
            "media_file_id": m.media_file_id, "path": m.path, "size": m.size, "rank": m.rank,
            "action": m.action, "keeper": m.media_file_id == g.keeper_id,
            "specs": json.loads(m.specs or "{}"), "reasons": json.loads(m.reasons or "{}"),
            "is_link": m.link_target is not None, "result": m.result} for m in ms]
    return out


def _filtered(status_: StatusFilter, category: str | None, exact_only: bool,
              resolution_differs: bool):
    q = select(DuplicateGroup)
    if status_ == "live":
        q = q.where(DuplicateGroup.status.in_(("open", "approved", "stale")))
    elif status_ != "all":
        q = q.where(DuplicateGroup.status == status_)
    if category:
        q = q.where(DuplicateGroup.category == category)
    if exact_only:
        q = q.where(DuplicateGroup.kind == "exact")
    if resolution_differs:
        q = q.where(DuplicateGroup.resolution_differs.is_(True))
    return q


def _get(db, gid: int) -> DuplicateGroup:
    g = db.get(DuplicateGroup, gid)
    if g is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such duplicate group.")
    return g


@router.post("/duplicates/scan")
def scan_duplicates(_: AuthDep, async_: bool = Query(False, alias="async")):
    """On demand. Reads only what it must (fingerprints for same-size files); never deletes. It runs
    as a job (Phase 10): this answers when the scan has ended, with the old fields and `job`;
    `?async=true` answers with the job at once (plan §3.9)."""
    from mediamaster.activity.runner import JobBusy, runner
    from mediamaster.duplicates.scan import start_scan_job

    try:
        job = start_scan_job()
    except JobBusy as exc:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})
    if async_:
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={"job": job})
    done = runner.wait(job["id"])
    return {**(done.get("result") or {}), "job": done}


def _selection_rows(db, groups):
    """Read members in batches and protect keepers even outside the requested filter."""
    from collections import Counter, defaultdict
    import hashlib
    from mediamaster.filemgr.locks import LockSnapshot

    members = defaultdict(list)
    ids = [g.id for g in groups]
    for start in range(0, len(ids), 500):
        query = (select(DuplicateMember).where(DuplicateMember.group_id.in_(ids[start:start + 500]))
                 .order_by(DuplicateMember.group_id, DuplicateMember.rank, DuplicateMember.id))
        for m in db.scalars(query):
            members[m.group_id].append(m)
    live = (select(DuplicateMember.media_file_id, DuplicateMember.dev, DuplicateMember.inode)
            .join(DuplicateGroup).where(DuplicateGroup.status.in_(("open", "approved"))))
    seen, physical = Counter(), Counter()
    for mid, dev, inode in db.execute(live):
        seen[mid] += 1
        physical[dev, inode] += 1
    locks = LockSnapshot(db)
    roots = sorted(db.scalars(select(LibraryRoot)), key=lambda r: -len(r.path))
    for g in groups:
        ms = members[g.id]
        valid = (g.status == "open" and any(m.media_file_id == g.keeper_id and m.action == "keep" for m in ms))
        allowed = set()
        for m in ms:
            if (not valid or m.media_file_id == g.keeper_id or m.action != "delete" or m.link_target is not None
                    or seen[m.media_file_id] != 1 or physical[m.dev, m.inode] != 1 or locks.check(m.path)):
                continue
            root = next((r for r in roots if m.path.startswith(r.path.rstrip("/") + "/")), None)
            if root and root.category != "other" and root.deletions_allowed:
                allowed.add(m.media_file_id)
        facts = [g.id, str(g.updated_at), g.keeper_id, g.status, sorted(allowed),
                 [(m.media_file_id, m.path, m.size, m.mtime, m.dev, m.inode, m.fingerprint, m.action) for m in ms]]
        yield g, ms, allowed, hashlib.sha256(json.dumps(facts).encode()).hexdigest()


class SelectedGroup(BaseModel):
    id: int = Field(gt=0)
    stamp: str = Field(min_length=64, max_length=64)
    copies: list[int] = Field(min_length=1)


class SelectionBody(BaseModel):
    groups: list[SelectedGroup] = Field(min_length=1)
    confirm: str


@router.post("/duplicates/approve-selection")
def approve_selection(body: SelectionBody, _: AuthDep, db: DbDep):
    """Single transaction, explicit copies only. No filesystem operation."""
    conflict = HTTPException(409, "The selection changed. Refresh and review the copies again.")
    requested = {entry.id: entry for entry in body.groups}
    ids = list(requested)
    if len(ids) != len(body.groups):
        raise conflict
    # Acquire the SQLite write transaction before checking the snapshots.
    connection = db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    groups = []
    for start in range(0, len(ids), 500):
        groups.extend(db.scalars(select(DuplicateGroup).where(DuplicateGroup.id.in_(ids[start:start + 500]))))
    if len(groups) != len(ids):
        raise conflict
    changes = []
    count = total = 0
    for g, ms, allowed, stamp in _selection_rows(db, groups):
        entry = requested[g.id]
        selected = set(entry.copies)
        if entry.stamp != stamp or len(selected) != len(entry.copies) or not selected <= allowed:
            raise conflict
        size = sum(m.size for m in ms if m.media_file_id in selected)
        count += len(selected)
        total += size
        changes.append((g, ms, selected, size))
    if body.confirm != f"delete {count} files":
        raise conflict
    now = utcnow()
    for g, ms, selected, size in changes:
        for m in ms:
            if m.action == "delete" and m.media_file_id not in selected:
                m.action = "keep"
                g.keeper_by = "user"
        g.reclaimable = size
        g.status, g.approved_at, g.updated_at = "approved", now, now
    db.commit()
    bus.publish("duplicates", {"status": "changed"})
    return {"approved": len(groups), "files": count, "bytes": total}


@router.get("/duplicates")
def list_duplicates(_: AuthDep, db: DbDep, status_: StatusFilter = Query("live", alias="status"),
                    category: str | None = None, exact_only: bool = False,
                    resolution_differs: bool = False, members: bool = False,
                    folder: str | None = None, library: str | None = None, cross_library: bool = False,
                    continuous: bool = False, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    from mediamaster.filemgr.listing import filter_conds
    from mediamaster.organize.views import in_folder_fast

    q = _filtered(status_, category, exact_only, resolution_differs)
    # Limit groups before pagination, never the copies sent for comparison.
    if folder or library:
        terms = filter_conds(db, {"library": library}, MediaFile.path)
        if folder:
            terms.append(in_folder_fast(folder.rstrip("/") + "/"))
        ids = (select(DuplicateMember.group_id).select_from(DuplicateMember)
               .join(MediaFile, MediaFile.id == DuplicateMember.media_file_id)
               .outerjoin(PlanRow, PlanRow.media_file_id == MediaFile.id)
               .where(MediaFile.gone_at.is_(None), *terms))
        q = q.where(DuplicateGroup.id.in_(ids))
    if cross_library:
        # Physical member paths only: a hardlink destination isn't an extra copy.
        prefix = LibraryRoot.path + "/"
        groups = (select(DuplicateMember.group_id).select_from(DuplicateMember)
                  .join(LibraryRoot, func.substr(DuplicateMember.path, 1, func.length(prefix)) == prefix)
                  .group_by(DuplicateMember.group_id).having(func.count(func.distinct(LibraryRoot.category)) > 1))
        q = q.where(DuplicateGroup.id.in_(groups))
    if continuous:
        rows = list(db.scalars(q.order_by(DuplicateGroup.reclaimable.desc(), DuplicateGroup.id)))
        items = []
        for g, ms, allowed, stamp in _selection_rows(db, rows):
            item = _group_out(db, g, True, ms)
            item["stamp"] = stamp
            for member in item["members"]:
                member["selectable"] = member["media_file_id"] in allowed
            items.append(item)
        return JSONResponse({"items": items, "total": len(items), "reclaimable": sum(g.reclaimable for g in rows),
                             "dry_run": bool(get_setting(db, "dry_run"))})
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    reclaim = db.scalar(select(func.coalesce(func.sum(q.subquery().c.reclaimable), 0))) or 0
    rows = db.scalars(q.order_by(DuplicateGroup.reclaimable.desc(), DuplicateGroup.id)
                      .limit(limit).offset(offset))
    return {"items": [_group_out(db, g, members) for g in rows], "total": total,
            "reclaimable": reclaim, "limit": limit, "offset": offset,
            "dry_run": bool(get_setting(db, "dry_run"))}


@router.get("/duplicates/audit")
def audit(_: AuthDep, db: DbDep, limit: int = 100, offset: int = 0) -> dict:
    limit = min(max(limit, 1), 500)
    total = db.scalar(select(func.count()).select_from(DeletionAudit)) or 0
    rows = db.scalars(select(DeletionAudit).order_by(DeletionAudit.id.desc())
                      .limit(limit).offset(max(offset, 0)))
    return {"items": [executor.audit_json(r) for r in rows], "total": total,
            "limit": limit, "offset": offset}


@router.get("/duplicates/{gid}")
def get_group(gid: int, _: AuthDep, db: DbDep) -> dict:
    return _group_out(db, _get(db, gid)) | {"dry_run": bool(get_setting(db, "dry_run"))}


class KeeperBody(BaseModel):
    keeper_id: int
    keep_ids: list[int] = Field(default_factory=list, max_length=100)  # also kept ("keep both")


@router.put("/duplicates/{gid}/keeper")
def set_keeper(gid: int, body: KeeperBody, _: AuthDep, db: DbDep) -> dict:
    g = _get(db, gid)
    if g.status not in ("open", "approved"):
        raise HTTPException(status.HTTP_409_CONFLICT, "This group can no longer be changed; scan again.")
    ms = _members(db, gid)
    ids = {m.media_file_id for m in ms}
    if body.keeper_id not in ids or not set(body.keep_ids) <= ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That file is not in this group.")
    keep = set(body.keep_ids) | {body.keeper_id}
    for m in ms:
        m.action = "keep" if m.media_file_id in keep else "delete"
    g.keeper_id, g.keeper_by = body.keeper_id, "user"
    g.reclaimable = sum(m.size for m in ms if m.action == "delete" and m.link_target is None)
    if g.status == "approved":
        g.status, g.approved_at = "open", None  # a changed choice needs a new approval
    g.updated_at = utcnow()
    db.commit()
    bus.publish("duplicates", {"status": "changed", "group": gid})
    return _group_out(db, g)


@router.post("/duplicates/{gid}/approve")
def approve(gid: int, _: AuthDep, db: DbDep) -> dict:
    g = _get(db, gid)
    if g.status != "open":
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Only an open group can be approved." if g.status != "stale"
                            else "The files changed since the scan; scan again first.")
    if not any(m.action == "delete" for m in _members(db, gid)):
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Every copy is kept, so there is nothing to approve; use Keep both.")
    g.status, g.approved_at, g.updated_at = "approved", utcnow(), utcnow()
    db.commit()
    bus.publish("duplicates", {"status": "changed", "group": gid})
    return _group_out(db, g)


@router.post("/duplicates/{gid}/dismiss")
def dismiss(gid: int, _: AuthDep, db: DbDep) -> dict:
    """Keep both / not duplicates: stored as a permanent exception for this set of files."""
    import hashlib

    g = _get(db, gid)
    if g.status == "executed":
        raise HTTPException(status.HTTP_409_CONFLICT, "This group was already carried out.")
    ms = _members(db, gid)
    sig = hashlib.sha256("\n".join(sorted(m.path for m in ms)).encode()).hexdigest()
    db.add(DuplicateException(key=g.key, signature=sig, label=g.label, created_at=utcnow()))
    g.status, g.updated_at = "dismissed", utcnow()
    db.commit()
    bus.publish("duplicates", {"status": "changed", "group": gid})
    return _group_out(db, g)


class BulkBody(BaseModel):
    group_ids: list[int] | None = Field(default=None, max_length=1000)
    exact_only: bool = False
    category: str | None = None
    resolution_differs: bool = False
    confirm: str | None = None


@router.post("/duplicates/approve")
def bulk_approve(body: BulkBody, _: AuthDep, db: DbDep):
    """Bulk approve (SPEC §8.4): only exact duplicates or an explicit selection, behind a
    typed confirmation that names the file count and total bytes."""
    if body.group_ids is None and not body.exact_only:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Bulk approve works on exact duplicates or on groups you picked.")
    q = _filtered("open", body.category, body.exact_only, body.resolution_differs)
    if body.group_ids is not None:
        q = q.where(DuplicateGroup.id.in_(body.group_ids))
    groups = list(db.scalars(q))
    files = 0
    total = 0
    for g in groups:
        for m in _members(db, g.id):
            if m.action == "delete":
                files += 1
                total += m.size
    phrase = f"delete {files} files"
    if (body.confirm or "").strip().lower() != phrase:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={
            "detail": f"Type \"{phrase}\" to approve {len(groups)} groups: {files} files, "
                      f"{total} bytes.", "phrase": phrase, "groups": len(groups), "files": files,
            "bytes": total})
    now = utcnow()
    for g in groups:
        g.status, g.approved_at, g.updated_at = "approved", now, now
    db.commit()
    bus.publish("duplicates", {"status": "changed"})
    return {"approved": len(groups), "files": files, "bytes": total}


class ExecuteBody(BaseModel):
    group_ids: list[int] | None = Field(default=None, max_length=1000)
    preview_token: str | None = Field(default=None, max_length=64)


@router.post("/duplicates/execute")
def execute(body: ExecuteBody, _: AuthDep, db: DbDep, preview: bool | None = None,
            confirm_permanent: bool = False,
            preview_token: str | None = None, async_: bool = Query(False, alias="async")):
    """Carry out approved groups through the one delete executor (SPEC §8.5). In preview
    mode it answers with the exact operations (quarantine / delete / subtitle moves) and
    changes nothing; it runs with preview=false and the preview's token (Phase 8). A real run is a
    job (Phase 10, duplicates_remove): this answers when it has ended, with the old fields and
    `job`; `?async=true` answers with the job at once."""
    from mediamaster import history
    from mediamaster.activity.runner import runner

    try:
        if history.wants_preview(db, preview):
            out = executor.execute_approved(db, body.group_ids, dry_run=True)
        else:
            history.check_removal(db, preview_token or body.preview_token, confirm_permanent)
            job = executor.start_removal_job(db, body.group_ids, token=preview_token or body.preview_token)
            if async_:
                return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={"job": job})
            done = runner.wait(job["id"])
            out = {**(done.get("result") or {}), "job": done}
    except history.StaleToken as exc:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": str(exc)})
    bus.publish("duplicates", {"status": "executed", "dry_run": out["dry_run"],
                               "deleted": out["deleted"]})
    if out["deleted"]:
        bus.publish("files", {"status": "changed"})
    return out



class QualityPick(BaseModel):
    keeper_id: int = Field(gt=0)
    pick_token: str = Field(min_length=64, max_length=64)
    include_same_resolution: bool = Field(default=False, strict=True)


@router.post("/duplicates/{gid}/quality-pick")
def save_quality_pick(gid: int, body: QualityPick, _: AuthDep, db: DbDep):
    """Save only a freshly confirmed preference. Never approve or mark any victims."""
    from mediamaster.duplicates import quality
    from sqlalchemy import update

    g = _get(db, gid)
    _, _, _, _, _, reviews = quality._plan(db, [gid], body.include_same_resolution)
    if (not reviews or reviews[0].get("pick_token") != body.pick_token
            or reviews[0]["kept"]["id"] != body.keeper_id):
        raise HTTPException(409, "This comparison changed. Preview again.")
    result = db.execute(update(DuplicateGroup).where(
        DuplicateGroup.id == gid, DuplicateGroup.status == "open", DuplicateGroup.keeper_by == "rank",
        DuplicateGroup.updated_at == g.updated_at).values(
            keeper_id=body.keeper_id, keeper_by="user", reclaimable=0, updated_at=utcnow()))
    if result.rowcount != 1:
        raise HTTPException(409, "This group changed. Preview again.")
    for member in _members(db, gid):
        member.action = "keep"
    db.commit()
    bus.publish("duplicates", {"status": "changed", "group": gid})
    return {"group_id": gid, "keeper_id": body.keeper_id}


class QualityBody(BaseModel):
    include_same_resolution: bool = Field(default=False, strict=True)
    group_ids: list[int] = Field(min_length=1, max_length=50)
    preview_token: str | None = Field(default=None, max_length=64)


@router.post("/duplicates/quality-cleanup")
def quality_cleanup(body: QualityBody, _: AuthDep, db: DbDep, preview: bool = True,
                    confirm_permanent: bool = False,
                    preview_token: str | None = None, async_: bool = Query(False, alias="async")):
    from mediamaster import history
    from mediamaster.activity.runner import runner
    from mediamaster.duplicates import quality

    try:
        if not preview:
            history.check_removal(db, preview_token or body.preview_token, confirm_permanent)
        result = quality.cleanup(db, sorted(set(body.group_ids)), preview, preview_token or body.preview_token,
                                 include_same_resolution=body.include_same_resolution)
    except history.StaleToken as exc:
        raise HTTPException(409, str(exc)) from exc
    if preview:
        return result
    if async_:
        return JSONResponse(status_code=202, content={"job": result})
    done = runner.wait(result["id"])
    return {**(done.get("result") or {}), "job": done}
