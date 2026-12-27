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
from mediamaster.activity import writer
from mediamaster.api.organize_routes import refused_response
from mediamaster.auth import AuthDep, DbDep
from mediamaster.db import new_session
from mediamaster.events import bus
from mediamaster.models import ChangeSet, JournalOp
from mediamaster.organize.apply import ApplyError, RevertRefused, revert_ops

router = APIRouter(prefix="/api/v1")


@router.get("/history")
def list_history(_: AuthDep, db: DbDep, kind: str | None = Query(None, max_length=80),
                 revertible: bool | None = None, q: str | None = Query(None, max_length=200),
                 limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 file: str | None = Query(None, max_length=6500, description="a file's uid, or several separated by commas: every change of them, oldest first"),
                 folder: str | None = Query(None, max_length=4096, description="changes that touched a file under this folder")) -> dict:
    """The changes, newest first. `with_newer` is accepted and ignored on every route (plan §5.5).
    Each change says `superseded` (a later restore passed some of its files); each file step with
    `now_at` is where the file is now when that differs from where the change left it."""
    return history.list_changes(db, kind=kind, revertible=revertible, q=(q or "").strip() or None,
                                limit=limit, offset=offset, file=file, folder=folder)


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


def _check(db, cs: ChangeSet, *, quarantined_original: bool = False) -> None:
    wn = history.why_not(cs)
    if quarantined_original and cs.kind == "compress" and wn == history.TOO_OLD:
        return  # Explicit recovery of a retained original is independent of History expiry.
    if wn is not None:
        raise history.HistoryRefused(history.refusal_words(db, wn), why_not=wn)


def _run(db, ops, *, kind: str, preview: bool | None, token: str | None, title: str,
         job_kind: str | None = None, async_: bool = False, quarantined_original: bool = False):
    """A revert or a restore of these rows. A preview answers at once; a run is a job (`job_kind`,
    Phase 10 part 4): the job plans again with its own claims, checks the token and runs."""
    if history.wants_preview(db, preview):
        try:
            return revert_ops(db, ops, kind=kind, preview=True, token=token, title=title)
        except RevertRefused as exc:  # nothing to revert (R2-I2): the answer says so, as a 409
            return refused_response(exc)
    ids = [o.id for o in ops]
    paths = [p for o in ops for p in (o.src, o.dst)]

    def job(ctx):
        with new_session() as d2:
            rows = history.rows_by_id(d2, ids)
            if len(rows) != len(ids) or any(j.status != "done" for j in rows):
                raise history.StaleToken(history.STALE)
            for batch in {j.batch for j in rows}:
                change = history.change_of(d2, batch)
                if not change:
                    raise history.HistoryRefused(history.BACKFILLED)
                _check(d2, change, quarantined_original=quarantined_original)
            out = revert_ops(d2, rows, kind=kind, preview=False, token=token, title=title,
                             job_id=ctx.job_id, ctx=ctx)
            if any(j.op == "setting" for j in rows):
                from mediamaster.api.routes import _public
                from mediamaster.organize.plan import plan_pending

                if any(j.src.startswith("naming\t") for j in rows):
                    plan_pending(d2)
                bus.publish("settings", _public(d2).model_dump())
        bus.publish("files", {"status": "undone"})
        bus.publish("duplicates", {"status": "changed"})
        return out

    # one item per file the revert plans (R2-M4): the activity bar counts them, and each file is claimed
    from mediamaster.organize import libraries
    from mediamaster.organize.apply import plan_revert

    groups = plan_revert(db, ops, libraries.allowed_roots(db))
    items = [(g.fid, g.inv[0].src, sum(int(i.j.size or 0) for i in g.inv)) for g in groups if not g.refused and g.inv]
    return writer.start(job_kind or kind, title, paths, job, async_=async_, items=items)


@router.post("/history/{change_id}/revert")
def revert_change(change_id: int, _: AuthDep, db: DbDep, preview: bool | None = None,
                  preview_token: str | None = None, with_newer: bool = False, async_: bool = Query(False, alias="async")):
    """Revert a sort / undo, or restore removed duplicates from quarantine, as one new
    change. `with_newer` is accepted and ignored (Phase 10 part 4, plan §5.5): a file moved
    by a newer change is followed to where it is now."""
    cs = _get(db, change_id)
    try:
        _check(db, cs)
    except history.HistoryRefused as exc:
        return refused_response(exc)
    # Phase 9: restoring compressed files is a restore too (the originals come back).
    # Phase 10 part 4: no overlap refusal; with_newer is accepted and ignored (plan §5.5). Each
    # file is followed by its chain to where it is now.
    kind = "restore" if cs.kind in ("duplicates", "compress") else "revert"
    title = (f"Restored: {cs.title}" if kind == "restore" else f"Reverted: {cs.title}")
    return _run(db, _done_ops(db, [cs.batch]), kind=kind, preview=preview,
                token=preview_token, title=title, async_=async_)


