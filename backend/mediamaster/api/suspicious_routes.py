"""The Security tab's routes: find suspicious files, list them, remove them.

`GET /suspicious` is the tab's page. `POST /suspicious/scan` runs the check as a reader job.
`POST /suspicious/remove` moves the chosen files to quarantine (restorable). `POST
/suspicious/delete` removes them for good and always needs the token of a confirmed preview, so
nothing is ever deleted without the dialog the user said yes to.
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
                    severity: str | None = Query(None, pattern=r"^(high|medium|low)$")) -> dict:
    """The suspicious files found by the last check: worst first, with where each one is, how big
    it is, why it was flagged, and both dates (when mediaMaster first saw it, and the file's own)."""
    return suspicious.list_items(db, limit, offset, severity)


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
                      preview_token: str | None = Query(None, max_length=128)) -> dict:
    """Remove: each file moves to its library's quarantine folder, so it can be restored. In preview
    mode it lists the moves first; the run needs that preview's token (SPEC §17.1)."""
    try:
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
                      preview_token: str | None = Query(None, max_length=128)) -> dict:
    """Force delete: no quarantine. Always a preview first; a real run needs that preview's token."""
    try:
        out = suspicious.force_delete(db, body.ids, preview=preview, token=preview_token)
    except history.StaleToken as exc:
        return refused_response(exc)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if not out.get("preview"):
        bus.publish("suspicious", {"status": "changed"})
        bus.publish("files", {"status": "changed"})
    return out
