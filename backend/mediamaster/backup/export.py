"""The export job (Phase 10 part 4, plan §6.2, §6.3).

A job of kind `backup_export`. Its total is the number of videos and sidecars in the database, fixed
before it starts. For each file it writes one record (plan §6.2); fingerprints missing in the database
are computed here (at most 2 MiB read each) and are not stored. The rules come from an allow-list of
setting keys and from the library tables. The file is written to
`<data>/.mediamaster-tmp/export-<job id>.mmbackup`, and nothing else changes: no file is moved or
read for its bytes, no setting or row is written (except the install id, made on first need).

Never read or written: media bytes, thumbnails, stills, credentials, API keys, session data, the
History list, the journal.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster import __version__
from mediamaster.activity.runner import runner
from mediamaster.backup import format as F
from mediamaster.backup.install import install_id
from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.duplicates.executor import discard_app_file
from mediamaster.filemgr import identity
from mediamaster.filemgr.locks import is_locked
from mediamaster.models import (
    EpisodeRow,
    Identity,
    LibraryRoot,
    Lock,
    Match,
    MediaFile,
    WatchRule,
    iso_utc,
)
from mediamaster.settings_store import get_setting

KIND = "backup_export"
READER_KEY = "backup"
TITLE = "Exporting a backup"
TMP_NAME = ".mediamaster-tmp"  # under the data folder; the app's temporary folder
TRASH_NAME = ".mediamaster-trash"  # quarantine folders: their files are never exported
PREFIX = "export-"
KEEP_SECONDS = 24 * 60 * 60  # an export file is removed after a download, or after a day
ALLOWED_SETTINGS = ("naming", "routing_rules", "files_prefs")  # the only setting keys read


class TmpUnavailable(Exception):
    """Neither temporary folder can be written, so a backup cannot be exported or imported."""


TMP_UNAVAILABLE = ("The backup's temporary folder cannot be written, in the data folder or in the config folder. "
                   "Nothing was changed. Fix the folder's permissions or free some space, then try again.")


def _writable(folder: Path) -> bool:
    """True when the folder exists (made if missing) and a file can be created in it."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):  # made and removed by the standard library
            pass
    except OSError:
        return False
    return True


def tmp_dir() -> Path:
    """`<data>/.mediamaster-tmp` (plan §6.3); `<config>/tmp` when the data folder's cannot be written.
    Raises TmpUnavailable when neither can be."""
    settings = get_settings()
    for folder in (Path(settings.data_dir) / TMP_NAME, Path(settings.config_dir) / "tmp"):
        if _writable(folder):
            return folder
    raise TmpUnavailable(TMP_UNAVAILABLE)


def export_file(job_id: int) -> Path:
    return tmp_dir() / f"{PREFIX}{job_id}{F.EXTENSION}"


def export_items(db: Session) -> list[tuple[int, str, int]]:
    """(media_file id, path, size) of every video and sidecar that is in the library now."""
    rows = db.execute(select(MediaFile.id, MediaFile.path, MediaFile.size).where(
        MediaFile.gone_at.is_(None), MediaFile.role.in_(("video", "sidecar"))).order_by(MediaFile.path)).all()
    return [(r.id, r.path, r.size) for r in rows if f"/{TRASH_NAME}/" not in r.path]


def sweep_old() -> None:
    """Remove export files and spools left more than a day ago (a download removes its own file)."""
    try:
        base = tmp_dir()
    except TmpUnavailable:  # nothing can have been kept here; the job that needs a folder says so
        return
    if not base.is_dir():
        return
    cutoff = time.time() - KEEP_SECONDS
    for p in base.iterdir():
        if not p.name.startswith(PREFIX):
            continue
        suffix = next((s for s in (F.EXTENSION, F.SPOOL_SUFFIX) if p.name.endswith(s)), None)
        if suffix is None:
            continue
        try:
            old = p.stat().st_mtime < cutoff
        except OSError:
            continue
        if old:
            discard_app_file(p, base, (suffix,))


def discard_export(job_id: int) -> None:
    """Remove the export file of a job, and its spool (missing files are fine)."""
    try:
        base = tmp_dir()
    except TmpUnavailable:  # no folder can hold a file: none is kept
        return
    path = base / f"{PREFIX}{job_id}{F.EXTENSION}"
    discard_app_file(path, base, (F.EXTENSION,))
    discard_app_file(Path(str(path) + F.SPOOL_SUFFIX), base, (F.SPOOL_SUFFIX,))


def start(db: Session, who: str = "you") -> dict[str, Any]:
    """Start the export job; returns the job object. Raises JobBusy while another export runs."""
    sweep_old()
    items = export_items(db)
    return runner.start(KIND, TITLE, who=who, items=items, run=_body, reader_key=READER_KEY, busy="refuse")


# --- the body -------------------------------------------------------------------------------------


def _roots(db: Session) -> list[LibraryRoot]:
    return list(db.scalars(select(LibraryRoot).order_by(LibraryRoot.id)))