@router.post("/history/ops/{op_id}/revert")
def revert_op(op_id: int, _: AuthDep, db: DbDep, preview: bool | None = None,
              preview_token: str | None = None, async_: bool = Query(False, alias="async")):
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
        _check(db, cs)
    except history.HistoryRefused as exc:
        return refused_response(exc)
    from pathlib import Path

    q = next((o for o in ops if o.op == "quarantine"), None)
    name = Path((q or j).src or j.dst).name
    if j.op == "setting":
        name = j.src.partition("\t")[0].replace("_", " ")
    kind = "restore" if cs.kind in ("duplicates", "compress") else "revert"
    title = f"Restored {name} from quarantine" if kind == "restore" else f"Put back {name}"
    return _run(db, ops, kind=kind, preview=preview, token=preview_token, title=title, async_=async_)


# --- Phase 10 part 4: restore that follows the file (plan §5.4, §5.5, §5.8) ----------------


class RestoreBody(BaseModel):
    mode: str = Field("original", pattern="^(original|renamed|to_folder)$")
    folder: str | None = Field(None, max_length=4096)
    confirm_changed: bool = False
    # a file that cannot be told apart (plan §5.8): the operation's id (as a string) and the path the user
    # picked from its candidates; the pick is proven again before anything moves
    pick: dict[str, str] | None = Field(None, max_length=50)
    preview: bool | None = None
    preview_token: str | None = None


class QuarantineRestoreBody(RestoreBody):
    op_ids: list[int] = Field(default_factory=list, max_length=5000)
    selection: dict | None = None
    restore_original: bool = False


class ItemsRestoreBody(RestoreBody):
    originals_only: bool = False
    selection: dict | None = None


def _restore(db, starts: list[JournalOp], body: RestoreBody, title: str, *, async_: bool = False,
             refused_before: list[dict] | None = None, quarantine: bool = False):
    """Plan here (the answer, the preview, the refusals); the run is a job `restore` that plans again
    with its own claims and checks the token, so a file moved, locked or claimed since is refused."""
    from mediamaster.restore import follow

    picks = {}
    for k, v in (body.pick or {}).items():
        if not (k.isdigit() and isinstance(v, str) and 0 < len(v) <= 4096):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "A pick is an operation id and a path.")
        picks[int(k)] = v
    kw = dict(mode=body.mode, folder=body.folder, confirm_changed=body.confirm_changed, pick=picks)
    plans = follow.plan(db, starts, **kw)
    steps = [fr.step() for fr in plans]
    refused = list(refused_before or []) + [
        {"path": fr.place, "reason": fr.reason, "op_id": fr.start.id,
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
    ids = [s.id for s in starts]
    paths = [p for fr in plans for p in (fr.place, fr.target) if p]

    def job(ctx):
        from mediamaster.activity.runner import runner

        with new_session() as d2:
            starts2 = history.rows_by_id(d2, ids)
            if len(starts2) != len(ids):
                raise history.StaleToken(history.STALE)
            if not quarantine:
                for batch in {j.batch for j in starts2}:
                    history.guard(d2, history.change_of(d2, batch))
            plans2 = follow.plan(d2, starts2, job_id=ctx.job_id, **kw)
            history.check_token(d2, [fr.step() for fr in plans2], body.preview_token)
            if not any(fr.state == "ok" for fr in plans2):
                raise history.HistoryRefused(next((fr.reason for fr in plans2 if fr.reason), "There is nothing to restore."))
            refused2 = [{"path": fr.place, "reason": fr.reason, "op_id": fr.start.id, "candidates": fr.candidates}
                        for fr in plans2 if fr.state == "refused"]
            out = follow.run(d2, plans2, title=title, ctx=ctx)
            for fr in plans:  # a file planned at the preview and not run now: its item is skipped
                if fr.state == "ok":
                    runner.mark_item(ctx.job_id, fr.place, "skipped", "Not restored: the plan changed since the preview.")
        bus.publish("files", {"status": "undone"})
        bus.publish("history", {"status": "changed"})
        return {**out, "preview": False, "refused": refused2}

    # one item per file the plan will move (plan §3.3): the activity bar counts them to the total
    items = [(fr.start.media_file_id, fr.place, int(fr.size or 0)) for fr in plans if fr.state == "ok"]
    return writer.start("restore", title, paths, job, async_=async_, items=items)


@router.post("/history/ops/{op_id}/restore")
def restore_op(op_id: int, body: RestoreBody, _: AuthDep, db: DbDep, async_: bool = Query(False, alias="async")):
    """Restore this file to the name and place it had (or renamed, or to a folder), from wherever
    it is now (plan §5.4). One restore change."""
    from pathlib import Path

    from mediamaster.restore.follow import STEP_OPS

    j = db.get(JournalOp, op_id)
    if j is None or j.op not in STEP_OPS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "There is no such operation.")
    name = Path(j.src or j.dst).name
    cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == j.batch))
    if cs is not None:  # the History window and why_not apply to a restore of a change (P4-I2, §5.5)
        try:
            _check(db, cs)
        except history.HistoryRefused as exc:
            return refused_response(exc)
    return _restore(db, [j], body, f"Restored {name}", async_=async_)


