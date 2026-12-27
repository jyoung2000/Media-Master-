"""Rename (Phase 10 part 3, plan §8.2): one file, several files to the naming pattern, and a folder.

Every rename is a `move` journal row written before the rename (with the file's identity), in one
change of kind `rename`. A name is never overwritten (`rename_noreplace`). A case-only rename runs as
two steps through a hidden name in the same folder; a folder rename needs renameat2 and moves every
row and lock below it in one transaction (`movedir`).
"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import case, func, literal, or_, select, update
from sqlalchemy.orm import Session

from mediamaster.filemgr.locks import is_locked, locked_inside_by_inode, locks_under, path_under
from mediamaster.history import Step
from mediamaster.models import Lock, MediaFile, utcnow

BAD = set('/\\:*?"<>|')
HIDDEN_SUFFIX = ".mm-rename"
MAX_BYTES = 255


class RenameError(Exception):
    """A refusal in plain words; `status` is the HTTP code the API answers with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def check_name(raw: str) -> str:
    """One path component, NFC, not empty, not `.` or `..`, not ending in a space or a dot, at most
    255 bytes, no forbidden character or control character (plan §8.2)."""
    name = unicodedata.normalize("NFC", (raw or "").strip("\r\n"))
    if not name or name in (".", ".."):
        raise RenameError("Type a name for the file.")
    if any(c in BAD for c in name):
        raise RenameError("A name can't contain / \\ : * ? \" < > | .")
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise RenameError("A name can't contain control characters.")
    if name != name.rstrip(" ") or name.endswith("."):
        raise RenameError("A name can't end in a space or a dot.")
    if len(name.encode("utf-8")) > MAX_BYTES:
        raise RenameError("That name is too long (more than 255 bytes).")
    return name


def _clash(folder: Path, name: str, skip: Path | None, cache: dict | None = None) -> str | None:
    """The existing name that clashes with `name` (case-insensitively), other than `skip`."""
    low = name.casefold()
    try:
        if cache is None:
            names = os.listdir(folder)
        else:
            if folder not in cache:
                by_name = {}
                for entry in os.listdir(folder):
                    by_name.setdefault(entry.casefold(), []).append(entry)
                cache[folder] = by_name
            names = cache[folder].get(low, ())
    except OSError:
        return None
    for n in names:
        if n.casefold() == low and (skip is None or folder / n != skip):
            return n
    return None


def sidecars_of(db: Session, m: MediaFile) -> list[MediaFile]:
    return list(db.scalars(select(MediaFile).where(MediaFile.parent_id == m.id, MediaFile.gone_at.is_(None))))


def _sidecar_name(old_stem: str, new_stem: str, side_name: str) -> str:
    """Keep a sidecar's own suffix (language, forced, sdh, extension) on the new stem."""
    if side_name.startswith(old_stem):
        return new_stem + side_name[len(old_stem):]
    return side_name


@dataclass
class Plan:
    steps: list[Step] = field(default_factory=list)
    pairs: list[tuple[Path, Path, int | None]] = field(default_factory=list)  # (src, dst, size)
    new_name: str = ""
    error: str | None = None


def plan_one(db: Session, m: MediaFile, new_name: str, *, confirm_extension: bool = False,
             check_running=None, locks=None, allowed=None, names=None) -> Plan:
    """What renaming this file to `new_name` would do. Changes nothing. Raises RenameError for the
    refusals that stop the whole plan (name rules, extension, a clash, a lock, a running job)."""
    name = check_name(new_name)
    src = Path(m.path)
    folder = src.parent
    dst = folder / name
    if src.name == name:
        raise RenameError("That is already the name.")
    _inside_folders(db, src, dst, allowed=allowed)
    locked = locks.check if locks is not None else lambda p: is_locked(p, db)
    if locked(str(src)) is not None:
        raise RenameError("Locked: unlock it first.", 409)
    if check_running is not None:
        title = check_running(str(src))
        if title:
            raise RenameError(f"In use by a running job: {title}. Wait or stop it.", 409)
    if src.suffix.lower() != dst.suffix.lower() and not confirm_extension:
        raise RenameError(f"Change the extension from {src.suffix or 'no extension'} to "
                          f"{dst.suffix or 'no extension'}? The file may stop playing.", 409)
    clash = _clash(folder, name, src, names)
    if clash is not None:
        raise RenameError(f"There is already a file called {clash}.", 409)
    plan = Plan(new_name=name)
    plan.pairs.append((src, dst, m.size))
    for sc in sidecars_of(db, m):
        sp = Path(sc.path)
        sdst = folder / _sidecar_name(src.stem, dst.stem, sp.name)
        if sdst != sp:
            if locked(str(sp)) is not None:  # the pair goes together: a locked sidecar holds the video back
                raise RenameError(f"Locked: {sp.name} is locked, so nothing was renamed. Unlock it first.", 409)
            if os.path.lexists(sdst):  # refused here, not after the video has moved (P3-M5)
                raise RenameError(f"There is already a file called {sdst.name}.", 409)
            plan.pairs.append((sp, sdst, sc.size))
    for s, d, size in plan.pairs:
        plan.steps.append(Step("move", str(s), str(d), size))
    return plan


