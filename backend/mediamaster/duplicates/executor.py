"""The delete executor (SPEC §8.5, §13 rule 2): the only module that removes files.

`_remove_file` is the one function in the program that removes a file. Everything that
removes anything goes through one of the entry points below, each with its own guard:

- `execute_group` / `execute_approved`: duplicate deletion. Every §8.5 precondition is
  checked **at execution time**; any failure aborts the whole group before the first removal
  and marks it `stale`. Global preview mode (dry run) only reports what would go.
- `remove_own_copy`: Undo of a copy / hard link / symlink this app made (SPEC §4.6). Refuses
  unless the original is still in place, so Undo can never remove the only copy.
- `discard_partial`: a hidden `.mm-partial` file this app was writing (failed copy).
- `discard_app_file`: a file this app made under its own folder in /config (thumbnails,
  dataset downloads).

Removing an empty folder (`os.rmdir`) is the only other removal (§13 rule 2).
"""

from __future__ import annotations

import errno
import logging
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint
from mediamaster.models import (
    DeletionAudit,
    DuplicateGroup,
    DuplicateMember,
    JournalOp,
    LibraryRoot,
    MediaFile,
    utcnow,
)
from mediamaster.pipeline.media_types import (
    DISC_IMAGE_EXTENSIONS,
    SIDECAR_EXTENSIONS,
    SUBTITLE_EXTENSIONS,
    VIDEO_EXTENSIONS,
)
from mediamaster.settings_store import get_setting

log = logging.getLogger(__name__)

TRASH_DIR = ".mediamaster-trash"


def _remove_file(path: str | Path) -> None:
    """The one function in mediaMaster that removes a file (or a symlink, as a link)."""
    os.unlink(path)


# --- small guarded removals used by other modules ----------------------------------------


class RemovalRefused(Exception):
    pass


def discard_partial(path: str | Path) -> None:
    """Remove a hidden partial copy this app was writing (`.<name>.mm-partial`)."""
    p = Path(path)
    if not (p.name.startswith(".") and p.name.endswith(".mm-partial")) or p.is_symlink():
        raise RemovalRefused(f"not a partial copy: {p}")
    try:
        _remove_file(p)
    except FileNotFoundError:
        pass


def discard_app_file(path: str | Path, base: str | Path, suffixes: tuple[str, ...]) -> bool:
    """Remove a file this app made inside its own folder `base` (thumbnail cache, dataset
    download). Refuses anything outside `base` or with another suffix. False when missing."""
    p = Path(path)
    b = Path(base).resolve()
    rp = p.parent.resolve() / p.name
    if not rp.is_relative_to(b) or rp == b or not p.name.endswith(suffixes) or p.is_symlink():
        raise RemovalRefused(f"refusing to remove {p}: not an app file under {b}")
    try:
        _remove_file(rp)
        return True
    except FileNotFoundError:
        return False


def remove_own_copy(op: str, src: str, dst: str, size: int | None, mtime: float | None,
                    allowed: list[Path]) -> None:
    """Undo of a copy / hard link / symlink this app made at `dst` from `src`.

    Removes `dst` only while it is unchanged, inside the configured folders, and the original
    at `src` is still there (for a hard link: the same inode), so no data can be lost."""
    d = Path(dst)
    rp = d.parent.resolve() / d.name
    if not any(rp == a or rp.is_relative_to(a) for a in allowed):
        raise RemovalRefused("The sorted file is outside your folders.")
    try:
        dst_st = os.lstat(d)
    except FileNotFoundError:
        raise RemovalRefused("The sorted file is no longer there.") from None
    if op == "symlink":
        if not os.path.islink(d) or os.readlink(d) != src:
            raise RemovalRefused("The link changed after it was sorted, so it cannot be put back.")
    else:
        if os.path.islink(d) or (size is not None and dst_st.st_size != size) or (
                mtime is not None and abs(dst_st.st_mtime - mtime) >= 1e-3):
            raise RemovalRefused("The file changed after it was sorted, so it cannot be put back.")
        try:
            src_st = os.stat(src)
        except FileNotFoundError:
            raise RemovalRefused("The original is gone, so the sorted file is the only copy; "
                                 "it was left in place.") from None
        if op == "hardlink" and (src_st.st_dev, src_st.st_ino) != (dst_st.st_dev, dst_st.st_ino):
            raise RemovalRefused("The original is no longer the same file, so the sorted file "
                                 "was left in place.")
        if op == "copy" and src_st.st_size != dst_st.st_size:
            raise RemovalRefused("The original changed, so the sorted copy was left in place.")
    _remove_file(d)


