"""The actions on a selection (Phase 10 part 3, plan §8.5, §8.2, §8.3, §L). Each action resolves its
selection through the one resolver (filemgr/listing.py), plans it, answers the preview with a token
when preview mode is on, and runs it as a job through the activity runner (plan §3). Scan and
duplicates change no file and take no preview.

The compress actions call the Phase 9 route functions with the candidate ids of the selection, so
their behaviour and answers are Phase 9's."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select

from mediamaster import history
from mediamaster.activity.keys import keys_for
from mediamaster.activity.runner import JobConflict, runner
from mediamaster.auth import AuthDep, DbDep
from mediamaster.db import new_session
from mediamaster.filemgr import delete as DEL
from mediamaster.filemgr import listing
from mediamaster.filemgr import rename as RN
from mediamaster.filemgr.locks import set_file_lock
from mediamaster.models import CompressCandidate, MediaFile

router = APIRouter(prefix="/api/v1")


def _bad(msg: str, code: int = status.HTTP_400_BAD_REQUEST) -> HTTPException:
    return HTTPException(code, msg)


def _claim_check(path: str) -> str | None:
    return runner.claimed_by(path)


class Common(BaseModel):
    selection: dict[str, Any] | None = None
    preview: bool | None = None
    preview_token: str | None = None


class RenameBody(BaseModel):
    id: int | None = None
    selection: dict[str, Any] | None = None
    folder: str | None = None
    name: str
    lock: bool = False
    confirm_extension: bool = False
    preview: bool | None = None
    preview_token: str | None = None


def _ids_of(db, sel: dict | None) -> list[int]:
    try:
        if sel and "parts" in sel:
            # Run a multi-folder selection as one job with one count and one token.
            parts = sel["parts"]
            if not isinstance(parts, list) or not 1 <= len(parts) <= 500:
                raise ValueError("Select between 1 and 500 folders or groups.")
            ids = {}
            for part in parts:
                if not isinstance(part, dict) or not any(part.get(k) for k in ("folder", "groups", "ids")):
                    raise ValueError("Choose a folder, group or files.")
                ids.update(dict.fromkeys(listing.resolve(db, part)))
                if len(ids) > 50000:
                    raise ValueError("Select up to 50000 files at once.")
            return list(ids)
        return listing.resolve(db, sel or {})
    except ValueError as exc:
        raise _bad(str(exc)) from None


def _refused(exc: Exception) -> HTTPException:
    return HTTPException(getattr(exc, "status", 400), str(exc))


def _run(kind: str, title: str, items: list[tuple[int | None, str, int]], body, wait: bool,
         paths: list[str]) -> dict:
    """Start the job (its writer locks are its folders'), wait for it unless asked not to."""
    with new_session() as db:
        keys = keys_for(db, paths)
    try:
        job = runner.start(kind, title, who="you", items=items, lock_keys=keys, run=body)
    except JobConflict as exc:
        raise _bad(str(exc), status.HTTP_409_CONFLICT) from None
    if wait:
        job = runner.wait(job["id"], timeout=170)
    return {"job": job, "job_id": job.get("id")}


def _rename_body(kind: str, title: str, plan_fn, lock: bool):
    """A job body that applies the plan and marks each item done or refused."""

    def body(ctx):
        from mediamaster.history import Change

        with new_session() as db:
            ch = Change(db, uuid.uuid4().hex, kind, "user", title)
            ch.ensure()
            n = 0
            for item in ctx.items():
                try:
                    pairs = plan_fn(db, item)
                    # a lock, a real path or a claim that changed since the preview refuses the item (P3-I2/I3);
                    # every pair is checked before the first one is renamed
                    RN.check_pairs_now(db, [(s_, d_) for _m, s_, d_, _z in pairs],
                                       claimed=lambda p: runner.claimed_by(p, ctx.job_id))
                    for mid, src, dst, size in pairs:
                        RN.apply_pair(ch, mid, Path(src), Path(dst), size)
                        if lock and mid == item["media_file_id"]:
                            set_file_lock(db, dst, True)
                            db.commit()
                    ctx.done(item, "done")
                    n += 1
                except RN.RenameError as exc:
                    ctx.done(item, "refused", str(exc))
            ch.finish(title, "done" if n else "failed")
            ctx.set_result({"change_batch": ch.batch, "renamed": n})

    return body


class CombineBody(BaseModel):
    source: str
    destination: str
    preview: bool = True
    preview_token: str | None = None


@router.post("/items/combine")
def combine_folders(body: CombineBody, _: AuthDep, db: DbDep, wait: bool = Query(True)) -> dict:
    from mediamaster.filemgr import combine

    src, dst = body.source, body.destination
    try:
        moves = combine.plan(db, src, dst)
    except RN.RenameError as exc:
        raise _refused(exc) from None
    except (OSError, ValueError, RuntimeError) as exc:
        raise _bad(f"Cannot read these folders: {exc}") from None
    signature = combine.token(moves)
    if body.preview:
        result = history.preview_payload([m.step() for m in moves])
        result["preview_token"] = signature
        return result
    if body.preview_token != signature:
        raise _bad("Preview these folders again before combining them.", 409)
    title = f"Combined {Path(src).name} into {Path(dst).name}"
    items = [(m.fid, str(m.src), m.stamp[2]) for m in moves]
    return _run("rename", title, items, lambda ctx: combine.execute(ctx, src, dst, moves, title),
                wait, [src, dst])


@router.post("/items/rename")
def items_rename(body: RenameBody, _: AuthDep, db: DbDep, wait: bool = Query(True)) -> dict:
    """Rename one file (id or a selection of one), or one folder (folder). Never overwrites."""
    if body.folder:
        try:
            plan = RN.plan_folder(db, body.folder, body.name, check_running=_claim_check)
        except RN.RenameError as exc:
            raise _refused(exc) from None
        steps = plan.steps
        count = db.scalar(select(func.count(MediaFile.id)).where(
            MediaFile.path.startswith(str(Path(body.folder)) + "/", autoescape=True),
            MediaFile.gone_at.is_(None)))
        # Bind the count to the token so a growing folder cannot bypass confirmation.
        bound = [*steps, history.Step("folder_count", str(Path(body.folder)), "", count)]
        if history.wants_preview(db, body.preview):
            out = history.preview_payload(steps, new_name=plan.new_name, files=count)
            out["preview_token"] = history.token_of(bound)
            return out
        try:
            history.check_token(db, bound, body.preview_token)
        except history.StaleToken as exc:
            raise _bad(str(exc), status.HTTP_409_CONFLICT) from None
        src, dst = Path(body.folder), Path(body.folder).parent / plan.new_name
        title = f"Renamed folder '{src.name}' to '{dst.name}'"

        def fbody(ctx):
            from mediamaster.history import Change

            with new_session() as d2:
                ch = Change(d2, uuid.uuid4().hex, "rename", "user", title)
                ch.ensure()
                for item in ctx.items():
                    try:
                        RN.check_folder_now(d2, str(src), claimed=lambda p: runner.claimed_by(p, ctx.job_id))
                        RN.apply_folder(ch, src, dst)
                        ctx.done(item, "done")
                    except RN.RenameError as exc:
                        ctx.done(item, "refused", str(exc))
                ch.finish(title, None)

        return _run("rename", title, [(None, str(src), 0)], fbody, wait, [str(src)])
    ids = [body.id] if body.id is not None else _ids_of(db, body.selection)
    if len(ids) != 1:
        raise _bad("Choose one file to rename.")
    m = db.get(MediaFile, ids[0])
    if m is None:
        raise _bad("There is no such file.", status.HTTP_404_NOT_FOUND)
    try:
        plan = RN.plan_one(db, m, body.name, confirm_extension=body.confirm_extension,
                           check_running=_claim_check)
    except RN.RenameError as exc:
        raise _refused(exc) from None
    if history.wants_preview(db, body.preview):
        return history.preview_payload(plan.steps, new_name=plan.new_name,
                                       sidecars=[Path(d).name for _s, d, _z in plan.pairs[1:]])
    try:
        history.check_token(db, plan.steps, body.preview_token)
    except history.StaleToken as exc:
        raise _bad(str(exc), status.HTTP_409_CONFLICT) from None
    title = RN.rename_title(Path(m.path).name, plan.new_name)
    pairs = [(m.id, str(s), str(d), z) for s, d, z in plan.pairs]
    items = [(m.id, m.path, m.size)]

    def plan_fn(d2, item):
        return pairs

    return _run("rename", title, items, _rename_body("rename", title, plan_fn, body.lock), wait, [m.path])


class PatternBody(BaseModel):
    selection: dict[str, Any] | None = None
    folder: str | None = None
    preview: bool | None = None
    preview_token: str | None = None


@router.post("/items/rename_pattern")
def items_rename_pattern(body: PatternBody, _: AuthDep, db: DbDep, wait: bool = Query(True)) -> dict:
    """Rename identified, unlocked files to what the naming pattern gives them, in place (plan §8.2,
    C4). The planner is the tidy planner (organize/plan.py)."""
    from mediamaster.organize.plan import rename_targets
    from mediamaster.organize.libraries import allowed_roots

    sel = {"view": "all", "folder": body.folder} if body.folder else (body.selection or {})
    ids = _ids_of(db, sel)
    steps, pairs, skipped = [], [], []
    allowed = allowed_roots(db)
    names = {}
    for m, t, locks in rename_targets(db, ids):
        if t.error or t.dst is None:
            skipped.append({"path": m.path, "reason": "Not identified yet." if t.error is None else t.error})
            continue
        new_name = Path(t.dst).name
        if new_name == Path(m.path).name:
            skipped.append({"path": m.path, "reason": "Already has the right name."})
            continue
        try:
            plan = RN.plan_one(db, m, new_name, confirm_extension=True, check_running=_claim_check,
                               locks=locks, allowed=allowed, names=names)
        except RN.RenameError as exc:
            skipped.append({"path": m.path, "reason": str(exc)})
            continue
        steps += plan.steps
        pairs.append((m.id, m, plan))
    if history.wants_preview(db, body.preview):
        return history.preview_payload(steps, skipped=skipped, files=len(pairs))
    try:
        history.check_token(db, steps, body.preview_token)
    except history.StaleToken as exc:
        raise _bad(str(exc), status.HTTP_409_CONFLICT) from None
    if not pairs:
        raise _bad("Nothing to rename: every file is skipped.", status.HTTP_409_CONFLICT)
    title = f"Renamed {len(pairs)} file{'s' if len(pairs) != 1 else ''} to the naming pattern"
    items = [(mid, m.path, m.size) for mid, m, _p in pairs]
    plan_map = {mid: [(mid, str(s), str(d), z) for s, d, z in p.pairs] for mid, _m, p in pairs}

    def plan_fn(d2, item):
        return plan_map.get(item["media_file_id"], [])

    return _run("rename_pattern", title, items, _rename_body("rename", title, plan_fn, False), wait,
                [m.path for _mid, m, _p in pairs])


@router.post("/items/delete")
def items_delete(body: Common, _: AuthDep, db: DbDep, wait: bool = Query(True),
                 confirm_permanent: bool = False) -> dict:
    """Bind the quarantine policy to the checked selection before starting a job."""
    from mediamaster.settings_store import quarantine_enabled

    trash = quarantine_enabled(db)
    ids = _ids_of(db, body.selection)
    items = DEL.plan_items(db, ids, check_running=_claim_check)
    steps = DEL.steps_of(items, trash=trash)
    accepted = [it for it in items if it.reason is None]
    if history.wants_preview(db, body.preview):
        n_files = sum(1 + len(it.sidecars) for it in accepted)
        size = sum(it.media.size or 0 for it in accepted)
        return history.preview_payload(steps, files=n_files, bytes=int(size),
                                       refused=DEL.refusal_words(items))
    try:
        history.check_removal(db, body.preview_token, confirm_permanent)
        history.check_token(db, steps, body.preview_token)
    except history.StaleToken as exc:
        raise _bad(str(exc), status.HTTP_409_CONFLICT) from None
    if not accepted:
        raise _bad("Nothing to move: every file is refused.", status.HTTP_409_CONFLICT)
    title = DEL.title_for(len(accepted), trash=trash)
    job_items = [(it.media.id, it.media.path, it.media.size) for it in accepted]
    # The steps the user previewed: each file with its sidecars (P3-M6). A file whose sidecar set changed
    # since the preview is refused, not moved with a sidecar nobody previewed.
    approved_ids = [it.media.id for it in accepted]
    previewed = {it.media.id: sorted(str(sc.path) for sc in it.sidecars) for it in accepted}

    def dbody(ctx):
        from mediamaster.history import Change

        pending = list(ctx.items())  # this job holds its own claims, so no claim check here
        with new_session() as d2:
            fresh = DEL.plan_items(d2, approved_ids)
            if not trash:
                if quarantine_enabled(d2):
                    raise history.StaleToken("Quarantine is now on. Review the files again.")
                history.check_token(d2, DEL.steps_of(fresh, trash=False), body.preview_token)
            for it in fresh:
                now = sorted(str(sc.path) for sc in it.sidecars)
                if it.reason is None and now != previewed.get(it.media.id, now):
                    it.reason = "Its sidecar files changed since the preview, so it was left in place."
            ch = Change(d2, uuid.uuid4().hex, "remove", "user", title)
            ch.ensure()
            by_path = {item["path"]: item for item in pending}
            told: set[str] = set()

            def on_item(path: str, state: str, reason: str | None) -> None:
                item = by_path.get(path)
                if item is None or path in told:
                    return
                if state == "running":
                    runner.mark_item(ctx.job_id, path, "running")
                    return
                told.add(path)
                ctx.done(item, state, reason)  # the bar moves file by file, not all at the end

            moved, refused = DEL.run_items(ch, fresh, ctx=ctx, trash=trash, on_item=on_item)
            ch.finish(DEL.title_for(moved, trash=trash), None)
            result = {"change_batch": ch.batch, "moved": moved if trash else 0,
                      "deleted": 0 if trash else moved, "refused": refused}
            ctx.set_result(result)
            why = {r["path"]: r["reason"] for r in refused}
            for item in pending:
                if item["path"] in told:
                    continue
                if item["path"] in why:
                    ctx.done(item, "refused", why[item["path"]])
                else:
                    ctx.done(item, "done")
            return result

    return _run("delete", title, job_items, dbody, wait, [it.media.path for it in accepted])


@router.post("/items/sort")
def items_sort(body: Common, _: AuthDep, db: DbDep, request_nfo: bool = False) -> dict:
    """Sort the selection through the existing sort plan (plan §8.5), as a sort job."""
    from mediamaster.organize import apply as A

    ids = _ids_of(db, body.selection)
    planned = A.plan_sort(db, ids)
    steps = A.sort_steps(planned)
    if history.wants_preview(db, body.preview):
        return history.preview_payload(steps, files=sum(p.reason is None for p in planned))
    try:
        history.check_token(db, steps, body.preview_token)
    except history.StaleToken as exc:
        raise _bad(str(exc), status.HTTP_409_CONFLICT) from None
    job = A.start_sort_job(db, planned, kind="sort", who="you", request_nfo=request_nfo)
    return {"job": job, "job_id": job.get("id") if job else None}


@router.post("/items/scan")
def items_scan(body: Common, _: AuthDep, db: DbDep, response: Response, wait: bool = Query(False),
               confirm_empty: bool = Query(False)) -> dict:
    """Scan a folder (its watch rule) or re-read a selection's folders. Changes no file. A job (plan §8.5):
    it answers at once with `{job}` (202) and the activity bar shows it; `?wait=true` holds the answer
    until the job ends (at most 170 s) for callers that want the finished job."""
    from mediamaster.models import WatchRule
    from mediamaster.pipeline.scan import empty_question, scan_rule

    sel = body.selection or {}
    folder = sel.get("folder")
    if not folder:
        ids = _ids_of(db, sel)
        folders = sorted({str(Path(p).parent) for p in db.scalars(select(MediaFile.path).where(MediaFile.id.in_(ids)))}) \
            if ids else []
        if not folders:
            raise _bad("Choose a folder or files to scan.")
        folder = folders[0]
    rules = [r for r in db.scalars(select(WatchRule).order_by(WatchRule.id))
             if Path(folder).is_relative_to(r.path)]
    if not rules:
        raise _bad("That folder is not one of your folders.", status.HTTP_409_CONFLICT)
    rid = sorted(rules, key=lambda r: len(r.path))[-1].id
    if not confirm_empty:  # R6-I4: an empty folder is asked about first (409 needs_confirm), never scanned silently
        question = empty_question(new_session, rid)
        if question:
            return JSONResponse(status_code=status.HTTP_409_CONFLICT,
                                content={"detail": "needs_confirm", "question": question})

    def body_fn(ctx):
        stats = scan_rule(new_session, rid, ctx=ctx, confirm_empty=confirm_empty)
        ctx.set_result(stats.__dict__ if hasattr(stats, "__dict__") else {})

    job = runner.start("scan", f"Scanning {Path(folder).name}", who="you", run=body_fn,
                       reader_key=f"wr:{rid}")
    if wait:
        return {"job": runner.wait(job["id"], timeout=170), "job_id": job["id"]}
    response.status_code = status.HTTP_202_ACCEPTED
    return {"job": job, "job_id": job["id"]}


@router.post("/items/duplicates")
def items_duplicates(body: Common, _: AuthDep, db: DbDep, wait: bool = Query(True)) -> dict:
    """Look for duplicates in the selection, as a `duplicates_scan` job (prompt §L, P3-I6). It reads and
    removes nothing; an incremental scan around the selected files (duplicates/scan.py `scan`)."""
    from mediamaster.duplicates.scan import scan

    ids = _ids_of(db, body.selection)
    if not ids:
        raise _bad("Choose files to look for duplicates of.")

    def dbody(ctx):
        with new_session() as d2:
            out = scan(d2, file_ids=ids, ctx=ctx)
        ctx.set_result(out)
        return out

    job = runner.start("duplicates_scan", f"Looking for duplicates of {len(ids)} files", who="you", run=dbody)
    if wait:
        job = runner.wait(job["id"], timeout=170)
    return {"job": job, "job_id": job.get("id")}


class CompressSel(BaseModel):
    selection: dict[str, Any] | None = None
    preview: bool | None = None
    preview_token: str | None = None
    preset: str | None = None
    codec: str | None = None
    quality: str | None = None
    video_format: str | None = None


def _video_candidate_ids(db, ids: list[int], limit: int | None = None) -> list[int]:
    # Resolve by indexed path in batches, then restore the selection order.
    out = []
    for i in range(0, len(ids), 500):
        batch = ids[i:i + 500]
        matches = dict(db.execute(
            select(MediaFile.id, CompressCandidate.id)
            .join(CompressCandidate, CompressCandidate.path == MediaFile.path)
            .where(MediaFile.id.in_(batch), CompressCandidate.kind == "video")
        ).all())
        out.extend(matches[mid] for mid in batch if mid in matches)
        if limit and len(out) >= limit:
            break
    return out[:limit] if limit else out


@router.post("/items/check_compress")
def items_check_compress(body: CompressSel, _: AuthDep, db: DbDep) -> dict:
    """"Check what can be made smaller" for the selection (a compress_scan job; Phase 9's scan)."""
    from mediamaster.api.compress_routes import ScanBody, scan

    from mediamaster.filemgr.listing import picture_selection

    kind = "image" if picture_selection(body.selection or {}) else "video"
    res = scan(_, db, ScanBody(kind=kind), wait=True)
    return res if isinstance(res, dict) else {"scanned": True}


def _named(value: str | None, allowed: tuple[str, ...], what: str) -> str | None:
    if value is None or value == "":
        return None
    if value not in allowed:
        raise _bad(f"Unknown {what} {value!r}: use one of {', '.join(allowed)}.")
    return value


@router.post("/items/test")
def items_test(body: CompressSel, _: AuthDep, db: DbDep, wait: bool = Query(True)) -> dict:
    """Test up to 20 videos of the selection with Phase 9's sample test (compress_test)."""
    from mediamaster.api.compress_routes import TestBody, test

    # The request's quality and video format are Phase 9's preset and codec (prompt §K, P3-M8); an unknown
    # value is refused, not ignored.
    preset = body.preset or _named(body.quality, ("transparent", "balanced", "smaller"), "quality")
    codec = body.codec or _named(body.video_format, ("hevc", "av1"), "video format")
    ids = _ids_of(db, body.selection)
    all_cids = _video_candidate_ids(db, ids)
    cids = all_cids[:20]
    if not cids:
        raise _bad("Choose videos to test.")
    kw = {}
    if preset:
        kw["preset"] = preset
    if codec:
        kw["codec"] = codec
    out = test(TestBody(candidate_ids=cids, **kw), _, db, wait=wait)
    if isinstance(out, dict):  # the answer says how many of the selection were not tested (P3-M8)
        out["left_out"] = len(all_cids) - len(cids)
    return out


@router.post("/items/compress")
def items_compress(body: CompressSel, _: AuthDep, db: DbDep, preview: bool | None = None,
                   preview_token: str | None = None, wait: bool = Query(False)):
    """Compress the selection's videos (Phase 9's queue, one job per run). `preview` and `preview_token`
    are read from the body, as every other /items action reads them (the query is an alias) (P3-I5)."""
    from mediamaster.api.compress_routes import JobsBody, queue_jobs

    ids = _ids_of(db, body.selection)
    cids = _video_candidate_ids(db, ids)
    if not cids:
        raise _bad("Choose videos to compress.")
    kw = {}
    if body.preset:
        kw["preset"] = body.preset
    if body.codec:
        kw["codec"] = body.codec
    return queue_jobs(JobsBody(kind="video", candidate_ids=cids, **kw), _, db,
                      preview=body.preview if body.preview is not None else preview,
                      preview_token=body.preview_token or preview_token, wait=wait)


def _image_candidate_ids(db, sel: dict | None) -> list[int]:
    """The image candidates a selection names: explicit `candidate_ids` (the compress view lists them), or
    the candidates at the paths of the selected media rows. Images have no media row of their own (plan
    §8.6), so nothing else is taken (P3-I5: never every image of the library)."""
    sel = sel or {}
    from mediamaster.filemgr import listing

    if listing.picture_selection(sel):
        return list(db.scalars(listing.pictures(db, sel).with_only_columns(CompressCandidate.id)))
    ids = _ids_of(db, sel)
    if not ids:
        return []
    paths = list(db.scalars(select(MediaFile.path).where(MediaFile.id.in_(ids))))
    if not paths:
        return []
    return list(db.scalars(select(CompressCandidate.id).where(
        CompressCandidate.kind == "image", CompressCandidate.path.in_(paths))))


@router.post("/items/optimize")
def items_optimize(body: CompressSel, _: AuthDep, db: DbDep, preview: bool | None = None,
                   preview_token: str | None = None, wait: bool = Query(False)):
    """Optimize the selection's pictures (Phase 9's image queue). Only the selection; with nothing chosen
    the answer is 400 (P3-I5)."""
    from mediamaster.api.compress_routes import JobsBody, queue_jobs

    cids = _image_candidate_ids(db, body.selection)
    if not cids:
        raise _bad("Choose pictures to optimize.")
    return queue_jobs(JobsBody(kind="image", candidate_ids=cids), _, db,
                      preview=body.preview if body.preview is not None else preview,
                      preview_token=body.preview_token or preview_token, wait=wait)