def _inside_folders(db: Session, src: Path, dst: Path | None = None, *, allowed=None) -> None:
    """The real path of the source (and target) must be inside a folder of the library (P3-I3): a folder
    replaced by a symlink to a place outside the folders must not be renamed through it."""
    from mediamaster.organize import libraries

    if allowed is None:
        allowed = libraries.allowed_roots(db)
    for p in (src, dst):
        if p is not None and not libraries.is_allowed(p, allowed):
            raise RenameError("This file is outside your folders.")


def check_now(db: Session, src: str, dst: str, claimed=None) -> None:
    """The checks a rename runs again when its job runs, for each pair (sidecars too): the real path, the
    lock on the source, and a claim by another running job (`claimed(path)` gives its title). Raises
    RenameError, which marks the item refused; nothing is written before it (P3-I2, P3-I3, P3-M5)."""
    _inside_folders(db, Path(src), Path(dst))
    if is_locked(src, db) is not None:
        raise RenameError("Locked since the preview, so it was left in place.", 409)
    title = claimed(src) if claimed is not None else None
    if title:
        raise RenameError(f"In use by a running job: {title}. Wait or stop it.", 409)


def check_pairs_now(db: Session, pairs, claimed=None) -> None:
    """`check_now` for every (src, dst) pair of one rename (video and sidecars) BEFORE the first one is renamed, so a
    locked sidecar does not leave the video renamed alone (rule L1)."""
    for src, dst in pairs:
        check_now(db, str(src), str(dst), claimed)


def check_folder_now(db: Session, src: str, claimed=None) -> None:
    """The folder rename's checks at run time (P3-I2): inside the folders, no lock on it or a parent or
    below it, and no claim by another job."""
    _inside_folders(db, Path(src))
    if is_locked(src, db) is not None or locks_under(db, src) or locked_inside_by_inode(db, src) is not None:
        raise RenameError("Locked since the preview, so it was left in place.", 409)
    title = claimed(src) if claimed is not None else None
    if title:
        raise RenameError(f"In use by a running job: {title}. Wait or stop it.", 409)


def rename_title(old: str, new: str) -> str:
    return f"Renamed '{old}' to '{new}'"


def move_rows(db: Session, old: str, new: str) -> None:
    """Rewrite every media row and every lock at or below `old` to `new` (a folder rename, or its
    revert). `old` itself is matched as well (a file rename uses the same rule for its own row)."""
    prefix = old.rstrip("/") + "/"
    replacement = literal(new.rstrip("/") + "/")

    def rewritten(column):
        return replacement + func.substr(column, len(prefix) + 1)

    # Keep the directory journal and both updates in the caller's transaction.
    # Synchronize any already-loaded objects without loading the entire subtree.
    db.flush()
    for model in (MediaFile, Lock):
        path = model.path
        statement = update(model).where(or_(path == old, path_under(path, prefix))).values(
            path=case((path == old, new), else_=rewritten(path)))
        if model is MediaFile:
            unit = MediaFile.unit_path
            statement = statement.values(unit_path=case(
                ((path != old) & path_under(unit, prefix), rewritten(unit)), else_=unit))
        db.execute(statement.execution_options(synchronize_session="fetch"))


