"""Phase 3 API (SPEC §10): folders, templates, browse, files (detail, thumb, frames, stream,
reprocess, undo), titles, review, match rules, plans, journal, about."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from mediamaster import __version__, media
from mediamaster.api.pipeline_routes import _file_out
from mediamaster.auth import AuthDep, DbDep, StreamAuthDep
from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.events import bus
from mediamaster.pipeline.scan import ScanBusy
from mediamaster.models import (
    EpisodeRow,
    Identity,
    JournalOp,
    LibraryRoot,
    Match,
    MatchRule,
    MediaFile,
    ParsedNameRow,
    PlanRow,
    ReviewItem,
    SeriesGroup,
    WatchRule,
    iso_utc,
)
from mediamaster.organize import libraries, naming, views
from mediamaster import history
from mediamaster.organize.apply import (
    ApplyError,
    RevertRefused,
    _latest_sort_op,
    apply_plans,
    plan_sort,
    sort_steps,
    undo_batch,
    undo_file,
)
from mediamaster.organize.identify import Identifier
from mediamaster.organize.pipeline import leave_group, load_group, save_decision
from mediamaster.organize.plan import plan_pending
from mediamaster.pipeline.media_types import VIDEO_EXTENSIONS
from mediamaster.settings_store import get_setting, set_setting
from mediamaster.sources.base import Category, Kind, SourceError
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.config_store import get_order
from mediamaster.sources.scheduler import INTERACTIVE

router = APIRouter(prefix="/api/v1")
View = Literal["all", "left", "needs_you", "sorted", "duplicates", "problems"]


def _processor(request: Request):
    return request.app.state.processor


def _bad(msg: str, code: int = status.HTTP_400_BAD_REQUEST) -> HTTPException:
    return HTTPException(code, msg)


# --- folders (SPEC §4.9, UI_SPEC §4 Folders card) -------------------------------------


@router.get("/fs/browse")
def fs_browse(_: AuthDep, path: str | None = None) -> dict:
    try:
        return libraries.browse(path)
    except libraries.FolderError as exc:
        raise _bad(str(exc)) from None


class FoldersBody(BaseModel):
    movie: str = ""
    tv: str = ""
    anime: str = ""
    new: str = ""


def _folders_view(db) -> dict:
    out: dict = {"movie": "", "tv": "", "anime": "", "new": ""}
    libs = []
    for r in libraries.roots(db):
        rule = db.scalar(select(WatchRule).where(WatchRule.library_id == r.id))
        libs.append({"id": r.id, "category": r.category, "path": r.path,
                     "organize_in_place": r.organize_in_place,
                     "deletions_allowed": r.deletions_allowed,
                     "scan_rule_id": rule.id if rule else None})
        if not out[r.category]:
            out[r.category] = r.path
    new = db.scalar(select(WatchRule).where(WatchRule.library_id.is_(None)).order_by(WatchRule.id))
    out["new"] = new.path if new else ""
    out["new_rule_id"] = new.id if new else None
    out["libraries"] = libs
    out["warnings"] = libraries.filesystem_warnings({k: out[k] for k in ("movie", "tv", "anime", "new")})
    return out


@router.get("/libraries")
def get_libraries(_: AuthDep, db: DbDep) -> dict:
    return _folders_view(db)


@router.put("/libraries")
def put_folders(body: FoldersBody, request: Request, _: AuthDep, db: DbDep) -> dict:
    """Save the Folders card: Movies, TV and Anime are required; New files is optional."""
    paths: dict[str, str] = {}
    for key in ("movie", "tv", "anime", "new"):
        raw = getattr(body, key).strip()
        if not raw:
            if key != "new":
                raise _bad(f"Choose a {libraries.LABELS[key]} folder.")
            paths[key] = ""
            continue
        try:
            paths[key], _w = libraries.validate_folder(raw)
        except libraries.FolderError as exc:
            raise _bad(f"{libraries.LABELS[key]}: {exc}") from None
    try:
        libraries.check_not_nested(paths)
    except libraries.FolderError as exc:
        raise _bad(str(exc)) from None
    # Other watch rules (more staging folders) must not overlap the libraries either.
    extra_rules = list(db.scalars(select(WatchRule).where(WatchRule.library_id.is_(None))
                                  .order_by(WatchRule.id)))
    first_new = extra_rules[0] if extra_rules else None
    for r in extra_rules[1:]:
        for key in ("movie", "tv", "anime"):
            a, b = Path(r.path), Path(paths[key])
            if a == b or a.is_relative_to(b) or b.is_relative_to(a):
                raise _bad(f"The watched folder {r.path} overlaps the {libraries.LABELS[key]} folder.")
    svc = request.app.state.watch_service
    changed_rules: list[int] = []
    for key in ("movie", "tv", "anime"):
        root = db.scalar(select(LibraryRoot).where(LibraryRoot.category == key).order_by(LibraryRoot.id))
        if root is None:
            root = LibraryRoot(category=key, path=paths[key], organize_in_place=True)
            db.add(root)
        elif root.path != paths[key]:
            other = db.scalar(select(LibraryRoot).where(LibraryRoot.path == paths[key]))
            if other is not None and other.id != root.id:
                db.delete(other)
                db.flush()
            root.path = paths[key]
        db.flush()
        rule = libraries.sync_library_rule(db, root)
        if rule is not None:
            changed_rules.append(rule.id)
    if paths["new"]:
        if first_new is None:
            first_new = WatchRule(path=paths["new"],
                                  include_extensions=json.dumps(sorted(VIDEO_EXTENSIONS)),
                                  ignore_patterns=json.dumps(["sample", "trailer", "extras", "featurettes"]))
            db.add(first_new)
        first_new.path = paths["new"]
        db.flush()
        changed_rules.append(first_new.id)
    elif first_new is not None:
        db.delete(first_new)
    db.commit()
    for rid in changed_rules:
        svc.reload(rid)
    bus.publish("files", {"status": "folders"})
    return _folders_view(db)


class LibraryPatch(BaseModel):
    organize_in_place: bool | None = None
    deletions_allowed: bool | None = None


@router.patch("/libraries/{lib_id}")
def patch_library(lib_id: int, body: LibraryPatch, request: Request, _: AuthDep, db: DbDep) -> dict:
    root = db.get(LibraryRoot, lib_id)
    if root is None:
        raise _bad("Folder not found", status.HTTP_404_NOT_FOUND)
    if body.organize_in_place is not None:
        root.organize_in_place = body.organize_in_place
    if body.deletions_allowed is not None:
        root.deletions_allowed = body.deletions_allowed
    rule = libraries.sync_library_rule(db, root)
    db.commit()
    if rule is not None:
        request.app.state.watch_service.reload(rule.id)
    return _folders_view(db)


@router.delete("/libraries/{lib_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_library(lib_id: int, _: AuthDep, db: DbDep) -> Response:
    """Forget a folder. Nothing on disk is touched."""
    root = db.get(LibraryRoot, lib_id)
    if root is None:
        raise _bad("Folder not found", status.HTTP_404_NOT_FOUND)
    rule = db.scalar(select(WatchRule).where(WatchRule.library_id == root.id))
    if rule is not None:
        db.delete(rule)
    db.delete(root)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/libraries/{lib_id}/scan")
async def scan_library(lib_id: int, request: Request, _: AuthDep, wait: bool = False) -> dict:
    """Tidy in place: scan the folder now (otherwise weekly, SPEC §3.1)."""
    with new_session() as db:
        rule = db.scalar(select(WatchRule).where(WatchRule.library_id == lib_id))
        if rule is None:
            raise _bad("Organize in place is off for this folder.")
        rid = rule.id
    svc = request.app.state.watch_service
    if wait:
        try:
            stats = await asyncio.to_thread(svc.scan_now, rid)
        except ScanBusy:
            raise _bad("This folder is already being scanned", status.HTTP_409_CONFLICT) from None
        return {"status": "finished", "stats": stats.to_dict()}
    try:
        job = svc.scan_background(rid)
    except ScanBusy:
        # Compatibility (plan §3.9, P2-M1): this route answered 200 "started" while the folder was being
        # scanned; the answer is still that, with the running scan's job (null when none is found).
        from mediamaster.activity.runner import runner

        return {"status": "started", "job": runner.running_reader("scan", f"wr:{rid}")}
    return {"status": "started", "job": job}


# --- naming (SPEC §6) ------------------------------------------------------------------


class NamingBody(BaseModel):
    preset: str = naming.DEFAULT_PRESET
    movie: str | None = None
    tv: str | None = None
    colon: str = Field(" - ", max_length=5)


def _naming_view(db) -> dict:
    cfg = get_setting(db, "naming") or {}
    preset = cfg.get("preset") or naming.DEFAULT_PRESET
    return {
        "preset": preset, "movie": cfg.get("movie"), "tv": cfg.get("tv"),
        "colon": cfg.get("colon", " - "),
        "presets": [{"id": p.id, "name": p.name, "movie": p.movie, "tv": p.tv}
                    for p in naming.PRESETS.values()],
        "tokens": list(naming.TOKENS),
    }


@router.get("/templates")
def get_templates(_: AuthDep, db: DbDep) -> dict:
    return _naming_view(db)


@router.put("/templates")
def put_templates(body: NamingBody, request: Request, _: AuthDep, db: DbDep) -> dict:
    if body.preset not in naming.PRESETS:
        raise _bad("Unknown preset.")
    for cat in ("movie", "tv"):
        tpl = getattr(body, cat)
        if tpl:
            try:
                naming.validate(tpl, cat)
            except naming.TemplateError as exc:
                raise _bad(f"{'Movie' if cat == 'movie' else 'TV'} template: {exc}") from None
    set_setting(db, "naming", body.model_dump())
    db.commit()
    plan_pending(db)  # destinations follow the new names (nothing moves in preview mode)
    _processor(request).kick()
    return _naming_view(db)


class PreviewBody(BaseModel):
    movie: str | None = None
    tv: str | None = None
    preset: str | None = None
    colon: str = " - "


@router.post("/templates/preview")
def preview_templates(body: PreviewBody, _: AuthDep) -> dict:
    """Live preview against sample filenames (SPEC §6.2)."""
    preset = naming.PRESETS.get(body.preset or naming.DEFAULT_PRESET, naming.PRESETS[naming.DEFAULT_PRESET])
    out = {}
    for cat in ("movie", "tv"):
        tpl = getattr(body, cat) or getattr(preset, cat)
        try:
            parts = naming.render_path(tpl, naming.SAMPLE_VALUES[cat], cat, body.colon)
            out[cat] = {"sample": naming.SAMPLE_NAMES[cat], "result": "/".join(parts), "error": None}
        except naming.TemplateError as exc:
            out[cat] = {"sample": naming.SAMPLE_NAMES[cat], "result": None, "error": str(exc)}
    return out


# --- browse (UI_SPEC §2) --------------------------------------------------------------


@router.get("/browse/groups")
def browse_groups(_: AuthDep, db: DbDep, view: View = "left", q: str | None = None,
                  limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    return views.list_groups(db, view, q, limit, offset)


@router.get("/browse/files")
def browse_files(_: AuthDep, db: DbDep, view: View = "left", q: str | None = None,
                 group: str | None = Query(None, pattern=r"^[igf]\d+$"),
                 limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    return views.list_files(db, view, q, limit, offset, group=group)


@router.get("/browse/folder")
def browse_folder(_: AuthDep, db: DbDep, path: str, view: View = "all", q: str | None = None,
                  limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    allowed = [Path(p) for p in views._root_parents(db)]
    if not any(Path(path) == a or Path(path).is_relative_to(a) for a in allowed):
        raise _bad("That folder is not one of your folders.")
    return views.folder_view(db, path, view, q, limit, offset)


# --- files ------------------------------------------------------------------------------


def _facts(db, m: MediaFile, parsed: dict | None, info: dict) -> dict:
    from mediamaster.organize.language import file_languages, normalize_list

    p = parsed or {}
    langs = file_languages(db, m, info)
    quality = " ".join(x for x in (info.get("resolution") or p.get("resolution"), p.get("source"),
                                   p.get("hdr"), (info.get("video_codec") or p.get("video_codec") or "")
                                   .upper() or None) if x) or None
    return {
        "quality": quality,
        "duration": info.get("duration"),
        "size": m.size,
        # SPEC §7: from ffprobe and external subtitle names; the name's hints only when the
        # file could not be read. Untagged tracks are counted so the UI can flag them.
        "audio": langs["audio"] or ([] if langs["probed"] else normalize_list(
            [x for x in p.get("language_hints", []) if not x.startswith("sub:") and len(x) <= 3])),
        "subtitles": langs["subs"] or ([] if langs["probed"] else normalize_list(
            [x[4:] for x in p.get("language_hints", []) if x.startswith("sub:")])),
        "audio_untagged": langs["audio_untagged"],
        "sub_untagged": langs["sub_untagged"],
        # Phase 7: languages heard by the opt-in speech detection, per untagged audio track.
        # Shown as "detected", never merged into "audio" (a real tag always wins).
        "audio_detected": _detected(db, m),
        "readable": not info.get("error") if info else None,
    }


def _detected(db, m: MediaFile) -> list[dict]:
    from mediamaster.models import SpeechDetection

    rows = db.scalars(select(SpeechDetection).where(SpeechDetection.media_file_id == m.id,
                                                    SpeechDetection.probe_key == m.probe_key)
                      .order_by(SpeechDetection.track))
    return [{"track": r.track, "status": r.status, "language": r.language,
             "confidence": round(r.confidence, 3)} for r in rows]


async def _ensure_probe(file_id: int) -> tuple[MediaFile | None, dict]:
    def _load():
        with new_session() as db:
            return db.get(MediaFile, file_id), libraries.allowed_roots(db)

    m, allowed = await asyncio.to_thread(_load)
    if m is None:
        return None, {}
    # ffprobe / ffmpeg only read files inside your folders (SPEC §13 rule 3; audit M4): a
    # symlink in a watched folder that points elsewhere gets no probe, poster or stills.
    if not libraries.is_allowed(Path(m.path), allowed):
        return m, {"error": "The file is outside your folders."}
    try:
        st = os.stat(m.path)
    except OSError:
        return m, {"error": "The file is no longer there."}
    key = media.probe_key(st)
    if m.media_info and m.probe_key == key:
        return m, json.loads(m.media_info)
    info = await media.probe(m.path)

    def _save():
        with new_session() as db:
            row = db.get(MediaFile, file_id)
            if row is not None:
                row.media_info, row.probe_key = json.dumps(info), key
                db.commit()

    await asyncio.to_thread(_save)
    return m, info


@router.get("/files/{file_id}")
async def get_file(file_id: int, _: AuthDep) -> dict:
    m, info = await _ensure_probe(file_id)
    if m is None:
        raise _bad("File not found", status.HTTP_404_NOT_FOUND)
    return await asyncio.to_thread(_file_detail, file_id, info)


def _file_detail(file_id: int, info: dict) -> dict:
    with new_session() as db:
        m = db.get(MediaFile, file_id)
        pn = db.get(ParsedNameRow, file_id)
        parsed = json.loads(pn.data) if pn else None
        out = _file_out(m)
        out["parsed"] = parsed
        row = db.execute(views._joined(select(views.STATUS, PlanRow, Match, Identity)
                                       .where(MediaFile.id == file_id))).first()
        st, plan, mt, ident = row if row else ("problem", None, None, None)
        roots = views._root_parents(db)
        out["ui"] = views.row_out(m, st, plan, mt, ident, roots)
        out["status"] = st
        out["facts"] = _facts(db, m, parsed, info)
        out["playable"] = media.browser_playable(info, m.path)
        out["match"] = None
        if mt is not None and ident is not None:
            src = SOURCES.get(ident.source)
            out["match"] = {
                "title": ident.title, "year": ident.year, "kind": ident.kind,
                "season": mt.season, "episodes": json.loads(mt.episodes or "[]"),
                "episode_title": mt.episode_title, "episode": views.episode_label(mt),
                "source": src.name if src else ident.source, "score": mt.score,
                "method": mt.method, "note": mt.note, "identity_id": ident.id,
            }
        out["plan"] = ({"action": plan.action, "dst": plan.dst, "dst_short": views.short_path(plan.dst, roots),
                        "status": plan.status, "reason": plan.reason} if plan else None)
        out["where_now"] = m.path
        out["duplicate_of"] = m.duplicate_of
        from mediamaster.models import DuplicateGroup, DuplicateMember

        out["duplicate_group_id"] = db.scalar(
            select(DuplicateGroup.id).join(DuplicateMember, DuplicateMember.group_id == DuplicateGroup.id)
            .where(DuplicateMember.media_file_id == file_id,
                   DuplicateGroup.status.in_(("open", "approved", "stale")))
            .order_by(DuplicateGroup.id.desc()))
        out["note"] = _note(m, mt, plan, st)
        out["can_undo"] = _latest_sort_op(db, file_id) is not None
        g = db.get(SeriesGroup, m.group_id) if m.group_id else None
        out["group"] = None
        if g is not None:
            counts = dict(db.execute(select(MediaFile.state, func.count()).where(
                MediaFile.group_id == g.id, MediaFile.gone_at.is_(None)).group_by(MediaFile.state)).all())
            review = db.scalar(select(ReviewItem).where(ReviewItem.series_group_id == g.id))
            out["group"] = {"id": g.id, "title": g.title, "year": g.year, "status": g.status,
                            "files": sum(counts.values()), "sorted": counts.get("applied", 0),
                            "candidates": json.loads(g.candidates or "[]"),
                            "review_id": review.id if review and review.status == "open" else None,
                            "reason": g.reason}
        return out


def _note(m: MediaFile, mt: Match | None, plan: PlanRow | None, st: str) -> str | None:
    if mt is not None and mt.note:
        return mt.note
    if plan is not None and plan.action == "move" and st == "ready":
        rule = None
        with new_session() as db:
            rule = db.get(WatchRule, m.watch_rule_id) if m.watch_rule_id else None
        if rule is not None and rule.library_id is not None:
            return "Found in the wrong place or with the wrong name inside your library; it will be moved."
    if st in ("waiting", "needs_you", "problem") and m.state_reason:
        return m.state_reason
    return None


def _video_info(file_id: int) -> tuple[MediaFile | None, dict]:
    with new_session() as db:
        m = db.get(MediaFile, file_id)
        return m, (json.loads(m.media_info) if m and m.media_info else {})


async def _frame_response(file_id: int, n: int | None) -> Response:
    m, info = await _ensure_probe(file_id)
    if m is None:
        raise _bad("File not found", status.HTTP_404_NOT_FOUND)
    if info.get("error") or not info.get("has_video"):
        raise _bad("No preview", status.HTTP_404_NOT_FOUND)
    key = f"{m.probe_key or m.path}"
    out = await media.frame(get_settings().config_dir, m.path, key, info.get("duration"), n)
    if out is None:
        raise _bad("No preview", status.HTTP_404_NOT_FOUND)
    return FileResponse(out, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/files/{file_id}/thumb")
async def file_thumb(file_id: int, _: StreamAuthDep) -> Response:
    return await _frame_response(file_id, None)


@router.get("/files/{file_id}/frames/{n}")
async def file_frame(file_id: int, n: int, _: StreamAuthDep) -> Response:
    """Stills at the start, 25%, 50% and 75% (n = 0..3), made when the file is opened."""
    if n not in range(len(media.STILL_POINTS)):
        raise _bad("Frames are numbered 0 to 3.", status.HTTP_404_NOT_FOUND)
    return await _frame_response(file_id, n)


@router.get("/files/{file_id}/stream")
def file_stream(file_id: int, _: StreamAuthDep) -> Response:
    """The original file with HTTP Range; no transcoding (UI_SPEC §3)."""
    with new_session() as db:
        m = db.get(MediaFile, file_id)
        allowed = libraries.allowed_roots(db)
    if m is None or m.role != "video":
        raise _bad("File not found", status.HTTP_404_NOT_FOUND)
    p = Path(m.path)
    if not p.is_file() or not libraries.is_allowed(p, allowed):
        raise _bad("The file is no longer there.", status.HTTP_404_NOT_FOUND)
    ctype = {".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
             ".mkv": "video/x-matroska", ".mov": "video/quicktime"}.get(p.suffix.lower(),
                                                                         "application/octet-stream")
    return FileResponse(p, media_type=ctype)


@router.post("/files/{file_id}/reprocess")
def reprocess(file_id: int, request: Request, _: AuthDep, db: DbDep) -> dict:
    """Try again: forget the match and plan (not the file) and identify it again."""
    m = db.get(MediaFile, file_id)
    if m is None:
        raise _bad("File not found", status.HTTP_404_NOT_FOUND)
    if m.state == "applied":
        raise _bad("This file is sorted; use Undo first.", status.HTTP_409_CONFLICT)
    plan = db.scalar(select(PlanRow).where(PlanRow.media_file_id == file_id))
    if plan is not None:
        db.delete(plan)
    db.query(Match).filter(Match.media_file_id == file_id).delete()
    if m.category and db.get(ParsedNameRow, file_id) is not None:
        m.state, m.state_reason, m.duplicate_of, m.group_id = "classified", None, None, None
    db.commit()
    _processor(request).kick()
    return {"ok": True}


def refused_response(exc: Exception) -> JSONResponse:
    """409 in plain words; a revert that refused every file lists each one and why."""
    body: dict = {"detail": str(exc)}
    if isinstance(exc, RevertRefused):
        body["refused"] = exc.refused
    if isinstance(exc, history.HistoryRefused):
        body |= exc.extra
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content=body)


@router.post("/files/{file_id}/undo")
def undo_one(file_id: int, _: AuthDep, db: DbDep, preview: bool | None = None,
             preview_token: str | None = None):
    """Undo: put the file back. In preview mode it lists what it would do (Phase 8)."""
    try:
        result = undo_file(db, file_id, preview=history.wants_preview(db, preview), token=preview_token)
    except (ApplyError, history.StaleToken, history.HistoryRefused) as exc:
        return refused_response(exc)
    if not result["preview"]:
        bus.publish("files", {"status": "undone"})
    return result


# --- organize run, plans, journal (SPEC §4.5, §4.6) ------------------------------------


@router.post("/organize/run")
async def organize_run(request: Request, _: AuthDep, wait: bool = False) -> dict:
    proc = _processor(request)
    if wait:
        await proc.wait_idle()
        return await proc.run_once()
    proc.kick()
    return {"status": "started"}


@router.get("/plans")
def list_plans(_: AuthDep, db: DbDep, status_: Literal["planned", "held", "applied", "duplicate", "failed"] | None =
               Query(None, alias="status"), limit: int = Query(100, ge=1, le=500),
               offset: int = Query(0, ge=0)) -> dict:
    conds = [PlanRow.status == status_] if status_ else []
    total = db.scalar(select(func.count()).select_from(PlanRow).where(*conds)) or 0
    rows = db.scalars(select(PlanRow).where(*conds).order_by(PlanRow.dst).limit(limit).offset(offset))
    return {"items": [{"file_id": p.media_file_id, "action": p.action, "src": p.src, "dst": p.dst,
                       "status": p.status, "reason": p.reason,
                       "sidecars": json.loads(p.sidecars or "[]")} for p in rows],
            "total": total, "limit": limit, "offset": offset}


class ApplyBody(BaseModel):
    file_ids: list[int] | None = Field(None, max_length=50000)
    preview_token: str | None = Field(None, max_length=64)


SORT_RESULT_DEFAULTS = {"applied": 0, "failed": 0, "skipped": 0, "batch": None, "errors": [],
                        "nfo_written": 0, "change_id": None, "preview": False}


def job_answer(job: dict, result: dict | None) -> dict:
    """The old response fields (from the job's result) with the job object added (plan §3.9)."""
    out = {**SORT_RESULT_DEFAULTS, **(result or {}), "job": job}
    out["preview"] = False
    return out


@router.post("/plans/apply")
async def plans_apply(body: ApplyBody, request: Request, _: AuthDep, preview: bool | None = None,
                      preview_token: str | None = None, async_: bool = Query(False, alias="async")):
    """Sort now. While preview mode is on this answers with the exact operations it would
    run; it sorts only with preview=false and the preview's token (Phase 8, SPEC 0.6:
    "nothing moves until you say so"). The sort runs as a job (Phase 10): this answers when the
    job has ended or paused, with its old fields and `job`; `?async=true` answers with the job."""
    from mediamaster.activity.runner import runner
    from mediamaster.organize.apply import start_sort_job

    proc = _processor(request)
    await proc.wait_idle()
    token = preview_token or body.preview_token

    def _go():
        with new_session() as db:
            planned = plan_sort(db, body.file_ids)
            steps = sort_steps(planned)
            if history.wants_preview(db, preview):
                return history.preview_payload(steps, title=f"Sort {len(planned)} files")
            history.check_token(db, steps, token)
            return start_sort_job(db, planned, file_ids=body.file_ids)

    try:
        started = await asyncio.to_thread(_go)
    except history.StaleToken as exc:
        return refused_response(exc)
    if "preview" in started and started.get("preview") is not None and "job" not in started:
        return started  # the preview answer changes nothing
    if async_:
        return JSONResponse(status_code=202, content={"job": started})
    done = await asyncio.to_thread(runner.wait, started["id"])
    bus.publish("files", {"status": "applied", "batch": (done.get("result") or {}).get("batch")})
    return job_answer(done, done.get("result"))


@router.get("/journal")
def journal(_: AuthDep, db: DbDep, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    conds = [JournalOp.op.in_(("move", "copy", "hardlink", "symlink", "nfo"))]
    total = db.scalar(select(func.count()).select_from(JournalOp).where(*conds)) or 0
    rows = db.scalars(select(JournalOp).where(*conds).order_by(JournalOp.id.desc()).limit(limit).offset(offset))
    return {"items": [{"id": j.id, "batch": j.batch, "file_id": j.media_file_id, "op": j.op,
                       "src": j.src, "dst": j.dst, "status": j.status, "error": j.error,
                       "at": iso_utc(j.created_at), "undone_at": iso_utc(j.undone_at)} for j in rows],
            "total": total, "limit": limit, "offset": offset}


@router.post("/journal/{op_id}/undo")
def journal_undo(op_id: int, _: AuthDep, db: DbDep, whole_batch: bool = False,
                 preview: bool | None = None, preview_token: str | None = None):
    j = db.get(JournalOp, op_id)
    if j is None:
        raise _bad("Journal entry not found", status.HTTP_404_NOT_FOUND)
    pv = history.wants_preview(db, preview)
    try:
        if whole_batch:
            result = undo_batch(db, j.batch, preview=pv, token=preview_token)
        else:
            if j.media_file_id is None:
                raise _bad("This entry has no file to put back.", status.HTTP_409_CONFLICT)
            result = undo_file(db, j.media_file_id, preview=pv, token=preview_token)
    except (ApplyError, history.StaleToken, history.HistoryRefused) as exc:
        return refused_response(exc)
    if not result.get("preview"):
        bus.publish("files", {"status": "undone"})
    return result


# --- titles (SPEC §10, §4.9 per-season expected / present / missing) -----------------


@router.get("/titles")
def titles(_: AuthDep, db: DbDep, category: Literal["movie", "tv", "anime"] | None = None,
           limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    conds = [MediaFile.gone_at.is_(None), MediaFile.role == "video"]
    if category:
        conds.append(Identity.category == category)
    stmt = (select(Identity, MediaFile.state, func.count()).join(Match, Match.identity_id == Identity.id)
            .join(MediaFile, MediaFile.id == Match.media_file_id).where(*conds)
            .group_by(Identity.id, MediaFile.state))
    by: dict[int, dict] = {}
    for ident, st, n in db.execute(stmt):
        row = by.setdefault(ident.id, {"id": ident.id, "title": ident.title, "year": ident.year,
                                       "category": ident.category, "kind": ident.kind, "counts": {}})
        row["counts"][st] = n
    items = sorted(by.values(), key=lambda r: r["title"].casefold())
    return {"items": items[offset:offset + limit], "total": len(items), "limit": limit, "offset": offset}


@router.get("/titles/{identity_id}")
def title_detail(identity_id: int, _: AuthDep, db: DbDep) -> dict:
    ident = db.get(Identity, identity_id)
    if ident is None:
        raise _bad("Title not found", status.HTTP_404_NOT_FOUND)
    present: dict[tuple[int, int], int] = {}
    for mt in db.scalars(select(Match).join(MediaFile, MediaFile.id == Match.media_file_id)
                         .where(Match.identity_id == identity_id, MediaFile.gone_at.is_(None))):
        for e in json.loads(mt.episodes or "[]"):
            present[(mt.season, e)] = mt.media_file_id
    seasons: dict[int, dict] = {}
    for e in db.scalars(select(EpisodeRow).where(EpisodeRow.identity_id == identity_id)):
        s = seasons.setdefault(e.season or 0, {"season": e.season or 0, "expected": 0, "present": 0, "missing": []})
        s["expected"] += 1
        if (e.season, e.episode) in present:
            s["present"] += 1
        else:
            s["missing"].append(e.episode)
    return {"id": ident.id, "title": ident.title, "year": ident.year, "category": ident.category,
            "kind": ident.kind, "seasons": [seasons[k] for k in sorted(seasons)]}


# --- review (SPEC §4.8, UI_SPEC §2 Needs you) -----------------------------------------


@router.get("/review")
def review_list(_: AuthDep, db: DbDep, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    conds = [ReviewItem.status == "open"]
    total = db.scalar(select(func.count()).select_from(ReviewItem).where(*conds)) or 0
    rows = db.execute(select(ReviewItem, SeriesGroup).join(SeriesGroup, SeriesGroup.id == ReviewItem.series_group_id)
                      .where(*conds).order_by(ReviewItem.id).limit(limit).offset(offset)).all()
    items = []
    for item, g in rows:
        n = db.scalar(select(func.count()).select_from(MediaFile).where(
            MediaFile.group_id == g.id, MediaFile.state == "needs_review", MediaFile.gone_at.is_(None))) or 0
        items.append({"id": item.id, "group_id": g.id, "title": g.title, "year": g.year,
                      "category": g.category, "reason": item.reason, "files": n,
                      "candidates": json.loads(g.candidates or "[]")})
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _providers(category: str, scheduler) -> dict:
    from mediamaster.sources.registry import build_provider

    out = {}
    with new_session() as db:
        order = get_order(db)[category]
    for sid, enabled in order:
        sdef = SOURCES.get(sid)
        if enabled and sdef and sdef.built and Category(category) in sdef.categories:
            try:
                out[sid] = build_provider(sid, scheduler, lane=INTERACTIVE)
            except SourceError:
                continue
    return out


def _review_group(review_id: int) -> tuple[int, str, str]:
    with new_session() as db:
        item = db.get(ReviewItem, review_id)
        if item is None:
            raise _bad("Review item not found", status.HTTP_404_NOT_FOUND)
        g = db.get(SeriesGroup, item.series_group_id)
        return g.id, g.category, g.memo_key


class ChooseBody(BaseModel):
    source: str
    ext_id: str = Field(max_length=64)
    remember: bool = True
    # Anime only: "entries" keeps the chosen entry as its own series folder (SPEC §4.9).
    layout: Literal["seasons", "entries"] | None = None


@router.post("/review/{review_id}/choose")
async def review_choose(review_id: int, body: ChooseBody, request: Request, _: AuthDep) -> dict:
    """The answer applies to the whole series group and is remembered (SPEC §4.8)."""
    gid, category, memo = await asyncio.to_thread(_review_group, review_id)
    return await _choose(gid, category, memo, body, request)


def _file_group(file_id: int) -> tuple[int, str, str]:
    with new_session() as db:
        m = db.get(MediaFile, file_id)
        if m is None or m.group_id is None:
            raise _bad("This file has not been identified yet.", status.HTTP_409_CONFLICT)
        if m.state == "applied":
            raise _bad("This file is sorted; use Undo first, then change the match.",
                       status.HTTP_409_CONFLICT)
        g = db.get(SeriesGroup, m.group_id)
        return g.id, g.category, g.memo_key


@router.post("/files/{file_id}/choose")
async def file_choose(file_id: int, body: ChooseBody, request: Request, _: AuthDep) -> dict:
    """Change match: same as answering the review question for the file's series group."""
    gid, category, memo = await asyncio.to_thread(_file_group, file_id)
    return await _choose(gid, category, memo, body, request)


async def _choose(gid: int, category: str, memo: str, body: ChooseBody, request: Request) -> dict:
    provs = _providers(category, request.app.state.scheduler)
    prov = provs.get(body.source)
    if prov is None:
        raise _bad("That source is switched off or not available.")

    def _inp():
        with new_session() as db:
            return load_group(db, gid)[1]

    inp = await asyncio.to_thread(_inp)
    try:
        if category == "anime":
            from mediamaster.organize.pipeline import resolve_anime_group

            dec = await resolve_anime_group(new_session, list(provs.values()), inp,
                                            forced=body.ext_id, layout=body.layout,
                                            forced_source=body.source)
        else:
            dec = await Identifier([prov]).from_details(inp, prov, body.ext_id, "user")
    except SourceError as exc:
        raise _bad(exc.message, status.HTTP_502_BAD_GATEWAY) from None
    except ValueError as exc:
        raise _bad(str(exc)) from None
    if dec.details is None:
        raise _bad(dec.reason or "That title does not fit these files.")
    dec.status = "matched"
    dec.reason = None

    def _save() -> dict:
        with new_session() as db:
            for m in db.scalars(select(MediaFile).where(MediaFile.group_id == gid,
                                                        MediaFile.state.in_(("planned", "skipped")))):
                m.state = "matched"  # re-planned against the new answer
            db.commit()
            matched, review = save_decision(db, gid, dec, "user")
            if body.remember:
                src, ext = dec.details.source, dec.details.ext_id
                if category == "anime":
                    src, ext = body.source, body.ext_id  # the chosen entry, not the series
                ident = db.scalar(select(Identity).where(Identity.source == src,
                                                         Identity.ext_id == ext))
                if ident is None and category == "anime":
                    ident = Identity(source=src, ext_id=ext, category="anime", kind="series",
                                     title=dec.details.title, year=dec.details.year,
                                     external_ids="{}", episodes_loaded=False)
                    db.add(ident)
                    db.flush()
                action = "entry_folder" if body.layout == "entries" else "match"
                db.add(MatchRule(pattern=memo, category=category, identity_id=ident.id if ident else None,
                                 action=action, pinned=True))
                db.commit()
            plan_pending(db)
            return {"matched": matched, "still_need_you": review}

    result = await asyncio.to_thread(_save)
    bus.publish("files", {"status": "review"})
    return result


class SearchBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    year: int | None = Field(None, ge=1870, le=2100)


@router.post("/review/{review_id}/search")
async def review_search(review_id: int, body: SearchBody, request: Request, _: AuthDep) -> dict:
    _gid, category, _memo = await asyncio.to_thread(_review_group, review_id)
    return await _search(category, body, request)


@router.post("/files/{file_id}/search")
async def file_search(file_id: int, body: SearchBody, request: Request, _: AuthDep) -> dict:
    _gid, category, _memo = await asyncio.to_thread(_file_group, file_id)
    return await _search(category, body, request)


async def _search(category: str, body: SearchBody, request: Request) -> dict:
    kind = Kind.MOVIE if category == "movie" else Kind.SERIES
    out, errors = [], []
    for sid, prov in _providers(category, request.app.state.scheduler).items():
        try:
            for c in (await prov.search(body.title, body.year, kind))[:5]:
                out.append({"source": sid, "ext_id": c.ext_id, "title": c.title, "year": c.year,
                            "kind": str(c.kind)})
        except SourceError as exc:
            errors.append(exc.message)
        if len(out) >= 5:
            break
    return {"items": out[:10], "errors": errors}


@router.post("/review/{review_id}/skip")
def review_skip(review_id: int, _: AuthDep, db: DbDep, remember: bool = True) -> dict:
    """Leave it here: the files stay where they are; remembered for later files."""
    item = db.get(ReviewItem, review_id)
    if item is None:
        raise _bad("Review item not found", status.HTTP_404_NOT_FOUND)
    g = db.get(SeriesGroup, item.series_group_id)
    n = leave_group(db, g.id)
    if remember:
        db.add(MatchRule(pattern=g.memo_key, category=g.category, action="leave", pinned=True))
        db.commit()
    bus.publish("files", {"status": "review"})
    return {"left": n}


# --- match rules ----------------------------------------------------------------------


def _rule_out(db, r: MatchRule) -> dict:
    ident = db.get(Identity, r.identity_id) if r.identity_id else None
    cat, title, year = (r.pattern.split("|") + ["", "", ""])[:3]
    return {"id": r.id, "pattern": r.pattern, "name": f"{title}{f' ({year})' if year else ''}",
            "category": r.category, "action": r.action, "pinned": r.pinned,
            "identity": {"id": ident.id, "title": ident.title, "year": ident.year, "source": ident.source}
            if ident else None}


@router.get("/match-rules")
def match_rules(_: AuthDep, db: DbDep, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)) -> dict:
    total = db.scalar(select(func.count()).select_from(MatchRule)) or 0
    rows = db.scalars(select(MatchRule).order_by(MatchRule.id.desc()).limit(limit).offset(offset))
    return {"items": [_rule_out(db, r) for r in rows], "total": total, "limit": limit, "offset": offset}


class RulePatch(BaseModel):
    pinned: bool | None = None


@router.patch("/match-rules/{rule_id}")
def patch_rule(rule_id: int, body: RulePatch, _: AuthDep, db: DbDep) -> dict:
    r = db.get(MatchRule, rule_id)
    if r is None:
        raise _bad("Rule not found", status.HTTP_404_NOT_FOUND)
    if body.pinned is not None:
        r.pinned = body.pinned
    db.commit()
    return _rule_out(db, r)


@router.delete("/match-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rule(rule_id: int, _: AuthDep, db: DbDep) -> Response:
    r = db.get(MatchRule, rule_id)
    if r is None:
        raise _bad("Rule not found", status.HTTP_404_NOT_FOUND)
    db.delete(r)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- about ------------------------------------------------------------------------------


@router.get("/about")
def about(_: AuthDep, db: DbDep) -> dict:
    order = get_order(db)
    enabled = {sid for rows in order.values() for sid, on in rows if on}
    credits = [{"id": s.id, "name": s.name, "text": s.attribution.text, "url": s.attribution.url}
               for s in SOURCES.values() if s.id in enabled and s.attribution]
    return {"name": "mediaMaster", "version": __version__, "credits": credits,
            "ffmpeg": media.tool("ffmpeg") is not None, "ffprobe": media.tool("ffprobe") is not None}

