"""The import plan (Phase 10 part 4, plan §6.4 to §6.7): a job of kind `backup_plan` that reads and
validates an uploaded backup, then decides each record's outcome. It changes no file and no setting;
its only writes are its own job items and the fingerprints it stores on media rows.

- Validation is `format.read_backup`: a damaged, truncated, newer or path-escaping file is refused
  whole, and the upload is removed.
- Recognition (plan §6.5), per record, the first step that proves the file is used:
  1. same install (the header's install_id is this install's), a live row with the record's device and
     inode, proven by size and mtime or fingerprint;
  2. the record's uid is in this database: the file's chain (restore/follow.py) gives its place, proven
     against the chain's own values (a file compressed since the backup is found this way);
  3. live rows (never a walk) with the record's size and fingerprint, grouped by (size, fingerprint):
     equal counts pair up (the rows already at a record's target take it, the rest pair in path order);
     unequal counts make the group ambiguous until the user's choices settle it;
  4. otherwise not found (or "unchecked" when the folder was not scanned since the backup).
- Folders: a backup root equal to one of this install's folders of the same category maps to it; any
  other root is a question (`folder_map` answers it). Nothing is added to or removed from the folders.
- Rules: each rule of the backup that differs from the one in force is a section, ticked by default.
- The preview token has two parts: `inputs_token` (the file's sha256, the rules, the folder map and the
  choices) and `plan_token` (the hash of the plan's items). Apply checks the first, then each step.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from mediamaster.activity.runner import runner
from mediamaster.backup import format as F
from mediamaster.backup import rules as R
from mediamaster.backup.export import TmpUnavailable, tmp_dir
from mediamaster.db import new_session
from mediamaster.duplicates.executor import RemovalRefused, discard_app_file
from mediamaster.duplicates.hashing import stat_key
from mediamaster.filemgr import identity
from mediamaster.filemgr.locks import is_locked
from mediamaster.models import Job, JobItem, JournalOp, LibraryRoot, MediaFile, WatchRule
from mediamaster.organize import libraries
from mediamaster.restore import follow
from mediamaster.settings_store import get_setting

KIND = "backup_plan"
TITLE = "Planning the import of a backup"
UPLOAD = "import-{}" + F.EXTENSION
UPLOAD_TMP = "import-upload-{}.part"
KEEP_SECONDS = 24 * 60 * 60
PAGE = 50  # the first page of each outcome in the plan's result
class _Ask:
    """The mark of a backup root the user has not answered yet (plan §6.6)."""


ASK = _Ask()
ROLE_OF = {False: "video", True: "sidecar"}
NAMING_NOTE = "The next tidy may rename the files again"
LABEL = {"movie": "Movie", "tv": "TV", "anime": "Anime", "mixed": "Mixed", "other": "Other"}
CAT_NAME = {"movie": "movies", "tv": "tv", "anime": "anime", "mixed": "mixed", "other": "other"}
OUTCOMES = ("already", "move", "match", "not_found", "in_quarantine", "ambiguous", "refused_target",
            "refused_locked", "refused_busy", "refused_fs", "not_in_backup", "unchecked", "stale")

EXPIRED = "This preview has expired. Upload the backup again."
NOT_FOUND = "This file is in the backup but mediaMaster can't find it."
UNCHECKED = "This folder has not been checked since the backup was made. Scan first."
CHANGED = "This file changed since the backup, so it stays where it is."
# fix pass I (R7-M6): a record with no fingerprint cannot be proven; the file did not necessarily change
NO_FINGERPRINT = ("The backup has no fingerprint for this file, so mediaMaster cannot prove it is the same file; "
                  "it stays where it is.")
IN_QUARANTINE = "In Quarantine now. Restore it from the Quarantine view."
NOT_IN_BACKUP = "Not in the backup. Left as it is."
LOCKED = "Locked: unlock it first."
TARGET = "Something else is at {target}, so this file is not moved. It is not overwritten."
BUSY = "In use by a running job: {title}."
CROSS = "The target is on another filesystem, so this file can't be moved safely."
ANY_PAIR = "Any pairing gives the same result; the plan takes the one with the fewest moves."
AMBIGUOUS = "Several files match this one. Choose which one: {list}."
VIDEO_NOT_PLACED = "Its video is not placed, so this file stays where it is."
STALE = "This file changed since the preview. Preview again to include it."
OUTSIDE = "The target is not inside one of your folders, so this file is not moved. It is not overwritten."
SAME_TARGET = "Another file in the backup goes to {target}, so this file is not moved. It is not overwritten."


class PreviewGone(Exception):
    """The upload kept for a plan is gone (its day is over, or it was applied)."""

    def __init__(self) -> None:
        super().__init__(EXPIRED)


# --- files ----------------------------------------------------------------------------------------


def upload_path(job_id: int) -> Path:
    return tmp_dir() / UPLOAD.format(job_id)


def new_upload_path() -> Path:
    return tmp_dir() / UPLOAD_TMP.format(uuid.uuid4().hex)  # raises TmpUnavailable when no folder works


def upload_exists(job_id: int) -> bool:
    return upload_path(job_id).is_file()


def sweep_old() -> None:
    """Remove uploads kept for more than a day (and any unfinished upload left behind). It reads the app's
    own temporary folder, never a library folder."""
    try:
        base = tmp_dir()
    except TmpUnavailable:  # nothing can have been kept here; the job that needs a folder says so
        return
    if not base.is_dir():
        return
    cutoff = time.time() - KEEP_SECONDS
    for name in os.listdir(base):
        if not name.startswith("import-"):
            continue
        p = base / name
        try:
            old = p.stat().st_mtime < cutoff
        except OSError:
            continue
        if old:
            _discard(p)


def _discard(path: Path) -> None:
    try:
        base = tmp_dir()
    except TmpUnavailable:  # no folder can hold an upload: none is kept
        return
    try:
        discard_app_file(path, base, (F.EXTENSION, F.SPOOL_SUFFIX))
    except RemovalRefused:  # not an upload of this app: left alone
        return


def discard_upload(path: Path) -> None:
    """Remove an upload (or its unfinished spool) of this app; a missing one is fine."""
    _discard(path)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _h(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
                          .encode("utf-8")).hexdigest()


def inputs_token(file_sha: str, rules: list[str], folder_map: dict, choices: dict) -> str:
    return _h([file_sha, sorted(rules), sorted((k, v) for k, v in folder_map.items()),
               sorted((k, v) for k, v in choices.items())])


# --- the plan ---------------------------------------------------------------------------------------


@dataclass
class Item:
    """One line of the plan: a rule to write, a record's outcome (and its move or match), or a lock."""

    kind: str  # rule | record | lock | orphan
    outcome: str | None
    words: str
    path: str
    fid: int | None = None
    size: int = 0
    mtime: float | None = None
    uid: str | None = None
    move_to: str | None = None
    match_new: dict | None = None  # the backup's match, when it is put back
    rule: dict | None = None  # {"key", "now", "new"}
    lock: dict | None = None  # {"folder": bool, "locked": bool}
    root_id: int | None = None  # the local folder a record is about (unchecked and not found)
    candidates: list[dict] | None = None  # an ambiguous record: the copies to choose from ({id, path})
    follows: str | None = None  # a sidecar's move follows its video's move: the video's uid (P4-I4)
    seq: int = 0
    token: str = ""

    def hash_fields(self) -> list:
        return [self.kind, self.outcome, self.path, self.fid, self.uid, self.size, self.mtime, self.move_to,
                self.match_new, self.rule, self.lock]