def remove_own_nfo(path: str | Path, size: int | None, mtime: float | None,
                   allowed: list[Path], marker: str) -> None:
    """Undo of an NFO file this app wrote (organize.nfo). Removed only while it is inside
    your folders, a regular file named *.nfo, unchanged since it was written (size and
    modification time as journaled) and still carrying our marker; otherwise it stays."""
    d = Path(path)
    rp = d.parent.resolve() / d.name
    if not any(rp == a or rp.is_relative_to(a) for a in allowed):
        raise RemovalRefused("The NFO file is outside your folders, so it was left in place.")
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        raise RemovalRefused("The NFO file is no longer there.") from None
    if os.path.islink(d) or not d.name.endswith(".nfo") or not os.path.isfile(d):
        raise RemovalRefused("That is not an NFO file this app wrote, so it was left in place.")
    if (size is not None and st.st_size != size) or (
            mtime is not None and abs(st.st_mtime - mtime) >= 1e-3):
        raise RemovalRefused("The NFO file was changed after it was written, so it was kept.")
    with open(d, encoding="utf-8", errors="replace") as fh:
        if marker not in fh.read(4096):
            raise RemovalRefused("The NFO file was not written by this app, so it was kept.")
    _remove_file(d)


def drop_old_name(old: str | Path, new: str | Path) -> None:
    """Finish a move done as hard link + unlink (organize.apply.rename_noreplace).

    Removes the name `old` only while `new` is the very same file (same device and inode,
    at least two links), so no data is removed: the file stays at `new`."""
    o, n = os.lstat(old), os.lstat(new)
    if (o.st_dev, o.st_ino) != (n.st_dev, n.st_ino) or o.st_nlink < 2:
        raise RemovalRefused("The new name is not the same file, so the old name was kept.")
    _remove_file(old)


# --- the duplicate delete executor (SPEC §8.5) --------------------------------------------


class Refused(Exception):
    """A §8.5 precondition failed: the group is aborted and marked stale."""


@dataclass
class GroupResult:
    group_id: int
    status: str
    deleted: list[str] = field(default_factory=list)
    would_delete: list[str] = field(default_factory=list)
    moved: list[list[str]] = field(default_factory=list)
    freed: int = 0
    notes: list[str] = field(default_factory=list)
    reason: str | None = None
    dry_run: bool = False

    def to_dict(self) -> dict:
        return {"group_id": self.group_id, "status": self.status, "deleted": self.deleted,
                "would_delete": self.would_delete, "moved": self.moved, "freed": self.freed,
                "notes": self.notes, "reason": self.reason, "dry_run": self.dry_run}


@dataclass
class _Sidecar:
    path: Path
    move_to: Path | None  # a subtitle the keeper lacks


@dataclass
class _Victim:
    member: DuplicateMember
    path: Path
    is_link: bool
    nlink: int
    root: LibraryRoot
    sidecars: list[_Sidecar]
    left: list[str] = field(default_factory=list)  # same stem, not a known sidecar type


def _real_location(p: Path) -> Path:
    """Real path of the folder plus the name: a symlink is judged where it sits, as a link."""
    return p.parent.resolve() / p.name