@router.post("/history/{change_id}/restore")
def restore_change(change_id: int, body: RestoreBody, _: AuthDep, db: DbDep,
                   async_: bool = Query(False, alias="async")):
    """Restore every file of a change to its earlier state, from wherever each one is now."""
    from mediamaster.restore.follow import own_rows

    cs = _get(db, change_id)
    try:  # the window and why_not, as a revert has them (P4-I2); /quarantine/restore is not limited
        _check(db, cs)
    except history.HistoryRefused as exc:
        return refused_response(exc)
    starts = list(own_rows(db, cs.batch).values())
    return _restore(db, starts, body, f"Restored: {cs.title}", async_=async_)


@router.post("/items/restore")
def restore_items(body: ItemsRestoreBody, _: AuthDep, db: DbDep, async_: bool = Query(False, alias="async")):
    """The same restore for a selection of Files items: each file's own row in its latest change
    (plan §8.4). A file whose latest change has no step row is left out."""
    from mediamaster.filemgr import listing
    from mediamaster.models import MediaFile
    from mediamaster.restore.follow import DONE_LIKE, STEP_OPS, own_rows

    if body.originals_only:
        from mediamaster.models import CompressCandidate, CompressJob

        selection = body.selection or {}
        if listing.picture_selection(selection):
            candidates = listing.pictures(db, selection).with_only_columns(CompressCandidate.id)
        else:
            try:
                mids = listing.resolve(db, selection)
            except ValueError as exc:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
            candidates = select(CompressCandidate.id).where(
                CompressCandidate.kind == "video", CompressCandidate.gone.is_(False),
                CompressCandidate.path.in_(select(MediaFile.path).where(MediaFile.id.in_(mids))))
        originals = list(db.scalars(select(JournalOp).select_from(CompressCandidate)
            .join(CompressJob, CompressJob.id == listing._latest_job())
            .join(JournalOp, JournalOp.id == CompressJob.op_id)
            .where(CompressCandidate.id.in_(candidates), CompressCandidate.state == "done",
                   CompressJob.status == "done", JournalOp.op == "quarantine",
                   JournalOp.status == "done").order_by(JournalOp.id)))
        if not originals:
            return refused_response(history.HistoryRefused("No compressed original is available to restore."))
        # A compression must reverse the swap and quarantine steps together.
        # The ordinary file history chain deliberately refuses this operation.
        try:
            for batch in {row.batch for row in originals}:
                change = history.change_of(db, batch)
                if not change or change.kind != "compress":
                    raise history.HistoryRefused("The compression record is missing.")
                _check(db, change)
        except history.HistoryRefused as exc:
            return refused_response(exc)
        units = {(row.batch, row.unit) for row in originals}
        ops = [op for op in db.scalars(select(JournalOp).where(
            JournalOp.unit.in_([row.unit for row in originals]), JournalOp.status == "done"))
               if (op.batch, op.unit) in units]
        return _run(db, ops, kind="restore", preview=body.preview, token=body.preview_token,
                    title=f"Restored {len(originals)} originals", async_=async_)

    try:
        ids = listing.resolve(db, body.selection or {})
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    starts: list[JournalOp] = []
    for mid in ids:
        m = db.get(MediaFile, mid)
        if m is None:
            continue
        last = db.scalar(select(JournalOp).where(JournalOp.uid == m.uid, JournalOp.op.in_(STEP_OPS),
                                                 JournalOp.status.in_(DONE_LIKE)).order_by(JournalOp.id.desc()))
        if last is None:
            continue
        starts.append(own_rows(db, last.batch).get(m.uid, last))
    if not starts:
        return refused_response(history.HistoryRefused("There is nothing to restore in this selection."))
    # R2-I3: the window and why_not apply per file, as the History routes apply them (plan §8.4). A
    # refused file is left out and listed with its words; the others run.
    kept: list[JournalOp] = []
    refused: list[dict] = []
    for st in starts:
        cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == st.batch))
        try:
            if cs is not None:
                _check(db, cs)
        except history.HistoryRefused as exc:
            refused.append({"path": st.src or st.dst, "reason": str(exc), "op_id": st.id, "candidates": []})
            continue
        kept.append(st)
    if not kept:  # every file is refused: 409, as a History route answers, with each file and its words
        exc = history.HistoryRefused("No file in this selection can be restored. Each one is listed with its words.",
                                     refused=refused)
        return refused_response(exc)
    return _restore(db, kept, body, f"Restored {len(kept)} files", async_=async_, refused_before=refused)


