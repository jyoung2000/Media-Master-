"""Phase 7 settings: spoken-language detection (SPEC §7) and NFO files."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool

from mediamaster.auth import AuthDep, DbDep
from mediamaster.events import bus
from mediamaster.settings_store import get_setting, set_setting
from mediamaster.speech import SETTING as SPEECH_SETTING

router = APIRouter(prefix="/api/v1")


def _worker(request: Request):
    w = getattr(request.app.state, "speech_worker", None)
    if w is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The speech worker is not running.")
    return w


class SpeechBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("/speech")
def speech_status(request: Request, _: AuthDep, db: DbDep) -> dict:
    return _worker(request).status(db)


@router.put("/speech")
def speech_set(body: SpeechBody, request: Request, _: AuthDep, db: DbDep) -> dict:
    """Turn detection on or off. Turning it on downloads the model once (size shown first in
    the UI) and starts the worker; off stops it after the current file."""
    w = _worker(request)
    set_setting(db, SPEECH_SETTING, body.enabled)
    db.commit()
    w.kick(delay=False)
    out = w.status(db)
    bus.publish("speech", {"state": out["state"]})
    return out


@router.post("/speech/model")
def speech_download_now(request: Request, _: AuthDep, db: DbDep) -> dict:
    """Try the model download again now (after a failure it otherwise waits a day)."""
    w = _worker(request)
    if not get_setting(db, SPEECH_SETTING):
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Turn spoken-language detection on first; the model downloads then.")
    w.kick(delay=False, force_download=True)
    return w.status(db)


@router.post("/speech/run")
def speech_run_now(request: Request, _: AuthDep, db: DbDep) -> dict:
    w = _worker(request)
    w.kick(delay=False)
    return w.status(db)


# --- NFO files ---------------------------------------------------------------------------


@router.get("/nfo")
def nfo_status(_: AuthDep, db: DbDep) -> dict:
    from mediamaster.organize import nfo

    return {"enabled": bool(get_setting(db, nfo.SETTING)),
            "dry_run": bool(get_setting(db, "dry_run")),
            "written": nfo.written_count(db)}


@router.post("/nfo/run")
def nfo_run(_: AuthDep, db: DbDep, apply: bool = False, async_: bool = Query(False, alias="async")):
    """Write NFO files for files sorted before NFO writing was turned on. Use apply=true for an explicit
    write independent of the legacy dry_run default. A real run is an nfo job (Phase 10):
    this answers when it has ended, with the old fields and `job`; `?async=true` answers with the
    job at once."""
    from mediamaster.activity.runner import runner
    from mediamaster.organize import nfo

    if not get_setting(db, nfo.SETTING):
        raise HTTPException(status.HTTP_409_CONFLICT, "Turn on NFO files first.")
    if not apply and get_setting(db, "dry_run"):
        res = nfo.write_for_files(db, nfo.sorted_file_ids(db))
        res["dry_run"] = True
        return res
    job = nfo.start_nfo_job(db, nfo.sorted_file_ids(db))
    if async_:
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={"job": job})
    done = runner.wait(job["id"])
    return {**(done.get("result") or {}), "dry_run": False, "job": done}
