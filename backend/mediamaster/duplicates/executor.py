"""The delete executor (SPEC §8.5, §13 rule 2): the only module that removes files.

`_remove_file` is the one function in the program that removes a file. Everything that
removes anything goes through one of the entry points below, each with its own guard:

- `execute_group` / `execute_approved`: duplicate deletion. Every §8.5 precondition is
  checked **at execution time**; any failure aborts the whole group before the first removal
  and marks it `stale`. Global preview mode (dry run) only reports what would go and changes
  nothing (Phase 8: not even the group's status). Removed copies go to quarantine (on by
  default) or are deleted; either way each removal is journaled before it runs.
- `purge_quarantined`: History's quarantine cleanup (per file, journal driven).
- `remove_own_copy`: Undo of a copy / hard link / symlink this app made (SPEC §4.6). Refuses
  unless the original is still in place, so Undo can never remove the only copy.
- `discard_partial`: a hidden `.mm-partial` file this app was writing (failed copy).
- `discard_app_file`: a file this app made under its own folder in /config (thumbnails,
  dataset downloads).
- `discard_compress_part` (Phase 9): the `.mm-compress.part` file a compress job recorded
  and created itself.
- `remove_compressed_output` (Phase 9): Restore of a compressed file (set aside in quarantine
  first), only while it is unchanged and the original is whole where it is now.

Removing an empty folder (`os.rmdir`) is the only other removal (§13 rule 2).

`QUARANTINE_LOCK` (Phase 9, second review): one per-process lock. Every code path that removes
a compress original from quarantine or removes a compressed file takes it and re-checks its
precondition under it, immediately before the removal; the swap, its settling and each Restore
group hold it while they move those files. So a purge and a Restore of the same file can never
interleave (docs/plans/phase9-plan.md §2.1 lists every caller).
"""

from __future__ import annotations

import errno
import logging
import os
import re
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint
from mediamaster.db import new_session
from mediamaster.filemgr.locks import is_locked
from mediamaster.models import (
    DeletionAudit,
    DuplicateGroup,
    DuplicateMember,
    LibraryRoot,
    MediaFile,
    iso_utc,
    utcnow,
)
from mediamaster.pipeline.media_types import (
    DISC_IMAGE_EXTENSIONS,
    SIDECAR_EXTENSIONS,
    SUBTITLE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    media_kind,
)
from mediamaster.settings_store import get_setting, quarantine_enabled

log = logging.getLogger(__name__)

TRASH_DIR = ".mediamaster-trash"

# Re-entrant: a Restore group holds it while its steps (which take it again) run.
QUARANTINE_LOCK = threading.RLock()


def _remove_file(path: str | Path, *, imdb_work: Path | None = None) -> None:
    """The one function in mediaMaster that removes a file (or a symlink, as a link)."""
    from mediamaster.dataset_safety import require_not_imdb

    if imdb_work is None:
        try:
            require_not_imdb(path)
        except ValueError as exc:
            raise RemovalRefused(str(exc)) from None
    elif not _imdb_work_file(Path(path), imdb_work):
        raise RemovalRefused(f"Not a managed IMDb work file: {path}")
    os.unlink(path)


# --- small guarded removals used by other modules ----------------------------------------


class RemovalRefused(Exception):
    pass


def _imdb_work_file(path: Path, folder: Path) -> bool:
    from mediamaster.imdb_dataset import FILES, MARKER, MARKER_TEXT

    if path.parent != folder or folder.is_symlink() or path.is_symlink() or not path.is_file():
        return False
    if re.fullmatch(r"\.imdb-[a-z0-9_]{8}\.sqlite3", path.name):
        return True  # NamedTemporaryFile made by the index importer
    marker = folder / MARKER
    return (folder.name.startswith(".imdb-generation-") and path.name in (*FILES, "imdb.sqlite3", MARKER)
            and not marker.is_symlink() and marker.is_file() and marker.stat().st_size <= 64
            and marker.read_bytes() == MARKER_TEXT.encode())


def discard_imdb_temp(path: Path) -> None:
    if path.exists() and re.fullmatch(r"\.imdb-[a-z0-9_]{8}\.sqlite3", path.name):
        _remove_file(path, imdb_work=path.parent)


def discard_imdb_generation(root: Path, folder: Path) -> None:
    """Only the updater calls this on its retired or failed generations. Never recurse."""
    from mediamaster.imdb_dataset import MARKER

    if (folder.parent != root or root.is_symlink() or folder.is_symlink()
            or not folder.name.startswith(".imdb-generation-")):
        return
    try:
        # Even a directory containing only a temporary index must carry
        # our marker. A matching directory name alone proves no ownership.
        if not _imdb_work_file(folder / MARKER, folder):
            return
        files = list(folder.iterdir())
        if not all(_imdb_work_file(p, folder) for p in files):
            return  # Keep a directory containing anything unexpected intact.
        for entry in sorted(files, key=lambda p: p.name == MARKER):
            _remove_file(entry, imdb_work=folder)
        folder.rmdir()
    except (OSError, RemovalRefused):
        logging.getLogger(__name__).warning("Could not retire IMDb generation %s", folder)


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