def apply_pair(ch, m_id: int | None, src: Path, dst: Path, size: int | None) -> None:
    """One rename: journal the move (identity included), rename without replacing, then move the
    media row and its lock. A case-only rename goes through the hidden name (plan §8.2): both
    steps are journaled with the file's uid, the first one before the first rename runs."""
    from mediamaster.organize.apply import rename_noreplace

    db = ch.db
    if src.name.casefold() == dst.name.casefold() and src.name != dst.name:
        tmp = src.with_name(f".{src.name}{HIDDEN_SUFFIX}")
        uid = db.get(MediaFile, m_id).uid if m_id is not None else None
        # both rows carry the file's mtime: the second row is journaled before the hidden name exists,
        # so it cannot read the mtime itself (its proof would have no mtime; Part 4, case 7)
        mt = os.lstat(src).st_mtime
        j1 = ch.journal(m_id, "move", str(src), str(tmp), size, mt, uid=uid, status="pending")
        j2 = ch.journal(m_id, "move", str(tmp), str(dst), size, mt, uid=uid, status="pending")
        try:
            rename_noreplace(src, tmp)
        except OSError as exc:
            j1.status, j1.error = "failed", str(exc)
            db.commit()
            raise RenameError(f"The rename did not finish ({exc.strerror or exc}).") from None
        j1.status = "done"
        db.commit()
        try:
            rename_noreplace(tmp, dst)
        except OSError as exc:
            j2.status, j2.error = "failed", str(exc)
            db.commit()
            try:  # put the first step back: its rollback row is journaled before the rename (P3-I4)
                rb = ch.journal(m_id, "rollback", str(tmp), str(src), size, None, undoes=j1.id, status="pending",
                                uid=uid)
                try:
                    rename_noreplace(tmp, src)
                except OSError:
                    rb.status = "failed"
                    db.commit()
                    raise
                rb.status = "done"
                db.commit()
            except OSError:
                raise RenameError(f"The rename did not finish; the file is at {tmp}.") from None
            raise RenameError(f"The rename did not finish ({exc.strerror or exc}); the name is as it was.") from None
        j2.status = "done"
    else:
        j = ch.journal(m_id, "move", str(src), str(dst), size, None)
        try:
            rename_noreplace(src, dst)
        except OSError as exc:
            j.status, j.error = "failed", str(exc)
            db.commit()
            raise RenameError(f"The rename did not finish ({exc.strerror or exc}).") from None
        j.status = "done"
    db.commit()
    source, target = str(src), str(dst)
    db.execute(update(MediaFile).where(MediaFile.path == source).values(
        path=target, updated_at=utcnow(),
        unit_path=case((MediaFile.unit_path == source, target), else_=MediaFile.unit_path)))
    db.execute(update(Lock).where(Lock.path == source).values(path=target))
    db.commit()


def plan_folder(db: Session, folder: str, new_name: str, *, check_running=None) -> Plan:
    """A folder rename: refused for a library folder, without renameat2, with anything locked
    below, when a job claims it, or when the name is taken."""
    from mediamaster.organize import apply as A
    from mediamaster.organize import libraries

    name = check_name(new_name)
    src = Path(folder)
    dst = src.parent / name
    for root in libraries.roots(db):
        if Path(root.path) == src:
            raise RenameError("This is one of your library folders; change it in Settings.")
    from mediamaster.models import WatchRule

    if db.scalar(select(WatchRule.id).where(WatchRule.path == str(src))) is not None:
        # a New files folder (watch rule) is refused like a library folder: its rule would point at nothing (P3-M9)
        raise RenameError("This is one of your New files folders; change it in Settings.")
    if not libraries.is_allowed(src, libraries.allowed_roots(db)):
        raise RenameError("That folder is not one of your folders.")
    if A._renameat2 is None:
        raise RenameError("This system can't rename a folder safely here, so the folder was not renamed.")
    if is_locked(str(src), db) is not None:  # a folder lock on a parent covers this folder too (P3-I2)
        raise RenameError("A lock covers this folder: unlock it first.", 409)
    below = locks_under(db, str(src))
    if below:
        raise RenameError(f"Something inside this folder is locked: {Path(below[0].path).name}. "
                          "Unlock it first.", 409)
    by_inode = locked_inside_by_inode(db, str(src))  # R6-M4: a locked file moved in by hand
    if by_inode is not None:
        raise RenameError(f"Something inside this folder is locked: {Path(by_inode.path).name}. "
                          "Unlock it first.", 409)
    if check_running is not None:
        title = check_running(str(src))
        if title:
            raise RenameError(f"In use by a running job: {title}. Wait or stop it.", 409)
    if src.name == name:
        raise RenameError("That is already the name.")
    if dst.exists() or _clash(src.parent, name, src) is not None:
        raise RenameError(f"There is already a file called {name}.", 409)
    plan = Plan(new_name=name)
    plan.pairs.append((src, dst, None))
    plan.steps.append(Step("movedir", str(src), str(dst), None))
    return plan


def apply_folder(ch, src: Path, dst: Path) -> None:
    """Journal the folder move (movedir, identity dir:<dev>-<inode>), rename, then rewrite every row
    and lock below in one transaction. A kill between the rename and the transaction is settled by
    recovery (history._settle_pending treats movedir like move)."""
    from mediamaster.organize.apply import rename_noreplace

    db = ch.db
    j = ch.journal(None, "movedir", str(src), str(dst), None, None)
    try:
        rename_noreplace(src, dst)
    except OSError as exc:
        j.status, j.error = "failed", str(exc)
        db.commit()
        raise RenameError(f"The folder was not renamed ({exc.strerror or exc}).") from None
    move_rows(db, str(src), str(dst))
    j.status = "done"
    db.commit()
