"""The activity model's endpoints (Phase 10 part 2, plan §3.6, §4): one snapshot, the job list and
items, and Pause, Resume and Stop for one job."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select

from mediamaster import sizes
from mediamaster.activity import kinds as K
from mediamaster.activity.runner import JobConflict, JobNotFound, NeedsConfirm, runner
from mediamaster.auth import AuthDep, DbDep
from mediamaster.models import Job, JobItem

router = APIRouter(prefix="/api/v1")


class StopBody(BaseModel):
    confirm: bool = False


@router.get("/activity")
def activity(_: AuthDep) -> dict[str, Any]:
    """The whole picture in one call: the bar, the queue, what finished, and the folder sizes."""
    return runner.snapshot()


@router.get("/sizes")
def sizes_view(_: AuthDep, db: DbDep) -> dict[str, Any]:
    """Live folder sizes (plan §4). Reads the totals only; no folder is listed."""
    return {"rows": sizes.snapshot(db)}


@router.get("/jobs")
def list_jobs(_: AuthDep, db: DbDep, status_: str | None = Query(None, alias="status", max_length=12),
              kind: str | None = Query(None, max_length=24), limit: int = Query(50, ge=1, le=200),
              offset: int = Query(0, ge=0)) -> dict[str, Any]:
    conds = []
    if status_:
        conds.append(Job.status == status_)
    if kind:
        conds.append(Job.kind == kind)
    total = db.scalar(select(func.count()).select_from(Job).where(*conds)) or 0
    rows = db.scalars(select(Job).where(*conds).order_by(Job.id.desc()).offset(offset).limit(limit)).all()
    return {"items": [runner._job_dict(db, j) for j in rows], "total": total}


@router.get("/jobs/{job_id}")
def get_job(job_id: int, _: AuthDep, db: DbDep) -> dict[str, Any]:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return runner._job_dict(db, job)


@router.get("/jobs/{job_id}/items")
def job_items(job_id: int, _: AuthDep, db: DbDep, state: str | None = Query(None, max_length=12),
              outcome: str | None = Query(None, max_length=24), offset: int = Query(0, ge=0),
              limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    if db.get(Job, job_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    conds = [JobItem.job_id == job_id]
    if state:
        conds.append(JobItem.state == state)
    if outcome:
        conds.append(JobItem.outcome == outcome)
    total = db.scalar(select(func.count()).select_from(JobItem).where(*conds)) or 0
    rows = db.scalars(select(JobItem).where(*conds).order_by(JobItem.seq).offset(offset).limit(limit)).all()
    return {"items": [{"id": r.id, "seq": r.seq, "media_file_id": r.media_file_id, "path": r.path,
                       "size": r.size, "state": r.state, "reason": r.reason, "outcome": r.outcome}
                      for r in rows], "total": total}


def _conflict(exc: JobConflict) -> HTTPException:
    if isinstance(exc, JobNotFound):  # P2-M9: an unknown job is 404, not a conflict
        return HTTPException(status.HTTP_404_NOT_FOUND, exc.detail)
    return HTTPException(status.HTTP_409_CONFLICT, exc.detail)


@router.post("/jobs/{job_id}/pause", status_code=status.HTTP_202_ACCEPTED)
def pause_job(job_id: int, _: AuthDep) -> dict[str, Any]:
    try:
        return {"job": runner.pause(job_id)}
    except JobConflict as exc:
        raise _conflict(exc) from None


@router.post("/jobs/{job_id}/resume", status_code=status.HTTP_202_ACCEPTED)
def resume_job(job_id: int, _: AuthDep) -> dict[str, Any]:
    try:
        return {"job": runner.resume(job_id)}
    except JobConflict as exc:
        raise _conflict(exc) from None


@router.post("/jobs/{job_id}/stop", status_code=status.HTTP_202_ACCEPTED)
def stop_job(job_id: int, _: AuthDep, body: StopBody | None = None) -> dict[str, Any]:
    confirm = bool(body and body.confirm)
    try:
        return {"job": runner.stop(job_id, confirm=confirm)}
    except NeedsConfirm as exc:  # the shape of plan §3.6: {detail: "needs_confirm", question}
        return JSONResponse(status_code=status.HTTP_409_CONFLICT,
                            content={"detail": "needs_confirm", "question": exc.question})
    except JobConflict as exc:
        raise _conflict(exc) from None


KIND_NAMES = tuple(K.KINDS)