def _root_header(db: Session, roots: list[LibraryRoot]) -> list[dict[str, Any]]:
    out = []
    for r in roots:
        checked = db.scalar(select(WatchRule.last_scan_at).where(WatchRule.library_id == r.id)
                            .order_by(WatchRule.id).limit(1))
        out.append({
            "category": r.category, "path": r.path, "new_titles": bool(r.new_titles),
            "organize_in_place": bool(r.organize_in_place), "deletions_allowed": bool(r.deletions_allowed),
            "checked_at": iso_utc(checked),
        })
    return out


def _rules(db: Session) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key in ALLOWED_SETTINGS:
        value = get_setting(db, key)
        if value is not None:
            out.append({"type": "rule", "key": key, "value": value})
    locks = list(db.scalars(select(Lock.path).where(Lock.kind == "folder").order_by(Lock.path)))
    out.append({"type": "rule", "key": "folder_locks", "value": locks})
    return out


def _root_of(path: str, roots: list[LibraryRoot]) -> LibraryRoot | None:
    best: LibraryRoot | None = None
    for r in roots:
        inside = path == r.path or path.startswith(r.path.rstrip("/") + "/")
        if inside and (best is None or len(r.path) > len(best.path)):
            best = r
    return best


def _match(db: Session, row: MediaFile) -> dict[str, Any] | None:
    m = db.get(Match, row.id)
    if m is None:
        return None
    ident = db.get(Identity, m.identity_id)
    if ident is None:
        return None
    episodes = json.loads(m.episodes or "[]")
    absolute = None
    if m.season is not None and episodes:
        absolute = db.scalar(select(EpisodeRow.absolute).where(
            EpisodeRow.identity_id == ident.id, EpisodeRow.season == m.season,
            EpisodeRow.episode == episodes[0]).limit(1))
    ext = json.loads(ident.external_ids or "{}")
    ids = {str(k): v for k, v in ext.items() if isinstance(v, str) or (type(v) is int)}
    return {"source": ident.source, "external_ids": ids, "title": ident.title, "year": ident.year,
            "season": m.season, "episodes": episodes, "absolute": absolute}


def _record(db: Session, mid: int, roots: list[LibraryRoot]) -> dict[str, Any] | str:
    """The record of one file, or the words for why it is left out."""
    row = db.get(MediaFile, mid)
    if row is None or row.gone_at is not None:
        return "It left the library before the backup reached it."
    root = _root_of(row.path, roots)
    if root is None:
        return "It is not inside a library folder."
    rel = unicodedata.normalize("NFC", os.path.relpath(row.path, root.path))
    category = row.category if row.category in F.FILE_CATEGORIES else ("new" if root.category in ("mixed", "other") else root.category)
    lock = is_locked(row.path, db)
    inherited = lock is not None and lock.kind == "folder" and lock.by_folder is not None
    return {
        "uid": row.uid, "parent_uid": row.parent_uid,
        "name": unicodedata.normalize("NFC", os.path.basename(row.path)),
        "category": category, "root": root.path, "rel": rel, "status": row.state,
        "match": _match(db, row), "size": row.size, "mtime": row.mtime,
        "fingerprint": row.fingerprint or identity.fingerprint(row.path),
        "dev": row.dev, "inode": row.inode,
        "locked": lock is not None, "locked_by": lock.path if inherited else None,
    }


def _body(ctx) -> dict[str, Any]:
    job_id = ctx.job_id
    out = export_file(job_id)  # raises TmpUnavailable (the job's reason) when no folder can be written
    writer: F.BackupWriter | None = None
    try:
        with new_session() as db:
            roots = _roots(db)
            header_roots = _root_header(db, roots)
            rules = _rules(db)
            install = install_id(db)
        writer = F.BackupWriter(out, created_at=iso_utc(datetime.now(UTC)) or "", app_version=__version__,
                                install_id=install, roots=header_roots)
        for item in ctx.items():
            with new_session() as db:
                rec = _record(db, item["media_file_id"], roots)
            if isinstance(rec, str):
                ctx.done(item, "skipped", rec)
                continue
            try:
                writer.add_file(rec)
            except F.RecordError as exc:
                ctx.done(item, "skipped", f"It cannot be stored in a backup: {exc.reason}.")
                continue
            ctx.done(item, "done")
        ctx.phase("writing the file")
        for rule in rules:
            writer.add_rule(rule)
        writer.finish()
        result = {"file": out.name, "files": writer.files, "rules": writer.rules, "bytes": out.stat().st_size}
        ctx.set_result(result)
        return result
    except BaseException:
        discard_export(job_id)  # a stopped or failed export keeps nothing
        raise
    finally:
        if writer is not None:  # the spool is never kept (a missing one is fine)
            discard_app_file(writer.spool_path, writer.spool_path.parent, (F.SPOOL_SUFFIX,))