def _root_of(rp: Path, roots: list[LibraryRoot]) -> LibraryRoot | None:
    best = None
    for r in roots:
        base = Path(r.path).resolve()
        if rp != base and rp.is_relative_to(base) and (best is None or len(r.path) > len(best.path)):
            best = r
    return best


def _check_unchanged(m: DuplicateMember, who: str) -> os.stat_result:
    """§8.5.2: size, mtime and fingerprint equal what the scan recorded."""
    p = Path(m.path)
    name = p.name
    try:
        lst = os.lstat(p)
    except FileNotFoundError:
        raise Refused(f"{who} {name} is no longer there; scan again.") from None
    if m.link_target is not None:
        if not os.path.islink(p) or os.readlink(p) != m.link_target:
            raise Refused(f"{who} {name} changed since the scan (the link points elsewhere); "
                          "scan again.")
    elif os.path.islink(p):
        raise Refused(f"{who} {name} changed since the scan (it is now a link); scan again.")
    try:
        st = os.stat(p)
    except OSError:
        raise Refused(f"{who} {name} changed since the scan (the link is broken); scan again.") from None
    if st.st_size != m.size or abs(st.st_mtime - m.mtime) >= 1e-3:
        raise Refused(f"{who} {name} changed since the scan (size or date); scan again.")
    if m.link_target is None and (st.st_dev, st.st_ino) != (m.dev, m.inode):
        raise Refused(f"{who} {name} changed since the scan (it was replaced); scan again.")
    try:
        fp = fingerprint(p)
    except OSError:
        raise Refused(f"{who} {name} could not be read; nothing was deleted.") from None
    if fp != m.fingerprint:
        raise Refused(f"{who} {name} changed since the scan (its content); scan again.")
    return lst


_MAIN_EXTENSIONS = VIDEO_EXTENSIONS | DISC_IMAGE_EXTENSIONS


def _owner_stem(name: str, stems: list[str]) -> str | None:
    """The longest stem that prefixes `name` at a `.` / `-` boundary owns it."""
    best = None
    for st in stems:
        if (name.startswith(st + ".") or name.startswith(st + "-")) and (best is None or len(st) > len(best)):
            best = st
    return best


def _sidecars_of(video: Path, keeper: Path, protected: set[str],
                 left: list[str] | None = None) -> list[_Sidecar]:
    """Files that belong to `video` alone, judged on the filesystem now. A file is a sidecar
    only when all of these hold (anything unclear is left alone):

    - a regular file or a link in the video's own folder, sharing its stem (`stem.` / `stem-`);
    - not a video or disc image (pipeline/media_types.py tables), so never another film;
    - not in `protected`: the members of every duplicate group and every main media_file row;
    - no other video in the folder has a longer stem that also prefixes it ("Cars.2.en.srt"
      belongs to "Cars.2.mkv", not to "Cars.mkv");
    - not also the keeper's (same folder and stem);
    - its extension is in SIDECAR_EXTENSIONS (allow-list). Any other type sharing the stem
      (an archive, music, a partial download such as `Cars.2.mkv.part`) is left in place and
      its name added to `left`.
    """
    stem = video.stem
    k_stem = keeper.stem
    same_dir_as_keeper = _real_location(video).parent == _real_location(keeper).parent
    out: list[_Sidecar] = []
    try:
        entries = list(os.scandir(video.parent))
    except OSError:
        return out
    stems = [stem]
    for e in entries:
        if e.name == video.name:
            continue
        p = Path(e.path)
        if p.suffix.lower() in _MAIN_EXTENSIONS or str(p) in protected:
            stems.append(p.stem)
    for e in entries:
        n = e.name
        p = Path(e.path)
        if n == video.name or str(p) in protected:
            continue
        if not (n.startswith(stem + ".") or n.startswith(stem + "-")):
            continue
        try:
            if not (e.is_symlink() or e.is_file(follow_symlinks=False)):
                continue  # folders, devices, sockets: never
        except OSError:
            continue
        if p.suffix.lower() in _MAIN_EXTENSIONS:
            continue  # another video or disc image, never a sidecar
        if _owner_stem(n, stems) != stem or stems.count(stem) > 1:
            continue  # a longer stem owns it, or ownership is unclear
        if same_dir_as_keeper and (n.startswith(k_stem + ".") or n.startswith(k_stem + "-")):
            continue
        if p.suffix.lower() not in SIDECAR_EXTENSIONS:
            if left is not None:
                left.append(n)
            continue
        suffix = n[len(stem):]
        move_to = None
        if p.suffix.lower() in SUBTITLE_EXTENSIONS:
            target = keeper.parent / (k_stem + suffix)
            if not os.path.lexists(target):
                move_to = target
        out.append(_Sidecar(p, move_to))
    out.sort(key=lambda s: s.path.name)
    return out


