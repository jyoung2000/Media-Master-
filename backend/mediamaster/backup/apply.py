"""Apply an import (Phase 10 part 4, plan §6.8): a job of kind `backup_import`, one change of kind
`import` in History.

- The route checks the preview: the upload is there (else 404 "This preview has expired. Upload the
  backup again."), the inputs token matches the rules, the folder map and the choices (else 409 "Something
  changed since the preview. Preview again."), and the plan the token names exists.
- The job rebuilds the plan with the same inputs and compares each step's token with the token the
  preview stored. A step whose token differs (a file moved, locked or claimed since the preview) is
  refused for that file alone, with outcome `stale`; the other steps go ahead.
- Order: the ticked rules (`setting` rows, library flags, the routing rules, folder locks), then the file
  moves (through `follow.move_row`, the one executor of moves), then the matches, then the locks. Every
  row is journaled before its write. A stop leaves the steps done in History; a second import finishes
  the rest.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.activity.keys import keys_for
from mediamaster.activity.runner import runner
from mediamaster.backup import format as F
from mediamaster.backup import plan as P
from mediamaster.backup import rules as R
from mediamaster.db import new_session
from mediamaster.filemgr.locks import is_locked
from mediamaster.history import Change
from mediamaster.models import Job, JobItem, MediaFile
from mediamaster.organize import libraries
from mediamaster.restore import follow

KIND = "backup_import"
CHANGE_KIND = "import"
STALE_ITEM = "This file changed since the preview. Preview again to include it."
STALE_ALL = "Something changed since the preview. Preview again."
LOCKED = "Locked: unlock it first."
BUSY = "In use by a running job: {title}. Wait or stop it."
TARGET = "Something else is at {target}, so this file is not moved. It is not overwritten."
CROSS = "The target is on another filesystem, so this file can't be moved safely."
FOLLOW = "Its video was not moved, so this sidecar is left in place."
GONE = "The file is no longer where it was found, so it was not moved."
PHASES = ("rule", "move", "match", "lock")


class StaleImport(Exception):
    """The preview does not match the inputs now (409)."""

    def __init__(self) -> None:
        super().__init__(STALE_ALL)


def check_preview(db: Session, plan_job_id: int, token: str, rules: list[str], folder_map: dict,
                  choices: dict) -> Any:
    """The preview's checks, in plan §6.8 order: the upload, the inputs, then the plan the token names."""
    if not P.upload_exists(plan_job_id):
        raise P.PreviewGone()
    parts = (token or "").split(".")
    if len(parts) != 2:
        raise StaleImport()
    sha = P.file_sha256(P.upload_path(plan_job_id))
    if P.inputs_token(sha, rules, folder_map, choices) != parts[0]:
        raise StaleImport()
    job = P.find_preview(db, plan_job_id, token)
    if job is None:
        raise StaleImport()
    return job


def _steps(db: Session, preview: Job) -> tuple[list[tuple[str, int]], list[tuple[int | None, str, int]]]:
    """The steps the preview fixed (plan §6.8): (phase, plan seq) for each, and the job items for them,
    read from the preview's own rows, so a step the rebuild now refuses is still checked."""
    steps = [(ph, seq) for ph, seq in json.loads(preview.result or "{}")["steps"]]
    rows = {ji.seq: ji for ji in db.scalars(select(JobItem).where(JobItem.job_id == preview.id))}
    items = [(rows[seq].media_file_id, rows[seq].path, rows[seq].size) for _ph, seq in steps]
    return steps, items


