"""One reviewed, same-library folder consolidation. Never infer a metadata match."""
import hashlib
import json
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from mediamaster import history
from mediamaster.activity.runner import runner
from mediamaster.db import new_session
from mediamaster.filemgr import rename as rn
from mediamaster.filemgr.locks import LockSnapshot, is_locked
from mediamaster.models import DuplicateGroup, DuplicateMember, MediaFile, PlanRow
from mediamaster.organize import apply, libraries


@dataclass(frozen=True)
class Move:
    src: Path
    dst: Path
    fid: int | None
    stamp: tuple[int, ...]

    def step(self):
        return history.Step("move", str(self.src), str(self.dst), self.stamp[2])


def stamp(path):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode):
        raise rn.RenameError(f"Not a regular file: {path}")
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def token(moves):
    data = [(str(m.src), str(m.dst), m.fid, m.stamp) for m in moves]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def _directory(path):
    if not path.is_absolute() or path.resolve() != path or not path.is_dir():
        raise rn.RenameError("Select real folders, not links, missing folders or relative paths.")
    if not os.access(path, os.W_OK | os.X_OK):
        raise rn.RenameError(f"Media Master cannot write in {path}.")


def _destination(src, old, new):
    relative = src.relative_to(old)
    code = re.search(r"(?i)(?<![a-z0-9])S(\d{1,3})E\d+", src.name)
    if len(relative.parts) == 1 and code:
        season = new / f"Season {int(code[1]):02d}"
        if season.is_dir():
            return season / src.name
    return new / relative


def _paths(folder):
    for path in sorted(folder.iterdir()):
        if path.is_symlink() or path.name.startswith(".") or os.path.ismount(path):
            raise rn.RenameError(f"Check the hidden, linked or mounted item first: {path}")
        if path.is_dir():
            _directory(path)
            yield from _paths(path)
        else:
            yield path


def plan(db, old, new, job_id=None):
    old, new = Path(old), Path(new)
    if old == new or old.is_relative_to(new) or new.is_relative_to(old):
        raise rn.RenameError("Select two different folders, neither inside the other.")
    roots = []
    claimed = lambda p: runner.claimed_by(p, job_id)
    for folder in (old, new):
        root = libraries.containing_root(db, str(folder))
        if not root or folder == Path(root.path) or root.category == "other" or not root.organize_in_place:
            raise rn.RenameError("Choose two subfolders of the same writable Movies, TV or Anime library.")
        if any(x.startswith(".") for x in folder.relative_to(root.path).parts):
            raise rn.RenameError("Hidden folders cannot be combined.")
        _directory(folder)
        rn.check_folder_now(db, str(folder), claimed)
        roots.append(root.id)
    if roots[0] != roots[1] or old.stat().st_dev != new.stat().st_dev:
        raise rn.RenameError("Both folders must be in the same library and filesystem.")
    moves, targets, entries = [], set(), {}
    planned_dirs = set()
    # One read snapshot per plan. Execution still rechecks every source and
    # destination immediately before moving it.
    locks = LockSnapshot(db)
    for src in _paths(old):
        if len(moves) >= history.PREVIEW_LIMIT:
            raise rn.RenameError("Too many files for a single preview. Combine one season at a time.")
        dst = _destination(src, old, new)
        items = stamp(src)
        if not os.access(src, os.R_OK) or items[0] != new.stat().st_dev:
            raise rn.RenameError(f"Cannot move {src}.")
        if dst.resolve() != dst or locks.check(str(dst)) or not libraries.is_allowed(dst, [new]):
            raise rn.RenameError(f"The destination is linked or locked: {dst}")
        parent = new
        for part in dst.relative_to(new).parts:
            child = parent / part
            if parent not in entries:
                entries[parent] = {x.name.casefold(): x for x in parent.iterdir()} if parent.exists() else {}
            key = str(child).casefold()
            if key in targets or (child == dst and key in planned_dirs):
                raise rn.RenameError(f"The source contains conflicting paths: {child}", 409)
            if child != dst:
                planned_dirs.add(key)
            existing = entries[parent].get(part.casefold())
            if existing is not None:
                if child == dst or child != existing or not child.is_dir():
                    raise rn.RenameError(f"Already exists: {existing}. Resolve the conflict first.", 409)
                _directory(child)
            parent = child
        targets.add(str(dst).casefold())
        moves.append(Move(src, dst, None, items))
    for start in range(0, len(moves), 400):
        chunk = moves[start:start + 400]
        paths = [str(p) for m in chunk for p in (m.src, m.dst)]
        rows = {r.path: r for r in db.execute(select(
            MediaFile.path, MediaFile.id, MediaFile.gone_at, MediaFile.dev, MediaFile.inode, MediaFile.size
        ).where(MediaFile.path.in_(paths)))}
        for i, m in enumerate(chunk, start):
            if str(m.dst) in rows:
                raise rn.RenameError(f"Conflicting destination: {m.dst}. Nothing will be overwritten.", 409)
            row = rows.get(str(m.src))
            if row and (row.gone_at or (row.dev, row.inode, row.size) != m.stamp[:3]):
                raise rn.RenameError(f"Scan this changed file first: {m.src}", 409)
            if row:
                moves[i] = Move(m.src, m.dst, row.id, m.stamp)
    if not moves:
        raise rn.RenameError("The source folder has no files to combine.")
    return moves