def _protected_near(db: Session, folders: set[Path]) -> set[str]:
    """Paths in these folders that may never be treated as sidecars: members of any
    duplicate group and main media_file rows (videos, disc images, extras)."""
    out: set[str] = set()
    for d in folders:
        prefix = str(d).rstrip("/") + "/"
        for col, q in ((DuplicateMember.path, select(DuplicateMember.path)),
                       (MediaFile.path, select(MediaFile.path).where(
                           MediaFile.role.in_(("video", "disc", "extra")),
                           MediaFile.gone_at.is_(None)))):
            for path in db.scalars(q.where(col.startswith(prefix, autoescape=True))):
                if "/" not in path[len(prefix):]:
                    out.add(path)
    return out


def _keeper_still_ok(keeper: DuplicateMember) -> None:
    """Hardening: right before each removal, the keeper is still there and unchanged."""
    try:
        st = os.stat(keeper.path)
    except OSError:
        raise Refused(f"The keeper {Path(keeper.path).name} disappeared while deleting; "
                      "nothing further was deleted.") from None
    if st.st_size != keeper.size or abs(st.st_mtime - keeper.mtime) >= 1e-3:
        raise Refused(f"The keeper {Path(keeper.path).name} changed while deleting; "
                      "nothing further was deleted.")


def _move_sidecar(src: Path, dst: Path) -> None:
    """Move a subtitle to the keeper's stem without ever overwriting."""
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, "exists", str(dst))
    try:
        os.link(src, dst)  # fails if dst appeared meanwhile
    except OSError as exc:
        if exc.errno == errno.EEXIST:
            raise
        os.rename(src, dst)  # no hard links here: checked above that dst is free
        return
    _remove_file(src)


def _trash_target(p: Path, root: LibraryRoot, today: str) -> Path:
    base = Path(root.path).resolve()
    trash = base.parent / TRASH_DIR / today
    rel = _real_location(p).relative_to(base.parent)
    t = trash / rel
    n = 1
    while os.path.lexists(t):
        t = t.with_name(f"{t.stem}.{n}{t.suffix}")
        n += 1
    return t


def _dispose(p: Path, root: LibraryRoot, trash: bool, today: str) -> str:
    """Remove one file (trash mode: move it to <data>/.mediamaster-trash/<date>/)."""
    if not trash:
        _remove_file(p)
        return "deleted"
    from mediamaster.organize.libraries import inside_roots

    t = _trash_target(p, root, today)
    if not inside_roots(t.parent.parent):
        raise Refused("The trash folder would be outside the folders mediaMaster may use.")
    t.parent.mkdir(parents=True, exist_ok=True)
    os.rename(p, t)  # same drive as the library: a rename, never a copy
    return "trashed"


def _prune(start: Path, root: Path) -> None:
    """Remove folders the deletion left empty, up to (never including) the root."""
    d = start
    while d != root and d.is_relative_to(root):
        try:
            os.rmdir(d)  # only succeeds when empty
        except OSError:
            return
        d = d.parent