def start(db: Session, *, plan_job_id: int, preview_token: str, rules: list[str], folder_map: dict,
          choices: dict, who: str = "you") -> dict:
    """Start the apply of a preview. Returns the job object (202)."""
    preview = check_preview(db, plan_job_id, preview_token, rules, folder_map, choices)
    steps, items = _steps(db, preview)
    upload = P.upload_path(plan_job_id)
    backup = F.read_backup(upload)
    fresh = P.build(db, backup, file_sha=P.file_sha256(upload), rules=rules, folder_map=folder_map, choices=choices)
    by_seq = {it.seq: it for it in fresh.items}
    targets = [by_seq[seq].move_to for ph, seq in steps if ph == "move" and seq in by_seq and by_seq[seq].move_to]
    keys = keys_for(db, [path for _fid, path, _size in items] + targets)
    params = {"plan_job": preview.id, "upload_job": plan_job_id, "rules": rules, "folder_map": folder_map,
              "choices": choices, "steps": [[ph, seq] for ph, seq in steps]}
    title = f"Putting back {sum(1 for ph, _seq in steps if ph == 'move')} files from a backup"
    return runner.start(KIND, title, who, items=items, params=params, lock_keys=keys,
                        run=lambda ctx: _run(ctx, params))


# --- the steps ----------------------------------------------------------------------------------


def _rule_step(db: Session, ch: Change, it: P.Item) -> tuple[str, str | None, str | None]:
    key, new = it.rule["key"], it.rule["new"]
    if key == R.FOLDER_LOCKS:
        now = R.folder_lock_paths(db)
        for path in sorted(set(new) - set(now)) + sorted(set(now) - set(new)):
            locked = path in set(new)
            row = ch.journal(None, "lock", path, R.lock_text(locked), hash=R.lock_text(not locked), uid=None)
            R.set_lock(db, path, folder=True, locked=locked)
            row.status = "done"
            db.commit()
        return "done", None, None
    prev = R.current(db, key)
    row = ch.journal(None, "setting", R.setting_text(key, prev), R.setting_text(key, new))
    try:
        R.write(db, key, new)
    except R.RuleRefused as exc:
        row.status, row.error = "failed", str(exc)
        db.commit()
        return "refused", str(exc), None
    row.status = "done"
    db.commit()
    return "done", None, None


def _move_step(db: Session, ch: Change, ctx_job: int, it: P.Item, allowed: list[Path],
               moved: dict[str, str]) -> tuple[str, str | None, str | None]:
    place, target = it.path, it.move_to
    if not os.path.lexists(place):
        return "refused", GONE, "stale"
    if not libraries.is_allowed(Path(target), allowed):  # checked again before the write (P4-I1)
        return "refused", P.OUTSIDE, "refused_target"
    if it.follows is not None and it.follows not in moved:  # the video did not move: neither does this
        return "refused", FOLLOW, "refused_target"
    if is_locked(place, db) is not None or is_locked(target, db) is not None:
        return "refused", LOCKED, "refused_locked"
    busy = runner.claimed_by(place, ctx_job)
    if busy:
        return "refused", BUSY.format(title=busy), "refused_busy"
    if os.path.lexists(target):
        return "refused", TARGET.format(target=target), "refused_target"
    if P._device(place) != P._device(P._nearest(target)):
        return "refused", CROSS, "refused_fs"
    st = os.lstat(place)
    follow.make_parents(db, ch, it.fid, Path(target), allowed)
    # review 4, R4-M4 (fix pass F): a record from another install carries a uid this database does not have. The file
    # keeps its own row's uid (it follows the file), so the move carries that uid and the row goes on at the target.
    uid = it.uid
    if it.fid is not None and db.scalar(select(MediaFile.uid).where(MediaFile.uid == it.uid).limit(1)) is None:
        own = db.scalar(select(MediaFile.uid).where(MediaFile.id == it.fid))
        if own:
            uid = own
    row, ok = follow.move_row(db, ch, fid=it.fid, op="move", place=place, target=target, size=st.st_size,
                              mtime=st.st_mtime, uid=uid)
    if not ok:
        return "failed", row.error, None
    from mediamaster.organize.apply import _remove_empty_dirs

    if it.uid:
        moved[it.uid] = target
    _remove_empty_dirs(ch, it.fid, Path(place).parent, allowed)
    return "done", None, "move"