def discard_app_link(path: str | Path, base: str | Path) -> bool:
    """Remove a symlink this app made inside its own folder `base` (share links point one at a
    source file for a subtitle burn-in). Only the link goes, never what it points at. Refuses
    anything that is not a symlink directly under `base`. False when missing."""
    p = Path(path)
    b = Path(base).resolve()
    rp = p.parent.resolve() / p.name
    if not rp.is_relative_to(b) or rp == b or not p.is_symlink():
        raise RemovalRefused(f"refusing to remove {p}: not an app link under {b}")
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


COMPRESS_PART_SUFFIX = ".mm-compress.part"


def _inside(p: Path, allowed: list[Path]) -> bool:
    rp = p.parent.resolve() / p.name
    return any(rp == a or rp.is_relative_to(a) for a in (Path(x).resolve() for x in allowed))


def discard_compress_part(path: str | Path, recorded_path: str | None, allowed: list[Path]) -> bool:
    """Phase 9: remove the `.mm-compress.part` file a compress job was writing (failed,
    not worth it, cancelled, startup recovery). Only when all hold: the name ends with
    `.mm-compress.part`; it is a regular file, not a link; `path` is exactly the `part_path`
    the caller loaded from its `compress_jobs` row (recorded before the app created the
    file with O_EXCL); the resolved folder is inside `allowed`. False when it is missing."""
    p = Path(path)
    if not p.name.endswith(COMPRESS_PART_SUFFIX):
        raise RemovalRefused(f"refusing to remove {p}: not a compress part file")
    if recorded_path is None or str(p) != str(recorded_path):
        raise RemovalRefused(f"refusing to remove {p}: not the part file this job recorded")
    if not _inside(p, allowed):
        raise RemovalRefused(f"refusing to remove {p}: outside your folders")
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    import stat as _stat

    if not _stat.S_ISREG(st.st_mode):
        raise RemovalRefused(f"refusing to remove {p}: not a regular file")
    _remove_file(p)
    return True


NEW_FILE_CHANGED = ("The compressed file was changed after mediaMaster made it, so it was left alone. "
                    "The original stays in quarantine.")
ORIGINAL_NOT_SAFE = ("The original is gone or changed, so the compressed file was kept "
                     "(it is the only copy).")


def compressed_output_problem(path: str | Path, size: int | None, mtime: float | None,
                              hash: str | None) -> str | None:
    """None while the file at `path` is the compressed file a `swap_in` row recorded (a regular
    file, not a link; size, mtime and fingerprint as journaled); otherwise why not. Reads only."""
    p = Path(path)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return NEW_FILE_CHANGED
    if os.path.islink(p) or not os.path.isfile(p):
        return NEW_FILE_CHANGED
    if (size is not None and st.st_size != size) or (mtime is not None and abs(st.st_mtime - mtime) >= 1e-3):
        return NEW_FILE_CHANGED
    if hash:
        try:
            if fingerprint(p) != hash:
                return NEW_FILE_CHANGED
        except OSError:
            return NEW_FILE_CHANGED
    return None


def remove_compressed_output(path: str | Path, size: int | None, mtime: float | None, hash: str | None,
                             original: tuple[str, int | None, float | None, str | None],
                             allowed: list[Path]) -> None:
    """Phase 9, Restore from History: remove the compressed file. Only while it is unchanged
    since the swap (size, mtime and fingerprint as journaled in its `swap_in` row), inside
    `allowed`, not a link, **and** the original is whole where it is now (`original`: its path,
    size, mtime and fingerprint; `quarantine_copy_problem`), so the user can never be left with
    neither file. Since the second review the Restore sets the compressed file aside in
    quarantine and calls this last, once the original is back at its path (`allowed` is then
    the quarantine folders). Checked and removed under QUARANTINE_LOCK."""
    p = Path(path)
    if not _inside(p, allowed):
        raise RemovalRefused("The compressed file is outside your folders, so it was left alone.")
    with QUARANTINE_LOCK:
        why = compressed_output_problem(p, size, mtime, hash)
        if why is not None:
            raise RemovalRefused(why)
        opath, osize, omtime, ohash = original
        if not opath or quarantine_copy_problem(opath, osize, omtime, ohash) is not None:
            raise RemovalRefused(ORIGINAL_NOT_SAFE)
        _remove_file(p)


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
    ops: list[dict] = field(default_factory=list)  # Phase 8: the operations, preview words

    def to_dict(self) -> dict:
        return {"group_id": self.group_id, "status": self.status, "deleted": self.deleted,
                "would_delete": self.would_delete, "moved": self.moved, "freed": self.freed,
                "notes": self.notes, "reason": self.reason, "dry_run": self.dry_run,
                "ops": self.ops[:200]}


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


