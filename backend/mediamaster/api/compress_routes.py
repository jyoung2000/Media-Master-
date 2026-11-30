"""Phase 9 API: Compress (plan docs/plans/phase9-plan.md §5), under /api/v1/compress.

Preview mode follows Phase 8: `preview` and `preview_token` query parameters. Queuing
(`POST /jobs`) and "Purge now" (`POST /purge`) preview while preview mode is on and run only
with the preview's token. Scan, Test, the lists, status, pause, resume and cancel change no
media file and run as usual (cancel only removes the app's own `.part`)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select

from mediamaster import history
from mediamaster.activity.runner import JobConflict, runner
from mediamaster.api.organize_routes import refused_response
from mediamaster.auth import AuthDep, DbDep
from mediamaster.compress import ACTIVE, codec_of, images, keep_days, preset_of, probe, swap
from mediamaster.compress.scan import est_saving_sql
from mediamaster.compress.service import Busy, REDETECT_BUSY, candidate_json, get_service, jobs_json
from mediamaster.models import CompressCandidate, CompressJob
from mediamaster.organize import libraries
from mediamaster.settings_store import get_setting

router = APIRouter(prefix="/api/v1/compress")

Kind = Literal["video", "image"]
Preset = Literal["transparent", "balanced", "smaller"]
Codec = Literal["hevc", "av1"]
IMAGES_OFF = "Image optimizing is switched off in Settings."
NO_FOLDERS = "Add your folders in Settings first."
NONE_OK = "None of these files can be compressed."
NO_ORIGINALS = "There are no originals in quarantine."
NO_AV1 = "AV1 is not available with this ffmpeg."


class ScanBody(BaseModel):
    kind: Literal["video", "image", "all"] = "all"


class TestBody(BaseModel):
    candidate_ids: list[int] = Field(min_length=1, max_length=20)
    preset: Preset | None = None
    codec: Codec | None = None


class JobsBody(BaseModel):
    kind: Kind
    candidate_ids: list[int] | None = Field(default=None, max_length=50000)
    all: bool = False
    q: str | None = Field(default=None, max_length=200)
    preset: Preset | None = None
    codec: Codec | None = None


class QueueBody(BaseModel):
    kind: Kind | None = None
    job_ids: list[int] | None = Field(default=None, max_length=50000)


class PurgeBody(BaseModel):
    kind: Kind | None = None
    job_ids: list[int] | None = Field(default=None, max_length=50000)


def _job_header(job: dict | None) -> dict:
    """A 202 answer keeps its body and adds `job` there (plan §3.9); the header stays for old callers."""
    return {"X-Job-Id": str(job["id"])} if job else {}


def _conflict(detail: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={"detail": detail, **extra})


def _video_ready(db, codec: str = "hevc") -> str | None:
    """None when this codec can be encoded; otherwise the 409 words."""
    caps = probe.capabilities(db)
    if not caps["ffmpeg"]["found"]:
        return probe.NO_FFMPEG
    if not caps["hevc"]["available"]:
        return probe.NO_ENCODER_409
    if codec == "av1" and not caps["av1"]["available"]:
        return NO_AV1
    return None


def _images_ready(db) -> str | None:
    if not get_setting(db, "compress_images"):
        return IMAGES_OFF
    caps = probe._images()
    if not (caps["png"] or caps["jpeg"]):
        return images.TOOLS_MISSING
    return None


# --- capabilities -------------------------------------------------------------------------------


@router.get("/capabilities")
def capabilities(_: AuthDep, db: DbDep) -> dict:
    if probe.state() == "probing":
        return probe.public(probe.saved_or_none(db), "probing")
    return probe.public(probe.capabilities(db))


@router.post("/capabilities/redetect")
def redetect(_: AuthDep, db: DbDep):
    if get_service().video_busy():
        return _conflict(REDETECT_BUSY)
    return probe.public(probe.capabilities(db, force=True))


# --- scan and candidates --------------------------------------------------------------------------


@router.post("/scan")
def scan(_: AuthDep, db: DbDep, body: ScanBody | None = None, wait: bool = False):
    kind = (body or ScanBody()).kind
    if not libraries.roots(db):
        return _conflict(NO_FOLDERS)
    images_on = bool(get_setting(db, "compress_images"))
    if kind == "image" and not images_on:
        return _conflict(IMAGES_OFF)
    kinds = {"video", "image"} if kind == "all" else {kind}
    if not images_on:
        kinds.discard("image")
    svc = get_service()
    try:
        if wait:
            return svc.scan_now(kinds, kind)
        job = svc.start_scan(kinds, kind)
    except Busy as exc:
        return _conflict(str(exc))
    return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={"scanning": True, "job": job}, headers=_job_header(job))


STATE_FILTER = {"ready": ("ready",), "queued": ("queued", "running"), "done": ("done",),
                "skipped": ("skipped", "unsupported", "not_worth_it", "failed", "restored")}


@router.get("/candidates")
def candidates(_: AuthDep, db: DbDep, kind: Kind,
               state: Literal["ready", "queued", "done", "skipped", "all"] = "ready",
               q: str | None = Query(None, max_length=200),
               sort: Literal["size", "saving", "name", "path", "bitrate"] = "size",
               dir: Literal["asc", "desc"] = "desc", limit: int = Query(100, ge=1, le=500),
               offset: int = Query(0, ge=0)) -> dict:
    preset = preset_of(db)
    C = CompressCandidate
    conds = [C.kind == kind, C.gone.is_(False)]
    if state != "all":
        conds.append(C.state.in_(STATE_FILTER[state]))
    q = (q or "").strip()
    if q:
        conds.append(C.path.contains(q, autoescape=True))
    est = case((C.state == "ready", est_saving_sql(preset)), else_=0) if kind == "video" else None
    total, size, saving = db.execute(select(func.count(), func.coalesce(func.sum(C.size), 0),
                                            func.coalesce(func.sum(est), 0) if est is not None else func.count())
                                     .where(*conds)).one()
    folder = func.rtrim(C.path, func.replace(C.path, "/", ""))  # the path up to its last "/"
    name = func.lower(func.substr(C.path, func.length(folder) + 1))
    col = {"size": C.size, "saving": est if est is not None else C.size, "name": name, "path": C.path,
           "bitrate": C.bitrate}[sort]
    order = col.asc() if dir == "asc" else col.desc()
    rows = list(db.scalars(select(C).where(*conds).order_by(order, C.id).limit(limit).offset(offset)))
    latest = {}
    if rows:
        sub = (select(func.max(CompressJob.id)).where(CompressJob.candidate_id.in_([r.id for r in rows]))
               .group_by(CompressJob.candidate_id))
        jobs = list(db.scalars(select(CompressJob).where(CompressJob.id.in_(sub))))
        latest = {j.candidate_id: o for j, o in zip(jobs, jobs_json(db, jobs))}
    items = [candidate_json(r, preset, latest.get(r.id)) for r in rows]
    return {"total": total or 0,
            "totals": {"files": total or 0, "bytes": int(size or 0),
                       "est_saving_bytes": int(saving or 0) if kind == "video" else None},
            "items": items}


# --- test ----------------------------------------------------------------------------------------


@router.post("/test")
def test(body: TestBody, _: AuthDep, db: DbDep, wait: bool = False):
    preset, codec = preset_of(db, body.preset), codec_of(db, body.codec)
    why = _video_ready(db, codec)
    if why:
        return _conflict(why)
    ok, refused = [], []
    for cid in dict.fromkeys(body.candidate_ids):
        c = db.get(CompressCandidate, cid)
        if c is None:
            refused.append({"id": cid, "reason": "There is no such file."})
        elif c.kind != "video":
            refused.append({"id": cid, "reason": "Only videos can be tested."})
        elif c.gone:
            refused.append({"id": cid, "reason": "The file is no longer there; scan again."})
        elif not c.duration:
            refused.append({"id": cid, "reason": c.reason or "This file has not been read; scan again."})
        else:
            ok.append(cid)
    svc = get_service()
    if wait:
        res = svc.run_tests_now(ok, preset, codec)
        return {"queued": 0, "results": res["results"], "refused": refused, "job": res["job"]}
    job = svc.queue_tests(ok, preset, codec)
    return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={"queued": len(ok), "refused": refused, "job": job},
                        headers=_job_header(job))


# --- jobs ----------------------------------------------------------------------------------------


@router.post("/jobs")
def queue_jobs(body: JobsBody, _: AuthDep, db: DbDep, preview: bool | None = None,
               preview_token: str | None = None, wait: bool = False):
    kind = body.kind
    preset, codec = preset_of(db, body.preset), codec_of(db, body.codec)
    why = _images_ready(db) if kind == "image" else _video_ready(db, codec)
    if why:
        return _conflict(why)
    steps, cands, refused = swap.plan_jobs(db, kind=kind, candidate_ids=body.candidate_ids, all_=body.all,
                                           q=(body.q or "").strip() or None)
    if not steps:
        return _conflict(NONE_OK, refused=refused)
    # The token also covers what the preview promised beyond the file list: the preset and
    # codec the files are encoded with, and how long their originals are kept.
    bound = steps + [history.Step("settings", kind, f"{preset}/{codec}" if kind == "video" else "",
                                  keep_days(db))]
    if history.wants_preview(db, preview):
        out = history.preview_payload(steps, **swap.preview_extra(db, kind, steps, cands, preset))
        out["preview_token"] = history.token_of(bound)
        return out
    try:
        history.check_token(db, bound, preview_token)
    except history.StaleToken as exc:
        return refused_response(exc)
    if all(s.will != "ok" for s in steps):
        return _conflict(NONE_OK, refused=refused)
    approved = bool(get_setting(db, "dry_run"))  # queued by the preview's Apply: the user's say-so
    job_ids, lost = swap.create_jobs(db, kind, steps, cands, preset=preset, codec=codec)
    refused = refused + lost
    if not job_ids:
        return _conflict(NONE_OK, refused=refused)
    svc = get_service()
    if approved:
        svc.approve(kind, job_ids)
    out = {"preview": False, "queued": len(job_ids), "job_ids": job_ids, "refused": refused}
    activity = svc.open_queue_job(kind, job_ids)  # the run's job (plan §3.9): video or optimize_images
    if wait:
        svc.run_now(kind, job_ids)
        db.expire_all()
        jobs = list(db.scalars(select(CompressJob).where(CompressJob.id.in_(job_ids)).order_by(CompressJob.id)))
        out["jobs"] = jobs_json(db, jobs)
        out["job"] = runner.job(activity["id"]) if activity else None
    else:
        svc.kick(kind)
        out["job"] = activity
    svc.publish_queue(kind)
    return out


@router.get("/jobs")
def list_jobs(_: AuthDep, db: DbDep, kind: Kind | None = None, status_: str | None = Query(None, alias="status",
                                                                                           max_length=200),
              limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0),
              order: Literal["newest", "oldest"] = "newest") -> dict:
    """Newest first by default; `order=oldest` lists the queue in the order it runs."""
    conds = []
    if kind:
        conds.append(CompressJob.kind == kind)
    if status_:
        wanted = set()
        for s in status_.split(","):
            s = s.strip()
            wanted |= set(ACTIVE) if s == "active" else {s}
        conds.append(CompressJob.status.in_(wanted))
    total = db.scalar(select(func.count()).select_from(CompressJob).where(*conds)) or 0
    by = [CompressJob.id.desc() if order == "newest" else CompressJob.id.asc()]
    if not status_:
        by.insert(0, case((CompressJob.status.in_(ACTIVE), 0), else_=1))
    jobs = list(db.scalars(select(CompressJob).where(*conds).order_by(*by).limit(limit).offset(offset)))
    return {"total": total, "items": jobs_json(db, jobs)}


# --- queue control -----------------------------------------------------------------------------


@router.post("/pause")
def pause(_: AuthDep, db: DbDep, body: QueueBody | None = None):
    svc = get_service()
    try:
        svc.pause((body or QueueBody()).kind)
    except JobConflict as exc:  # a check in progress: Pause is not offered (plan §3.4)
        return _conflict(exc.detail)
    return svc.queues_json(db)


@router.post("/resume")
def resume(_: AuthDep, db: DbDep, body: QueueBody | None = None) -> dict:
    svc = get_service()
    svc.resume((body or QueueBody()).kind)
    return svc.queues_json(db)


@router.post("/cancel")
def cancel(_: AuthDep, db: DbDep, body: QueueBody | None = None) -> dict:
    b = body or QueueBody()
    svc = get_service()
    n = svc.cancel(b.kind, b.job_ids)
    db.expire_all()
    return svc.queues_json(db) | {"cancelled": n}


@router.get("/status")
def compress_status(_: AuthDep, db: DbDep) -> dict:
    return get_service().status(db)


# --- purge -------------------------------------------------------------------------------------


@router.post("/purge")
def purge(_: AuthDep, db: DbDep, body: PurgeBody | None = None, preview: bool | None = None,
          preview_token: str | None = None, async_: bool = Query(False, alias="async")):
    """"Purge now". A real run is a quarantine_clear job (Phase 10): it re-checks each original's
    replacement when it runs. This answers when the job has ended, with the old fields and `job`;
    `?async=true` answers with the job at once."""
    b = body or PurgeBody()
    if not swap.originals(db, job_ids=b.job_ids, kind=b.kind):
        return _conflict(NO_ORIGINALS)
    try:
        if history.wants_preview(db, preview):
            return swap.purge_originals(db, preview=True, token=preview_token, job_ids=b.job_ids, kind=b.kind)
        job = swap.start_purge_originals_job(db, token=preview_token, job_ids=b.job_ids, kind=b.kind)
    except history.StaleToken as exc:
        return refused_response(exc)
    if async_:
        return JSONResponse(status_code=202, content={"job": job})
    done = runner.wait(job["id"])
    return {**(done.get("result") or {}), "job": done}
