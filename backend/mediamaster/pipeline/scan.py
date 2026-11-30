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
import threading
import time
from collections.abc import Callable
from typing import Any
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.filemgr.merge import adoptable_uid, copy_uids_for, gone_for_good, merge_moved, merge_weak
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


_locks: dict[int, threading.Lock] = {}
_locks_guard = threading.Lock()


def _rule_lock(rule_id: int) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(rule_id, threading.Lock())


def is_scanning(rule_id: int) -> bool:
    return _rule_lock(rule_id).locked()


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
        for u in self.units:
            self._unit(u, existing, now)
        db.commit()
        db.expunge_all()
        self.units.clear()
        self.nfiles = 0

    def _upsert(self, e: FileEntry, u: ReleaseUnit, existing: dict[str, MediaFile], now) -> tuple[MediaFile, bool]:
        """Return (row, needs_work). needs_work is False for an unchanged, settled file."""
        st = self.stats
        st.files += 1
        row = existing.get(str(e.path))
        if row is not None and row.gone_at is not None and gone_for_good(self.db, row.uid):
            # The file this row stood for went to quarantine (or was deleted) and is not coming back
            # here: its row keeps its uid, lock and history at a placeholder path, and the new file
            # at this path gets a row of its own (plan §5.1: a removed identity is never taken).
            row.path = f"{row.path}.gone-{row.uid}"
            existing.pop(str(e.path), None)
            row = None
        if row is not None and _same_key(row, e) and row.state != "discovered":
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
        row.watch_rule_id = self.rule_id
        row.unit_path, row.unit_kind, row.role = str(u.path), u.kind, e.role
        _apply_stat(row, e)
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
            db.flush()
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
        pn = self.db.get(ParsedNameRow, row.id) if row.id is not None else None
        if pn is None:
            self.db.flush()
            pn = ParsedNameRow(media_file_id=row.id)
            self.db.add(pn)
        pn.parser_version = PARSER_VERSION
        pn.title, pn.year, pn.season = p.title, p.year, p.season
        pn.data = json.dumps(p.to_dict(), separators=(",", ":"))


def scan_rule(
    session_factory: Callable[[], Session],
    rule_id: int,
    *,
    now: float | None = None,
    threshold: int = DEFAULT_ANIME_THRESHOLD,
    title_index: Callable[[str], bool] | None = None,
    ctx: Any = None,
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
            batch = _Batch(db, rule_id, hint, stats, {"threshold": threshold, "title_index": title_index},
                           scan_start)
            seen: set[str] = set()
            sink = WalkSink()  # the walk lists the folder; the figures below reuse what it saw (B-M4)
            if spec.path.is_dir():
                for unit in walk_rule(spec, time.time() if now is None else now, sink):
                    if ctx is not None:
                        ctx.checkpoint()  # a Pause or Stop takes effect between units (plan §3.4)
                        ctx.seen(stats.files)
                    seen.update(str(m.path) for m in unit.members)
                    batch.add(unit)
            batch.flush()
            gone_ids: list[int] = []
            stats.gone = _mark_gone(db, rule_id, seen, gone_ids)
            db.commit()
            # plan §5.1 and fix pass F rule 1A: a file that moved inside one filesystem keeps its row, uid and lock,
            # whichever folder is scanned first (the same inode proves it)
            merge_moved(db, scan_start, gone_ids)
            rule = db.get(WatchRule, rule_id)
            if rule is not None:
                # fix pass F: a scan that completes sets both times; one that fails or is stopped sets neither
                rule.last_scan_started_at = scan_start
                rule.last_scan_at = _now_dt()
            db.commit()
            # fix pass F rule 1B: the same content, once every enabled folder has been scanned since the file went gone
            merge_weak(db)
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


def _mark_gone(db: Session, rule_id: int, seen: set[str], gone_ids: list[int] | None = None) -> int:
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
                if gone_ids is not None:
                    gone_ids.append(r.id)
        last_id = rows[-1].id
        db.commit()
        db.expunge_all()
    return gone
