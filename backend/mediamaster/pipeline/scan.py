"""Scan a watch rule: discover → parse → classify, persisted in batches.

- Work is done once per file, keyed on (device, inode, size, mtime). An
  unchanged file costs one ``stat`` and no database write (SPEC §3.1).
- Release units are pulled from the discovery generator and written in
  transactions of about 500 files.
- Files still being copied (stability window) stay ``discovered`` with a
  reason and are parsed on a later scan.
- Files that disappeared are marked ``gone_at``; their rows are kept.
  Nothing on disk is modified.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable
from typing import Any
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from mediamaster.filemgr.locks import refresh_lock_inode
from mediamaster.filemgr.merge import (
    adoptable_uid,
    copy_back_proof,
    copy_uids_for,
    gone_for_good,
    lock_may_be_copies,
    lock_new_copies,
    merge_moved,
    missing_locked_files,
)
from mediamaster.models import MediaFile, ParsedNameRow, WatchRule, new_uid
from mediamaster.pipeline.classify import DEFAULT_ANIME_THRESHOLD, classify
from mediamaster.pipeline.discover import FileEntry, ReleaseUnit, RuleSpec, WalkSink, walk_rule
from mediamaster.pipeline.media_types import EXTRA_REASON
from mediamaster.pipeline.parse import parse_path

PARSER_VERSION = 1
BATCH_FILES = 500
WAITING_REASON = "waiting for the file to finish copying"


@dataclass
class ScanStats:
    units: int = 0
    files: int = 0
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    classified: int = 0
    waiting: int = 0
    skipped: int = 0
    gone: int = 0
    seconds: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


class ScanBusy(RuntimeError):
    pass


class FolderUnavailable(RuntimeError):
    """fix pass G rule I2: the folder is not there, cannot be listed, or is empty while the library holds files of it.
    The scan does not complete: it marks nothing gone and sets no time."""


class FolderEmpty(FolderUnavailable):
    """fix pass H (R6-I4): the folder is there, can be listed and is empty, while the library holds live rows of it.
    Only a scan the user asks for, with `confirm_empty`, may go on (the timer never confirms). The route answers 409
    `needs_confirm` with these words."""


def _folder_words(path: Path) -> str:
    return (f"{path} is not there or is empty. If its disk is offline, connect it and scan again. "
            "If you emptied it yourself, scan it again and confirm.")


def _check_folder(db: Session, rule_id: int, path: Path) -> None:
    """Before the walk: the folder must be a directory (a stat, no listing)."""
    if not path.is_dir():
        raise FolderUnavailable(_folder_words(path))


def _check_empty(db: Session, rule_id: int, path: Path, confirm_empty: bool = False) -> None:
    """After a walk that saw no file: a folder that cannot be listed, or is empty while it holds rows, is not scanned
    (the listing is read only in that case, so a normal scan lists the folder once). An empty folder that can be
    listed is scanned when the user confirmed it (fix pass H, R6-I4): its rows are then marked gone."""
    try:
        with os.scandir(path) as entries:
            empty = next(entries, None) is None
    except OSError:
        raise FolderUnavailable(_folder_words(path)) from None
    if empty and db.scalar(select(MediaFile.id).where(MediaFile.watch_rule_id == rule_id,
                                                      MediaFile.gone_at.is_(None)).limit(1)) is not None:
        if not confirm_empty:
            raise FolderEmpty(_folder_words(path))


def empty_question(session_factory: Callable[[], Session], rule_id: int) -> str | None:
    """fix pass H (R6-I4): the words of the 409 `needs_confirm` answer when a scan of this folder would be refused as
    empty, else None. It lists the one folder (no library is walked) and only when that folder is empty."""
    with session_factory() as db:
        rule = db.get(WatchRule, rule_id)
        if rule is None or not os.path.isdir(rule.path):
            return None
        try:
            with os.scandir(rule.path) as entries:
                if next(entries, None) is not None:
                    return None
        except OSError:
            return None
        has_rows = db.scalar(select(MediaFile.id).where(MediaFile.watch_rule_id == rule_id,
                                                        MediaFile.gone_at.is_(None)).limit(1)) is not None
        return _folder_words(Path(rule.path)) if has_rows else None

_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def _rule_lock(rule_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(rule_id, threading.Lock())


def is_scanning(rule_id: int) -> bool:
    return _rule_lock(rule_id).locked()


def library_category(db: Session, rule: WatchRule) -> str | None:
    """The category of the library folder a watch rule scans in place (Anime, TV, Movies), else None."""
    from mediamaster.models import LibraryRoot

    if rule.library_id is None:
        return None
    root = db.get(LibraryRoot, rule.library_id)
    return root.category if root is not None else None


def rule_spec(rule: WatchRule) -> RuleSpec:
    return RuleSpec(
        path=Path(rule.path),
        recursive=rule.recursive,
        include_extensions=frozenset(e.lower() for e in json.loads(rule.include_extensions)),
        ignore_patterns=tuple(json.loads(rule.ignore_patterns)),
        min_size_bytes=rule.min_size_bytes,
        stability_seconds=rule.stability_seconds,
    )


def _now_dt() -> datetime:
    return datetime.now(UTC)


def _apply_stat(row: MediaFile, e: FileEntry) -> None:
    if (row.dev, row.inode, row.size, row.mtime) != (e.dev, e.inode, e.size, e.mtime):
        # fix pass G (R5-I2): a fingerprint is for one stat; once the file's stat changes it is no proof any more
        row.fingerprint = row.full_hash = row.fingerprint_key = None
    row.dev, row.inode, row.size, row.mtime = e.dev, e.inode, e.size, e.mtime


def _same_key(row: MediaFile, e: FileEntry) -> bool:
    return (row.dev, row.inode, row.size, row.mtime) == e.key


class _Batch:
    def __init__(self, db: Session, rule_id: int, hint: str, stats: ScanStats, classify_kw: dict,
                 scan_start: datetime | None = None) -> None:
        self.db, self.rule_id, self.hint, self.stats, self.kw = db, rule_id, hint, stats, classify_kw
        self.units: list[ReleaseUnit] = []
        self.nfiles = 0
        # Phase 10 part 3 (plan §5.1): the rows this scan creates carry this time as first_seen_at.
        self.scan_start = scan_start or _now_dt()
        self.copy_uids: dict[str, str] = {}
        self.arrivals: list[MediaFile] = []  # new, revived or changed at this path
        self.parsed: list[tuple[MediaFile, dict]] = []
        self.missing: list | None = None  # the locked files not at their paths, asked once per scan

    def add(self, u: ReleaseUnit) -> None:
        self.units.append(u)
        self.nfiles += len(u.members)
        if self.nfiles >= BATCH_FILES:
            self.flush()

    def flush(self) -> None:
        if not self.units:
            return
        db, now = self.db, _now_dt()
        paths = [str(m.path) for u in self.units for m in u.members]
        existing: dict[str, MediaFile] = {}
        for i in range(0, len(paths), BATCH_FILES):
            chunk = paths[i : i + BATCH_FILES]
            for row in db.scalars(select(MediaFile).where(MediaFile.path.in_(chunk))):
                existing[row.path] = row
        # plan §5.2: a copy, hard link or symlink made by a sort gives its new file its uid
        self.copy_uids = copy_uids_for(db, [p for p in paths if p not in existing])
        # Read fingerprints before changing any source row in this batch.
        if self.missing is None:
            self.missing = missing_locked_files(db)
        for u in self.units:
            self._unit(u, existing, now)
        if self.parsed:
            # One upsert batch, including previously discovered files. No SELECT per title.
            db.flush()
            stmt = insert(ParsedNameRow)
            fields = ("parser_version", "title", "year", "season", "data")
            db.execute(stmt.on_conflict_do_update(
                index_elements=[ParsedNameRow.media_file_id],
                set_={key: stmt.excluded[key] for key in fields}),
                [dict(media_file_id=row.id, **values) for row, values in self.parsed])
            self.parsed.clear()
        if self.arrivals:
            # Include replaced and revived rows before any planner can see them.
            lock_new_copies(db, self.arrivals, self.missing)
            self.arrivals.clear()
        db.commit()
        db.expunge_all()
        self.units.clear()
        self.nfiles = 0

    def _upsert(self, e: FileEntry, u: ReleaseUnit, existing: dict[str, MediaFile], now) -> tuple[MediaFile, bool]:
        """Return (row, needs_work). needs_work is False for an unchanged, settled file."""
        st = self.stats
        st.files += 1
        row = existing.get(str(e.path))
        kept_fp: tuple[str, str] | None = None  # R6-M1: a fingerprint proven now, kept on the row
        if row is not None and row.gone_at is not None and gone_for_good(self.db, row.uid):
            # The file this row stood for went to quarantine (or was deleted) and is not coming back
            # here: its row keeps its uid, lock and history at a placeholder path, and the new file
            # at this path gets a row of its own (plan §5.1: a removed identity is never taken).
            row.path = f"{row.path}.gone-{row.uid}"
            existing.pop(str(e.path), None)
            row = None
        arriving = row is None or row.gone_at is not None or not _same_key(row, e)
        if row is not None and _same_key(row, e) and row.state != "discovered":
            if arriving:
                self.arrivals.append(row)
            if row.gone_at is not None or row.unit_path != str(u.path) or row.role != e.role:
                row.gone_at = None
                row.unit_path, row.unit_kind, row.role = str(u.path), u.kind, e.role
                row.last_seen_at = now
            st.unchanged += 1
            return row, False
        if row is None:
            uid, revive = adoptable_uid(self.db, str(e.path), self.copy_uids.get(str(e.path)))
            if revive is not None:
                row = revive  # the gone row of that copy's uid comes back at this path
                row.path, row.state = str(e.path), "discovered"
            else:
                row = MediaFile(path=str(e.path), first_seen_at=self.scan_start, state="discovered",
                                uid=uid or new_uid())
                self.db.add(row)
            st.new += 1
        elif not _same_key(row, e):
            st.changed += 1
            if row.size == e.size and abs(row.mtime - e.mtime) < 1e-3 and (row.dev, row.inode) != (e.dev, e.inode):
                # rule L1 (R6-M1): a copy-back of a locked file keeps its lock only when the content is proven
                # now, by the fingerprint the row stored (size and mtime alone never move a lock's inode)
                kept_fp = copy_back_proof(self.db, row, str(e.path))
                if kept_fp is not None:
                    refresh_lock_inode(self.db, str(e.path), e.dev, e.inode)
        if arriving:
            self.arrivals.append(row)
        row.watch_rule_id = self.rule_id
        row.unit_path, row.unit_kind, row.role = str(u.path), u.kind, e.role
        _apply_stat(row, e)
        if kept_fp is not None:
            row.fingerprint, row.fingerprint_key = kept_fp
        row.gone_at = None
        row.last_seen_at = row.updated_at = now
        return row, True

    def _unit(self, u: ReleaseUnit, existing: dict[str, MediaFile], now) -> None:
        st, db = self.stats, self.db
        st.units += 1
        main_row: MediaFile | None = None
        main_work = False
        if u.main is not None:
            main_row, main_work = self._upsert(u.main, u, existing, now)
            if main_work:
                if not u.stable:
                    main_row.state, main_row.state_reason = "discovered", WAITING_REASON
                    st.waiting += 1
                else:
                    self._parse_and_classify(main_row, u)
                    st.classified += 1
            if main_row.id is None and len(u.members) > 1:
                db.flush()  # sidecars need this parent's id
        for m in u.members:
            if u.main is not None and m is u.main:
                continue
            row, work = self._upsert(m, u, existing, now)
            if main_row is not None:
                row.parent_id = main_row.id
                row.parent_uid = main_row.uid  # plan §5.2: a sidecar carries its video's uid
            if work:
                if u.skipped_reason:
                    row.state, row.state_reason = "skipped", u.skipped_reason
                    st.skipped += 1
                else:
                    # Sidecars and extras travel with their video; they are
                    # not parsed or identified on their own.
                    row.state = "discovered"
                    row.state_reason = "attached" if main_row is not None else None

    def _parse_and_classify(self, row: MediaFile, u: ReleaseUnit) -> None:
        assert u.main is not None
        p = parse_path(u.main.path.name, u.folders)
        row.state = "parsed"  # parsed and classified commit together with the batch
        c = classify(p, hint=self.hint, **self.kw)
        row.category, row.classify_rule, row.anime_score = c.category, c.rule, c.anime_score
        if p.is_extra:
            row.state, row.state_reason = "skipped", EXTRA_REASON
        else:
            row.state, row.state_reason = "classified", None
        self.parsed.append((row, dict(parser_version=PARSER_VERSION, title=p.title, year=p.year,
                                      season=p.season, data=json.dumps(p.to_dict(), separators=(",", ":")))))


def scan_rule(
    session_factory: Callable[[], Session],
    rule_id: int,
    *,
    now: float | None = None,
    threshold: int = DEFAULT_ANIME_THRESHOLD,
    title_index: Callable[[str], bool] | None = None,
    ctx: Any = None,
    confirm_empty: bool = False,
) -> ScanStats:
    """Scan one watch rule. Raises ScanBusy if that rule is already scanning. `ctx` (a job context,
    Phase 10) is told how many files the walk has seen and checkpoints between units."""
    lock = _rule_lock(rule_id)
    if not lock.acquire(blocking=False):
        raise ScanBusy(f"watch rule {rule_id} is already scanning")
    t0 = time.monotonic()
    scan_start = _now_dt()  # recorded before the walk (plan §5.1)
    if title_index is None:
        # SPEC §4.3: a hit in the local anime title index is an anime signal (Phase 4).
        from mediamaster.anime.resolve import title_index_check

        title_index = title_index_check(session_factory)
    try:
        with session_factory() as db:
            rule = db.get(WatchRule, rule_id)
            if rule is None:
                raise LookupError(f"watch rule {rule_id} not found")
            spec = rule_spec(rule)
            hint = rule.category_hint
            stats = ScanStats()
            batch = _Batch(db, rule_id, hint, stats, {"threshold": threshold, "title_index": title_index,
                                                      "library": library_category(db, rule)},
                           scan_start)
            seen: set[str] = set()
            sink = WalkSink()  # the walk lists the folder; the figures below reuse what it saw (B-M4)
            _check_folder(db, rule_id, spec.path)  # fix pass G rule I2: nothing is marked gone in a folder that is not there
            for unit in walk_rule(spec, time.time() if now is None else now, sink):
                if ctx is not None:
                    ctx.checkpoint()  # a Pause or Stop takes effect between units (plan §3.4)
                    ctx.seen(stats.files)
                seen.update(str(m.path) for m in unit.members)
                batch.add(unit)
            if not seen:
                _check_empty(db, rule_id, spec.path, confirm_empty)  # rule I2: an empty folder that holds rows is not scanned
            batch.flush()
            stats.gone = _mark_gone(db, rule_id, seen)
            db.commit()
            # fix pass G rule I1: a row this scan created takes the uid, match, history and lock of the one row
            # whose file it is (same inode, same size and mtime, and the same fingerprint when one is stored)
            merge_moved(db, scan_start)
            db.commit()
            # fix pass G rule L2: a locked file that is gone may have a copy in this folder; that copy is locked too
            lock_may_be_copies(db, rule_id)
            db.commit()
            rule = db.get(WatchRule, rule_id)
            if rule is not None:
                # fix pass F: a scan that completes sets both times; one that fails or is stopped sets neither
                rule.last_scan_started_at = scan_start
                rule.last_scan_at = _now_dt()
            db.commit()
            if spec.path.is_dir():
                # Phase 10 (plan §4): the folder's figures are set from what this scan saw.
                from mediamaster import sizes

                sizes.reconcile_folder(db, str(spec.path), sink.files if sink.complete else None)
                db.commit()
            stats.seconds = round(time.monotonic() - t0, 3)
            return stats
    finally:
        lock.release()


def _mark_gone(db: Session, rule_id: int, seen: set[str]) -> int:
    gone = 0
    now = _now_dt()
    last_id = 0
    while True:
        rows = db.scalars(
            select(MediaFile)
            .where(MediaFile.watch_rule_id == rule_id, MediaFile.gone_at.is_(None), MediaFile.id > last_id)
            .order_by(MediaFile.id)
            .limit(BATCH_FILES)
        ).all()
        if not rows:
            break
        for r in rows:
            if r.path not in seen:
                r.gone_at = now
                gone += 1
        last_id = rows[-1].id
        db.commit()
        db.expunge_all()
    return gone
