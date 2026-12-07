"""Watch rules and discovered files (SPEC §10): CRUD /watch-rules,
POST /watch-rules/{id}/scan, GET /files, GET /files/{id}."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from mediamaster.auth import AuthDep, DbDep
from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.models import MediaFile, WatchRule, iso_utc
from mediamaster.pipeline.media_types import DEFAULT_IGNORE_PATTERNS, VIDEO_EXTENSIONS
from mediamaster.pipeline.scan import ScanBusy, is_scanning

router = APIRouter(prefix="/api/v1")

Hint = Literal["auto", "movie", "tv", "anime"]
Mode = Literal["move", "copy", "hardlink", "symlink"]
FileState = Literal[
    "discovered", "parsed", "classified", "matched", "needs_review", "planned",
    "applied", "failed", "skipped",
]  # fmt: skip


def _norm_exts(v: list[str]) -> list[str]:
    out = []
    for e in v:
        e = e.strip().lower()
        if not e:
            continue
        e = e if e.startswith(".") else f".{e}"
        if len(e) > 10 or not e[1:].isalnum():
            raise ValueError(f"bad extension: {e!r}")
        if e not in out:
            out.append(e)
    return out


class WatchRuleFields(BaseModel):
    category_hint: Hint = "auto"
    recursive: bool = True
    target_library_id: int | None = None
    action_mode: Mode = "hardlink"
    include_extensions: list[str] = Field(default_factory=lambda: sorted(VIDEO_EXTENSIONS), max_length=64)
    ignore_patterns: list[str] = Field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS), max_length=64)
    min_size_bytes: int = Field(0, ge=0)
    stability_seconds: int = Field(60, ge=0, le=86400)
    rescan_minutes: int = Field(60, ge=1, le=60 * 24 * 30)
    enabled: bool = True

    @field_validator("include_extensions")
    @classmethod
    def _exts(cls, v: list[str]) -> list[str]:
        return _norm_exts(v)

    @field_validator("ignore_patterns")
    @classmethod
    def _patterns(cls, v: list[str]) -> list[str]:
        v = [p.strip() for p in v if p.strip()]
        if any(len(p) > 100 for p in v):
            raise ValueError("pattern too long")
        return v


class WatchRuleCreate(WatchRuleFields):
    path: str = Field(min_length=1, max_length=4096)


class WatchRulePatch(BaseModel):
    path: str | None = Field(None, min_length=1, max_length=4096)
    category_hint: Hint | None = None
    recursive: bool | None = None
    target_library_id: int | None = None
    action_mode: Mode | None = None
    include_extensions: list[str] | None = Field(None, max_length=64)
    ignore_patterns: list[str] | None = Field(None, max_length=64)
    min_size_bytes: int | None = Field(None, ge=0)
    stability_seconds: int | None = Field(None, ge=0, le=86400)
    rescan_minutes: int | None = Field(None, ge=1, le=60 * 24 * 30)
    enabled: bool | None = None

    @field_validator("include_extensions")
    @classmethod
    def _exts(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _norm_exts(v)


class WatchRuleOut(WatchRuleFields):
    id: int
    path: str
    last_scan_at: str | None  # UTC with Z (models.iso_utc)
    scanning: bool


class FileOut(BaseModel):
    id: int
    path: str
    unit_path: str
    unit_kind: str
    role: str
    parent_id: int | None
    size: int
    state: str
    state_reason: str | None
    category: str | None
    classify_rule: str | None
    anime_score: int | None
    watch_rule_id: int | None
    gone: bool


class FileDetail(FileOut):
    parsed: dict | None


class Page(BaseModel):
    items: list[FileOut]
    total: int
    limit: int
    offset: int


def _validate_path(raw: str) -> str:
    """Absolute, existing directory inside a browse root (SPEC §4.9, §13.3)."""
    p = Path(raw)
    if not p.is_absolute():
        raise HTTPException(422, "Path must be absolute")
    real = Path(os.path.realpath(p))
    from mediamaster.dataset_safety import protected

    if protected(real, ancestors=True):
        raise HTTPException(422, "Dataset storage is protected app data, not a media folder.")
    if not real.is_dir():
        raise HTTPException(422, "Folder does not exist")
    roots = [Path(os.path.realpath(r)) for r in get_settings().browse_root_paths]
    if not any(real == r or real.is_relative_to(r) for r in roots):
        raise HTTPException(422, "Folder is outside the allowed folders")
    return str(real)


def _check_nesting(db, path: str, exclude_id: int | None = None) -> None:
    p = Path(path)
    for rid, other in db.execute(select(WatchRule.id, WatchRule.path)):
        if rid == exclude_id:
            continue
        o = Path(other)
        if p == o:
            raise HTTPException(status.HTTP_409_CONFLICT, "A watch rule for this folder already exists")
        if p.is_relative_to(o) or o.is_relative_to(p):
            raise HTTPException(status.HTTP_409_CONFLICT, "Watch rule folders cannot be nested")


def _out(r: WatchRule) -> WatchRuleOut:
    return WatchRuleOut(
        id=r.id,
        path=r.path,
        category_hint=r.category_hint,
        recursive=r.recursive,
        target_library_id=r.target_library_id,
        action_mode=r.action_mode,
        include_extensions=json.loads(r.include_extensions),
        ignore_patterns=json.loads(r.ignore_patterns),
        min_size_bytes=r.min_size_bytes,
        stability_seconds=r.stability_seconds,
        rescan_minutes=r.rescan_minutes,
        enabled=r.enabled,
        last_scan_at=iso_utc(r.last_scan_at),
        scanning=is_scanning(r.id),
    )


def _get_rule(db, rule_id: int) -> WatchRule:
    r = db.get(WatchRule, rule_id)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Watch rule not found")
    return r


def _service(request: Request):
    return request.app.state.watch_service


@router.get("/watch-rules")
def list_watch_rules(_: AuthDep, db: DbDep) -> list[WatchRuleOut]:
    # Bounded in practice (a handful of inbox folders); capped defensively.
    rows = select(WatchRule).where(WatchRule.library_id.is_(None)).order_by(WatchRule.id).limit(500)
    return [_out(r) for r in db.scalars(rows)]


@router.post("/watch-rules", status_code=status.HTTP_201_CREATED)
def create_watch_rule(body: WatchRuleCreate, request: Request, _: AuthDep, db: DbDep) -> WatchRuleOut:
    path = _validate_path(body.path)
    _check_nesting(db, path)
    data = body.model_dump(exclude={"path", "include_extensions", "ignore_patterns"})
    r = WatchRule(
        path=path,
        include_extensions=json.dumps(body.include_extensions),
        ignore_patterns=json.dumps(body.ignore_patterns),
        **data,
    )
    db.add(r)
    db.commit()
    _service(request).reload(r.id)
    return _out(r)


@router.get("/watch-rules/{rule_id}")
def get_watch_rule(rule_id: int, _: AuthDep, db: DbDep) -> WatchRuleOut:
    return _out(_get_rule(db, rule_id))


@router.patch("/watch-rules/{rule_id}")
def update_watch_rule(rule_id: int, body: WatchRulePatch, request: Request, _: AuthDep, db: DbDep) -> WatchRuleOut:
    r = _get_rule(db, rule_id)
    changes = body.model_dump(exclude_unset=True)
    if "path" in changes:
        if changes["path"] is None:
            raise HTTPException(422, "Path cannot be empty")
        changes["path"] = _validate_path(changes["path"])
        _check_nesting(db, changes["path"], exclude_id=rule_id)
    for key, value in changes.items():
        if key in ("include_extensions", "ignore_patterns"):
            if value is None:
                continue
            value = json.dumps(value)
        elif value is None and key != "target_library_id":
            continue
        setattr(r, key, value)
    db.commit()
    _service(request).reload(r.id)
    return _out(r)


@router.delete("/watch-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_watch_rule(rule_id: int, request: Request, _: AuthDep, db: DbDep) -> Response:
    """Removes the rule only. Files on disk and discovered-file rows stay."""
    r = _get_rule(db, rule_id)
    db.delete(r)
    db.commit()
    _service(request).reload(rule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/watch-rules/{rule_id}/scan", status_code=status.HTTP_202_ACCEPTED)
async def scan_watch_rule(rule_id: int, request: Request, _: AuthDep, wait: bool = False,
                          confirm_empty: bool = False) -> dict:
    """Start a scan. With ``wait=true`` the scan runs to completion and its counts are returned. `confirm_empty`
    (R6-I4): an empty folder is scanned when the user confirms; otherwise the answer is 409 needs_confirm."""
    from mediamaster.pipeline.scan import empty_question

    with new_session() as db:
        _get_rule(db, rule_id)
    if is_scanning(rule_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "This folder is already being scanned")
    if not confirm_empty:
        question = empty_question(new_session, rule_id)
        if question:
            return JSONResponse(status_code=status.HTTP_409_CONFLICT,
                                content={"detail": "needs_confirm", "question": question})
    svc = _service(request)
    if wait:
        try:
            stats = await asyncio.to_thread(svc.scan_now, rule_id, "you", confirm_empty)
        except ScanBusy:
            raise HTTPException(status.HTTP_409_CONFLICT, "This folder is already being scanned") from None
        return {"status": "finished", "stats": stats.to_dict()}
    try:
        job = svc.scan_background(rule_id, "you", confirm_empty)
    except ScanBusy:
        raise HTTPException(status.HTTP_409_CONFLICT, "This folder is already being scanned") from None
    return {"status": "started", "job": job}


def _file_out(m: MediaFile) -> dict:
    return dict(
        id=m.id,
        path=m.path,
        unit_path=m.unit_path,
        unit_kind=m.unit_kind,
        role=m.role,
        parent_id=m.parent_id,
        size=m.size,
        state=m.state,
        state_reason=m.state_reason,
        category=m.category,
        classify_rule=m.classify_rule,
        anime_score=m.anime_score,
        watch_rule_id=m.watch_rule_id,
        gone=m.gone_at is not None,
    )


_SORTS = {
    "path": MediaFile.path,
    "-path": MediaFile.path.desc(),
    "id": MediaFile.id,
    "-id": MediaFile.id.desc(),
    "updated": MediaFile.updated_at,
    "-updated": MediaFile.updated_at.desc(),
}


@router.get("/files")
def list_files(
    _: AuthDep,
    db: DbDep,
    state: FileState | None = None,
    category: Literal["movie", "tv", "anime"] | None = None,
    role: Literal["video", "sidecar", "extra", "other", "disc", "any"] = "video",
    watch_rule_id: int | None = None,
    include_gone: bool = False,
    sort: Literal["path", "-path", "id", "-id", "updated", "-updated"] = "path",
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> Page:
    conds = []
    if state:
        conds.append(MediaFile.state == state)
    if category:
        conds.append(MediaFile.category == category)
    if role != "any":
        conds.append(MediaFile.role == role)
    if watch_rule_id is not None:
        conds.append(MediaFile.watch_rule_id == watch_rule_id)
    if not include_gone:
        conds.append(MediaFile.gone_at.is_(None))
    total = db.scalar(select(func.count()).select_from(MediaFile).where(*conds)) or 0
    rows = db.scalars(select(MediaFile).where(*conds).order_by(_SORTS[sort]).limit(limit).offset(offset))
    return Page(items=[FileOut(**_file_out(m)) for m in rows], total=total, limit=limit, offset=offset)


# GET /files/{id} moved to organize_routes (Phase 3: adds match, plan, facts, preview).
