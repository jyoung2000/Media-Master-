"""Restore that follows the file (Phase 10 part 4, plan §5.2 to §5.5, §5.8).

- `chain(db, start)`: the place the app last left a file, read from the journal rows of its uid
  (plan §5.3 step 1). Each row applies only when its `src` is the expected place; the first row
  that does not apply stops the chain. `movedir` rows are followed by prefix.
- `prove(place)`: the file at the place is the recorded one (size, and mtime or fingerprint; a
  place inside quarantine is proved by `quarantine_copy_problem`, §5.3 step 2).
- `find(db, uid, place)`: among scanned rows, by identity (§5.3 step 3). Dev and inode never
  prove anything; exactly one proven candidate is the file, more than one is ambiguous.
- `original_place(db, start)`: the change's own `src` for the file, rewritten through the later
  `movedir` rows (§5.4).
- `plan(db, starts, mode, folder, pick, confirm_changed)`: one `FileRestore` per file, with the
  words of §5.8 when it cannot run. Changes nothing.
- `run(db, plans, title)`: the restore change. Its moves go through `rename_noreplace` and are
  journaled before they run, with the file's identity. Rows of the file that the restore passes
  are set `superseded` (§5.5), the restored change's own row `undone`.
- `revive(db, batch)`: a reverted restore sets its superseded rows back to `done`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediamaster.filemgr.identity import fingerprint as file_fingerprint
from mediamaster.filemgr.locks import is_locked
from mediamaster.filemgr.merge import mark_removed_path
from mediamaster.history import TRASH_DIR, Change, Step, token_of
from mediamaster.models import JournalOp, Lock, LibraryRoot, MediaFile, ParsedNameRow, WatchRule, utcnow

ORIG = "orig-"
DONE_LIKE = ("done", "undone", "undoing", "superseded", "purged", "kept")
SKIP_STATUS = ("pending", "failed", "refused", "rolled_back")
# Rows that are a file's step in a chain (plan §5.3 step 1).
STEP_OPS = ("move", "restore", "rollback", "swap_in", "aside", "quarantine", "delete",
            "uncopy", "unhardlink", "unsymlink", "copy", "hardlink", "symlink")
COPY_OPS = ("copy", "hardlink", "symlink")
REMOVE_OPS = ("uncopy", "unhardlink", "unsymlink")
SUPERSEDABLE = ("move", "quarantine", "restore")

NOT_FOUND = "mediaMaster can't find this file. It is not where it was left and no scanned file matches it."
AMBIGUOUS = "This may be one of these files: {list}. Choose which to restore."
PICK_NOT_A_MATCH = "That file is not one of the files that match this one."
PICK_NOT_PROVEN = "The file you chose has changed since that change, so it can't be restored."
CHANGED = "This file was changed after that change. Confirm that this is the file to restore its name and place."
ANOTHER = "Another file is at this place now; it is not the file that change moved."
QUARANTINE_BAD = "The copy in quarantine is missing or changed, so it can't be restored."
DELETED = "This was deleted permanently and can't be restored."
REMOVED = "mediaMaster removed this copy; the original is still at {src}."
OCCUPIED = "Something else is at the original place, so this file is not restored."
UNCHECKED = "mediaMaster can't find this file yet. Scan {folder}, then try again."
LIFTED_BY_SETTINGS = "Switching a folder off in Settings also lifts it."
UNCHECKED_AGAIN = ("mediaMaster can't find this file yet. Scan {folder} again (a scan that was already running "
                   "does not count), then try again.")
TOO_MANY = "More than 50 files have this size, and none of the first 50 checked matches this one."
ORIGINAL_GONE = "The original is gone, so the sorted file is the only copy; it was left in place."
LOCKED = "Locked: unlock it first."
BUSY = "In use by a running job: {title}. Wait or stop it."
OUTSIDE = "The original folder is not one of your folders. Restore to…"
CROSS = "The file is now on another drive than its earlier place, so it can't be moved back safely."
ALREADY = "It is already at this name and place. Nothing to do."
LEGACY = ("This change was made before mediaMaster recorded file identities. It can be restored only "
          "while the file is still where the change left it.")
SET_ASIDE = "Restore original is the way back for this compressed file."


def under(path: str, prefix: str) -> bool:
    """The §5.3 prefix test: `path` is `prefix` or lies below it."""
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


@dataclass
class Place:
    path: str
    size: int | None = None
    mtime: float | None = None
    fingerprint: str | None = None
    dev: int | None = None
    inode: int | None = None
    row_ids: list[int] = field(default_factory=list)
    ended: str | None = None  # set_aside | deleted | removed


def _values(place: Place, row: JournalOp) -> None:
    place.path = row.dst
    place.size, place.mtime = row.size, row.mtime
    place.fingerprint = row.fingerprint or row.hash
    place.dev, place.inode = row.dev, row.inode


def _orig_copy_dst(db: Session, uid: str, batch: str, unit, path: str) -> JournalOp | None:
    """The `orig-<uid>` quarantine row whose dst is `path` (the original brought back, §5.6)."""
    return db.scalar(select(JournalOp).where(JournalOp.op == "quarantine", JournalOp.dst == path,
                                             JournalOp.uid.like(ORIG + "%")))


def chain(db: Session, start: JournalOp) -> Place:
    """The place the app last left the file of `start` (its own step row), §5.3 step 1."""
    place = Place(start.dst, start.size, start.mtime, start.fingerprint or start.hash, start.dev,
                  start.inode, [start.id])
    if start.uid is None:
        # Legacy rows (no uid, §5.7): followed by path equality. Each later row of the same kind
        # whose src is the place it left the file at moves the place on.
        cur = start.id
        while True:
            nxt = db.scalar(select(JournalOp).where(
                JournalOp.uid.is_(None), JournalOp.id > cur, JournalOp.src == place.path,
                JournalOp.op.in_(("move", "restore", "rollback", "quarantine")),
                JournalOp.status.in_(DONE_LIKE)).order_by(JournalOp.id).limit(1))
            folder = None
            for mv in db.scalars(select(JournalOp).where(
                    JournalOp.op == "movedir", JournalOp.id > cur, JournalOp.status.in_(DONE_LIKE))
                    .order_by(JournalOp.id)):
                if under(place.path, mv.src):
                    folder = mv
                    break
            if folder is not None and (nxt is None or folder.id < nxt.id):
                place.path = folder.dst + place.path[len(folder.src):]  # a folder renamed since (§5.3)
                place.row_ids.append(folder.id)
                cur = folder.id
                continue
            if nxt is None:
                return place
            _values(place, nxt)
            place.row_ids.append(nxt.id)
            cur = nxt.id
    rows = list(db.scalars(select(JournalOp).where(JournalOp.uid == start.uid, JournalOp.id > start.id)
                           .order_by(JournalOp.id)))
    folders = list(db.scalars(select(JournalOp).where(
        JournalOp.op == "movedir", JournalOp.id > start.id, JournalOp.status.in_(DONE_LIKE))
        .order_by(JournalOp.id)))
    events = sorted(rows + folders, key=lambda r: r.id)
    for r in events:
        if r.op == "movedir":  # shared by other files: followed by prefix, never stops the chain
            if r.status in DONE_LIKE and under(place.path, r.src) and place.ended is None:
                place.path = r.dst + place.path[len(r.src):]
                place.row_ids.append(r.id)
            continue
        if r.status in SKIP_STATUS or r.status not in DONE_LIKE:
            continue
        if r.op in ("mkdir", "rmdir", "nfo", "unnfo", "match", "lock", "setting", "swap_out"):
            continue
        if r.op in COPY_OPS and r.undoes is not None:  # a redo restarts the chain of its uid (§5.3)
            _values(place, r)
            place.ended = None
            place.row_ids.append(r.id)
            continue
        if place.ended == "set_aside":
            if r.op == "restore" and _orig_copy_dst(db, start.uid, r.batch, r.unit, r.src) is not None:
                _values(place, r)  # the original brought back: the chain starts again (§5.6)
                place.ended = None
                place.row_ids.append(r.id)
                continue
            break
        if place.ended is not None:
            break
        if r.op == "rollback":
            undone = db.get(JournalOp, r.undoes) if r.undoes is not None else None
            if undone is None or undone.status in ("rolled_back", "failed"):
                continue  # the pair cancels out, or it put back a step never in this chain
        if r.op in ("move", "restore", "rollback", "quarantine"):
            if r.src != place.path:
                break
            _values(place, r)
        elif r.op == "swap_in":
            orig = db.scalar(select(JournalOp).where(
                JournalOp.op == "quarantine", JournalOp.batch == r.batch, JournalOp.unit == r.unit,
                JournalOp.uid.like(ORIG + "%")) if r.unit is not None else JournalOp.id == -1)
            if orig is None or place.path != orig.src:
                break
            _values(place, r)
        elif r.op == "aside":
            if place.path != r.src:
                break
            place.ended = "set_aside"
        elif r.op == "delete":
            if place.path != r.src:
                break
            place.ended = "deleted"
        elif r.op in REMOVE_OPS:
            if place.path != r.dst:
                break
            place.ended = "removed"
        else:
            break
        place.row_ids.append(r.id)
    return place


def proves(place: Place, path: str, *, full_hash_ok: bool = False) -> str:
    """'ok', 'missing', 'changed' or 'quarantine' (§5.3 step 2). Nothing is changed."""
    if not os.path.lexists(path):
        return "missing"
    if f"/{TRASH_DIR}/" in path.replace(os.sep, "/") or path.endswith("/" + TRASH_DIR):
        from mediamaster.duplicates import executor

        problem = executor.quarantine_copy_problem(path, place.size, place.mtime, place.fingerprint,
                                                   full_hash_ok=full_hash_ok)
        return "ok" if problem is None else "quarantine"
    try:
        st = os.lstat(path)
    except OSError:
        return "missing"
    if place.size is None or st.st_size != place.size:
        return "changed"
    if place.mtime is not None and abs(st.st_mtime - place.mtime) < 1e-3:
        return "ok"
    if place.fingerprint and file_fingerprint(path) == place.fingerprint:
        return "ok"
    return "changed"


def _other_file(db: Session, place: Place, path: str) -> bool:
    """Fix pass H (R6-I2): the file at the place has another inode than the journal recorded for the place, and
    another size: it is a different file put there, not the record's file edited (that one stays "changed")."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if place.size is None or st.st_size == place.size:
        return False
    j = db.scalar(select(JournalOp).where(JournalOp.id.in_(place.row_ids), JournalOp.dev.is_not(None),
                                          JournalOp.inode.is_not(None)).order_by(JournalOp.id.desc()).limit(1))
    return j is not None and (st.st_dev, st.st_ino) != (j.dev, j.inode)


