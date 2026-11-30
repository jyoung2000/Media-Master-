"""The organization backup (Phase 10 part 4, plan §6.3 to §6.9, §K): the export (start, download) and the
import (upload, re-plan, apply).

The export file is removed after its download (the response's background task), or after a day
(`export.sweep_old`, run when an export starts). The import upload is the raw request body (a file
of type application/octet-stream): multipart parsing would need a package this app does not carry.
The upload is kept for a day or until its apply, at `<data>/.mediamaster-tmp/import-<plan job>.mmbackup`."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from mediamaster.activity.runner import JobBusy, runner
from mediamaster.auth import AuthDep, DbDep
from mediamaster.backup import apply as IM
from mediamaster.backup import export as EX
from mediamaster.backup import format as F
from mediamaster.backup import plan as P

router = APIRouter(prefix="/api/v1")


@router.post("/backup/export", status_code=status.HTTP_202_ACCEPTED)
def start_backup_export(_: AuthDep, db: DbDep) -> dict:
    """Start the export of the library's organization (a `backup_export` job). Returns the job."""
    try:
        job = EX.start(db)
    except JobBusy:
        raise HTTPException(status.HTTP_409_CONFLICT, "A backup is already being exported.") from None
    return {"job": job}


@router.get("/backup/export/{job_id}/download")
def download_backup_export(job_id: int, _: AuthDep) -> FileResponse:
    job = runner.job(job_id)
    if job is None or job["kind"] != EX.KIND:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such backup export.")
    if job["status"] != "done":
        raise HTTPException(status.HTTP_409_CONFLICT, "This backup is not ready yet.")
    try:
        path = EX.export_file(job_id)
    except EX.TmpUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This backup is no longer there. Export it again.")
    name = f"mediamaster-backup-{datetime.now(UTC):%Y-%m-%d}.mmbackup"
    return FileResponse(path, media_type="application/octet-stream", filename=name,
                        background=BackgroundTask(EX.discard_export, job_id))


# --- import ----------------------------------------------------------------------------------------


class ImportPlanBody(BaseModel):
    rules: list[str] | None = Field(None, max_length=64)
    folder_map: dict[str, int | None] = Field(default_factory=dict)
    choices: dict[str, int | None] = Field(default_factory=dict)


class ImportApplyBody(BaseModel):
    plan_job_id: int
    preview_token: str = Field(max_length=300)
    rules: list[str] = Field(default_factory=list, max_length=64)
    folder_map: dict[str, int | None] = Field(default_factory=dict)
    choices: dict[str, int | None] = Field(default_factory=dict)


@router.post("/backup/import", status_code=status.HTTP_202_ACCEPTED)
async def start_backup_import(request: Request, _: AuthDep) -> dict:
    """Upload a backup (the raw file as the body) and start its plan (a `backup_plan` job). The result
    holds the preview token, the counts and the first page of each outcome."""
    try:
        tmp = P.new_upload_path()
    except EX.TmpUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    written = 0
    try:
        with open(tmp, "wb") as out:
            async for chunk in request.stream():
                written += len(chunk)
                if written > F.MAX_FILE:
                    raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, F.TOO_LARGE)
                out.write(chunk)
    except BaseException:
        P.discard_upload(tmp)
        raise
    return {"job": P.start_upload(tmp)}


@router.post("/backup/import/{plan_job_id}/plan", status_code=status.HTTP_202_ACCEPTED)
def replan_backup_import(plan_job_id: int, body: ImportPlanBody, _: AuthDep) -> dict:
    """Re-plan from the upload kept for `plan_job_id`, with the choices made in the preview. Its result
    holds the new preview token."""
    try:
        job = P.start_replan(plan_job_id, rules=body.rules, folder_map=body.folder_map, choices=body.choices)
    except P.PreviewGone:
        raise HTTPException(status.HTTP_404_NOT_FOUND, P.EXPIRED) from None
    except EX.TmpUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    return {"job": job}


@router.post("/backup/import/apply", status_code=status.HTTP_202_ACCEPTED)
def apply_backup_import(body: ImportApplyBody, _: AuthDep, db: DbDep) -> dict:
    """Apply a preview (a `backup_import` job). 409 when the inputs changed since the preview; 404 when the
    upload is gone. A file that changed since the preview is refused alone, with outcome `stale`."""
    try:
        job = IM.start(db, plan_job_id=body.plan_job_id, preview_token=body.preview_token, rules=body.rules,
                       folder_map=body.folder_map, choices=body.choices)
    except P.PreviewGone:
        raise HTTPException(status.HTTP_404_NOT_FOUND, P.EXPIRED) from None
    except IM.StaleImport as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except EX.TmpUnavailable as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None
    return {"job": job}
