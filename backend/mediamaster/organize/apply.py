"""Apply plans with a journal, and undo (SPEC §4.6, §13).

Safety: never overwrite (an existing destination is a duplicate pair, not a target); every
write is journaled before it runs; every path is resolved and must sit inside a configured
folder; the only removals are folders a move left empty and, on undo, the link or copy this
app made itself while it is unchanged and the original is still in place. File removal goes
through mediamaster.duplicates.executor (SPEC §13 rule 2). A move across drives is refused:
it would have to delete the original outside the executor.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.duplicates import executor
from mediamaster.models import JournalOp, MediaFile, PlanRow, WatchRule, utcnow
from mediamaster.organize import libraries
from mediamaster.settings_store import get_setting

log = logging.getLogger(__name__)


class ApplyError(Exception):
    pass


CROSS_DRIVE = ("The destination is on another drive. A move there would have to delete the "
               "original, so it was not done; use hard link or copy, or keep the folders on "
               "one drive.")


@dataclass
class ApplyStats:
    applied: int = 0
    failed: int = 0
    skipped: int = 0
    batch: str = ""
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(applied=self.applied, failed=self.failed, skipped=self.skipped,
                    batch=self.batch, errors=self.errors[:20])


def _journal(db: Session, batch: str, fid: int | None, op: str, src: str, dst: str,
             size: int | None = None, mtime: float | None = None) -> JournalOp:
    j = JournalOp(batch=batch, media_file_id=fid, op=op, src=src, dst=dst, size=size,
                  mtime=mtime, status="pending", created_at=utcnow())
    db.add(j)
    db.commit()  # journaled before it runs (SPEC §13.5)
    return j


def _makedirs(db: Session, batch: str, fid: int, d: Path, allowed: list[Path]) -> None:
    missing = []
    p = d
    while not p.exists():
        missing.append(p)
        p = p.parent
    for m in reversed(missing):
        if not libraries.is_allowed(m, allowed):
            raise ApplyError("The destination is outside your folders.")
        j = _journal(db, batch, fid, "mkdir", "", str(m))
        os.mkdir(m)
        j.status = "done"
        db.commit()


def _do(op: str, src: Path, dst: Path, fallback: str) -> str:
    """Run one file operation without ever overwriting. Returns the op actually run."""
    if os.path.lexists(dst):
        raise FileExistsError(str(dst))
    if op == "move":
        if os.stat(src).st_dev != os.stat(dst.parent).st_dev:
            raise ApplyError(CROSS_DRIVE)
        os.rename(src, dst)  # same filesystem: atomic rename
        return "move"
    if op == "hardlink":
        try:
            os.link(src, dst)
            return "hardlink"
        except OSError as exc:
            if exc.errno != 18 or fallback != "copy":  # EXDEV
                raise
            _copy_verified(src, dst)
            return "copy"
    if op == "copy":
        _copy_verified(src, dst)
        return "copy"
    if op == "symlink":
        os.symlink(src, dst)
        return "symlink"
    raise ApplyError(f"unknown action {op}")


def _copy_verified(src: Path, dst: Path) -> None:
    tmp = dst.with_name(f".{dst.name}.mm-partial")
    shutil.copy2(src, tmp)
    if os.stat(tmp).st_size != os.stat(src).st_size:
        executor.discard_partial(tmp)
        raise ApplyError("The copy is not the same size as the original.")
    try:
        os.link(tmp, dst)  # fails if dst appeared meanwhile: never overwrite
    finally:
        executor.discard_partial(tmp)


def _remove_empty_dirs(db: Session, batch: str, fid: int, start: Path, stop_at: list[Path]) -> None:
    """Remove folders a move left empty, up to (never including) the folder roots."""
    stops = {s.resolve() for s in stop_at}
    d = start
    while d not in stops and any(d.is_relative_to(s) for s in stops):
        try:
            if any(d.iterdir()):
                return
        except OSError:
            return
        j = _journal(db, batch, fid, "rmdir", str(d), "")
        try:
            os.rmdir(d)
        except OSError:
            j.status = "failed"
            db.commit()
            return
        j.status = "done"
        db.commit()
        d = d.parent


def apply_plans(db: Session, file_ids: list[int] | None = None, *, include_held: bool = True,
                batch: str | None = None) -> ApplyStats:
    stats = ApplyStats(batch=batch or uuid.uuid4().hex)
    q = select(PlanRow).where(PlanRow.status.in_(("planned", "held") if include_held else ("planned",)))
    if file_ids is not None:
        q = q.where(PlanRow.media_file_id.in_(file_ids))
    plans = list(db.scalars(q.order_by(PlanRow.id)))
    allowed = libraries.allowed_roots(db)
    fallback = get_setting(db, "hardlink_fallback") or "fail"
    for plan in plans:
        m = db.get(MediaFile, plan.media_file_id)
        if m is None or m.state != "planned":
            stats.skipped += 1
            continue
        try:
            _apply_one(db, plan, m, allowed, fallback, stats.batch)
            stats.applied += 1
        except (OSError, ApplyError) as exc:
            db.rollback()
            msg = _plain(exc)
            plan.status, plan.reason = "failed", msg
            m.state, m.state_reason = "failed", msg
            db.commit()
            stats.failed += 1
            stats.errors.append(f"{m.path}: {msg}")
    return stats


def _plain(exc: Exception) -> str:
    if isinstance(exc, FileExistsError):
        return "A file already exists at the destination; nothing was overwritten."
    if isinstance(exc, PermissionError):
        return "mediaMaster may not write there."
    if isinstance(exc, OSError) and exc.errno == 18:
        return ("The destination is on another drive, so a hard link is not possible. "
                "Choose copy as the fallback in Settings, or use move.")
    if isinstance(exc, FileNotFoundError):
        return "The file is no longer where it was found."
    return str(exc) or exc.__class__.__name__


def _apply_one(db: Session, plan: PlanRow, m: MediaFile, allowed: list[Path], fallback: str,
               batch: str) -> None:
    src, dst = Path(plan.src), Path(plan.dst)
    if m.path != plan.src:
        raise ApplyError("The file moved since the plan was made; it will be planned again.")
    if not libraries.is_allowed(src, allowed) or not libraries.is_allowed(dst, allowed):
        raise ApplyError("The file or its destination is outside your folders.")
    st = os.stat(src)
    if st.st_size != m.size or abs(st.st_mtime - m.mtime) > 1e-3:
        raise ApplyError("The file changed since it was found; it will be checked again.")
    _makedirs(db, batch, m.id, dst.parent, allowed)
    j = _journal(db, batch, m.id, plan.action, str(src), str(dst), st.st_size, st.st_mtime)
    ran = _do(plan.action, src, dst, fallback)
    j.op, j.status = ran, "done"
    db.commit()
    moved = ran == "move"
    for s_src, s_dst in json.loads(plan.sidecars or "[]"):
        sp, dp = Path(s_src), Path(s_dst)
        if not sp.exists() or os.path.lexists(dp) or not libraries.is_allowed(dp, allowed):
            continue
        _makedirs(db, batch, m.id, dp.parent, allowed)
        sst = os.stat(sp)
        sj = _journal(db, batch, m.id, plan.action, str(sp), str(dp), sst.st_size, sst.st_mtime)
        try:
            sj.op = _do(plan.action, sp, dp, fallback)
            sj.status = "done"
            if moved:
                row = db.scalar(select(MediaFile).where(MediaFile.path == str(sp)))
                if row is not None:
                    row.path = str(dp)
                    row.unit_path = str(dst)
        except OSError as exc:
            sj.status, sj.error = "failed", _plain(exc)
        db.commit()
    plan.status, plan.reason = "applied", None
    m.state, m.state_reason, m.updated_at = "applied", None, utcnow()
    if moved:
        m.path = str(dst)
        m.unit_path = str(dst)
        m.unit_kind = "file"
        root = libraries.containing_root(db, str(dst))
        lib_rule = db.scalar(select(WatchRule).where(WatchRule.library_id == root.id)) if root else None
        if lib_rule is not None:
            m.watch_rule_id = lib_rule.id
        plan.src = plan.src  # kept: where it came from
    db.commit()
    if moved:
        stops = allowed
        _remove_empty_dirs(db, batch, m.id, src.parent, stops)


# --- undo -----------------------------------------------------------------------------


def _unchanged(path: Path, size: int | None, mtime: float | None) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if os.path.islink(path):
        return True
    return (size is None or st.st_size == size) and (mtime is None or abs(st.st_mtime - mtime) < 1e-3)


def undo_file(db: Session, file_id: int) -> dict:
    """Undo the latest applied batch of operations for one file (SPEC §4.6)."""
    last = db.scalar(select(JournalOp).where(JournalOp.media_file_id == file_id,
                                             JournalOp.status == "done",
                                             JournalOp.op.in_(("move", "copy", "hardlink", "symlink")))
                     .order_by(JournalOp.id.desc()))
    if last is None:
        raise ApplyError("There is nothing to undo for this file.")
    ops = list(db.scalars(select(JournalOp).where(JournalOp.media_file_id == file_id,
                                                  JournalOp.batch == last.batch,
                                                  JournalOp.status == "done")
                          .order_by(JournalOp.id.desc())))
    allowed = libraries.allowed_roots(db)
    # Check every file op first: undo only while the files are unchanged.
    for j in ops:
        if j.op in ("move", "copy", "hardlink", "symlink"):
            if not _unchanged(Path(j.dst), j.size, j.mtime):
                raise ApplyError("The file changed after it was sorted, so it cannot be put back.")
            if j.op == "move" and os.path.lexists(j.src):
                raise ApplyError("Something else now sits where the file was.")
            if j.op in ("copy", "hardlink") and not os.path.exists(j.src):
                raise ApplyError("The original is gone, so the sorted file is the only copy; "
                                 "it was left in place.")
    m = db.get(MediaFile, file_id)
    main = next((j for j in ops if m is not None and j.dst == m.path
                 and j.op in ("move", "copy", "hardlink", "symlink")), last)
    for j in ops:
        src, dst = Path(j.src), Path(j.dst)
        if j.op == "move":
            src.parent.mkdir(parents=True, exist_ok=True)
            if not libraries.is_allowed(src, allowed):
                raise ApplyError("The original folder is outside your folders.")
            os.rename(dst, src)
            row = db.scalar(select(MediaFile).where(MediaFile.path == str(dst)))
            if row is not None:
                row.path = str(src)
        elif j.op in ("copy", "hardlink", "symlink"):
            try:  # this app made it; removed only while unchanged and the original is in place
                executor.remove_own_copy(j.op, j.src, j.dst, j.size, j.mtime, allowed)
            except executor.RemovalRefused as exc:
                raise ApplyError(str(exc)) from None
        elif j.op == "mkdir":
            try:
                os.rmdir(dst)
            except OSError:
                pass  # not empty (something else lives there now): leave it
        elif j.op == "rmdir":
            src.mkdir(parents=True, exist_ok=True)
        j.status, j.undone_at = "undone", utcnow()
        db.commit()
    if m is not None:
        if main.op == "move":
            m.path = main.src
            m.unit_path = main.src
            owner = _owning_rule(db, main.src)
            if owner is not None:
                m.watch_rule_id = owner.id
        plan = db.scalar(select(PlanRow).where(PlanRow.media_file_id == file_id))
        if plan is not None:
            plan.status, plan.src = "held", m.path
            plan.reason = "Put back by Undo; it stays here until you sort it."
        m.state, m.state_reason = "planned", "Put back by Undo; it stays here until you sort it."
        db.commit()
    return {"undone": len(ops), "batch": last.batch}


def _owning_rule(db: Session, path: str) -> WatchRule | None:
    best = None
    for r in db.scalars(select(WatchRule)):
        if Path(path).is_relative_to(r.path) and (best is None or len(r.path) > len(best.path)):
            best = r
    return best


def undo_batch(db: Session, batch: str) -> dict:
    fids = sorted({fid for fid in db.scalars(select(JournalOp.media_file_id).where(
        JournalOp.batch == batch, JournalOp.status == "done")) if fid is not None}, reverse=True)
    done, errors = 0, []
    for fid in fids:
        try:
            undo_file(db, fid)
            done += 1
        except (ApplyError, OSError) as exc:
            db.rollback()
            errors.append(str(exc))
    # Folders this batch created and that are empty again are removed, deepest first.
    made = db.scalars(select(JournalOp.dst).where(JournalOp.batch == batch, JournalOp.op == "mkdir"))
    for d in sorted(set(made), key=len, reverse=True):
        try:
            os.rmdir(d)
        except OSError:
            pass
    return {"undone_files": done, "errors": errors[:20]}
