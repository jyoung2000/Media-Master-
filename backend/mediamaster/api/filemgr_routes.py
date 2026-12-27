"""The file manager's back end (Phase 10 part 3, plan §8): the selection summary, locks, the quarantine
list, the preferences of the Files view, and the download with HTTP Range (plan §8.8).

The actions that change files (rename, delete, scan, sort, duplicates, compress, optimize, test,
check) are in api/filemgr_actions.py; they are jobs through the runner."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from mediamaster.auth import AuthDep, DbDep, StreamAuthDep
from mediamaster.filemgr import listing, quarantine as Q, selection as SEL
from mediamaster.filemgr.locks import is_locked, set_file_lock, set_folder_lock
from mediamaster.models import JournalOp, MediaFile
from mediamaster.organize import libraries
from mediamaster.settings_store import get_setting, set_setting

router = APIRouter(prefix="/api/v1")

PREFS_KEY = "files_prefs"


def _bad(msg: str, code: int = status.HTTP_400_BAD_REQUEST) -> Exception:
    from fastapi import HTTPException

    return HTTPException(code, msg)


class SelectionBody(BaseModel):
    selection: dict[str, Any] = {}


class LockBody(BaseModel):
    selection: dict[str, Any] = {}
    locked: bool


@router.post("/selection/summary")
def selection_summary(body: SelectionBody, _: AuthDep, db: DbDep) -> dict:
    """{files, bytes, by_status, locked, folders} for a selection, from the same resolver as the
    actions (plan §8.5)."""
    try:
        return SEL.summary(db, body.selection)
    except ValueError as exc:
        raise _bad(str(exc)) from None


@router.post("/items/lock")
def items_lock(body: LockBody, _: AuthDep, db: DbDep) -> dict:
    """Record just the locks that changed, including paths unlocked by inode."""
    from mediamaster.backup.rules import lock_held, lock_text
    from mediamaster.history import record

    ops = []
    title = "Locked items" if body.locked else "Unlocked items"

    def change(path, media=None, folder=False):
        before = lock_held(db, path, folder)
        if folder:
            set_folder_lock(db, path, body.locked)
            removed = []
        else:
            removed = set_file_lock(db, path, body.locked)
        db.flush()
        changed = set(removed)
        if before != lock_held(db, path, folder):
            changed.add(path)
        for target in sorted(changed):
            ops.append(JournalOp(op="lock", src=target, dst=lock_text(body.locked),
                                 hash=lock_text(not body.locked),
                                 uid=None if folder else media.uid if media else "untracked",
                                 media_file_id=media.id if media and target == path else None))
        return removed

    sel = body.selection or {}
    if listing.picture_selection(sel):
        paths = [c.path for c in db.scalars(listing.pictures(db, sel))]
        for path in paths:
            change(path)
        record(db, "locks", title, ops)
        return {"locked": body.locked, "folders": 0, "files": len(paths)}
    if sel.get("folder") and not any(sel.get(k) for k in (
            "ids", "except", "except_folders", "filters", "q", "groups", "except_groups")) and sel.get("view", "all") == "all":
        folder = str(sel["folder"]).rstrip("/")
        allowed = libraries.allowed_roots(db)
        if not libraries.is_allowed(Path(folder), allowed):
            raise _bad("That folder is not one of your folders.")
        change(folder, folder=True)
        record(db, "locks", title, ops)
        return {"locked": body.locked, "folders": 1, "files": 0}
    try:
        ids = listing.resolve(db, sel)
    except ValueError as exc:
        raise _bad(str(exc)) from None
    n = 0
    removed: list[str] = []
    for mid in ids:
        m = db.get(MediaFile, mid)
        if m is None:
            continue
        removed += change(m.path, m)
        n += 1
    record(db, "locks", title, ops)
    # R6-I3: an Unlock names every lock it removed (the path the lock was made on, which may differ from the row's)
    out = {"locked": body.locked, "folders": 0, "files": n}
    if not body.locked:
        out["unlocked"] = sorted(set(removed))
    return out


@router.get("/quarantine")
def quarantine_list(_: AuthDep, db: DbDep, why: str | None = Query(None),
                    q: str | None = Query(None, max_length=200),
                    order: str | None = Query(None, pattern="^(name|size|changed)$"),
                    dir: str = Query("asc", pattern="^(asc|desc)$"),
                    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
    if why and why not in Q.WHY:
        raise _bad("why is duplicate, deleted or compressed_original.")
    return Q.list_items(db, why=why or None, q=q, limit=limit, offset=offset, order=order, direction=dir)


@router.get("/quarantine/{op_id}/download")
@router.get("/quarantine/{op_id}/stream")
def quarantine_media(op_id: int, request: Request, _: StreamAuthDep) -> Response:
    """Serve a recorded, still-quarantined regular file from a configured trash directory."""
    from mimetypes import guess_type
    from starlette.responses import FileResponse

    from mediamaster.db import new_session
    from mediamaster.history import trash_bases
    from mediamaster.models import JournalOp

    with new_session() as db:
        op = db.get(JournalOp, op_id)
        if not op or op.op != "quarantine" or op.status not in ("done", "kept") or not op.dst:
            raise _bad("Quarantine entry not found.", 404)
        path = Path(op.dst)
        if not path.is_absolute() or path.resolve() != path or not any(
                path.is_relative_to(root) for root in trash_bases(db)):
            raise _bad("Outside quarantine.", 403)
        if not path.is_file():
            raise _bad("This file is no longer in quarantine.", 404)
        name = Path(op.src).name
    stream = request.url.path.endswith("/stream")
    # Slim Linux images do not necessarily install the shared MIME database.
    mime = {".mkv": "video/x-matroska", ".m4v": "video/mp4", ".m4a": "audio/mp4",
            ".opus": "audio/ogg", ".flac": "audio/flac", ".wmv": "video/x-ms-wmv",
            ".avi": "video/x-msvideo"}.get(Path(name).suffix.lower()) or guess_type(name)[0] or ""
    if stream and not mime.startswith(("video/", "audio/")):
        raise _bad("This file is not playable.", 415)
    return FileResponse(path, media_type=mime if stream else "application/octet-stream",
                        filename=None if stream else name,
                        headers={"Cache-Control": "private, no-store"})


@router.get("/prefs/files")
def get_prefs(_: AuthDep, db: DbDep) -> dict:
    val = get_setting(db, PREFS_KEY)
    return val if isinstance(val, dict) else {}


@router.put("/prefs/files")
def put_prefs(body: dict[str, Any], _: AuthDep, db: DbDep) -> dict:
    """The last-used filters and column order (kept in the setting table, read by the backup)."""
    if not isinstance(body, dict):
        raise _bad("Send an object.")
    clean = {k: v for k, v in body.items() if k in ("filters", "columns", "order", "dir", "view")}
    set_setting(db, PREFS_KEY, clean)
    db.commit()
    return clean


_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
_CHUNK = 1 << 20


def content_disposition(name: str) -> str:
    """RFC 6266: an ASCII `filename`, and `filename*` (RFC 5987) when the name is not ASCII."""
    from urllib.parse import quote

    ascii_name = name.encode("ascii", "replace").decode("ascii").replace("?", "_").replace('"', "'")
    if name.isascii() and '"' not in name and "\\" not in name:
        return f'attachment; filename="{ascii_name}"'
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


@router.get("/files/{file_id}/download")
def file_download(file_id: int, request: Request, _: StreamAuthDep) -> Response:
    """The original file, as an attachment, with HTTP Range (206). Only files the database knows,
    whose real path is inside a configured folder; no zips (plan §8.8)."""
    from mediamaster.db import new_session

    with new_session() as db:
        m = db.get(MediaFile, file_id)
        allowed = libraries.allowed_roots(db)
    if m is None:
        raise _bad("File not found", status.HTTP_404_NOT_FOUND)
    real = Path(os.path.realpath(m.path))
    if not real.is_file():
        raise _bad("The file is no longer there.", status.HTTP_404_NOT_FOUND)
    if not libraries.is_allowed(real, [Path(os.path.realpath(a)) for a in allowed]):
        raise _bad("That file is outside your folders, so it can't be downloaded.", status.HTTP_403_FORBIDDEN)
    size = real.stat().st_size
    start, end, code = 0, size - 1, 200
    rng = request.headers.get("range")
    if rng:
        mt = _RANGE.match(rng.strip())
        if mt and (mt.group(1) or mt.group(2)):
            if mt.group(1):
                start = int(mt.group(1))
                end = int(mt.group(2)) if mt.group(2) else size - 1
            else:  # suffix range: the last N bytes
                start = max(0, size - int(mt.group(2)))
            end = min(end, size - 1)
            if start > end or start >= size:
                return Response(status_code=status.HTTP_416_REQUESTED_RANGE_NOT_SATISFIABLE,
                                headers={"Content-Range": f"bytes */{size}"})
            code = 206
    length = end - start + 1

    def body():
        with open(real, "rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                chunk = fh.read(min(_CHUNK, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    headers = {
        "Content-Disposition": content_disposition(m.path.rsplit("/", 1)[-1]),
        "Content-Length": str(length),
        "Accept-Ranges": "bytes",
    }
    if code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(body(), status_code=code, headers=headers,
                             media_type="application/octet-stream")


def _unused() -> None:  # keeps the imports used when a route moves
    _ = select, is_locked, Q, SEL
