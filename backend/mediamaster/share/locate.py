"""Where a shared file is now.

A share names its file by the media_file uid. mediaMaster keeps that uid through everything it
does to a file: Compress swaps the new file in under the same uid, and sorting, moving and
renaming update the row's path. So the link follows the file. A file moved by something else
(the uid lost to a fresh scan) is found again by its fingerprint, then by its last known path.
A file whose content changed (compressed) is prepared again, so the link plays the new file.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import select

from mediamaster.db import new_session
from mediamaster.models import MediaFile

from . import db

log = logging.getLogger("mediamaster.share")


def identity_of(path: Path) -> dict:
    """{file_uid, fingerprint} for a file, the uid from its media_file row when there is one."""
    from mediamaster.filemgr.identity import fingerprint

    with new_session() as s:
        uid = s.scalar(select(MediaFile.uid).where(MediaFile.path == str(path), MediaFile.gone_at.is_(None)))
    return {"file_uid": uid, "fingerprint": fingerprint(path)}


def _usable(p: str | None) -> bool:
    return bool(p) and os.path.isfile(p)


def find(share: dict) -> Path | None:
    """The file's current path, or None when it is not anywhere mediaMaster knows."""
    uid, fp, last = share.get("file_uid"), share.get("fingerprint"), share.get("src_path")
    with new_session() as s:
        if uid:
            p = s.scalar(select(MediaFile.path).where(MediaFile.uid == uid, MediaFile.gone_at.is_(None)))
            if _usable(p):
                return Path(p)
        if fp:
            for row_uid, p in s.execute(select(MediaFile.uid, MediaFile.path).where(
                    MediaFile.fingerprint == fp, MediaFile.gone_at.is_(None))):
                if _usable(p):
                    if row_uid and row_uid != uid:
                        db.update(share["token"], file_uid=row_uid)  # adopt the identity the file has now
                    return Path(p)
    if _usable(last):
        return Path(last)
    return None


def current(share: dict) -> Path | None:
    """find(), and the share's last known path brought up to date."""
    p = find(share)
    if p is not None and str(p) != share.get("src_path"):
        log.info("share %s: its file moved to %s", share["token"], p)
        db.update(share["token"], src_path=str(p))
        share["src_path"] = str(p)
    return p


def changed(share: dict, p: Path) -> bool:
    """True when the file is not the one that was prepared (compressed or replaced)."""
    if share.get("src_size") is None:
        return False
    try:
        st = p.stat()
    except OSError:
        return False
    return st.st_size != share["src_size"] or abs(st.st_mtime - (share.get("src_mtime") or 0)) > 1e-3
