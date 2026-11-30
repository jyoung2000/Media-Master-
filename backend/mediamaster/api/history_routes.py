"""Phase 8 API (SPEC 0.6 §10 History): the list of changes, one change with its operations,
Revert / Restore of a change or of one file, the quarantine summary and cleanup.

Every action previews while preview mode is on (or with preview=true) and runs only with
preview=false and the preview's token."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from mediamaster import history
from mediamaster.api.organize_routes import refused_response
from mediamaster.auth import AuthDep, DbDep
from mediamaster.events import bus
from mediamaster.models import ChangeSet, JournalOp
from mediamaster.organize.apply import ApplyError, revert_ops

router = APIRouter(prefix="/api/v1")


@router.get("/history")
def list_history(_: AuthDep, db: DbDep, kind: str | None = Query(None, max_length=80),
                 revertible: bool | None = None, q: str | None = Query(None, max_length=200),
                 limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    return history.list_changes(db, kind=kind, revertible=revertible, q=(q or "").strip() or None,
                                limit=limit, offset=offset)


@router.get("/quarantine/summary")
def quarantine_summary(_: AuthDep, db: DbDep) -> dict:
    return history.quarantine_summary(db)


@router.post("/quarantine/cleanup")
def quarantine_cleanup(_: AuthDep, db: DbDep, preview: bool | None = None,
                       preview_token: str | None = None, async_: bool = Query(False, alias="async")):
    """Remove quarantined files outside the revert window and past the day limit. A real run is a
    job (Phase 10, quarantine_clear): this answers when it has ended, with the old fields and `job`;
    `?async=true` answers with the job at once."""
    from mediamaster.activity.runner import runner

    try:
        if history.wants_preview(db, preview):
            out = history.purge_quarantine(db, preview=True)
        else:
            job = history.start_quarantine_job(db, token=preview_token)
            if async_:
                return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={"job": job})
            done = runner.wait(job["id"])
            out = {**(done.get("result") or {}), "job": done}
    except history.StaleToken as exc:
        return refused_response(exc)
    if not out["preview"]:
        bus.publish("files", {"status": "changed"})
    return out


def _get(db, change_id: int) -> ChangeSet:
    cs = db.get(ChangeSet, change_id)
    if cs is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such change.")
    return cs


@router.get("/history/{change_id}")
def get_change(change_id: int, _: AuthDep, db: DbDep, limit: int = Query(100, ge=1, le=500),
               offset: int = Query(0, ge=0)) -> dict:
    return history.change_detail(db, _get(db, change_id), limit=limit, offset=offset)


def _done_ops(db, batches: list[str]) -> list[JournalOp]:
    return list(db.scalars(select(JournalOp).where(JournalOp.batch.in_(batches), JournalOp.status == "done")))


def _check(db, cs: ChangeSet, window: set[int]) -> None:
    wn = history.why_not(cs, window)
    if wn is not None:
        raise history.HistoryRefused(history.refusal_words(db, wn), why_not=wn)


def _run(db, ops, *, kind: str, preview: bool | None, token: str | None, title: str):
    try:
        out = revert_ops(db, ops, kind=kind, preview=history.wants_preview(db, preview), token=token,
                         title=title)
    except (ApplyError, history.StaleToken) as exc:
        return refused_response(exc)
    if not out["preview"]:
        bus.publish("files", {"status": "undone"})
        bus.publish("duplicates", {"status": "changed"})
    return out


@router.post("/history/{change_id}/revert")
def revert_change(change_id: int, _: AuthDep, db: DbDep, preview: bool | None = None,
                  preview_token: str | None = None, with_newer: bool = False):
    """Revert a sort / undo, or restore removed duplicates from quarantine, as one new
    change. `with_newer` is accepted and ignored (Phase 10 part 4, plan §5.5): a file moved
    by a newer change is followed to where it is now."""
    cs = _get(db, change_id)
    try:
        _check(db, cs, history.window_ids(db))
    except history.HistoryRefused as exc:
        return refused_response(exc)
    # Phase 9: restoring compressed files is a restore too (the originals come back).
    # Phase 10 part 4: no overlap refusal; with_newer is accepted and ignored (plan §5.5). Each
    # file is followed by its chain to where it is now.
    kind = "restore" if cs.kind in ("duplicates", "compress") else "revert"
    title = (f"Restored: {cs.title}" if kind == "restore" else f"Reverted: {cs.title}")
    return _run(db, _done_ops(db, [cs.batch]), kind=kind, preview=preview,
                token=preview_token, title=title)


@router.post("/history/ops/{op_id}/revert")
def revert_op(op_id: int, _: AuthDep, db: DbDep, preview: bool | None = None,
              preview_token: str | None = None):
    """Put this file back / Restore this file: the file's own rows in that change."""
    j = db.get(JournalOp, op_id)
    if j is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such operation.")
    cs = history.change_of(db, j.batch)
    if cs is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such change.")
    if j.status != "done" or j.op not in history.REVERSIBLE_OPS:
        return refused_response(history.HistoryRefused("This step can't be reverted."))
    if j.unit is not None:  # Phase 9: a compress job's rows (the original and the new file)
        ops = list(db.scalars(select(JournalOp).where(JournalOp.batch == j.batch, JournalOp.unit == j.unit,
                                                      JournalOp.status == "done")))
    elif j.media_file_id is not None:
        ops = list(db.scalars(select(JournalOp).where(JournalOp.batch == j.batch,
                                                      JournalOp.media_file_id == j.media_file_id,
                                                      JournalOp.status == "done")))
    else:
        ops = [j]
    try:
        _check(db, cs, history.window_ids(db))
    except history.HistoryRefused as exc:
        return refused_response(exc)
    from pathlib import Path

    q = next((o for o in ops if o.op == "quarantine"), None)
    name = Path((q or j).src or j.dst).name
    kind = "restore" if cs.kind in ("duplicates", "compress") else "revert"
    title = f"Restored {name} from quarantine" if kind == "restore" else f"Put back {name}"
    return _run(db, ops, kind=kind, preview=preview, token=preview_token, title=title)


