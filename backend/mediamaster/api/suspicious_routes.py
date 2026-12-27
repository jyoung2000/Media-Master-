"""The Security tab's routes: find suspicious files, list them, remove them.

`GET /suspicious` is the tab's page. `POST /suspicious/scan` runs the check as a reader job.
`POST /suspicious/remove` and its legacy alias quarantine by default. Opting out also
requires a confirmation for the specific files.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from mediamaster import history, suspicious
from mediamaster.api.organize_routes import refused_response
from mediamaster.auth import AuthDep, DbDep
from mediamaster.events import bus

router = APIRouter(prefix="/api/v1")


class ChosenBody(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=5000)


@router.get("/suspicious")
def list_suspicious(_: AuthDep, db: DbDep, limit: int = Query(50, ge=1, le=200),
                    offset: int = Query(0, ge=0),
                    severity: str | None = Query(None, pattern=r"^(high|medium|low)$"),
                    folder: str | None = None, library: str | None = None) -> dict:
    """The suspicious files found by the last check: worst first, with where each one is, how big
    it is, why it was flagged, and both dates (when mediaMaster first saw it, and the file's own)."""
    return suspicious.list_items(db, limit, offset, severity, folder, library)


@router.post("/suspicious/scan")
def scan_suspicious(_: AuthDep, async_: bool = Query(False, alias="async")) -> dict:
    from mediamaster.activity.runner import JobBusy, runner

    try:
        job = suspicious.start_scan_job()
    except JobBusy as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    if async_:
        return {"job": job}
    return {"job": runner.wait(job["id"])}


@router.post("/suspicious/remove")
def remove_suspicious(body: ChosenBody, _: AuthDep, db: DbDep, preview: bool | None = None,
                      preview_token: str | None = Query(None, max_length=128), confirm_permanent: bool = False) -> dict:
    """Remove flagged files under the same policy as library deletions."""
    try:
        if not history.wants_preview(db, preview):
            history.check_removal(db, preview_token, confirm_permanent)
        out = suspicious.quarantine(db, body.ids, preview=history.wants_preview(db, preview), token=preview_token)
    except history.StaleToken as exc:
        return refused_response(exc)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if out.get("preview"):
        return out
    bus.publish("suspicious", {"status": "changed"})
    bus.publish("files", {"status": "changed"})
    return out


@router.post("/suspicious/delete")
def delete_suspicious(body: ChosenBody, _: AuthDep, db: DbDep, preview: bool = True,
                      preview_token: str | None = Query(None, max_length=128), confirm_permanent: bool = False) -> dict:
    """Compatibility endpoint. The same policy applies to both removal routes."""
    try:
        if not preview:
            history.check_removal(db, preview_token, confirm_permanent)
        out = suspicious.force_delete(db, body.ids, preview=preview, token=preview_token)
    except history.StaleToken as exc:
        return refused_response(exc)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if not out.get("preview"):
        bus.publish("suspicious", {"status": "changed"})
        bus.publish("files", {"status": "changed"})
    return out
