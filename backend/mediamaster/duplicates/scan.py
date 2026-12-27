"""Duplicate scan (SPEC §8.1, §8.2). A scan only writes duplicate rows (and caches
fingerprints / probe results on the file rows); it never deletes anything.

Exact: size bucket → fingerprint (size + first and last 1 MiB) → full hash only for
fingerprint collisions. Identity: same movie (id, edition, part) or episode (series, season,
episodes), with identities unified through shared external IDs.

Not duplicates: hard links to one inode (one copy is shown; the others are "linked, no extra
space"), a symlink and its target, parts of a multi-part movie, different editions (unless
`duplicate_editions` is on), samples / trailers / extras.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.orm import Session

from mediamaster.duplicates.hashing import fingerprint, full_hash, stat_key
from mediamaster.duplicates.rank import rank, specs_for
from mediamaster.models import (
    DuplicateException,
    DuplicateGroup,
    DuplicateMember,
    Identity,
    LibraryRoot,
    Match,
    MediaFile,
    ParsedNameRow,
    WatchRule,
    utcnow,
)
from mediamaster.pipeline.media_types import media_kind
from mediamaster.settings_store import get_setting

log = logging.getLogger(__name__)

LIVE = ("open", "approved", "stale")


@dataclass
class Cand:
    m: MediaFile
    path: str
    st: os.stat_result  # of the real file (a symlink's target)
    link_target: str | None
    parsed: dict
    key: str | None = None  # identity key
    label: str | None = None
    category: str | None = None
    kind: str = "video"  # video | audio | image: what the file is, from its extension
    fp: str | None = None
    full: str | None = None
    linked: list[str] = field(default_factory=list)  # other hard links to the same inode


def _scopes(db: Session, staging: bool) -> list[Path]:
    out = [Path(r.path).resolve() for r in db.scalars(select(LibraryRoot))]
    if staging:
        out += [Path(p).resolve() for p in db.scalars(
            select(WatchRule.path).where(WatchRule.library_id.is_(None)))]
    return out


def _in(path: str, scopes: list[Path]) -> bool:
    from mediamaster.dataset_safety import protected

    p = Path(path)
    return not protected(p) and any(p == s or p.is_relative_to(s) for s in scopes)


class _UF:
    def __init__(self) -> None:
        self.p: dict = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb, key=str)] = min(ra, rb, key=str)


def _identity_clusters(db: Session, ids: set[int]) -> dict[int, str]:
    """Identities that share any external ID are one title (tmdb:603 = imdb:tt0133093)."""
    if not ids:
        return {}
    uf = _UF()
    rows = list(db.scalars(select(Identity).where(Identity.id.in_(ids))))
    for i in rows:
        own = f"id:{i.source}:{i.ext_id}"
        uf.find(own)
        try:
            ext = json.loads(i.external_ids or "{}")
        except ValueError:
            ext = {}
        for k, v in ext.items():
            if v:
                uf.union(own, f"ext:{i.kind}:{str(k).lower()}:{v}")
    return {i.id: uf.find(f"id:{i.source}:{i.ext_id}") for i in rows}


def _label(ident: Identity | None, match: Match | None, parsed: dict, path: str) -> str:
    if ident is None:
        return Path(path).name
    if ident.kind == "movie":
        return f"{ident.title} ({ident.year})" if ident.year else ident.title
    eps = json.loads(match.episodes or "[]") if match else []
    se = ""
    if match and match.season is not None and eps:
        se = f" · S{match.season:02d}E" + "-E".join(f"{e:02d}" for e in eps)
    return f"{ident.title}{se}"


def _sidecar_names(path: str) -> list[str]:
    p = Path(path)
    try:
        return [e.name for e in os.scandir(p.parent)
                if e.name != p.name and e.name.startswith(p.stem + ".")]
    except OSError:
        return []


def scan(db: Session, *, file_ids: list[int] | None = None, probe=None, ctx=None) -> dict:
    """Full scan of the library roots (optionally staging), or an incremental scan around
    `file_ids` (SPEC §8.2: whenever applying hits an existing destination). `ctx` is the job
    context of the scan (plan §3.8): a checkpoint before each file, each hash block and each group."""
    tick = (lambda: ctx.checkpoint()) if ctx is not None else None
    if ctx is not None:
        ctx.phase("hashing")
    staging = bool(get_setting(db, "duplicate_scan_staging"))
    editions = bool(get_setting(db, "duplicate_editions"))
    scopes = _scopes(db, staging)
    incremental = file_ids is not None

    q = (select(MediaFile, ParsedNameRow.data, Match, Identity)
         .outerjoin(ParsedNameRow, ParsedNameRow.media_file_id == MediaFile.id)
         .outerjoin(Match, Match.media_file_id == MediaFile.id)
         .outerjoin(Identity, Identity.id == Match.identity_id)
         .where(MediaFile.gone_at.is_(None),
                or_(MediaFile.role == "video",
                    # Music and photos of their own (SPEC §8.1): a standalone file, never a
                    # film's artwork or subtitle, which belong to the video they sit beside.
                    and_(MediaFile.role.in_(("other", "sidecar", "extra")),
                         MediaFile.parent_id.is_(None)))))
    rows = list(db.execute(q))
    wanted: set[int] | None = None
    if incremental:
        want_ids = {m.identity_id for _f, _d, m, _i in rows if m is not None and _f.id in set(file_ids)}
        wanted = {f.id for f, _d, m, _i in rows
                  if f.id in set(file_ids) or (m is not None and m.identity_id in want_ids)}

    clusters = _identity_clusters(db, {m.identity_id for _f, _d, m, _i in rows if m is not None})
    by_inode: dict[tuple[int, int], Cand] = {}
    stats = {"files": 0, "fingerprinted": 0, "hashed": 0, "linked": 0}
    for f, pdata, match, ident in rows:
        if tick is not None:
            tick()
        if wanted is not None and f.id not in wanted:
            continue
        if not (_in(f.path, scopes) or (incremental and f.id in set(file_ids))):
            continue
        parsed = json.loads(pdata) if pdata else {}
        if parsed.get("is_extra"):
            continue
        kind = media_kind(f.path) or ("video" if f.role == "video" else None)
        if kind is None:
            continue  # a loose file that is neither music, a photo nor a video
        try:
            link = os.readlink(f.path) if os.path.islink(f.path) else None
            st = os.stat(f.path)
        except OSError:
            continue  # gone or a broken link: the next discovery scan marks it
        if st.st_size <= 0:
            continue
        c = Cand(f, f.path, st, link, parsed, kind=kind)
        # Only films and episodes have an identity; music and photos are matched on content.
        if match is not None and ident is not None and kind == "video":
            cl = clusters.get(ident.id)
            if ident.kind == "movie":
                from .movie_guard import conflicts
                ed = (parsed.get("edition") or "").lower() if not editions else ""
                if not conflicts(parsed, ident):
                    c.key = f"movie|{cl}|{ed}|{parsed.get('part') or ''}"
            else:
                eps = json.loads(match.episodes or "[]")
                if eps:
                    c.key = f"episode|{cl}|{match.season}|{','.join(str(e) for e in eps)}"
            c.label = _label(ident, match, parsed, f.path)
            c.category = ident.category
        else:
            c.category = f.category
        stats["files"] += 1
        ino = (st.st_dev, st.st_ino)
        prev = by_inode.get(ino)
        if prev is None:
            by_inode[ino] = c
            continue
        # One inode, several names: a hard link, or a symlink and its target. Not duplicates.
        stats["linked"] += 1
        keep, other = (prev, c)
        if prev.link_target is not None and c.link_target is None:
            keep, other = c, prev  # the real file represents the inode, not the link
        elif (prev.link_target is None) == (c.link_target is None) and c.path < prev.path:
            keep, other = c, prev
        keep.linked.append(other.path)
        keep.key = keep.key or other.key
        keep.label = keep.label or other.label
        by_inode[ino] = keep

    cands = list(by_inode.values())
    if incremental:
        # Only the copies of the same item as the new second copies (identity keys).
        fids = set(file_ids)
        keys = {c.key for c in cands if c.key and c.m.id in fids}
        cands = [c for c in cands if c.key in keys]
    uf = _UF()
    # Exact: size → fingerprint → full hash (full scans only).
    by_size: dict[int, list[Cand]] = {}
    for c in ([] if incremental else cands):
        by_size.setdefault(c.st.st_size, []).append(c)
    for group in by_size.values():
        if len(group) < 2:
            continue
        by_fp: dict[str, list[Cand]] = {}
        for c in group:
            c.fp = _fingerprint(c, stats)
            if c.fp:
                by_fp.setdefault(c.fp, []).append(c)
        for same in by_fp.values():
            if len(same) < 2:
                continue
            by_full: dict[str, list[Cand]] = {}
            for c in same:
                c.full = _full(c, stats, tick)
                if c.full:
                    by_full.setdefault(c.full, []).append(c)
            for exact in by_full.values():
                for c in exact[1:]:
                    uf.union(("f", exact[0].m.id), ("f", c.m.id))
    # Identity.
    by_key: dict[str, list[Cand]] = {}
    for c in cands:
        if c.key:
            by_key.setdefault(c.key, []).append(c)
    for same in by_key.values():
        for c in same[1:]:
            uf.union(("f", same[0].m.id), ("f", c.m.id))

    comps: dict = {}
    for c in cands:
        comps.setdefault(uf.find(("f", c.m.id)), []).append(c)
    groups = [sorted(v, key=lambda c: c.path) for v in comps.values() if len(v) > 1]

    seen_groups: set[int] = set()
    made = updated = 0
    cfg = get_setting(db, "duplicate_rank") or {}
    for members in groups:
        if tick is not None:
            tick()
        for c in members:  # every member needs a fingerprint for the executor's check
            if c.fp is None:
                c.fp = _fingerprint(c, stats)
        if any(c.fp is None for c in members):
            continue
        keys = sorted(c.key for c in members if c.key)
        fulls = {c.full for c in members}
        kind = "exact" if len(fulls) == 1 and None not in fulls else "identity"
        key = keys[0] if keys else f"hash|{members[0].full}"
        sig = hashlib.sha256("\n".join(sorted(c.path for c in members)).encode()).hexdigest()
        if db.scalar(select(DuplicateException.id).where(DuplicateException.key == key,
                                                         DuplicateException.signature == sig)):
            continue
        g, created = _upsert(db, key, kind, members, sig, cfg, probe)
        seen_groups.add(g.id)
        made += created
        updated += not created
        db.commit()

    stale = 0
    if not incremental:
        for g in db.scalars(select(DuplicateGroup).where(DuplicateGroup.status.in_(LIVE))):
            if g.id not in seen_groups and g.status != "stale":
                g.status, g.reason, g.updated_at = "stale", "These files are no longer duplicates.", utcnow()
                stale += 1
    db.commit()
    out = {"groups": len(seen_groups), "new": made, "updated": updated, "stale": stale, **stats}
    log.info("duplicate scan: %s", out)
    return out


def _fingerprint(c: Cand, stats: dict) -> str | None:
    key = stat_key(c.st)
    if c.m.fingerprint and c.m.fingerprint_key == key:
        return c.m.fingerprint
    try:
        fp = fingerprint(c.path)
    except OSError:
        return None
    stats["fingerprinted"] += 1
    c.m.fingerprint, c.m.fingerprint_key, c.m.full_hash = fp, key, None
    return fp


def _full(c: Cand, stats: dict, tick=None) -> str | None:
    if c.m.full_hash and c.m.fingerprint_key == stat_key(c.st):
        return c.m.full_hash
    try:
        h = full_hash(c.path, tick)
    except OSError:
        return None
    stats["hashed"] += 1
    c.m.full_hash = h
    return h


def _probe_info(c: Cand, probe) -> dict:
    from mediamaster import media

    key = media.probe_key(c.st)
    if c.m.media_info and c.m.probe_key == key:
        try:
            cached = json.loads(c.m.media_info)
            if c.kind != "video" or "track_roles" in cached:
                return cached
        except ValueError:
            pass
    info = (probe or media.probe_sync)(c.path)
    if not info.get("error") or "not installed" not in str(info.get("error")):
        c.m.media_info, c.m.probe_key = json.dumps(info), key
    return info


def _upsert(db: Session, key: str, kind: str, members: list[Cand], sig: str, cfg: dict,
            probe) -> tuple[DuplicateGroup, bool]:
    ids = {c.m.id for c in members}
    g = db.scalar(select(DuplicateGroup).where(DuplicateGroup.key == key,
                                               DuplicateGroup.status.in_(LIVE))
                  .order_by(DuplicateGroup.id.desc()))
    created = g is None
    if g is not None:
        old = {m.media_file_id: m for m in db.scalars(
            select(DuplicateMember).where(DuplicateMember.group_id == g.id))}
        if g.status == "approved" and set(old) == ids:
            return g, False  # approved: the recorded values stay as approved (§8.5 checks them)
    from . import owner_policy as rules
    details = {}
    specs = []
    for c in members:
        info = _probe_info(c, probe)
        details[c.path] = info
        specs.append(specs_for(c.path, c.st.st_size, info, c.parsed, c.m.first_seen_at,
                               _sidecar_names(c.path), kind=members[0].kind))
    ranked = rank(specs, cfg, kind=members[0].kind)
    by_path = {c.path: c for c in members}
    protected = None
    if members[0].kind == "video":
        best, note = rules.preferred(list(details.values()))
        if best:
            ranked.sort(key=lambda row: details[row[0].path] not in best)
        else:
            protected = note
        first = ranked[0][0].path
        for p in details:
            if rules.has_external(p):
                protected = "Keep external subtitles for review"
            if p != first:
                protected = protected or rules.block(details[first], details[p], kind == "exact")
        if protected or len(best) < len(details):
            ranked = [(s, facts, (protected or note) if i == 0 else 'Kept for review' if protected else note)
                      for i, (s, facts, why) in enumerate(ranked)]
    if created:
        g = DuplicateGroup(key=key, kind=kind, status="open", created_at=utcnow(),
                           label=next((c.label for c in members if c.label), Path(members[0].path).name))
        db.add(g)
        db.flush()
    else:
        if g.status == "approved":
            g.reason = "The files changed since you approved; check and approve again."
        else:
            g.reason = None
        g.status, g.approved_at = "open", None
        db.execute(delete(DuplicateMember).where(DuplicateMember.group_id == g.id))
    keeper_id = g.keeper_id if (g.keeper_by == "user" and g.keeper_id in ids) else None
    if keeper_id is None:
        keeper_id = by_path[ranked[0][0].path].m.id
        g.keeper_by = "rank"
    if members[0].kind == "video" and keeper_id != by_path[ranked[0][0].path].m.id:
        protected = "Manual keeper differs from the current recommendation; review all copies"
    if protected:
        g.reason = protected
    g.keeper_id, g.kind, g.updated_at = keeper_id, kind, utcnow()
    g.category = next((c.category for c in members if c.category), None)
    g.label = next((c.label for c in members if c.label), g.label)
    reclaim = 0
    heights = set()
    for i, (s, facts, why) in enumerate(ranked):
        c = by_path[s.path]
        is_keeper = c.m.id == keeper_id
        if s.height:
            heights.add(s.height)
        notes = list(facts)
        if c.linked:
            notes.append(f"linked, no extra space ({len(c.linked)} other name"
                         f"{'s' if len(c.linked) > 1 else ''})")
        if c.link_target is not None:
            notes.append("a link to another file")
        if not protected and not is_keeper and c.link_target is None and c.st.st_nlink == 1:
            reclaim += c.st.st_size
        db.add(DuplicateMember(
            group_id=g.id, media_file_id=c.m.id, path=c.path, size=c.st.st_size,
            mtime=c.st.st_mtime, dev=c.st.st_dev, inode=c.st.st_ino, fingerprint=c.fp,
            full_hash=c.full, link_target=c.link_target, rank=i + 1,
            specs=json.dumps(s.to_dict() | {"exact": c.full is not None and kind == "exact",
                                            "linked": c.linked}),
            reasons=json.dumps({"facts": notes, "why": why}),
            action="keep" if is_keeper or protected else "delete"))
    g.reclaimable = reclaim
    g.resolution_differs = len(heights) > 1
    return g, created


def start_scan_job(who: str = "you") -> dict:
    """The duplicate scan of the library roots as a reader job (plan §3.8, duplicates_scan). Its
    total is open-ended: the bar counts files as it goes, with no percentage."""
    from mediamaster.activity.runner import runner
    from mediamaster.db import new_session
    from mediamaster.events import bus

    def body(ctx):
        with new_session() as db:
            out = scan(db, ctx=ctx)
        bus.publish("duplicates", {"status": "scanned", **out})
        return out

    return runner.start("duplicates_scan", "Looking for duplicates in your library", who,
                        items=None, run=body, reader_key="all", busy="refuse")


class ScanTimer:
    """One sleeping task: a full duplicate scan every `duplicate_scan_hours` (SPEC §8.2).
    The last run is kept in the setting table so a restart does not rescan early."""

    def __init__(self, session_factory, hours: float) -> None:
        self._sf = session_factory
        self._period = max(hours, 1.0) * 3600
        self._task = None

    def start(self) -> None:
        import asyncio

        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        import asyncio

        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def _run(self) -> None:
        import asyncio
        import time

        from mediamaster.settings_store import set_setting

        while True:
            with self._sf() as db:
                last = float(get_setting(db, "duplicate_scan_last") or 0)
            wait = last + self._period - time.time()
            await asyncio.sleep(max(wait, 600.0))

            def _once() -> None:
                from mediamaster.activity.runner import JobBusy, runner

                with self._sf() as db:
                    set_setting(db, "duplicate_scan_last", time.time())
                    db.commit()
                try:
                    job = start_scan_job(who="automatic")
                except JobBusy:  # a scan of the same roots is running: this period is not needed
                    return
                runner.wait(job["id"])

            try:
                await asyncio.to_thread(_once)
            except Exception:  # noqa: BLE001 - logged; the next period tries again
                log.exception("scheduled duplicate scan failed")