def _record(db, move):
    if move.fid is None:
        return
    row = db.get(MediaFile, move.fid)
    p = db.scalar(select(PlanRow).where(PlanRow.media_file_id == move.fid))
    if p and p.status in ("planned", "failed"):
        # A manual destination supersedes the old automatic move, not review/duplicate holds.
        p.src, p.dst, p.action, p.status = str(move.src), str(move.dst), "move", "applied"
        p.sidecars, p.reason = "[]", None
        row.state, row.state_reason = "applied", None
    for m in db.scalars(select(DuplicateMember).where(DuplicateMember.media_file_id == move.fid)):
        g = db.get(DuplicateGroup, m.group_id)
        if g and g.status in ("open", "approved", "stale"):
            m.path, g.status = str(move.dst), "stale"
    db.commit()


def execute(ctx, old, new, moves, title):
    with new_session() as db:
        if plan(db, old, new, ctx.job_id) != moves:
            raise rn.RenameError("The folders changed. Preview again.", 409)
        ch = history.Change(db, uuid.uuid4().hex, "rename", "user", title)
        ch.ensure()
        moved, error = 0, None
        lookup = {str(m.src): m for m in moves}
        for item in ctx.items():
            if error:
                ctx.done(item, "refused", "Stopped after an earlier conflict.")
                continue
            try:
                m = lookup[item["path"]]
                rn.check_now(db, str(m.src), str(m.dst), lambda p: runner.claimed_by(p, ctx.job_id))
                if (m.src.resolve() != m.src or m.dst.resolve() != m.dst or stamp(m.src) != m.stamp
                        or is_locked(str(m.dst), db)):
                    raise rn.RenameError("The file or destination changed. Preview again.")
                apply._makedirs(ch, m.fid, m.dst.parent, [Path(new)])
                rn.apply_pair(ch, m.fid, m.src, m.dst, m.stamp[2])
                _record(db, m)
                moved += 1
                ctx.done(item, "done")
            except (rn.RenameError, OSError, apply.ApplyError) as exc:
                error = str(exc)
                ctx.done(item, "refused", error)
        if moved == len(moves):
            for directory in sorted({m.src.parent for m in moves}, key=lambda p: -len(p.parts)):
                if directory.exists() and directory.resolve() == directory:
                    apply._remove_empty_dirs(ch, None, directory, [Path(old).parent])
        ch.finish(title, "done" if moved else "failed")
        return {"change_batch": ch.batch, "moved": moved, "error": error}