def _keeper_checks_out(path: Path, info: dict) -> None:
    """§8.5.3: the file being kept is really the kind of file it looks like, read right now.

    A film or a song must play (ffprobe gives a length); a photo must have a picture size.
    Anything that cannot be read is refused and nothing is deleted.
    """
    kind = media_kind(path.name) or "video"
    if kind == "image":
        if not (info.get("width") and info.get("height")):
            why = info.get("error") or "ffprobe found no picture size"
            raise Refused(f"The keeper {path.name} did not check out as a readable image "
                          f"({why}); nothing was deleted.")
        return
    try:
        duration = float(info.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        why = info.get("error") or "ffprobe found no length"
        what = "a playable audio file" if kind == "audio" else "a playable video"
        raise Refused(f"The keeper {path.name} did not check out as {what} "
                      f"({why}); nothing was deleted.")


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


def check_permanent(db: Session, path: Path, root: LibraryRoot, size: int, mtime: float) -> None:
    """Recheck the live policy, folder boundary, lock and identity immediately before removal."""
    if quarantine_enabled(db):
        raise Refused("Quarantine was switched on. Review the files again.")
    if (root is None or getattr(root, "deletions_allowed", True) is False
            or getattr(root, "category", None) == "other"
            or not _real_location(path).is_relative_to(Path(root.path).resolve())):
        raise Refused("Permanent deletion is disabled for this folder.")
    if is_locked(str(path), db) is not None:
        raise Refused("This file is locked.")
    st = os.lstat(path)
    if st.st_size != size or abs(st.st_mtime - mtime) >= 1e-3:
        raise Refused("The file changed. Review the files again.")


def _dispose(p: Path, root: LibraryRoot, trash: bool, today: str, target: Path | None = None) -> str:
    """Remove one file (quarantine: move it to <data>/.mediamaster-trash/<date>/)."""
    from mediamaster.dataset_safety import require_media_path

    try:
        require_media_path(p)
    except ValueError as exc:
        raise RemovalRefused(str(exc)) from None
    if not trash:
        _remove_file(p)
        return "deleted"
    from mediamaster.organize.apply import rename_noreplace
    from mediamaster.organize.libraries import inside_roots

    t = target or _trash_target(p, root, today)
    if not inside_roots(t.parent.parent):
        raise Refused("The quarantine folder would be outside the folders mediaMaster may use.")
    t.parent.mkdir(parents=True, exist_ok=True)
    rename_noreplace(p, t)  # same drive as the library: a rename, never a copy or overwrite
    return "trashed"


NOT_OURS = ("The file at this quarantine path is not the copy mediaMaster put there (it "
            "changed or was replaced), so it was left in place.")


def quarantine_copy_problem(path: str | Path, size: int | None, mtime: float | None,
                            hash: str | None, *, full_hash_ok: bool = False) -> str | None:
    """None while the file at `path` is still the copy the journal recorded (size and
    modification time, and the fingerprint when one was recorded); otherwise why not.
    `full_hash_ok`: rows backfilled from the deletion audit may carry a whole-file hash."""
    p = Path(path)
    try:
        st = os.lstat(p)
    except OSError:
        return "The quarantine copy is already gone."
    if os.path.islink(p):  # a quarantined link: only the link's own time can be compared
        return NOT_OURS if mtime is not None and abs(st.st_mtime - mtime) >= 1e-3 else None
    if (size is not None and st.st_size != size) or (
            mtime is not None and abs(st.st_mtime - mtime) >= 1e-3):
        return NOT_OURS
    if hash:
        try:
            if fingerprint(p) == hash:
                return None
            if full_hash_ok:
                from mediamaster.duplicates.hashing import full_hash

                if full_hash(p) == hash:
                    return None
        except OSError:
            return NOT_OURS
        return NOT_OURS
    return None


def purge_quarantined(path: str | Path, size: int | None = None, mtime: float | None = None,
                      hash: str | None = None, *, full_hash_ok: bool = False) -> None:
    """History's quarantine cleanup: remove one quarantined file. Only a file or link inside
    a `.mediamaster-trash` folder within the folders mediaMaster may use, and only while it is
    still the copy the journal recorded (`quarantine_copy_problem`)."""
    from mediamaster.organize.libraries import inside_roots

    p = Path(path)
    rp = _real_location(p)
    if TRASH_DIR not in rp.parts or not inside_roots(rp.parent):
        raise RemovalRefused(f"refusing to remove {p}: not in quarantine")
    with QUARANTINE_LOCK:  # the caller re-checked its own precondition under it (history.purge_rows)
        if not (p.is_symlink() or p.is_file()):
            raise RemovalRefused(f"refusing to remove {p}: not a file")
        why = quarantine_copy_problem(rp, size, mtime, hash, full_hash_ok=full_hash_ok)
        if why is not None:
            raise RemovalRefused(why)
        _remove_file(rp)


def _prune(start: Path, root: Path, ch=None, fid: int | None = None) -> None:
    """Remove folders the deletion left empty, up to (never including) the root. Each
    removal is journaled first when a change is being recorded."""
    d = start
    while d != root and d.is_relative_to(root):
        try:
            if any(d.iterdir()):
                return
        except OSError:
            return
        j = ch.journal(fid, "rmdir", str(d), "") if ch is not None else None
        try:
            os.rmdir(d)  # only succeeds when empty
        except OSError as exc:
            if j is not None:
                j.status, j.error = "failed", str(exc)
                ch.db.commit()
            return
        if j is not None:
            j.status = "done"
            ch.db.commit()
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


@dataclass
class GroupPlan:
    """The plan step of one group: what would run, built by the same code that runs it."""

    group: DuplicateGroup | None
    keeper: DuplicateMember | None = None
    victims: list[_Victim] = field(default_factory=list)
    steps: list = field(default_factory=list)  # history.Step
    refused: str | None = None
    policy_probe: Callable | None = None
    trash: bool = True
    today: str = ""
    job_id: int | None = None  # the removal job that runs the plan: its own claims never refuse it (C-I1)


def plan_group(db: Session, group_id: int, probe: Callable[[str], dict] | None = None,
               job_id: int | None = None, *, quality: bool = False) -> GroupPlan:
    """Check every §8.5 precondition now and list the operations that would run. Changes
    nothing (no file, no row): the caller decides whether this is a preview or a run."""
    from mediamaster.history import Step

    g = db.get(DuplicateGroup, group_id)
    plan = GroupPlan(group=g, trash=True,
                     today=datetime.now(UTC).strftime("%Y-%m-%d"), job_id=job_id)
    if g is None:
        plan.refused = "There is no such duplicate group."
        return plan
    if g.status != ("open" if quality else "approved"):
        plan.refused = "Approve the group first; nothing was deleted."
        return plan
    try:
        plan.policy_probe = _default_probe if quality else (probe or _default_probe)
        plan.victims, plan.keeper = _preflight(db, g, probe or _default_probe, job_id)
    except Refused as exc:
        plan.refused = str(exc)
        for m in db.scalars(select(DuplicateMember).where(DuplicateMember.group_id == g.id,
                                                          DuplicateMember.action == "delete")):
            plan.steps.append(Step("quarantine" if plan.trash else "delete", m.path, "", m.size,
                                   "refused", str(exc)))
        return plan
    plan.trash = quarantine_enabled(db)
    gone = "quarantine" if plan.trash else "delete"
    for v in plan.victims:
        for s in v.sidecars:
            if s.move_to is not None:
                plan.steps.append(Step("move", str(s.path), str(s.move_to), _size(s.path)))
        dst = str(_trash_target(v.path, v.root, plan.today)) if plan.trash else ""
        plan.steps.append(Step(gone, str(v.path), dst, v.member.size))
        for s in v.sidecars:
            if s.move_to is None and plan.trash:
                sdst = str(_trash_target(s.path, v.root, plan.today))
                plan.steps.append(Step(gone, str(s.path), sdst, _size(s.path)))
    return plan


def _claimed(path: Path, job_id: int | None) -> str | None:
    """The title of another running job that claims this path (plan §3.4), or None."""
    from mediamaster.activity.runner import runner

    return runner.claimed_by(str(path), job_id)


def _size(p: Path) -> int | None:
    try:
        return os.lstat(p).st_size
    except OSError:
        return None


def execute_group(db: Session, group_id: int, *, dry_run: bool | None = None,
                  probe: Callable[[str], dict] | None = None, plan: GroupPlan | None = None,
                  trigger: str = "user", confirmed: bool = False) -> GroupResult:
    """Run one approved group. Preconditions are checked now, not at approval time."""
    if dry_run is None:
        dry_run = bool(get_setting(db, "dry_run"))
    if plan is None:
        plan = plan_group(db, group_id, probe)
    g = plan.group
    res = GroupResult(group_id=group_id, status=g.status if g else "missing", dry_run=dry_run)
    res.ops = [s.public() for s in plan.steps]
    if g is None or (plan.refused and g.status != "approved"):
        res.reason = plan.refused
        return res
    if plan.refused:
        if dry_run:  # preview mode changes nothing, not even the group's status
            res.reason = plan.refused
            res.notes.append("Preview mode is on: nothing was deleted.")
            return res
        return _stale(db, g, plan.refused, res)

    for v in plan.victims:
        if v.left:
            res.notes.append(f"Left in place next to {v.path.name}: "
                             + ", ".join(v.left) + ".")
    if dry_run:
        for v in plan.victims:
            res.would_delete.append(str(v.path))
            for s in v.sidecars:
                if s.move_to is not None:
                    res.moved.append([str(s.path), str(s.move_to)])
                elif plan.trash:
                    res.would_delete.append(str(s.path))
        log.info("preview mode: duplicate group %s would delete %s", g.id, res.would_delete)
        res.notes.append("Preview mode is on: nothing was deleted.")
        return res
    if not plan.trash and not confirmed:
        from mediamaster.history import StaleToken, PREVIEW_FIRST
        raise StaleToken(PREVIEW_FIRST)
    return _execute(db, g, plan, res, trigger)


def _video_policy(keeper, copy, probe, info=None):
    from . import owner_policy as rules
    a, b = Path(keeper.path), Path(copy.path)
    if a.suffix.lower() in rules.SUBS or b.suffix.lower() in rules.SUBS:
        raise Refused("Keep separate subtitle files.")
    if a.suffix.lower() not in VIDEO_EXTENSIONS and b.suffix.lower() not in VIDEO_EXTENSIONS:
        return
    if a.suffix.lower() not in VIDEO_EXTENSIONS or b.suffix.lower() not in VIDEO_EXTENSIONS:
        raise Refused("Mixed video and non-video group.")
    if rules.has_external(a) or rules.has_external(b):
        raise Refused("Keep versions with external subtitles for review.")
    identical = bool(keeper.full_hash and keeper.full_hash == copy.full_hash)
    reason = rules.block(info if info is not None else probe(str(a)) or {}, probe(str(b)) or {}, identical)
    if reason:
        raise Refused(reason + "; both copies kept.")


def _preflight(db: Session, g: DuplicateGroup, probe: Callable[[str], dict], job_id: int | None = None):
    members = list(db.scalars(select(DuplicateMember).where(DuplicateMember.group_id == g.id)))
    if g.kind == "identity" and g.category == "movie":
        from .movie_guard import check_group
        if not check_group(db, members):
            raise Refused("The movie titles do not agree. Correct the match before removing copies.")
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
    _keeper_checks_out(keeper_path, info)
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
        if is_locked(str(p)) is not None:  # plan §8.1: a locked copy is never removed (the keeper may be)
            raise Refused("Locked: unlock it first, so this copy is left in place; nothing was deleted.")
        left: list[str] = []
        sides = _sidecars_of(p, keeper_path, protected, left)
        for sc in sides:  # a locked sidecar keeps its copy too (P3-I8); so does a lock where a subtitle would go
            if is_locked(str(sc.path)) is not None or (sc.move_to is not None and is_locked(str(sc.move_to)) is not None):
                raise Refused(f"Locked: {sc.path.name} is locked, so this copy is left in place; nothing was deleted.")
        for path in [p] + [sc.path for sc in sides]:  # plan §3.4: a path a running job claims is in use (C-I1)
            busy = _claimed(path, job_id)
            if busy:
                raise Refused(f"In use by a running job: {busy}. Wait or stop it; nothing was deleted.")
        _video_policy(keeper, m, probe, info)
        victims.append(_Victim(m, p, is_link, 1 if is_link else lst.st_nlink, root, sides,
                               sorted(left)))
    return victims, keeper


def _execute(db: Session, g: DuplicateGroup, plan: GroupPlan, res: GroupResult,
             trigger: str = "user") -> GroupResult:
    from mediamaster.history import Change

    keeper, victims, trash, today = plan.keeper, plan.victims, plan.trash, plan.today
    # Use the exact previewed destinations. A later collision must fail, not rename the target.
    destinations = {s.src: Path(s.dst) for s in plan.steps if s.op == "quarantine"}
    batch = f"dup-{g.id}-{uuid.uuid4().hex[:12]}"
    ch = Change(db, batch, "duplicates", trigger)
    label = g.label
    removed = 0

    def finish(status: str | None = None) -> None:
        what = "duplicate copy" if removed == 1 else "duplicate copies"
        if trash:
            title = f"Moved {removed} {what} of {label} to quarantine"
        else:
            title = f"Deleted {removed} {what} of {label} permanently"
        ch.finish(title, status)

    # A queued job may outlive the original probes.
    try:
        for v in victims:
            _video_policy(keeper, v.member, plan.policy_probe or _default_probe)
    except Refused as exc:
        finish()
        return _stale(db, g, str(exc), res)
    # Rule L1: the locks again, before the first file moves (a subtitle moves before any copy is removed)
    for v in victims:
        if is_locked(str(v.path)) is not None or any(
                is_locked(str(sc.path)) is not None or (sc.move_to is not None and is_locked(str(sc.move_to)) is not None)
                for sc in v.sidecars):
            finish()
            return _stale(db, g, f"Locked since the preview: {v.path.name} was left in place.", res)
    # §8.5.6 first half: subtitles the keeper lacks move to its stem. A failure here aborts
    # the group before anything is removed.
    for v in victims:
        for s in v.sidecars:
            if s.move_to is None:
                continue
            try:
                _keeper_still_ok(keeper)
            except Refused as exc:
                finish()
                return _stale(db, g, str(exc), res)
            sst = os.lstat(s.path)
            j = ch.journal(v.member.media_file_id, "move", str(s.path), str(s.move_to),
                           sst.st_size, sst.st_mtime)  # journaled before it runs (§13.5)
            try:
                _move_sidecar(s.path, s.move_to)
            except OSError as exc:
                j.status, j.error = "failed", str(exc)
                db.commit()
                finish()
                return _stale(db, g, f"A subtitle could not be moved to the keeper ({s.path.name}: "
                              f"{exc.strerror or exc}); nothing was deleted.", res)
            j.status = "done"
            row = db.scalar(select(MediaFile).where(MediaFile.path == str(s.path)))
            if row is not None:
                row.path, row.parent_id = str(s.move_to), keeper.media_file_id
            db.commit()
            res.moved.append([str(s.path), str(s.move_to)])

    now = utcnow()
    gone_op = "quarantine" if trash else "delete"
    try:
        for v in victims:
            m = v.member
            # Last look right before the removal (the full check ran moments ago).
            st = os.stat(v.path)
            if st.st_size != m.size or abs(st.st_mtime - m.mtime) >= 1e-3:
                raise Refused(f"{v.path.name} changed while deleting; it was left in place.")
            _keeper_still_ok(keeper)
            if is_locked(str(v.path)) is not None or any(is_locked(str(sc.path)) is not None for sc in v.sidecars):
                raise Refused(f"Locked since the preview: {v.path.name} was left in place.")
            for path in [v.path] + [sc.path for sc in v.sidecars]:  # the claims again, at run time (C-I1)
                busy = _claimed(path, plan.job_id)
                if busy:
                    raise Refused(f"In use by a running job since the preview: {busy}. {v.path.name} was left in place.")
            if len(victims) > 1:
                _video_policy(keeper, m, plan.policy_probe or _default_probe)
            target = destinations[str(v.path)] if trash else None
            lst = os.lstat(v.path)
            j = ch.journal(m.media_file_id, gone_op, str(v.path), str(target or ""), m.size,
                           lst.st_mtime, hash=m.fingerprint)
            try:
                if not trash:
                    check_permanent(db, v.path, v.root, lst.st_size, lst.st_mtime)
                    _check_unchanged(keeper, "The keeper")
                    _check_unchanged(m, "The copy")
                mode = _dispose(v.path, v.root, trash, today, target=target)
            except (OSError, Refused) as exc:
                j.status, j.error = "failed", str(exc)
                db.commit()
                raise
            j.status = "done"
            removed += 1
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
            # Only quarantine may take remaining sidecars.
            if not trash:
                _prune(_real_location(v.path).parent, Path(v.root.path).resolve(), ch, m.media_file_id)
                continue
            for s in v.sidecars:
                if s.move_to is not None or not os.path.lexists(s.path):
                    continue
                sst = os.lstat(s.path)
                _keeper_still_ok(keeper)
                starget = destinations[str(s.path)] if trash else None
                try:
                    shash = fingerprint(s.path) if not os.path.islink(s.path) else None
                except OSError:
                    shash = None
                sj = ch.journal(m.media_file_id, gone_op, str(s.path), str(starget or ""),
                                sst.st_size, sst.st_mtime, hash=shash)
                try:
                    smode = _dispose(s.path, v.root, trash, today, target=starget)
                except (OSError, Refused) as exc:
                    sj.status, sj.error = "failed", str(exc)
                    db.commit()
                    raise
                sj.status = "done"
                sfreed = 0 if (trash or stat_is_link(sst) or sst.st_nlink > 1) else sst.st_size
                db.add(DeletionAudit(at=now, path=str(s.path), size=sst.st_size, hash=shash or "",
                                     group_id=g.id, keeper_path=keeper.path, mode=smode,
                                     kind="sidecar", freed=sfreed))
                srow = db.scalar(select(MediaFile).where(MediaFile.path == str(s.path)))
                if srow is not None:
                    srow.gone_at, srow.state_reason = now, "Deleted with its duplicate."
                res.deleted.append(str(s.path))
                res.freed += sfreed
                db.commit()
            _prune(_real_location(v.path).parent, Path(v.root.path).resolve(), ch, m.media_file_id)
    except (OSError, Refused) as exc:
        db.rollback()
        reason = str(exc) if isinstance(exc, Refused) else f"Deleting stopped: {exc.strerror or exc}."
        g = db.get(DuplicateGroup, g.id)
        g.status, g.reason, g.updated_at = "stale", reason, utcnow()
        db.commit()
        finish("partial" if removed or res.moved else None)
        res.status, res.reason = "stale", reason
        return res
    g.status, g.executed_at, g.updated_at, g.reason = "executed", now, now, None
    keeper.result = "kept"
    db.commit()
    finish()
    res.status = "executed"
    log.info("duplicate group %s executed: removed %s, freed %d bytes", g.id, res.deleted, res.freed)
    return res


def stat_is_link(st: os.stat_result) -> bool:
    import stat as _stat

    return _stat.S_ISLNK(st.st_mode)


def _confirmation(plans: list[GroupPlan]) -> list:
    """Bind permanent operations to their approved group, keeper and scanned copies."""
    from mediamaster.history import PREVIEW_LIMIT, StaleToken, Step

    steps = [s for p in plans for s in p.steps]
    permanent = [p for p in plans if not p.trash and p.keeper is not None]
    if permanent and len(steps) > PREVIEW_LIMIT:
        raise StaleToken("Too many changes to show in full. Narrow the list and preview again.")
    for p in permanent:
        for m in [p.keeper, *(v.member for v in p.victims)]:
            steps.append(Step("approved", m.path, repr((p.group.id, p.group.updated_at, m.media_file_id,
                                                        m.dev, m.inode, m.mtime, m.fingerprint))))
    return steps


def _check_approved(db, plans, token):
    from mediamaster.history import StaleToken, check_token

    if not token and any(not p.trash for p in plans):
        raise StaleToken("Preview permanent removal first, then confirm it from the preview.")
    check_token(db, _confirmation(plans), token)


def execute_approved(db: Session, group_ids: list[int] | None = None, *,
                     dry_run: bool | None = None,
                     probe: Callable[[str], dict] | None = None,
                     token: str | None = None, require_token: bool = False,
                     trigger: str = "user", ctx=None) -> dict:
    """Plan every approved group, then preview or run them. With `require_token` (the API),
    a real run must present the token of the preview built from the same plan. `ctx` is the job
    context of a removal (plan §3.8): a checkpoint before each group, and each group's steps are
    marked on the job's items when the group has run."""
    if dry_run is None:
        dry_run = bool(get_setting(db, "dry_run"))
    q = select(DuplicateGroup.id).where(DuplicateGroup.status == "approved")
    if group_ids is not None:
        q = q.where(DuplicateGroup.id.in_(group_ids))
    job_id = ctx.job_id if ctx is not None else None
    plans = [plan_group(db, gid, probe, job_id) for gid in list(db.scalars(q.order_by(DuplicateGroup.id)))]
    if not dry_run and (require_token or token is not None or any(not p.trash for p in plans)):
        _check_approved(db, plans, token)
    return run_plans(db, plans, dry_run=dry_run, trigger=trigger, ctx=ctx, confirmed=bool(token))


def run_plans(db: Session, plans: list[GroupPlan], *, dry_run: bool, trigger: str = "user",
              ctx=None, recheck: Callable | None = None, confirmed: bool = False) -> dict:
    """Run only the plans the caller checked against the confirmation, never a new global query."""
    results = []
    for p in plans:
        if ctx is not None:
            ctx.checkpoint()  # Stop waits for the group in progress; the groups run stay done
            _start_group(ctx, p)  # the job leaves "counting" and the bar moves group by group
        if recheck is not None:
            p = recheck(p.group.id)
        res = execute_group(db, p.group.id, dry_run=dry_run, plan=p, trigger=trigger, confirmed=confirmed)
        results.append(res)
        if ctx is not None:
            _mark_group(ctx, p, res)
    out = {
        "dry_run": dry_run,
        "groups": len(results),
        "executed": sum(r.status == "executed" for r in results),
        "stale": sum(r.status == "stale" for r in results),
        "deleted": sum(len(r.deleted) for r in results),
        "would_delete": sum(len(r.would_delete) for r in results),
        "freed": sum(r.freed for r in results),
        "results": [r.to_dict() for r in results[:200]],
    }
    if dry_run:
        from mediamaster.history import preview_payload, token_of

        out |= preview_payload([s for p in plans for s in p.steps], preview_token=token_of(_confirmation(plans)))
        if any(not p.trash for p in plans):
            out["title"] = "Permanently delete duplicate videos? This cannot be undone."
    else:
        out["preview"] = False
    return out


def _start_group(ctx, plan: GroupPlan) -> None:
    """The group's files are being handled now (a removal showed "Counting…" until it had ended)."""
    from mediamaster.activity.runner import runner

    for src in dict.fromkeys(s.src for s in plan.steps):
        runner.mark_item(ctx.job_id, src, "running")


def _mark_group(ctx, plan: GroupPlan, res: GroupResult) -> None:
    """The job items of a group's steps follow the group's result (done, or skipped when the
    group was left in place)."""
    from mediamaster.activity.runner import runner

    state = "done" if res.status == "executed" else "skipped"
    for s in plan.steps:
        runner.mark_item(ctx.job_id, s.src, state, None if state == "done" else res.reason)


def start_removal_job(db: Session, group_ids: list[int] | None = None, *, token: str | None = None,
                      trigger: str = "user", who: str = "you") -> dict:
    """A real removal as a job (plan §3.8, duplicates_remove): the preview token is checked now,
    against the plan built now; the items are the steps of the approved groups; the writer locks
    are the folders of those steps. The job's body runs the same executor, group by group."""
    from mediamaster.history import check_token, token_of

    q = select(DuplicateGroup.id).where(DuplicateGroup.status == "approved")
    if group_ids is not None:
        q = q.where(DuplicateGroup.id.in_(group_ids))
    gids = list(db.scalars(q.order_by(DuplicateGroup.id)))
    plans = [plan_group(db, gid) for gid in gids]
    steps = [s for p in plans for s in p.steps]
    _check_approved(db, plans, token)
    expected = {p.group.id: token_of(_confirmation([p])) for p in plans}
    title = f"Removing {len(gids)} approved duplicate" + ("" if len(gids) == 1 else "s")

    def body(ctx):
        with new_session() as sdb:
            def recheck(gid):
                sdb.expire_all()
                current = plan_group(sdb, gid, job_id=ctx.job_id)
                check_token(sdb, _confirmation([current]), expected[gid])
                return current

            return run_plans(sdb, plans, dry_run=False, trigger=trigger, ctx=ctx,
                             recheck=recheck, confirmed=bool(token))

    return enqueue_removal(db, steps, title, who, body)


def enqueue_removal(db: Session, steps: list, title: str, who: str, body: Callable,
                    keepers: tuple[str, ...] = ()) -> dict:
    from mediamaster.activity.keys import keys_for
    from mediamaster.activity.runner import runner

    items: list[tuple[int | None, str, int]] = []
    seen: set[str] = set()
    for s in steps:
        if s.src not in seen:
            seen.add(s.src)
            items.append((None, s.src, int(s.size or 0)))
    keys = keys_for(db, [s.src for s in steps] + [s.dst for s in steps if s.dst] + list(keepers))
    return runner.start("duplicates_remove", title, who, items=items, lock_keys=keys, run=body)


def after_restore(db: Session, batch: str, restored: list[str]) -> None:
    """History restored these paths from quarantine: the files are back, so their rows are
    live again, and the duplicate group goes back to review (SPEC §8.4: `open`) while at
    least two of its copies are present; members still gone leave the group."""
    now = utcnow()
    for p in restored:
        row = db.scalar(select(MediaFile).where(MediaFile.path == p))
        if row is not None:
            row.gone_at = None
            if row.state_reason in ("Deleted as a duplicate.", "Deleted with its duplicate."):
                row.state_reason = None
            row.updated_at = now
    try:
        gid = int(batch.split("-")[1])
    except (IndexError, ValueError):
        db.commit()
        return
    g = db.get(DuplicateGroup, gid)
    if g is None:
        db.commit()
        return
    members = list(db.scalars(select(DuplicateMember).where(DuplicateMember.group_id == gid)))
    back = set(restored)
    for m in members:
        if m.path in back:
            m.result = None
    present = [m for m in members if m.result not in ("trashed", "deleted")]
    if g.status == "executed" and len(present) >= 2 and any(m.path in back for m in members):
        for m in members:
            if m.result in ("trashed", "deleted"):
                db.delete(m)
            elif m.result == "kept":
                m.result = None
        g.status, g.executed_at, g.approved_at = "open", None, None
        g.reason = "Restored from quarantine; review it again."
        g.updated_at = now
    db.commit()


def audit_json(row: DeletionAudit) -> dict:
    return {"id": row.id, "at": iso_utc(row.at), "path": row.path,
            "size": row.size, "hash": row.hash, "group_id": row.group_id,
            "keeper_path": row.keeper_path, "mode": row.mode, "kind": row.kind, "freed": row.freed}


__all__ = ["QUARANTINE_LOCK", "GroupPlan", "GroupResult", "RemovalRefused", "Refused", "after_restore", "audit_json",
           "discard_app_file", "discard_compress_part", "discard_partial", "execute_approved",
           "execute_group", "plan_group", "purge_quarantined", "quarantine_copy_problem",
           "remove_compressed_output", "remove_own_copy"]
