"""File identity (Phase 10 part 3, plan §5.1 to §5.3).

- `fingerprint(path)`: the sha256 of the size and the first and last 1 MiB (at most 2 MiB read).
- `identity_for(path)`: `{uid, dev, inode, size, mtime, fingerprint}` for a file on disk, the uid
  taken from its `media_file` row when there is one.
- `proves(...)`: the proof of §5.3 step 2. A file is the same file when its size is equal and
  either its mtime is equal or its fingerprint is equal. Dev and inode never prove anything: the
  same inode number is reused after a delete.
- `journal_fields(...)`: the identity a journal row records when it is written (§5.2).
"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint as _fingerprint
from mediamaster.models import JournalOp, MediaFile, new_uid

ORIG_PREFIX = "orig-"
# Ops whose rows describe a file or a folder that the chain or a restore needs (§5.2).
IDENTITY_OPS = frozenset({
    "move", "copy", "hardlink", "symlink", "quarantine", "restore", "rollback", "swap_in", "aside",
    "swap_out", "delete", "uncopy", "unhardlink", "unsymlink", "movedir", "rename",
})
COPY_OPS = frozenset({"copy", "hardlink", "symlink"})
MTIME_TOLERANCE = 1e-3


def fingerprint(path: str | Path) -> str | None:
    """The fingerprint of a regular file, or None when it cannot be read."""
    try:
        return _fingerprint(path)
    except OSError:
        return None


def proves(size_a: int | None, mtime_a: float | None, fp_a: str | None,
           size_b: int | None, mtime_b: float | None, fp_b: str | None) -> bool:
    """§5.3 step 2 and §5.1 step 1: equal size, and equal mtime or equal fingerprint."""
    if size_a is None or size_b is None or size_a != size_b:
        return False
    if mtime_a is not None and mtime_b is not None and abs(mtime_a - mtime_b) < MTIME_TOLERANCE:
        return True
    return bool(fp_a and fp_b and fp_a == fp_b)


def uid_at(db: Session, path: str) -> str | None:
    """The uid of the media_file row at this exact path, or None."""
    return db.scalar(select(MediaFile.uid).where(MediaFile.path == path))


def identity_for(path: str | Path, db: Session | None = None) -> dict:
    """{uid, dev, inode, size, mtime, fingerprint} of the file at `path` (values None when the
    file is not there). The uid is the media_file row's uid at that path, if there is one."""
    p = str(path)
    out: dict = {"uid": None, "dev": None, "inode": None, "size": None, "mtime": None, "fingerprint": None}
    try:
        st = os.lstat(p)
    except OSError:
        return out
    out.update(dev=st.st_dev, inode=st.st_ino, size=st.st_size, mtime=st.st_mtime)
    if os.path.isfile(p) and not os.path.islink(p):
        out["fingerprint"] = fingerprint(p)
    if db is not None:
        out["uid"] = uid_at(db, p)
    return out


def journal_fields(db: Session, op: str, src: str, dst: str, *, undoes_row: JournalOp | None,
                   uid: str | None | object, size: int | None, mtime: float | None,
                   fp: str | None, hash_: str | None) -> dict:
    """The identity columns of one journal row, as §5.2 says. `uid` is the caller's own value
    (a sentinel object when the caller left it to this function)."""
    if op in ("match", "lock"):  # plan §5.2: the file's uid, and no identity values
        return {"uid": None if uid is _AUTO else uid, "dev": None, "inode": None, "fingerprint": hash_}
    if op not in IDENTITY_OPS:
        return {"uid": None, "dev": None, "inode": None, "fingerprint": hash_}
    dev = inode = None
    fp = fp or hash_
    if op == "movedir":
        try:
            st = os.lstat(src)
            dev, inode = st.st_dev, st.st_ino
            the_uid = f"dir:{dev}-{inode}"
        except OSError:
            the_uid = None
        return {"uid": the_uid, "dev": dev, "inode": inode, "fingerprint": None}
    try:
        st = os.lstat(src)
        dev, inode = st.st_dev, st.st_ino
        if fp is None and os.path.isfile(src) and not os.path.islink(src):
            fp = fingerprint(src)
    except OSError:
        pass
    if uid is not _AUTO:
        the_uid = uid
    elif undoes_row is not None and undoes_row.uid is not None:
        # a reversal carries the uid of the row it reverses; the reversal of an orig- row that
        # brings the original back carries the file's own uid (§5.2)
        ru = undoes_row.uid
        if ru.startswith(ORIG_PREFIX) and op == "restore":
            ru = ru[len(ORIG_PREFIX):]
        the_uid = ru
    elif op in COPY_OPS:
        the_uid = new_uid()
    else:
        the_uid = uid_at(db, src)
    return {"uid": the_uid, "dev": dev, "inode": inode, "fingerprint": fp}


class _Auto:
    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "AUTO"


_AUTO = _Auto()
AUTO = _AUTO