def find(db: Session, uid: str, place: Place) -> tuple[str | None, str, list[str]]:
    """§5.3 step 3, fix pass F rule 2. Returns (path or None, state, paths). Never walks a folder.

    1. A live row has the record's uid (in an enabled watch folder): its file is the record's when it proves
       `ok`; a missing file answers "unchecked" with that row's folder, so a scan can mark the row gone and the
       merge can move the uid (rule 1). A row of a switched-off folder is not part of the library: it is skipped.
    2. No live row has the uid: nothing moves by search. "unchecked" until every enabled watch folder has
       *started* a completed scan since the record's place went stale; then the fresh live rows of other uids
       inside the library that prove the place are the candidates ("ambiguous", the user picks one). No candidate
       is "missing". A candidate may be locked or claimed: the pick is refused then, by plan()."""
    from mediamaster.organize import libraries

    folders = _enabled_folders(db)
    for m in db.scalars(select(MediaFile).where(MediaFile.uid == uid, MediaFile.gone_at.is_(None))):
        state = proves(place, m.path)
        if state == "ok":
            return m.path, "ok", []
        if not _in_folders(m.path, folders):  # R4-M1: a switched-off folder is not part of the library
            continue
        if state == "missing":
            # R3-B1: the record's own row is live and its file is not there. Only a scan can say where it is.
            return None, "unchecked", [_folder_of(db, m.path)]
        if state == "changed" and _other_file(db, place, m.path):  # R6-I2: not the file: no confirm offered
            state = "other"
        return None, state, [m.path]  # a file that is there but changed: the confirm targets that path (P4-M3)
    since = db.scalar(select(JournalOp.created_at).where(JournalOp.id.in_(place.row_ids))
                      .order_by(JournalOp.id.desc()))
    if since is None:  # no journaled place to compare with: no candidate can be shown to be the file
        return None, "missing", []
    if place.size == 0:  # R3-M1: every empty file matches an empty record; nothing can prove it is the file
        return None, "missing", []
    gone = db.scalar(select(func.max(MediaFile.gone_at)).where(MediaFile.uid == uid))
    ref = gone if gone is not None and _ts(gone) > _ts(since) else since  # the later of the gone mark and the place
    stale = _unscanned_rules(db, ref)
    if stale:
        again = any(r.last_scan_at is not None and _ts(r.last_scan_at) >= _ts(ref) for r in stale)
        return None, ("unchecked_again" if again else "unchecked"), [r.path for r in stale]
    allowed = libraries.allowed_roots(db)
    cands, truncated = _candidates(db, uid, place, folders, allowed)
    if not cands:
        return None, ("toomany" if truncated else "missing"), []
    return None, "ambiguous", cands