@dataclass
class Plan:
    items: list[Item]
    sections: list[dict]
    questions: list[dict]
    counts: dict[str, int]
    waiting: int
    left_out: int
    scan: list[dict]
    inputs_token: str
    plan_token: str
    file_sha: str


@dataclass
class _Found:
    path: str
    fid: int | None
    trash: bool = False


@dataclass
class _Pend:
    n: int
    rec: dict
    root: Any  # the local LibraryRoot
    target: str


@dataclass
class _Ctx:
    db: Session
    trusted: bool
    created: datetime
    allowed: list[Path]
    last_scan: dict[int, datetime | None]
    fps: dict[str, str | None] = field(default_factory=dict)
    claimed: set[int] = field(default_factory=set)
    job_id: int | None = None  # the job that plans (an apply's own claims are not "in use")
    targets: set[str] = field(default_factory=set)
    changed: dict[str, str] = field(default_factory=dict)  # R6-I2: uid -> a file found at its path that is not the record's

    def unchecked_roots(self) -> set[int]:
        """Folders not checked since the backup was made (plan §6.7, "Scan first")."""
        return {rid for rid, when in self.last_scan.items() if when is None or when < self.created}


def _utc(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d.replace(tzinfo=UTC) if d.tzinfo is None else d


def _parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _in_trash(path: str) -> bool:
    return f"/{follow.TRASH_DIR}/" in path.replace(os.sep, "/")


def _fingerprint(ctx: _Ctx, path: str, row: MediaFile | None = None) -> str | None:
    """The fingerprint of a file, computed at most once per file (the cache holds it, and a row keeps it). A stored
    fingerprint counts only when its key is the file's stat as it is on disk now (fix pass G, R5-I2; the duplicates
    scan keys the same way)."""
    if path in ctx.fps:
        return ctx.fps[path]
    try:
        key = stat_key(os.lstat(path))
    except OSError:
        key = None
    if row is not None and row.fingerprint and key is not None and row.fingerprint_key == key:
        ctx.fps[path] = row.fingerprint
        return row.fingerprint
    fp = identity.fingerprint(path)
    ctx.fps[path] = fp
    if row is not None and fp and key is not None:
        row.fingerprint, row.fingerprint_key = fp, key
    return fp


def _proves_app_place(ctx: _Ctx, place, path: str, row: MediaFile | None) -> bool:
    """Fix pass I (R7-I1 review, R7-M1): the file at the app's own journal place is the file the app placed when its
    size is the journal's and its fingerprint, computed now, equals the journal's. Size and mtime alone prove nothing
    (another file can carry both). Only a journal row without a fingerprint (written before fix pass G) falls back to
    size and mtime."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode) or place.size is None or st.st_size != place.size:
        return False
    if not place.fingerprint:
        return place.mtime is not None and abs(st.st_mtime - place.mtime) < 1e-3
    return _fingerprint(ctx, path, row) == place.fingerprint


def _proves_record(ctx: _Ctx, rec: dict, path: str, row: MediaFile | None) -> bool:
    """Fix pass H (R6-I2, plan §6.5): the file at `path` is the record's file when its size equals the record's and
    its fingerprint, computed now (or stored for this very stat), equals the record's. An equal mtime proves nothing
    here: a different file can carry the same mtime, and the row's own stat is not the record's."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode) or rec.get("size") is None or st.st_size != rec["size"]:
        return False
    fp = rec.get("fingerprint")
    return bool(fp) and _fingerprint(ctx, path, row) == fp


def _locate(ctx: _Ctx, rec: dict) -> _Found | None:
    """Steps 1 and 2 of plan §6.5 for one record. Never walks; returns None when neither proves it."""
    db = ctx.db
    if ctx.trusted and rec.get("dev") is not None and rec.get("inode") is not None:
        for row in db.scalars(select(MediaFile).where(MediaFile.dev == rec["dev"], MediaFile.inode == rec["inode"],
                                                      MediaFile.gone_at.is_(None))):
            if row.id not in ctx.claimed and _proves_record(ctx, rec, row.path, row):
                return _Found(row.path, row.id)
    row = db.scalar(select(MediaFile).where(MediaFile.uid == rec["uid"]))
    start = db.scalar(select(JournalOp).where(
        JournalOp.uid == rec["uid"], JournalOp.op.in_(follow.STEP_OPS), JournalOp.status.in_(follow.DONE_LIKE))
        .order_by(JournalOp.id).limit(1))
    place = follow.chain(db, start) if start is not None else None
    options: list[tuple[str, int | None, float | None, str | None, MediaFile | None]] = []
    if row is not None and row.gone_at is None:  # the scan merged the row: its path is where the file is
        options.append((row.path, row.size, row.mtime, row.fingerprint, row))
    if place is not None and place.ended is None:
        if not options or place.path != options[0][0]:
            options.append((place.path, place.size, place.mtime, place.fingerprint, None))
    # The app's own journal place proves the file it placed (a compress swap changes the bytes, §6.5); the row's stat
    # after a scan proves nothing (R6-I2), so the row is proven by the record's size and fingerprint only.
    app_place = place.path if place is not None and place.ended is None else None
    for path, size, mtime, fp, owner in options:
        fid = db.scalar(select(MediaFile.id).where(MediaFile.path == path)) or (row.id if row is not None else None)
        if _in_trash(path):
            if follow.proves(follow.Place(path, size, mtime, fp), path) == "ok":
                return _Found(path, fid, trash=True)
            continue
        if _proves_record(ctx, rec, path, owner) or (
                path == app_place and _proves_app_place(ctx, place, path, owner)):
            return _Found(path, fid)
        if _is_file(path):  # R6-I2: a file is at the recognised path, and it is not the record's
            ctx.changed.setdefault(rec["uid"], path)
    return None


def _is_file(path: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def _nearest(path: str) -> str:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return str(p)


def _device(path: str) -> int | None:
    try:
        return os.lstat(path).st_dev
    except OSError:
        return None


def _refusal(ctx: _Ctx, place: str, target: str) -> tuple[str, str] | None:
    """The check of plan §6.7 before a move: locks, jobs, the target and the filesystem."""
    if is_locked(place, ctx.db) is not None or is_locked(target, ctx.db) is not None:
        return "refused_locked", LOCKED
    busy = runner.claimed_by(place, ctx.job_id)
    if busy:
        return "refused_busy", BUSY.format(title=busy)
    if not libraries.is_allowed(Path(target), ctx.allowed):  # resolved: a symlinked folder is followed (P4-I1)
        return "refused_target", OUTSIDE
    if target in ctx.targets:
        return "refused_target", SAME_TARGET.format(target=target)
    if os.path.lexists(target):
        return "refused_target", TARGET.format(target=target)
    if _device(place) != _device(_nearest(target)):
        return "refused_fs", CROSS
    return None


def _label(m: dict | None) -> str:
    if not m:
        return "no match"
    return str(m.get("title") or (m.get("external_ids") or {}).get(m.get("source")) or m.get("source"))


def _decide(ctx: _Ctx, rec: dict, target: str, found: _Found, note: str | None = None) -> Item:
    """The record's outcome once its file is found: refused, moved, its match put back, or already there."""
    db = ctx.db
    base = dict(kind="record", path=found.path, fid=found.fid, uid=rec["uid"], size=rec["size"])
    if found.trash:
        return Item(outcome="in_quarantine", words=IN_QUARANTINE, **base)
    st = os.lstat(found.path)
    base.update(mtime=st.st_mtime)
    moving = found.path != target
    if moving:
        refused = _refusal(ctx, found.path, target)
        if refused is not None:
            return Item(outcome=refused[0], words=refused[1], **base)
    want = rec.get("match")
    now = R.match_now(db, found.fid) if found.fid is not None else None
    match_change = want is not None and found.fid is not None and R.match_key(now) != R.match_key(want)
    words = []
    if moving:
        outcome = "move"
        words.append(f"Will be moved: {found.path} → {target}")
    elif match_change:
        outcome = "match"
    else:
        outcome = "already"
    if match_change:
        words.append(f"Match will be put back: {_label(now)} → {_label(want)}")
    if not words:
        words.append("Already as in the backup.")
    if note and outcome in ("move", "already"):
        words.append(note)
    item = Item(outcome=outcome, words=" ".join(words), **base)
    if moving:
        item.move_to = target
        ctx.targets.add(target)
    if match_change:
        item.match_new = want
    return item


def _not_found(ctx: _Ctx, rec: dict, root: LibraryRoot) -> Item:
    """The file where the backup had it, under this install's folder (an absolute path, as the other items)."""
    where = str(Path(root.path) / rec["rel"])
    if root.id in ctx.unchecked_roots():
        return Item(kind="record", outcome="unchecked", words=UNCHECKED, path=where, uid=rec["uid"],
                    size=rec["size"], root_id=root.id)
    return Item(kind="record", outcome="not_found", words=NOT_FOUND, path=where, uid=rec["uid"],
                size=rec["size"], root_id=root.id)


def _map_roots(header_roots: list[dict], roots: list[LibraryRoot], folder_map: dict) -> tuple[dict, list[dict]]:
    """Each backup root → this install's LibraryRoot, None (left out), or ASK (a question, §6.6)."""
    by_id = {r.id: r for r in roots}
    same = {(r.category, os.path.normpath(r.path)): r for r in roots}
    mapping: dict[str, Any] = {}
    questions: list[dict] = []
    for hr in header_roots:
        path, cat = hr["path"], hr["category"]
        if path in folder_map:
            answer = folder_map[path]
            if answer is None:
                mapping[path] = None
                continue
            r = by_id.get(answer) if type(answer) is int else None
            if r is not None and r.category == cat:
                mapping[path] = r
                continue
        elif (cat, os.path.normpath(path)) in same:
            mapping[path] = same[(cat, os.path.normpath(path))]
            continue
        mapping[path] = ASK
        options = [{"id": r.id, "path": r.path} for r in roots if r.category == cat]
        questions.append({
            "backup_path": path, "category": cat, "options": options, "leave_out": "Leave these files out",
            "question": f"The backup's {LABEL[cat]} folder {path} is not one of your folders. Use which folder?",
        })
    return mapping, questions


def _sections(db: Session, backup: F.Backup, mapping: dict, roots_in: list[dict]) -> list[dict]:
    """The rules that differ from the ones in force, and the library flags (plan §6.6, C8)."""
    back = {r["key"]: r["value"] for r in backup.rules}
    out: list[dict] = []

    def add(key: str, label: str, now: Any, new: Any, note: str | None = None) -> None:
        out.append({"key": key, "label": label, "now": now, "backup": new, "note": note, "ticked": True})

    for key, label in (("naming", "Naming pattern"), ("routing_rules", "Routing rules"),
                       ("files_prefs", "Files: columns and filters")):
        if key in back:
            now = R.current(db, key)
            if R.dumps(now) != R.dumps(back[key]):
                add(key, label, now, back[key], NAMING_NOTE if key == "naming" else None)
    if R.FOLDER_LOCKS in back:
        now = R.folder_lock_paths(db)
        new = sorted(back[R.FOLDER_LOCKS])
        if now != new:
            add(R.FOLDER_LOCKS, "Folder locks", now, new)
    for hr in roots_in:
        local = mapping.get(hr["path"])
        if not isinstance(local, LibraryRoot):
            continue
        for flag in R.ROOT_FLAGS:
            now, new = bool(getattr(local, flag)), bool(hr[flag])
            if now != new:
                add(R.root_key(local.id, flag), f"{LABEL[local.category]} folder {local.path}: "
                    f"{R.ROOT_FLAG_LABELS[flag]}", now, new)
    return out


def _resolve_pending(ctx: _Ctx, pend: list[_Pend], choices: dict) -> tuple[dict[int, Any], dict[int, list[_Found]], set[int]]:
    """Step 3 of plan §6.5 for the records still unproven: by (size, fingerprint). Returns the found
    file for each record, and the candidate lists of the ambiguous groups."""
    db = ctx.db
    found: dict[int, _Found] = {}
    ambiguous: dict[int, list[_Found]] = {}
    paired: set[int] = set()
    sizes = {p.rec["size"] for p in pend if p.rec["fingerprint"] is not None}
    if not sizes:
        return found, ambiguous, paired
    groups: dict[tuple, list[MediaFile]] = {}
    for row in db.scalars(select(MediaFile).where(MediaFile.gone_at.is_(None), MediaFile.size.in_(sizes),
                                                  MediaFile.role.in_(("video", "sidecar")))):
        if row.id in ctx.claimed or _in_trash(row.path) or not libraries.is_allowed(Path(row.path), ctx.allowed):
            continue
        if not os.path.lexists(row.path):
            continue
        fp = _fingerprint(ctx, row.path, row)
        if fp is not None:
            groups.setdefault((row.size, fp, row.role), []).append(row)
    by_key: dict[tuple, list[_Pend]] = {}
    for p in pend:
        if p.rec["fingerprint"] is None:
            continue
        by_key.setdefault((p.rec["size"], p.rec["fingerprint"], ROLE_OF[p.rec["parent_uid"] is not None]),
                          []).append(p)
    for key, recs in by_key.items():
        cands = sorted(groups.get(key, []), key=lambda r: r.path)
        if not cands:
            continue
        if len(cands) == len(recs):
            for n, row in _pair(recs, cands).items():
                found[n] = _Found(row.path, row.id)
                if len(recs) > 1:
                    paired.add(n)
            continue
        picks = {p.rec["uid"]: choices[p.rec["uid"]] for p in recs if p.rec["uid"] in choices}
        ids = [v for v in picks.values() if v is not None]
        if len(picks) == len(recs) and all(v in {c.id for c in cands} for v in ids) and len(set(ids)) == len(ids):
            by_id = {c.id: c for c in cands}
            for p in recs:
                v = picks[p.rec["uid"]]
                if v is not None:
                    found[p.n] = _Found(by_id[v].path, v)
                else:
                    found[p.n] = None  # left out by the user
            continue
        for p in recs:
            ambiguous[p.n] = [_Found(c.path, c.id) for c in cands]
    return found, ambiguous, paired


def _pair(recs: list[_Pend], cands: list[MediaFile]) -> dict[int, MediaFile]:
    """Equal numbers: a candidate already at a record's target takes that record; the rest pair in path order."""
    out: dict[int, MediaFile] = {}
    used: set[int] = set()
    for p in recs:
        for c in cands:
            if c.id not in used and c.path == p.target:
                out[p.n] = c
                used.add(c.id)
                break
    rest_recs = sorted((p for p in recs if p.n not in out), key=lambda p: p.target)
    rest_cands = [c for c in cands if c.id not in used]
    for p, c in zip(rest_recs, rest_cands):
        out[p.n] = c
    return out


def _not_in_backup(ctx: _Ctx, roots: list[LibraryRoot], claimed: set[int]) -> list[Item]:
    out: list[Item] = []
    for row in ctx.db.scalars(select(MediaFile).where(MediaFile.gone_at.is_(None),
                                                      MediaFile.role.in_(("video", "sidecar"))).order_by(MediaFile.path)):
        if row.id in claimed or _in_trash(row.path):
            continue
        if any(row.path.startswith(r.path.rstrip("/") + "/") for r in roots):
            out.append(Item(kind="orphan", outcome="not_in_backup", words=NOT_IN_BACKUP, path=row.path,
                            fid=row.id, size=row.size, mtime=row.mtime, uid=row.uid))
    return out


def _lock_item(ctx: _Ctx, rec: dict, item: Item) -> Item | None:
    """A file lock the backup and this install disagree on (its own lock only; an inherited lock comes
    from its folder's rule)."""
    if item.fid is None or item.outcome not in ("already", "move", "match"):
        return None
    if rec["locked"] and rec["locked_by"] is not None:
        return None
    want = bool(rec["locked"])
    here = R.lock_held(ctx.db, item.path, folder=False)
    if want == here:
        return None
    path = item.move_to or item.path
    name = os.path.basename(path)
    words = f"Locked in the backup: {name}" if want else f"Unlocked, as in the backup: {name}"
    return Item(kind="lock", outcome=None, words=words, path=path, fid=item.fid, uid=item.uid,
                size=item.size, lock={"folder": False, "locked": want})


def _rule_item(s: dict) -> Item:
    if s["key"] == R.FOLDER_LOCKS:
        words = f"Folder locks: {len(s['backup'])} in the backup, {len(s['now'])} now"
    else:
        words = f"{s['label']}: {R.dumps(s['now'])} → {R.dumps(s['backup'])}"
    return Item(kind="rule", outcome=None, words=words, path=s["key"],
                rule={"key": s["key"], "now": s["now"], "new": s["backup"]})


def build(db: Session, backup: F.Backup, *, file_sha: str, rules: list[str] | None = None,
          folder_map: dict | None = None, choices: dict | None = None,
          checkpoint: Callable[[], None] | None = None, job_id: int | None = None) -> Plan:
    """The whole plan. Changes no file and no setting (fingerprints of rows are stored)."""
    folder_map = dict(folder_map or {})
    choices = dict(choices or {})
    roots = libraries.roots(db)
    mapping, questions = _map_roots(backup.header["roots"], roots, folder_map)
    sections = _sections(db, backup, mapping, backup.header["roots"])
    ticked = {s["key"] for s in sections} if rules is None else set(rules)
    for s in sections:
        s["ticked"] = s["key"] in ticked
    install = get_setting(db, "install_id")
    last_scan = {}
    for r in roots:
        when = db.scalar(select(WatchRule.last_scan_at).where(WatchRule.library_id == r.id)
                         .order_by(WatchRule.id).limit(1))
        last_scan[r.id] = _utc(when)
    ctx = _Ctx(db=db, trusted=bool(install) and install == backup.header["install_id"],
               created=_parse_time(backup.header["created_at"]), allowed=libraries.allowed_roots(db),
               last_scan=last_scan, job_id=job_id)
    seen: set[str] = set()
    for rec in backup.files:
        if rec["uid"] in seen:
            raise F.BackupRefused(F.INCOMPLETE, "a uid appears twice")
        seen.add(rec["uid"])

    outcomes: dict[int, Item] = {}
    pending: list[_Pend] = []
    waiting = left_out = 0
    for n, rec in enumerate(backup.files):
        if checkpoint is not None and n % 200 == 0:
            checkpoint()
        m = mapping[rec["root"]]
        if m is ASK:
            waiting += 1
            continue
        if m is None:
            left_out += 1
            continue
        target = F.rebuild_path(m.path, rec["rel"])
        found = _locate(ctx, rec)
        if found is not None:
            if found.fid is not None:
                ctx.claimed.add(found.fid)
            outcomes[n] = _decide(ctx, rec, target, found)
        else:
            pending.append(_Pend(n, rec, m, target))
    found, ambiguous, paired = _resolve_pending(ctx, pending, choices)
    for p in pending:
        if p.n in found:
            f = found[p.n]
            if f is None:
                left_out += 1
                continue
            if f.fid is not None:
                ctx.claimed.add(f.fid)
            outcomes[p.n] = _decide(ctx, p.rec, p.target, f, ANY_PAIR if p.n in paired else None)
        elif p.n in ambiguous:
            cands = ", ".join(c.path for c in ambiguous[p.n])
            outcomes[p.n] = Item(kind="record", outcome="ambiguous", words=AMBIGUOUS.format(list=cands),
                                 path=p.rec["rel"], uid=p.rec["uid"], size=p.rec["size"],
                                 candidates=[{"id": c.fid, "path": c.path} for c in ambiguous[p.n]])
            for c in ambiguous[p.n]:
                if c.fid is not None:
                    ctx.claimed.add(c.fid)  # the candidates are not "in no backup" either
        elif p.rec["uid"] in ctx.changed:  # R6-I2: listed with words, and never moved
            changed_path = ctx.changed[p.rec["uid"]]
            if is_locked(changed_path, ctx.db) is not None:  # the lock check comes first (fix H, R6-I2 order)
                outcomes[p.n] = Item(kind="record", outcome="refused_locked", words=LOCKED,
                                     path=changed_path, uid=p.rec["uid"], size=p.rec["size"], root_id=p.root.id)
            else:
                outcomes[p.n] = Item(kind="record", outcome="refused_changed",
                                     words=CHANGED if p.rec.get("fingerprint") else NO_FINGERPRINT,
                                     path=changed_path, uid=p.rec["uid"], size=p.rec["size"],
                                     root_id=p.root.id)
        else:
            outcomes[p.n] = _not_found(ctx, p.rec, p.root)
    items: list[Item] = [_rule_item(s) for s in sections if s["ticked"]]
    rec_items: list[Item] = []
    # A sidecar is planned only as a follower of its video's move (§6.5, P4-I4): every video comes
    # before every sidecar, so a sidecar's video is planned (and run) first.
    order = sorted(outcomes, key=lambda n: (backup.files[n].get("parent_uid") is not None, n))
    by_uid = {backup.files[n]["uid"]: outcomes[n].outcome for n in outcomes}
    for n in order:
        it = outcomes[n]
        rec = backup.files[n]
        if rec.get("parent_uid") is not None:
            parent = by_uid.get(rec["parent_uid"])
            if parent not in ("move", "already"):  # the video is refused, not found, or left out
                # R2-M1: the sidecar keeps its line and its words; a planned move becomes a refusal
                if it.outcome == "move":
                    it.outcome = "refused_target"
                    it.words = VIDEO_NOT_PLACED
                rec_items.append(it)
                continue
            if parent == "move" and it.outcome == "move":
                it.follows = rec["parent_uid"]
        rec_items.append(it)
        if it.outcome in ("already", "move", "match") and it.fid is not None:
            li = _lock_item(ctx, rec, it)
            if li is not None:
                rec_items.append(li)
    local = {m.id: m for m in mapping.values() if isinstance(m, LibraryRoot)}
    orphans = _not_in_backup(ctx, list(local.values()), ctx.claimed)
    items += rec_items + orphans
    for seq, it in enumerate(items):
        it.seq = seq
        it.token = _h(it.hash_fields())
    counts = {k: 0 for k in OUTCOMES}
    for it in items:
        if it.outcome in counts:
            counts[it.outcome] += 1
    stale_roots = {it.root_id for it in items if it.outcome == "unchecked"}
    scan = [{"root_id": r.id, "path": r.path} for r in roots if r.id in stale_roots]
    plan_token = _h([it.token for it in items])
    token_in = inputs_token(file_sha, sorted(ticked), folder_map, choices)
    return Plan(items=items, sections=sections, questions=questions, counts=counts, waiting=waiting,
                left_out=left_out, scan=scan, inputs_token=token_in, plan_token=plan_token, file_sha=file_sha)


# --- the job ----------------------------------------------------------------------------------------


def step_list(items: list[Item]) -> list[list]:
    """The steps of a plan in apply order (plan §6.8): [phase, seq]. Fixed at the preview, so a step the
    rebuild now refuses is still checked against its token and reported as stale."""
    out: list[list] = []
    out += [["rule", it.seq] for it in items if it.kind == "rule"]
    out += [["move", it.seq] for it in items if it.kind == "record" and it.move_to]
    out += [["match", it.seq] for it in items if it.kind == "record" and it.match_new is not None]
    out += [["lock", it.seq] for it in items if it.kind == "lock"]
    return out


def plan_result(plan: Plan, job_id: int, file_name: str, backup: F.Backup, upload_job: int,
                pages: dict[str, list[dict]]) -> dict:
    return {
        "preview_token": f"{plan.inputs_token}.{plan.plan_token}", "steps": step_list(plan.items),
        "inputs_token": plan.inputs_token, "plan_token": plan.plan_token,
        "file": file_name, "upload_job": upload_job, "created_at": backup.header["created_at"],
        "files": backup.header["counts"]["files"], "rules_in_backup": backup.header["counts"]["rules"],
        "counts": {**plan.counts, "left_out": plan.left_out, "waiting": plan.waiting,
                   "items": len(plan.items), "rules": sum(1 for s in plan.sections if s["ticked"])},
        "sections": plan.sections, "questions": plan.questions, "scan": plan.scan,
        "pages": pages, "job": job_id,
    }


def write_items(db: Session, job_id: int, plan: Plan) -> dict[str, list[dict]]:
    """The plan's items as job items (outcome, words, step token), and the first page of each outcome."""
    pages: dict[str, list[dict]] = {k: [] for k in OUTCOMES}
    total_bytes = 0
    for it in plan.items:
        total_bytes += int(it.size or 0)
        db.add(JobItem(job_id=job_id, seq=it.seq, media_file_id=it.fid, path=it.path, size=int(it.size or 0),
                       state="done", reason=it.words, outcome=it.outcome, step_token=it.token, bytes_done=0))
        if it.outcome in pages and len(pages[it.outcome]) < PAGE:
            pages[it.outcome].append({"seq": it.seq, "path": it.path, "outcome": it.outcome, "words": it.words,
                                      "media_file_id": it.fid, "move_to": it.move_to,
                                      "uid": it.uid, "candidates": it.candidates})
    db.flush()
    db.execute(update(Job).where(Job.id == job_id).values(
        total_items=len(plan.items), done_items=len(plan.items), total_bytes=total_bytes,
        done_bytes=total_bytes, total_known=True, updated_at=datetime.now(UTC)))
    return pages


def _body(ctx, *, upload_tmp: Path | None, source: int | None, rules: list[str] | None,
          folder_map: dict | None, choices: dict | None) -> dict:
    """The plan job's body. A first plan takes the upload and keeps it; a re-plan reads the kept upload."""
    job_id = ctx.job_id
    if source is None:
        final = upload_path(job_id)
        final.parent.mkdir(parents=True, exist_ok=True)
        os.replace(upload_tmp, final)
    else:
        final = upload_path(source)
        if not final.is_file():
            raise PreviewGone()
    keep = source is not None
    try:
        backup = F.read_backup(final)
        ctx.phase("planning")
        sha = file_sha256(final)
        with new_session() as db:
            plan = build(db, backup, file_sha=sha, rules=rules, folder_map=folder_map, choices=choices,
                         checkpoint=ctx.checkpoint, job_id=job_id)
            pages = write_items(db, job_id, plan)
            db.commit()
        result = plan_result(plan, job_id, final.name, backup, source or job_id, pages)
        ctx.set_result(result)
        return result
    except BaseException:
        if not keep:  # a refused, stopped or failed first plan keeps nothing
            discard_upload(final)
        raise


def start_upload(upload_tmp: Path, who: str = "you") -> dict:
    """Start the plan of an uploaded backup (its file is moved into place by the job)."""
    sweep_old()
    return runner.start(KIND, TITLE, who=who, items=None, params={},
                        run=lambda ctx: _body(ctx, upload_tmp=upload_tmp, source=None, rules=None,
                                              folder_map=None, choices=None))


def start_replan(source: int, *, rules: list[str] | None, folder_map: dict | None, choices: dict | None,
                 who: str = "you") -> dict:
    """Re-plan from the upload kept for `source` (a choice made in the preview). Its result holds the new token."""
    if not upload_exists(source):
        raise PreviewGone()
    params = {"source": source, "rules": rules, "folder_map": folder_map, "choices": choices}
    return runner.start(KIND, TITLE, who=who, items=None, params=params,
                        run=lambda ctx: _body(ctx, upload_tmp=None, source=source, rules=rules,
                                              folder_map=folder_map, choices=choices))


def find_preview(db: Session, plan_job_id: int, token: str) -> Job | None:
    """The finished plan (the first plan of the upload, or a re-plan from it) whose result holds this token."""
    for job in db.scalars(select(Job).where(Job.kind == KIND, Job.status == "done").order_by(Job.id.desc())):
        result = json.loads(job.result or "{}")
        if result.get("preview_token") == token and result.get("upload_job") == plan_job_id:
            return job
    return None