def _match_step(db: Session, ch: Change, it: P.Item) -> tuple[str, str | None, str | None]:
    prev = R.match_now(db, it.fid)
    row = ch.journal(it.fid, "match", R.dumps(prev), R.dumps(it.match_new), uid=it.uid)
    try:
        R.write_match(db, it.fid, it.match_new)
    except Exception as exc:  # noqa: BLE001 - the row says why; the import goes on
        row.status, row.error = "failed", str(exc)
        db.commit()
        return "failed", str(exc), None
    row.status = "done"
    db.commit()
    return "done", None, "match"


def _lock_step(db: Session, ch: Change, it: P.Item, moved: dict[str, str]) -> tuple[str, str | None, str | None]:
    path = moved.get(it.uid, it.path) if it.uid else it.path
    want = bool(it.lock["locked"])
    prev = R.lock_held(db, path, folder=False)
    row = ch.journal(it.fid, "lock", path, R.lock_text(want), hash=R.lock_text(prev), uid=it.uid)
    R.set_lock(db, path, folder=False, locked=want)
    row.status = "done"
    db.commit()
    return "done", None, None


def _step(db: Session, ch: Change, job_id: int, phase: str, it: P.Item, allowed: list[Path],
          moved: dict[str, str]) -> tuple[str, str | None, str | None]:
    if phase == "rule":
        return _rule_step(db, ch, it)
    if phase == "move":
        return _move_step(db, ch, job_id, it, allowed, moved)
    if phase == "match":
        return _match_step(db, ch, it)
    return _lock_step(db, ch, it, moved)


# --- the job --------------------------------------------------------------------------------------


def _run(ctx, p: dict) -> dict:
    """The job body: rebuild the plan from the kept upload, compare each step's token with the preview's,
    then run the steps that still hold. Every step is journaled before it runs. The change is finished in
    the same session, and the upload is removed whatever happens (a second import finishes the rest)."""
    upload = P.upload_path(p["upload_job"])
    batch = uuid.uuid4().hex
    ctx.set_batch(batch)
    counts = {"done": 0, "refused": 0, "failed": 0, "stale": 0}
    moved: dict[str, str] = {}
    moved_n = 0
    ch: Change | None = None
    when = ""
    row = None
    with new_session() as db:
        try:
            if not upload.is_file():
                raise P.PreviewGone()
            backup = F.read_backup(upload)
            when = _when(backup.header["created_at"])
            fresh = P.build(db, backup, file_sha=P.file_sha256(upload), rules=p["rules"],
                            folder_map=p["folder_map"], choices=p["choices"], job_id=ctx.job_id)
            by_seq = {it.seq: it for it in fresh.items}
            tokens = {ji.seq: ji.step_token for ji in db.scalars(
                select(JobItem).where(JobItem.job_id == p["plan_job"]))}
            ch = Change(db, batch, CHANGE_KIND, "user", None)
            allowed = libraries.allowed_roots(db)
            for item in ctx.items():
                phase, pseq = p["steps"][item["seq"]]
                it = by_seq.get(pseq)
                if it is None or tokens.get(pseq) != it.token:
                    counts["stale"] += 1
                    ctx.done(item, "refused", STALE_ITEM, "stale")
                    continue
                state, reason, outcome = _step(db, ch, ctx.job_id, phase, it, allowed, moved)
                counts[state] += 1
                if state == "done" and outcome == "move":
                    moved_n += 1
                ctx.done(item, state, reason, outcome)
        finally:
            if ch is not None:
                title = f"Imported a backup from {when}: {moved_n:,} files renamed or moved"
                row = ch.finish(title if when else None)
            P.discard_upload(upload)
    result = {"change_id": row.id if row is not None else None, "moved": moved_n, "batch": batch, **counts}
    ctx.set_result(result)
    return result


def _when(created: str) -> str:
    d = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone(UTC)
    return f"{d.day} {d:%b}"
