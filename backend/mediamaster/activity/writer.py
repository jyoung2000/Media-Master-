"""Writers as jobs (Phase 10 part 4, prompt "Runs as a job"). A restore, a revert, an Undo or a quarantine
restore is started through `runner.start` with its lock keys (the roots its paths touch, sorted), and its
body plans again and runs at once, so a lock or a claim is checked when it plans and when it runs.

The route keeps its old answer (plan §3.9, the compatibility rule): the old fields at the top, plus `job`.
A refusal found by the body is the job's result and becomes the route's 409, with the same `detail`."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse

from mediamaster import history
from mediamaster.activity.keys import keys_for
from mediamaster.activity.runner import JobConflict, runner
from mediamaster.db import new_session
from mediamaster.organize.apply import ApplyError, RevertRefused


def _refusal(exc: Exception) -> dict:
    """The 409 body of a refusal, as the routes have always answered it (organize_routes.refused_response)."""
    body: dict = {"detail": str(exc)}
    if isinstance(exc, RevertRefused):
        body["refused"] = exc.refused
    if isinstance(exc, history.HistoryRefused):
        body |= exc.extra
    return body


REFUSALS = (ApplyError, RevertRefused, history.HistoryRefused, history.StaleToken)


def start(kind: str, title: str, paths: list[str], body: Callable[[Any], dict], *,
          async_: bool = False, items: list[tuple[int | None, str, int]] | None = None) -> Any:
    """Start the writer as a job with the lock keys of `paths`. Waits for it unless `async_`."""
    with new_session() as d:
        keys = keys_for(d, [p for p in paths if p])

    def run(ctx) -> dict:
        try:
            return body(ctx)  # the job's result (the runner keeps what the body returns)
        except REFUSALS as exc:
            return {"refusal": _refusal(exc)}

    try:
        job = runner.start(kind, title, who="you", items=list(items or []), lock_keys=sorted(set(keys)),
                           run=run)
    except JobConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    if async_:
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={"job": job, "job_id": job.get("id")})
    done = runner.wait(job["id"], timeout=170)
    if done.get("status") == "failed":  # a fault, not a refusal: say so, with the runner's words
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, done.get("reason") or "The job failed.")
    res = done.get("result") or {}
    if "refusal" in res:
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content={**res["refusal"], "job": done})
    return {**res, "job": done}
