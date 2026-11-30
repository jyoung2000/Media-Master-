"""The organization backup, export side (Phase 10 part 4, plan §6.3, §6.9, §K): start an export job,
and download its file. The import routes come in a later part.

The export file is removed after its download (the response's background task), or after a day
(`export.sweep_old`, run when an export starts)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from mediamaster.activity.runner import JobBusy, runner
from mediamaster.auth import AuthDep, DbDep
from mediamaster.backup import export as EX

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
    path = EX.export_file(job_id)
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This backup is no longer there. Export it again.")
    name = f"mediamaster-backup-{datetime.now(UTC):%Y-%m-%d}.mmbackup"
    return FileResponse(path, media_type="application/octet-stream", filename=name,
                        background=BackgroundTask(EX.discard_export, job_id))