def _enabled_folders(db: Session) -> list[str]:
    return [r.path for r in db.scalars(select(WatchRule).where(WatchRule.enabled.is_(True)))]


def _in_folders(path: str, folders: list[str]) -> bool:
    return any(under(path, f) for f in folders)


def _folder_of(db: Session, path: str) -> str:
    """The folder a scan must cover to see `path` again: the longest enabled watch folder that holds it,
    else the longest library folder, else the file's own folder."""
    best = None
    for r in db.scalars(select(WatchRule).where(WatchRule.enabled.is_(True))):
        if under(path, r.path) and (best is None or len(r.path) > len(best)):
            best = r.path
    if best is None:
        for lib in db.scalars(select(LibraryRoot)):
            if under(path, lib.path) and (best is None or len(lib.path) > len(best)):
                best = lib.path
    return best or os.path.dirname(path)


def _blocking_folders(paths: list[str]) -> str:
    """Fix pass H (R6-I4): each folder that blocks the restore, with why: a folder that is not there or is empty
    (its scan is refused), or one not scanned since the change."""
    out = []
    for p in paths:
        if not os.path.isdir(p):
            why = "not there or is empty"
        else:
            try:
                with os.scandir(p) as entries:
                    why = "not there or is empty" if next(entries, None) is None else "not scanned since this change"
            except OSError:
                why = "not there or is empty"
        out.append(f"{p} ({why})")
    return ", ".join(out)