def _stale(db: Session, g: DuplicateGroup, reason: str, res: GroupResult) -> GroupResult:
    db.rollback()
    g = db.get(DuplicateGroup, g.id)
    g.status, g.reason, g.updated_at = "stale", reason, utcnow()
    db.commit()
    log.warning("duplicate group %s not executed: %s", g.id, reason)
    res.status, res.reason = "stale", reason
    res.deleted, res.would_delete = [], []
    return res


def _default_probe(path: str) -> dict:
    from mediamaster.media import probe_sync

    return probe_sync(path)


def execute_group(db: Session, group_id: int, *, dry_run: bool | None = None,
                  probe: Callable[[str], dict] | None = None) -> GroupResult:
    """Run one approved group. Preconditions are checked now, not at approval time."""
    g = db.get(DuplicateGroup, group_id)
    if dry_run is None:
        dry_run = bool(get_setting(db, "dry_run"))
    res = GroupResult(group_id=group_id, status=g.status if g else "missing", dry_run=dry_run)
    if g is None:
        res.reason = "There is no such duplicate group."
        return res
    if g.status != "approved":
        res.reason = "Approve the group first; nothing was deleted."
        return res
    try:
        victims, keeper = _preflight(db, g, probe or _default_probe)
    except Refused as exc:
        return _stale(db, g, str(exc), res)

    for v in victims:
        if v.left:
            res.notes.append(f"Left in place next to {v.path.name} (not a known sidecar type): "
                             + ", ".join(v.left) + ".")
    if dry_run:
        for v in victims:
            res.would_delete.append(str(v.path))
            for s in v.sidecars:
                if s.move_to is not None:
                    res.moved.append([str(s.path), str(s.move_to)])
                else:
                    res.would_delete.append(str(s.path))
        log.info("preview mode: duplicate group %s would delete %s", g.id, res.would_delete)
        res.notes.append("Preview mode is on: nothing was deleted.")
        return res
    return _execute(db, g, keeper, victims, res)