class QuarantineDeleteBody(BaseModel):
    op_ids: list[int] = Field(default_factory=list, max_length=5000)
    paths: list[str] = Field(default_factory=list, max_length=500)


@router.post("/quarantine/delete")
def delete_quarantine(body: QuarantineDeleteBody, _: AuthDep, db: DbDep, preview: bool = True,
                      preview_token: str | None = Query(None, max_length=128)):
    """Force delete chosen quarantined files for good (`op_ids` recorded rows, `paths` unrecorded files in a
    quarantine folder). Always a preview first, whatever preview mode is: a real run needs preview=false
    and the token of that preview. Nothing outside a quarantine folder is ever removed."""
    from mediamaster.filemgr import quarantine as Q

    try:
        out = Q.force_delete(db, body.op_ids, body.paths, preview=preview, token=preview_token)
    except history.StaleToken as exc:
        return refused_response(exc)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if not out["preview"]:
        bus.publish("files", {"status": "changed"})
    return out


@router.post("/quarantine/restore")
def restore_quarantine(body: QuarantineRestoreBody, _: AuthDep, db: DbDep, async_: bool = Query(False, alias="async")):
    """Put files back from quarantine (their own original place, renamed, or to a folder), for
    any recorded quarantine row still in quarantine, inside the window or not (plan §8.4). Takes
    `op_ids` (the quarantine rows), or a `selection` of Files items (their quarantine rows)."""
    from mediamaster.filemgr import listing

    ids = list(body.op_ids)
    if body.selection is not None:
        try:
            mids = listing.resolve(db, body.selection)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        ids += [j.id for j in db.scalars(select(JournalOp).where(
            JournalOp.media_file_id.in_(mids), JournalOp.op == "quarantine", JournalOp.status == "done"))]
    rows = list(db.scalars(select(JournalOp).where(JournalOp.id.in_(ids), JournalOp.op == "quarantine",
                                                   JournalOp.status == "done").order_by(JournalOp.id)))
    if body.restore_original or any(j.unit is not None for j in rows):
        # Restore both sides of a compression swap, never move an original over its replacement.
        if (not body.restore_original or len(rows) != 1 or rows[0].unit is None
                or body.mode != "original" or body.selection is not None):
            return refused_response(history.HistoryRefused("Choose one compressed file and use Restore original."))
        row = rows[0]
        cs = history.change_of(db, row.batch)
        if cs is None or cs.kind != "compress":
            return refused_response(history.HistoryRefused("The compression record is missing."))
        try:
            _check(db, cs, quarantined_original=True)
        except history.HistoryRefused as exc:
            return refused_response(exc)
        ops = list(db.scalars(select(JournalOp).where(JournalOp.batch == row.batch,
            JournalOp.unit == row.unit, JournalOp.status == "done")))
        return _run(db, ops, kind="restore", title="Restored an original from quarantine",
                    preview=body.preview, token=body.preview_token, async_=async_, quarantined_original=True)
    return _restore(db, rows, body, f"Restored {len(rows)} files from quarantine", async_=async_, quarantine=True)