def _unscanned_rules(db: Session, since: datetime) -> list[WatchRule]:
    """Fix pass F (R4-I2): the enabled watch folders whose last *started* completed scan is before `since`. A scan
    that started earlier may have walked past the file. A switched-off folder is never required (R4-M1). A folder
    whose scan failed (fix pass G rule I2) has no new start time, so it is named here."""
    t = _ts(since)
    return sorted((r for r in db.scalars(select(WatchRule).where(WatchRule.enabled.is_(True)))
                   if r.last_scan_started_at is None or _ts(r.last_scan_started_at) < t), key=lambda r: r.path)


SAME_SIZE_CAP = 50


def _proves_now(place: Place, path: str) -> bool:
    """Fix pass G rule I3: a candidate proves with what is on disk now. Its size must equal the record's; when the
    record has a fingerprint, the fingerprint of the file computed now must equal it (the candidate's stored
    fingerprint is never read, R5-I2); when the record has none, the file's mtime must equal the record's."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not os.path.isfile(path) or place.size is None or st.st_size != place.size:
        return False
    if place.fingerprint:
        return file_fingerprint(path) == place.fingerprint
    return place.mtime is not None and abs(st.st_mtime - place.mtime) < 1e-3


def _candidates(db: Session, uid: str, place: Place, folders: list[str], allowed) -> tuple[list[str], bool]:
    """Fix pass G rule I3: the candidates are the live rows of other uids inside an enabled, currently configured
    watch folder (a row of a removed or switched-off folder is never one: R5-I4; the folders are the enabled rules'
    paths, so a removed rule's rows are outside them), inside an allowed root, with no
    journal history of their own, whose file proves the place now (`_proves_now`). Locked rows are listed too (plan
    refuses the pick, with the lock's words). Above SAME_SIZE_CAP same-size rows only the first SAME_SIZE_CAP are
    checked; the flag says so. Nothing is moved by this; a pick must be one of these paths."""
    from mediamaster.organize import libraries

    rows = [m for m in db.scalars(select(MediaFile).where(
        MediaFile.size == place.size, MediaFile.uid != uid, MediaFile.gone_at.is_(None)).order_by(MediaFile.path))
        if _in_folders(m.path, folders) and libraries.is_allowed(Path(m.path), allowed)
        and not _has_history(db, m.uid)]
    truncated = len(rows) > SAME_SIZE_CAP
    return [m.path for m in rows[:SAME_SIZE_CAP] if _proves_now(place, m.path)], truncated


def _lock_words(db: Session, paths: list[str]) -> str:
    """The lock's own words for each locked candidate, so the choice says why it cannot be picked."""
    out = []
    for lk in db.scalars(select(Lock).where(Lock.path.in_(paths), Lock.kind == "file")):
        out.append(f"{lk.path}: {lk.note or 'Locked: unlock it first.'}")
    return " ".join(out)


def _in_trash(path: str) -> bool:
    return f"/{TRASH_DIR}/" in path.replace(os.sep, "/") or path.endswith("/" + TRASH_DIR)


def _has_history(db: Session, uid: str) -> bool:
    return db.scalar(select(JournalOp.id).where(JournalOp.uid == uid).limit(1)) is not None


def _ts(d: datetime) -> float:
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def original_place(db: Session, start: JournalOp) -> str:
    """The change's own `src` for the file, rewritten through later `movedir` rows (§5.4)."""
    target = start.src
    for mv in db.scalars(select(JournalOp).where(JournalOp.op == "movedir", JournalOp.id > start.id,
                                                 JournalOp.status.in_(DONE_LIKE)).order_by(JournalOp.id)):
        if under(target, mv.src):
            target = mv.dst + target[len(mv.src):]
    return target


def own_rows(db: Session, batch: str) -> dict[str, JournalOp]:
    """The change's own step row for each file (first step row by uid; legacy by media file)."""
    out: dict[str, JournalOp] = {}
    for j in db.scalars(select(JournalOp).where(JournalOp.batch == batch, JournalOp.op.in_(STEP_OPS),
                                                JournalOp.status.in_(DONE_LIKE)).order_by(JournalOp.id)):
        if j.undoes is not None and j.op in COPY_OPS:
            continue
        key = j.uid if j.uid is not None else f"legacy:{j.media_file_id or j.id}"
        if key.startswith(ORIG):
            continue
        out.setdefault(key, j)
    return out


def here_for(db: Session, j: JournalOp) -> str | None:
    """Where the file of a `move` row is now, by its chain (used by the revert path, §5.3)."""
    place = chain(db, j)
    if place.ended is not None or "/" + TRASH_DIR + "/" in place.path.replace(os.sep, "/"):
        return None  # a copy in quarantine is restored by a restore row, never by a revert (§5.5)
    return place.path


@dataclass
class FileRestore:
    start: JournalOp
    uid: str | None
    place: str  # where the file is now (or where the chain says)
    target: str  # where it goes
    state: str  # ok | already | refused
    reason: str | None = None
    size: int | None = None
    mtime: float | None = None
    op: str = "move"
    candidates: list[str] = field(default_factory=list)

    def step(self) -> Step:
        return Step(self.op, self.place, self.target, self.size, "refused" if self.state == "refused" else "ok",
                    self.reason)


def _nearest(p: Path) -> str:
    while not p.exists() and p != p.parent:
        p = p.parent
    return str(p)


def _device(p: str) -> int | None:
    try:
        return os.lstat(p).st_dev
    except OSError:
        return None


def _free_name(target: Path, taken: set[str]) -> Path:
    stem, ext = target.stem, target.suffix
    n = 0
    while True:
        name = f"{stem} (restored){'' if n == 0 else f' {n + 1}'}{ext}"
        cand = target.with_name(name)
        if not os.path.lexists(cand) and str(cand) not in taken:
            return cand
        n += 1


def plan(db: Session, starts: list[JournalOp], *, mode: str = "original", folder: str | None = None,
         confirm_changed: bool = False, job_id: int | None = None,
         pick: dict[int, str] | None = None) -> list[FileRestore]:
    """One FileRestore per file. Changes nothing; checks locks, jobs, targets and the proof."""
    from mediamaster.activity.runner import runner
    from mediamaster.organize import libraries

    allowed = libraries.allowed_roots(db)
    taken: set[str] = set()
    out: list[FileRestore] = []
    for s in starts:
        fr = FileRestore(start=s, uid=s.uid, place=s.dst, target="", state="refused",
                         size=s.size, mtime=s.mtime)
        out.append(fr)
        if s.op == "delete":
            fr.reason = DELETED
            continue
        if (s.uid is not None and s.uid.startswith(ORIG)) or s.unit is not None:
            # a compressed original (or a row of a compress job): Phase 9's rules (§5.6)
            fr.reason = SET_ASIDE
            continue
        if s.uid is None:  # legacy (§5.7): size and mtime only, no chain
            fr.place = s.dst
            if not os.path.lexists(s.dst) or proves(Place(s.dst, s.size, s.mtime), s.dst) != "ok":
                fr.reason = LEGACY
                continue
            place_path = s.dst
        else:
            place = chain(db, s)
            if place.ended == "deleted":
                fr.reason = DELETED
                continue
            if place.ended == "removed":
                fr.reason = REMOVED.format(src=s.src)
                continue
            if place.ended == "set_aside":
                fr.reason = SET_ASIDE
                continue
            fr.place = place.path
            fr.size, fr.mtime = place.size, place.mtime
            state = proves(place, place.path)
            place_path = place.path
            if state != "ok" and _in_trash(place.path):
                # §5.3 step 2 and §5.8: the proof is the quarantine copy alone. A missing or changed copy
                # never falls back to a search, which could move the keeper of a removed duplicate (P4-B2).
                fr.reason = QUARANTINE_BAD
                continue
            if state != "ok":
                found, fstate, cands = find(db, s.uid, place)
                chosen = (pick or {}).get(s.id)
                if chosen is not None and chosen != found:
                    # the user picked one of the matches (plan §5.8). A pick is never a way around the proof:
                    # it must be one of the proven matches, and still proven by its size and fingerprint or mtime
                    if chosen not in cands:
                        fr.candidates, fr.reason = cands or ([found] if found else []), PICK_NOT_A_MATCH
                        continue
                    if not _proves_now(place, chosen):
                        fr.candidates, fr.reason = cands, PICK_NOT_PROVEN
                        continue
                    found, fstate = chosen, "ok"
                if found is None:
                    if fstate in ("changed", "other") and any(is_locked(c, db) is not None for c in cands):
                        fr.reason = LOCKED  # fix I (lock first): a locked file is refused as locked, whatever else is wrong
                        continue
                    if fstate == "ambiguous":
                        fr.candidates = cands
                        fr.reason = " ".join(x for x in (AMBIGUOUS.format(list=", ".join(cands)),
                                                         _lock_words(db, cands)) if x)
                    elif fstate in ("unchecked", "unchecked_again"):
                        words = UNCHECKED_AGAIN if fstate == "unchecked_again" else UNCHECKED
                        fr.reason = f"{words.format(folder=_blocking_folders(cands))} {LIFTED_BY_SETTINGS}"
                    elif fstate == "toomany":
                        fr.reason = TOO_MANY
                    elif fstate == "other":  # R6-I2: a different file is at the place: refused, no confirm
                        fr.reason = ANOTHER
                    elif fstate == "changed" and not confirm_changed:
                        fr.reason = CHANGED
                    elif fstate == "quarantine":
                        fr.reason = QUARANTINE_BAD
                    elif fstate == "changed" and confirm_changed:
                        found = cands[0] if cands else place.path
                    else:
                        fr.reason = NOT_FOUND
                    if found is None:
                        continue
                place_path = found
                fr.place = found
        if s.op in COPY_OPS:
            # a copy or link the sort made (case 13): the restore removes it, and moves nothing. The
            # removal runs only while the original is in place (remove_own_copy checks it again).
            from mediamaster.organize.apply import REMOVE_OF

            fr.op, fr.target, fr.place = REMOVE_OF[s.op], s.src, place_path
            if not os.path.lexists(s.src):
                fr.reason = ORIGINAL_GONE
                continue
            if is_locked(place_path, db) is not None:
                fr.reason = LOCKED
                continue
            busy = runner.claimed_by(place_path, job_id)
            if busy:
                fr.reason = BUSY.format(title=busy)
                continue
            fr.state, fr.reason = "ok", None
            continue
        fr.op = "restore" if "/" + TRASH_DIR + "/" in place_path.replace(os.sep, "/") else "move"
        original = original_place(db, s)
        if mode == "renamed":
            target = _free_name(Path(original), taken)
        elif mode == "to_folder" and folder:
            target = Path(folder) / Path(original).name
        else:
            target = Path(original)
        fr.target = str(target)
        if not libraries.is_allowed(target.parent, allowed):
            fr.reason = OUTSIDE
            continue
        if str(target) == place_path:
            fr.state, fr.reason = "already", ALREADY
            continue
        taken.add(str(target))
        if is_locked(place_path, db) is not None or is_locked(str(target), db) is not None:  # folder locks
            fr.reason = LOCKED  # apply to a target that does not exist yet too (P4-I3)
            continue
        busy = runner.claimed_by(place_path, job_id) or runner.claimed_by(str(target), job_id)
        if busy:
            fr.reason = BUSY.format(title=busy)
            continue
        if os.path.lexists(str(target)) and mode == "original":
            fr.reason = OCCUPIED
            continue
        if _device(place_path) != _device(_nearest(target)):
            fr.reason = CROSS
            continue
        fr.state = "ok"
        fr.reason = None
    return out


def _supersede(db: Session, start: JournalOp, batch: str) -> None:
    """§5.5: the restored change's own row for the file is undone; later file-place rows of the
    file are superseded by this restore (never compress rows, match, lock, setting or folders)."""
    if start.uid is not None:
        later = db.scalars(select(JournalOp).where(
            JournalOp.uid == start.uid, JournalOp.id > start.id, JournalOp.op.in_(SUPERSEDABLE),
            JournalOp.status.in_(("done", "undone")), JournalOp.batch != batch)).all()
        for r in later:
            r.status, r.superseded_by = "superseded", batch
    if start.status == "done":
        start.status, start.undone_at = "undone", utcnow()


def supersede_by_revert(db: Session, uid: str, after_id: int, batch: str, keep: set[str]) -> int:
    """R2-I2 (§5.5): a move or quarantine revert brings the file's later move, quarantine and restore rows
    into superseded state, as a restore does. Rows of the reverted change (`keep`, the revert's own batch
    included) are never touched. Returns the number of rows superseded."""
    later = db.scalars(select(JournalOp).where(
        JournalOp.uid == uid, JournalOp.id > after_id, JournalOp.op.in_(SUPERSEDABLE),
        JournalOp.status.in_(("done", "undone")), JournalOp.batch.not_in(keep))).all()
    for r in later:
        r.status, r.superseded_by = "superseded", batch
    return len(later)


def make_parents(db: Session, ch, fid: int | None, target: Path, allowed: list[Path]) -> None:
    """The folders above `target` that do not exist are made, inside the folders only, each with a
    journaled `mkdir` row (plan §5.4). Shared by restore and import."""
    from mediamaster.organize import libraries

    missing = []
    d = target.parent
    while not d.exists():
        missing.append(d)
        d = d.parent
    for m in reversed(missing):
        if not libraries.is_allowed(m, allowed):
            break
        mk = ch.journal(fid, "mkdir", "", str(m))
        os.mkdir(m)
        mk.status = "done"
        db.commit()


def follow_rows(db: Session, uid: str | None, place: str, target: str) -> None:
    """The media rows of the file (by uid, or by path) follow it to its new place. R3-M2: when the file came
    from another row's place (a candidate restored by step 3), that row is the same file and is absorbed into
    the record's row, not left live at the empty place."""
    q = select(MediaFile).where(MediaFile.uid == uid) if uid else select(MediaFile).where(MediaFile.path == place)
    recs = list(db.scalars(q))
    if uid:
        for other in list(db.scalars(select(MediaFile).where(MediaFile.path == place, MediaFile.uid != uid))):
            rec = next((m for m in recs if m.gone_at is not None or m.path == place), None)
            if rec is None and not recs:
                # fix pass F: the record has no row here at all, so the chosen row takes the record's uid and goes on
                other.uid = uid
                other.path, other.gone_at = target, None
                if other.unit_path == place:
                    other.unit_path = target
                continue
            if rec is None:
                other.gone_at = utcnow()  # no live or gone row of the record to take it: the next scan marks it gone
                continue
            _absorb(db, rec, other)
    try:
        st = os.lstat(target)  # R5-M4: the record's row takes the stat of the file it now stands for
    except OSError:
        st = None
    for m in recs:
        m.path, m.gone_at = target, None
        if m.unit_path == place:
            m.unit_path = target
        if st is not None and (m.dev, m.inode, m.size, m.mtime) != (st.st_dev, st.st_ino, st.st_size, st.st_mtime):
            m.dev, m.inode, m.size, m.mtime = st.st_dev, st.st_ino, st.st_size, st.st_mtime
            m.fingerprint = m.full_hash = m.fingerprint_key = None


def _absorb(db: Session, rec: MediaFile, other: MediaFile) -> None:
    """Another row of the same file (R3-M2): its children move to `rec`, and the row goes (as merge.py `_merge`)."""
    pn = db.get(ParsedNameRow, other.id)
    if pn is not None:
        db.delete(pn)
    for child in db.scalars(select(MediaFile).where(MediaFile.parent_id == other.id)).all():
        child.parent_id = rec.id
        child.parent_uid = rec.uid
    db.delete(other)
    db.flush()


def move_row(db: Session, ch, *, fid: int | None, op: str, place: str, target: str, size: int | None,
             mtime: float | None, uid: str | None, undoes: int | None = None, after=None) -> tuple[JournalOp, bool]:
    """THE executor of a file move (plan §5.4), for restore and for import: the row is journaled first
    with the file's identity, the move is `rename_noreplace` (never over another file), and the media
    rows follow. `after` runs once the move has happened (restore supersedes its rows there). Returns
    the row and whether the move ran; a failed move is recorded on the row."""
    from mediamaster.organize.apply import rename_noreplace

    row = ch.journal(fid, op, place, target, size, mtime, uid=uid, undoes=undoes)
    try:
        rename_noreplace(Path(place), Path(target))
    except OSError as exc:
        row.status, row.error = "failed", str(exc)
        db.commit()
        return row, False
    if after is not None:
        after()
    row.status = "done"
    follow_rows(db, uid, place, target)
    db.commit()
    return row, True


def _reopen_duplicates(db: Session, fid: int | None) -> None:
    """SPEC §17.4: a restored duplicate re-opens the duplicate group its removal finished."""
    from mediamaster.models import DuplicateGroup, DuplicateMember

    if fid is None:
        return
    groups = db.scalars(select(DuplicateGroup).join(DuplicateMember, DuplicateMember.group_id == DuplicateGroup.id)
                        .where(DuplicateMember.media_file_id == fid, DuplicateGroup.status == "executed")).all()
    for g in groups:
        g.status, g.executed_at = "open", None
    if groups:
        db.commit()


def run(db: Session, plans: list[FileRestore], *, title: str, trigger: str = "user",
        batch: str | None = None, ctx=None) -> dict:
    """The restore as one change of kind `restore`. Each move goes through `move_row`, journaled first."""
    import uuid

    from mediamaster.organize import libraries
    batch = batch or uuid.uuid4().hex
    ch = Change(db, batch, "restore", trigger, title)
    ch.ensure()
    allowed = libraries.allowed_roots(db)
    from mediamaster.activity.runner import Stopped

    try:
        done, failed = _run_plans(db, ch, plans, batch, allowed, ctx)
    except Stopped:  # a stop leaves the steps done so far in History; any other fault is left as it was
        ch.finish(title, status=stopped_status(db, batch, [p for p in plans if p.state == "ok"]))
        raise
    row = ch.finish(title)
    return {"done": done, "failed": failed, "change_id": row.id if row else None, "batch": batch}


def stopped_status(db: Session, batch: str, planned: list) -> str | None:
    """R2-M3 (plan §3.4): a stop before every planned file ran leaves the change `partial`, with the
    steps done so far in History. None (the status is worked out from the rows) when all of them ran."""
    from sqlalchemy import distinct, func

    ran = db.scalar(select(func.count(distinct(JournalOp.uid))).where(
        JournalOp.batch == batch, JournalOp.uid.is_not(None), JournalOp.status.in_(DONE_LIKE)))
    return "partial" if (ran or 0) < len(planned) else None


def _run_plans(db: Session, ch, plans: list[FileRestore], batch: str, allowed: list[Path], ctx) -> tuple[int, int]:
    from mediamaster.organize.apply import REMOVE_OF, _remove_empty_dirs

    from mediamaster.activity.runner import runner

    def mark(fr: FileRestore, state: str, reason: str | None = None) -> None:
        """The job's item for this file follows its outcome (plan §3.3: the counts reach the totals)."""
        if ctx is not None:
            runner.mark_item(ctx.job_id, fr.place, state, reason)

    done = failed = 0
    for fr in plans:
        if fr.state != "ok":
            continue
        if ctx is not None:
            ctx.checkpoint()  # a pause or a stop is taken between files
        s = fr.start
        place = fr.place
        if fr.op in REMOVE_OF.values():  # case 13: the copy the sort made is removed (its original stays)
            from mediamaster.duplicates import executor

            if is_locked(place, db) is not None:  # rule L1: checked again when the run reaches the copy
                ch.journal(s.media_file_id, fr.op, s.src, place, fr.size, fr.mtime, status="refused", error=LOCKED,
                           uid=fr.uid or s.uid)
                failed += 1
                db.commit()
                mark(fr, "refused", LOCKED)
                continue
            row = ch.journal(s.media_file_id, fr.op, s.src, place, fr.size, fr.mtime, uid=fr.uid,
                             undoes=s.id if s.status == "done" else None, status="pending")
            try:
                executor.remove_own_copy(s.op, s.src, place, fr.size, fr.mtime, allowed)
            except executor.RemovalRefused as exc:
                row.status, row.error = "failed", str(exc)
                db.commit()
                failed += 1
                mark(fr, "failed", str(exc))
                continue
            row.status = "done"
            mark_removed_path(db, place)  # fix pass I (R7-I2): the copy this restore removed has no live row
            _supersede(db, s, batch)
            db.commit()
            _remove_empty_dirs(ch, s.media_file_id, Path(place).parent, allowed)
            done += 1
            mark(fr, "done")
            continue
        # the locks and claims are checked again when the run reaches the file (P4-I3, the Part 3 rule)
        from mediamaster.activity.runner import runner

        job_id = ctx.job_id if ctx is not None else None
        busy = runner.claimed_by(place, job_id) or runner.claimed_by(fr.target, job_id)
        if is_locked(place, db) is not None or is_locked(fr.target, db) is not None or busy:
            ch.journal(s.media_file_id, fr.op, place, fr.target, fr.size, fr.mtime, status="refused",
                       error=BUSY.format(title=busy) if busy else LOCKED, uid=fr.uid or s.uid)
            failed += 1
            mark(fr, "refused", BUSY.format(title=busy) if busy else LOCKED)
            continue
        ok = os.path.lexists(place) and not os.path.lexists(fr.target)
        if not ok:
            ch.journal(s.media_file_id, fr.op, place, fr.target, fr.size, fr.mtime, status="refused",
                       error=OCCUPIED, uid=fr.uid or s.uid)
            failed += 1
            db.commit()
            mark(fr, "refused", OCCUPIED)
            continue
        make_parents(db, ch, s.media_file_id, Path(fr.target), allowed)
        # undoes = the restored change's own row: reverting this restore puts that row back in effect
        _row, moved = move_row(db, ch, fid=s.media_file_id, op=fr.op, place=place, target=fr.target,
                               size=fr.size, mtime=fr.mtime, uid=fr.uid,
                               undoes=s.id if s.status == "done" else None,
                               after=lambda: _supersede(db, s, batch))
        if not moved:
            failed += 1
            mark(fr, "failed", "The file could not be moved.")
            continue
        _remove_empty_dirs(ch, s.media_file_id, Path(place).parent, allowed)  # folders left empty (§5.4)
        _reopen_duplicates(db, s.media_file_id)
        done += 1
        mark(fr, "done")
    return done, failed


def revive(db: Session, batch: str, fids: set[int | None] | None = None) -> int:
    """A reverted restore: the rows it superseded come back into effect (§5.5). `fids` limits it to
    the files whose revert ran (P4-M1); None means every superseded row of the batch."""
    q = select(JournalOp).where(JournalOp.superseded_by == batch)
    if fids is not None:
        live = [f for f in fids if f is not None]
        if not live:
            return 0
        q = q.where(JournalOp.media_file_id.in_(live))
    rows = list(db.scalars(q))
    for r in rows:
        r.status, r.superseded_by = "done", None
    db.commit()
    return len(rows)


def plan_token(plans: list[FileRestore]) -> str:
    return token_of([fr.step() for fr in plans])