# --- Phase 10 part 4: restore that follows the file (plan §5.4, §5.5, §5.8) ----------------


class RestoreBody(BaseModel):
    mode: str = Field("original", pattern="^(original|renamed|to_folder)$")
    folder: str | None = Field(None, max_length=4096)
    confirm_changed: bool = False
    preview: bool | None = None
    preview_token: str | None = None


class QuarantineRestoreBody(RestoreBody):
    op_ids: list[int] = Field(default_factory=list, max_length=5000)


def _restore(db, starts: list[JournalOp], body: RestoreBody, title: str):
    from mediamaster.restore import follow

    plans = follow.plan(db, starts, mode=body.mode, folder=body.folder, confirm_changed=body.confirm_changed)
    steps = [fr.step() for fr in plans]
    refused = [{"path": fr.place, "reason": fr.reason, "op_id": fr.start.id,
                "candidates": fr.candidates} for fr in plans if fr.state == "refused"]
    if history.wants_preview(db, body.preview):
        return history.preview_payload(steps, title=title, refused=refused)
    try:
        history.check_token(db, steps, body.preview_token)
    except history.StaleToken as exc:
        return refused_response(exc)
    if not any(fr.state == "ok" for fr in plans):
        return refused_response(history.HistoryRefused(
            refused[0]["reason"] if refused else "There is nothing to restore.", refused=refused))
    out = follow.run(db, plans, title=title)
    bus.publish("files", {"status": "undone"})
    bus.publish("history", {"status": "changed"})
    return {**out, "preview": False, "refused": refused}


@router.post("/history/ops/{op_id}/restore")
def restore_op(op_id: int, body: RestoreBody, _: AuthDep, db: DbDep):
    """Restore this file to the name and place it had (or renamed, or to a folder), from wherever
    it is now (plan §5.4). One restore change."""
    from pathlib import Path

    from mediamaster.restore.follow import STEP_OPS

    j = db.get(JournalOp, op_id)
    if j is None or j.op not in STEP_OPS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such operation.")
    name = Path(j.src or j.dst).name
    return _restore(db, [j], body, f"Restored {name}")


@router.post("/history/{change_id}/restore")
def restore_change(change_id: int, body: RestoreBody, _: AuthDep, db: DbDep):
    """Restore every file of a change to its earlier state, from wherever each one is now."""
    from mediamaster.restore.follow import own_rows

    cs = _get(db, change_id)
    starts = list(own_rows(db, cs.batch).values())
    return _restore(db, starts, body, f"Restored: {cs.title}")


@router.post("/quarantine/restore")
def restore_quarantine(body: QuarantineRestoreBody, _: AuthDep, db: DbDep):
    """Put files back from quarantine (their own original place, renamed, or to a folder), for
    any recorded quarantine row still in quarantine, inside the window or not (plan §8.4)."""
    rows = list(db.scalars(select(JournalOp).where(JournalOp.id.in_(body.op_ids), JournalOp.op == "quarantine",
                                                   JournalOp.status == "done").order_by(JournalOp.id)))
    return _restore(db, rows, body, f"Restored {len(rows)} files from quarantine")