def _preflight(db: Session, g: DuplicateGroup, probe: Callable[[str], dict]):
    members = list(db.scalars(select(DuplicateMember).where(DuplicateMember.group_id == g.id)))
    keeper = next((m for m in members if m.media_file_id == g.keeper_id), None)
    victims_m = [m for m in members if m.action == "delete" and m is not keeper]
    # §8.5.4: at least one member remains afterwards.
    if keeper is None or keeper.action == "delete":
        raise Refused("At least one copy must remain, and no keeper is chosen; nothing was deleted.")
    if not victims_m:
        raise Refused("No copy is marked for deletion.")
    roots = list(db.scalars(select(LibraryRoot)))
    # §8.5.3: the keeper exists, passes the same check, and plays.
    _check_unchanged(keeper, "The keeper")
    keeper_path = Path(keeper.path)
    keeper_real = keeper_path.resolve()
    info = probe(str(keeper_path)) or {}
    try:
        duration = float(info.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        why = info.get("error") or "ffprobe found no length"
        raise Refused(f"The keeper {keeper_path.name} did not check out as a playable video "
                      f"({why}); nothing was deleted.")
    protected = {keeper.path} | {m.path for m in members}
    protected |= _protected_near(db, {Path(m.path).parent for m in victims_m})
    victims: list[_Victim] = []
    seen: set[Path] = set()
    for m in victims_m:
        p = Path(m.path)
        rp = _real_location(p)
        # §8.5.1: real path inside a library root that allows deletions.
        root = _root_of(rp, roots)
        if root is None:
            raise Refused(f"{p.name} is outside your library folders; nothing was deleted.")
        if not root.deletions_allowed:
            raise Refused(f"Deletions are switched off for the folder {root.path}; "
                          "switch on \"deletions allowed\" in Settings.")
        lst = _check_unchanged(m, "The copy")
        is_link = os.path.islink(p)
        # §8.5.4 again: the path must not be the keeper itself under another spelling.
        if (not is_link and rp.resolve() == keeper_real) or rp in seen:
            raise Refused("At least one copy must remain: a copy marked for deletion is the "
                          "keeper itself; nothing was deleted.")
        seen.add(rp)
        left: list[str] = []
        sides = _sidecars_of(p, keeper_path, protected, left)
        victims.append(_Victim(m, p, is_link, 1 if is_link else lst.st_nlink, root, sides,
                               sorted(left)))
    return victims, keeper


def _execute(db: Session, g: DuplicateGroup, keeper: DuplicateMember, victims: list[_Victim],
             res: GroupResult) -> GroupResult:
    trash = bool(get_setting(db, "duplicate_trash"))
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    batch = f"dup-{g.id}-{uuid.uuid4().hex[:12]}"
    if trash:
        purge_trash(db)
    # §8.5.6 first half: subtitles the keeper lacks move to its stem. A failure here aborts
    # the group before anything is removed.
    for v in victims:
        for s in v.sidecars:
            if s.move_to is None:
                continue
            j = JournalOp(batch=batch, media_file_id=None, op="move", src=str(s.path),
                          dst=str(s.move_to), status="pending", created_at=utcnow())
            try:
                _keeper_still_ok(keeper)
            except Refused as exc:
                return _stale(db, g, str(exc), res)
            db.add(j)
            db.commit()  # journaled before it runs (§13.5)
            try:
                _move_sidecar(s.path, s.move_to)
            except OSError as exc:
                j.status, j.error = "failed", str(exc)
                db.commit()
                return _stale(db, g, f"A subtitle could not be moved to the keeper ({s.path.name}: "
                              f"{exc.strerror or exc}); nothing was deleted.", res)
            j.status = "done"
            row = db.scalar(select(MediaFile).where(MediaFile.path == str(s.path)))
            if row is not None:
                row.path, row.parent_id = str(s.move_to), keeper.media_file_id
            db.commit()
            res.moved.append([str(s.path), str(s.move_to)])

    now = utcnow()
    try:
        for v in victims:
            m = v.member
            # Last look right before the removal (the full check ran moments ago).
            st = os.stat(v.path)
            if st.st_size != m.size or abs(st.st_mtime - m.mtime) >= 1e-3:
                raise Refused(f"{v.path.name} changed while deleting; it was left in place.")
            _keeper_still_ok(keeper)
            mode = _dispose(v.path, v.root, trash, today)
            freed = 0 if (v.is_link or v.nlink > 1) else m.size
            if v.nlink > 1 and not v.is_link:
                res.notes.append(f"{v.path.name} has other hard links; its space is freed only "
                                 "when the last link goes.")
            if v.is_link:
                res.notes.append(f"{v.path.name} was a link; only the link was removed, its "
                                 "target is untouched.")
            if trash:
                freed = 0
            db.add(DeletionAudit(at=now, path=str(v.path), size=m.size,
                                 hash=m.full_hash or m.fingerprint, group_id=g.id,
                                 keeper_path=keeper.path, mode=mode,
                                 kind="link" if v.is_link else "video", freed=freed))
            m.result = mode
            row = db.get(MediaFile, m.media_file_id)
            if row is not None:
                row.gone_at, row.state_reason = now, "Deleted as a duplicate."
            res.deleted.append(str(v.path))
            res.freed += freed
            db.commit()
            # §8.5.6 second half: the remaining sidecars go too.
            for s in v.sidecars:
                if s.move_to is not None or not os.path.lexists(s.path):
                    continue
                sst = os.lstat(s.path)
                _keeper_still_ok(keeper)
                smode = _dispose(s.path, v.root, trash, today)
                sfreed = 0 if (trash or os.path.islink(s.path) or sst.st_nlink > 1) else sst.st_size
                db.add(DeletionAudit(at=now, path=str(s.path), size=sst.st_size, hash="",
                                     group_id=g.id, keeper_path=keeper.path, mode=smode,
                                     kind="sidecar", freed=sfreed))
                srow = db.scalar(select(MediaFile).where(MediaFile.path == str(s.path)))
                if srow is not None:
                    srow.gone_at, srow.state_reason = now, "Deleted with its duplicate."
                res.deleted.append(str(s.path))
                res.freed += sfreed
                db.commit()
            _prune(_real_location(v.path).parent, Path(v.root.path).resolve())
    except (OSError, Refused) as exc:
        db.rollback()
        reason = str(exc) if isinstance(exc, Refused) else f"Deleting stopped: {exc.strerror or exc}."
        g = db.get(DuplicateGroup, g.id)
        g.status, g.reason, g.updated_at = "stale", reason, utcnow()
        db.commit()
        res.status, res.reason = "stale", reason
        return res
    g.status, g.executed_at, g.updated_at, g.reason = "executed", now, now, None
    keeper.result = "kept"
    db.commit()
    res.status = "executed"
    log.info("duplicate group %s executed: removed %s, freed %d bytes", g.id, res.deleted, res.freed)
    return res


def execute_approved(db: Session, group_ids: list[int] | None = None, *,
                     dry_run: bool | None = None,
                     probe: Callable[[str], dict] | None = None) -> dict:
    q = select(DuplicateGroup.id).where(DuplicateGroup.status == "approved")
    if group_ids is not None:
        q = q.where(DuplicateGroup.id.in_(group_ids))
    results = [execute_group(db, gid, dry_run=dry_run, probe=probe)
               for gid in list(db.scalars(q.order_by(DuplicateGroup.id)))]
    if dry_run is None:
        dry_run = bool(get_setting(db, "dry_run"))
    return {
        "dry_run": dry_run,
        "groups": len(results),
        "executed": sum(r.status == "executed" for r in results),
        "stale": sum(r.status == "stale" for r in results),
        "deleted": sum(len(r.deleted) for r in results),
        "would_delete": sum(len(r.would_delete) for r in results),
        "freed": sum(r.freed for r in results),
        "results": [r.to_dict() for r in results[:200]],
    }


def purge_trash(db: Session, now: datetime | None = None) -> int:
    """Trash mode: remove dated trash folders older than `duplicate_trash_days`."""
    days = int(get_setting(db, "duplicate_trash_days") or 30)
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    removed = 0
    bases = {Path(r.path).resolve().parent / TRASH_DIR for r in db.scalars(select(LibraryRoot))}
    for base in bases:
        if not base.is_dir() or base.is_symlink():
            continue
        for day in base.iterdir():
            try:
                when = datetime.strptime(day.name, "%Y-%m-%d").replace(tzinfo=UTC)
            except ValueError:
                continue
            if when >= cutoff or day.is_symlink() or not day.is_dir():
                continue
            for dirpath, dirs, files in os.walk(day, topdown=False):
                for f in files:
                    _remove_file(Path(dirpath) / f)
                    removed += 1
                for d in dirs:
                    dp = Path(dirpath) / d
                    if dp.is_symlink():
                        _remove_file(dp)
                    else:
                        os.rmdir(dp)
            os.rmdir(day)
    if removed:
        log.info("trash: purged %d files older than %d days", removed, days)
    return removed


def audit_json(row: DeletionAudit) -> dict:
    return {"id": row.id, "at": row.at.isoformat() if row.at else None, "path": row.path,
            "size": row.size, "hash": row.hash, "group_id": row.group_id,
            "keeper_path": row.keeper_path, "mode": row.mode, "kind": row.kind, "freed": row.freed}


__all__ = ["GroupResult", "RemovalRefused", "Refused", "audit_json", "discard_app_file",
           "discard_partial", "execute_approved", "execute_group", "purge_trash",
           "remove_own_copy"]
