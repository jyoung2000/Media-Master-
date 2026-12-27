"""Apply plans with a journal, and undo (SPEC §4.6, §13).

Safety: never overwrite (an existing destination is a duplicate pair, not a target); every
write is journaled before it runs; every path is resolved and must sit inside a configured
folder; the only removals are folders a move left empty and, on undo, the link or copy this
app made itself while it is unchanged and the original is still in place. File removal goes
through mediamaster.duplicates.executor (SPEC §13 rule 2). A move across drives is refused:
it would have to delete the original outside the executor.
"""

from __future__ import annotations

import ctypes
import errno
import json
import logging
import os
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster import post, sizes
from mediamaster.duplicates import executor
from mediamaster.history import TRASH_DIR, Change, Step
from mediamaster.filemgr.locks import is_locked
from mediamaster.filemgr.merge import mark_removed_path, revive_path
from mediamaster.models import JournalOp, MediaFile, PlanRow, WatchRule, utcnow
from mediamaster.organize import libraries
from mediamaster.settings_store import get_setting

log = logging.getLogger(__name__)


LOCKED = "Locked: unlock it first."
LOCKED_SINCE = "Locked since the preview, so it was left in place."


class ApplyError(Exception):
    pass


CROSS_DRIVE = ("The destination is on another drive. A move there would have to delete the "
               "original, so it was not done; use hard link or copy, or keep the folders on "
               "one drive.")
NO_SAFE_MOVE = ("This drive cannot move a file without the risk of replacing another one, so "
                "it was not moved; use hard link or copy instead.")
EXISTS = "A file already exists at the destination; nothing was overwritten."
DUP_AT_APPLY = ("A file appeared at the destination before sorting; both are kept for "
                "duplicate review and nothing was overwritten.")

# --- a rename that never replaces (audit I3) --------------------------------------------
# os.rename silently replaces an existing destination. renameat2(RENAME_NOREPLACE) refuses
# atomically (Linux 3.15+, glibc 2.28+). Where the call or the filesystem does not support it,
# a hard link (which cannot replace a name either) plus dropping the old name does the move.

_AT_FDCWD = -100
_RENAME_NOREPLACE = 1
_UNSUPPORTED = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}


def _load_renameat2():
    if os.name != "posix":
        return None
    try:
        fn = ctypes.CDLL(None, use_errno=True).renameat2
    except (OSError, AttributeError):
        return None
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    return fn


_renameat2 = _load_renameat2()


def rename_noreplace(src: Path | str, dst: Path | str) -> None:
    """Rename on one filesystem. Raises FileExistsError, never replaces an existing ``dst``."""
    from mediamaster.dataset_safety import require_media_path

    require_media_path(src)
    require_media_path(dst)
    fn = _renameat2
    if fn is not None:
        if fn(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst), _RENAME_NOREPLACE) == 0:
            return
        e = ctypes.get_errno()
        if e not in _UNSUPPORTED:
            raise OSError(e, os.strerror(e), str(dst))
    try:
        os.link(src, dst, follow_symlinks=False)
    except OSError as exc:
        if exc.errno in (errno.EEXIST, errno.ENOENT, errno.EACCES, errno.EXDEV, errno.EROFS):
            raise
        raise ApplyError(NO_SAFE_MOVE) from None
    try:  # the same file now has both names; dropping the old one removes no data
        executor.drop_old_name(src, dst)
    except (executor.RemovalRefused, OSError) as exc:
        raise ApplyError(f"The file now has two names; the old one was kept ({exc}).") from None


@dataclass
class ApplyStats:
    applied: int = 0
    failed: int = 0
    skipped: int = 0
    batch: str = ""
    errors: list[str] = field(default_factory=list)
    nfo_written: int = 0
    change_id: int | None = None

    def to_dict(self) -> dict:
        return dict(applied=self.applied, failed=self.failed, skipped=self.skipped,
                    batch=self.batch, errors=self.errors[:20], nfo_written=self.nfo_written,
                    change_id=self.change_id, preview=False)


def _journal(ch: Change, fid: int | None, op: str, src: str, dst: str,
             size: int | None = None, mtime: float | None = None) -> JournalOp:
    return ch.journal(fid, op, src, dst, size, mtime)  # journaled before it runs (SPEC §13.5)


def _makedirs(ch: Change, fid: int, d: Path, allowed: list[Path]) -> None:
    db = ch.db
    missing = []
    p = d
    while not p.exists():
        missing.append(p)
        p = p.parent
    for m in reversed(missing):
        if not libraries.is_allowed(m, allowed):
            raise ApplyError("The destination is outside your folders.")
        j = _journal(ch, fid, "mkdir", "", str(m))
        os.mkdir(m)
        j.status = "done"
        db.commit()


def _do(op: str, src: Path, dst: Path, fallback: str) -> str:
    """Run one file operation without ever overwriting. Returns the op actually run."""
    from mediamaster.dataset_safety import require_media_path

    require_media_path(src)
    require_media_path(dst)
    if os.path.lexists(dst):
        raise FileExistsError(str(dst))
    if op == "move":
        if os.stat(src).st_dev != os.stat(dst.parent).st_dev:
            raise ApplyError(CROSS_DRIVE)
        rename_noreplace(src, dst)  # same filesystem; refuses to replace a file that appeared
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


CHUNK = 4 * 1024 * 1024  # a copy writes 4 MiB at a time; the job checkpoints between chunks (plan §3.4)
_JOB = threading.local()  # the job context of the sort running on this thread (None outside a job)


def _copy_verified(src: Path, dst: Path) -> None:
    """Copy to `.<name>.mm-partial`, check it, and link it in under the real name (never overwriting).
    The partial is discarded through executor.discard_partial whatever happens: a Stop, a failure
    or the link."""
    tmp = dst.with_name(f".{dst.name}.mm-partial")
    ctx = getattr(_JOB, "ctx", None)
    try:
        _copy_chunks(src, tmp, ctx)
        if os.stat(tmp).st_size != os.stat(src).st_size:
            raise ApplyError("The copy is not the same size as the original.")
        os.link(tmp, dst)  # fails if dst appeared meanwhile: never overwrite
    finally:
        executor.discard_partial(tmp)


def _copy_chunks(src: Path, tmp: Path, ctx) -> None:
    """The copy itself: chunks of CHUNK bytes, a checkpoint before each (Pause waits there, Stop
    raises Stopped there). The modification time and the mode are kept, as copy2 keeps them."""
    done = 0
    copy_range = getattr(os, "copy_file_range", None)
    buffer = None
    with open(src, "rb") as fi, open(tmp, "wb") as fo:
        while True:
            if ctx is not None:
                ctx.checkpoint()
            if copy_range is not None:
                try:
                    n = copy_range(fi.fileno(), fo.fileno(), CHUNK)
                except OSError as exc:
                    if exc.errno not in (errno.EXDEV, errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP,
                                         errno.EPERM, errno.EACCES):
                        raise
                    n = 0
                if not n:
                    if done == os.fstat(fi.fileno()).st_size:
                        break
                    # Cross-device and some network mounts can't offload the
                    # copy. Continue from the current offsets, including
                    # filesystems which report a premature EOF.
                    copy_range = None
            if copy_range is None:
                if buffer is None:
                    buffer = memoryview(bytearray(CHUNK))
                n = fi.readinto(buffer)
                if not n:
                    break
                fo.write(buffer[:n])
            done += n
            if ctx is not None:
                ctx.pos(done)
    shutil.copystat(src, tmp)


def _remove_empty_dirs(ch: Change, fid: int | None, start: Path, stop_at: list[Path]) -> None:
    """Remove folders a move left empty, up to (never including) the folder roots."""
    db = ch.db
    stops = {s.resolve() for s in stop_at}
    d = start
    while d not in stops and any(d.is_relative_to(s) for s in stops):
        try:
            if any(d.iterdir()):
                return
        except OSError:
            return
        j = _journal(ch, fid, "rmdir", str(d), "")
        try:
            os.rmdir(d)
        except OSError:
            j.status = "failed"
            db.commit()
            return
        j.status = "done"
        db.commit()
        d = d.parent


# --- sort: plan step and run step (Phase 8: the preview is built by the same code) --------


@dataclass
class PlannedSort:
    plan: PlanRow
    m: MediaFile
    reason: str | None  # set: the file would be refused, in plain words
    sidecars: list[tuple[Path, Path]]
    fingerprint: str | None = None


def _check_one(plan: PlanRow, m: MediaFile, allowed: list[Path], running: bool = False,
               locks=None, roots: list | None = None) -> str | None:
    """The checks a sort runs before it touches anything; the reason it would refuse. A lock is
    checked when the sort is planned and again when it runs (plan §8.1). `locks`: a LockSnapshot
    for a planning loop; a run (running=True) always asks live."""
    src, dst = Path(plan.src), Path(plan.dst)
    if m.path != plan.src:
        return "The file moved since the plan was made; it will be planned again."
    if not libraries.is_allowed(src, allowed) or not libraries.is_allowed(dst, allowed):
        return "The file or its destination is outside your folders."
    if roots is not None:
        home = libraries._home(roots, plan.src)
        if home is not None and home.category == "other":
            if not home.organize_in_place:
                return "Outbound sorting is off for Other. Enable it in Settings before sorting these files."
            if plan.action != "move":
                return "Other now moves matched files. Rescan to update this plan."
        for p in (src, dst):
            if libraries._home(roots, str(p)) != libraries._home(roots, str(p.resolve())):
                return "A link or relative component crosses a library boundary."
    if roots is not None and (cross := libraries.crosses_library(roots, plan.src, plan.dst)):
        return cross  # checked at the plan and again at the run, whatever made the plan
    locked = (lambda p: locks.check(p)) if locks is not None and not running else is_locked
    if locked(plan.src) is not None or locked(plan.dst) is not None:  # where it is, and where it would go
        return LOCKED_SINCE if running else LOCKED
    try:
        st = os.stat(src)
    except OSError as exc:
        return _plain(exc)
    if st.st_size != m.size or abs(st.st_mtime - m.mtime) > 1e-3:
        return "The file changed since it was found; it will be checked again."
    return None


def _sidecar_moves(plan: PlanRow, allowed: list[Path]) -> list[tuple[Path, Path]]:
    """Sidecars that follow the video: present, destination free and inside your folders."""
    out = []
    for s_src, s_dst in json.loads(plan.sidecars or "[]"):
        sp, dp = Path(s_src), Path(s_dst)
        if not sp.exists() or os.path.lexists(dp) or not libraries.is_allowed(dp, allowed):
            continue
        out.append((sp, dp))
    return out


def plan_sort(db: Session, file_ids: list[int] | None = None, *,
              include_held: bool = True) -> list[PlannedSort]:
    """What a sort would do now, changing nothing."""
    q = select(PlanRow).where(PlanRow.status.in_(("planned", "held") if include_held else ("planned",)))
    if file_ids is not None:
        q = q.where(PlanRow.media_file_id.in_(file_ids))
    from mediamaster.filemgr.locks import LockSnapshot

    allowed = libraries.allowed_roots(db)
    locks = LockSnapshot(db)  # read once: a whole-library preview asked the database twice per path
    rs = libraries.roots(db)
    plans = list(db.scalars(q.order_by(PlanRow.id)))
    ids = [p.media_file_id for p in plans]
    files: dict[int, MediaFile] = {}
    for k in range(0, len(ids), 500):
        files.update({m.id: m for m in db.scalars(select(MediaFile).where(MediaFile.id.in_(ids[k:k + 500])))})
    out = []
    for plan in plans:
        m = files.get(plan.media_file_id)
        if m is None or m.state != "planned":
            continue
        reason = _check_one(plan, m, allowed, locks=locks, roots=rs)
        if reason is None and os.path.lexists(plan.dst):
            reason = EXISTS
        sides = _sidecar_moves(plan, allowed) if reason is None else []
        for sp, dp in sides:  # a locked sidecar holds its video back, at the plan as at the run (P3-I8, rule L1)
            if locks.check(str(sp)) is not None or locks.check(str(dp)) is not None:
                reason, sides = f"Locked: {sp.name} is locked, so the file was left in place.", []
                break
        out.append(PlannedSort(plan, m, reason, sides))
    return out


def sort_steps(planned: list[PlannedSort]) -> list[Step]:
    steps: list[Step] = []
    for ps in planned:
        will = "refused" if ps.reason else "ok"
        steps.append(Step(ps.plan.action, ps.plan.src, ps.plan.dst, ps.m.size, will, ps.reason))
        for sp, dp in ps.sidecars:
            try:
                size = os.lstat(sp).st_size
            except OSError:
                size = None
            steps.append(Step(ps.plan.action, str(sp), str(dp), size))
    return steps


def apply_plans(db: Session, file_ids: list[int] | None = None, *, include_held: bool = True,
                batch: str | None = None, kind: str = "sort", trigger: str = "user",
                planned: list[PlannedSort] | None = None, ctx=None, request_nfo: bool = False) -> ApplyStats:
    """Run a sort plan. `ctx` (a job context, Phase 10) yields the items one at a time, so Pause and
    Stop take effect between files; without it the plan runs as one loop, as before."""
    stats = ApplyStats(batch=batch or uuid.uuid4().hex)
    if ctx is not None:
        ctx.set_batch(stats.batch)  # the job names its History change from the start (P2-M8)
    if planned is None:
        planned = plan_sort(db, file_ids, include_held=include_held)
    allowed = libraries.allowed_roots(db)
    fallback = get_setting(db, "hardlink_fallback") or "fail"
    ch = Change(db, stats.batch, kind, trigger)
    applied: list[dict] = []
    failed: list[dict] = []
    try:
        _apply_all(ch, planned, allowed, fallback, stats, applied, failed, ctx=ctx)
        if applied:
            # Phase 7: opt-in NFO files, journaled in this batch so Undo removes them.
            from mediamaster.organize import nfo

            try:
                res = nfo.write_for_files(db, [e["id"] for e in applied], batch=stats.batch,
                                          requested=request_nfo)
                stats.nfo_written = res["written"]
            except Exception:  # noqa: BLE001 - an NFO never undoes a sort
                db.rollback()
                log.exception("writing NFO files failed")
    finally:
        row = ch.finish()
        stats.change_id = row.id if row else None
        if ctx is not None:  # kept even when Stop ends the body early: what was moved stays reported (P2-M8)
            ctx.set_result(stats.to_dict())
        # SPEC §4.7: media-server refresh and the webhook (debounced, sent off this thread).
        post.record("applied", applied)
        post.record("failed", failed)
    return stats


def _event(m: MediaFile, plan: PlanRow, reason: str | None = None) -> dict:
    return {"id": m.id, "path": plan.src, "dst": plan.dst, "reason": reason}


def _walk_items(planned: list[PlannedSort], ctx):
    """(job item or None, planned step). With a job context the items are its pending items, in
    plan order; each one is a checkpoint (Pause and Stop act here)."""
    if ctx is None:
        for ps in planned:
            yield None, ps
        return
    for item in ctx.items():
        yield item, planned[item["seq"]]


def _report(ctx, item, state: str, reason: str | None = None) -> None:
    if ctx is not None and item is not None:
        ctx.done(item, state, reason)


def _apply_all(ch: Change, planned: list[PlannedSort], allowed: list[Path], fallback: str,
               stats: ApplyStats, applied: list[dict], failed: list[dict], ctx=None) -> None:
    _JOB.ctx = ctx  # the copies of this sort checkpoint through its job (None outside a job)
    try:
        _apply_items(ch, planned, allowed, fallback, stats, applied, failed, ctx)
    finally:
        _JOB.ctx = None


def _apply_items(ch: Change, planned: list[PlannedSort], allowed: list[Path], fallback: str,
                 stats: ApplyStats, applied: list[dict], failed: list[dict], ctx) -> None:
    db = ch.db
    for item, ps in _walk_items(planned, ctx):
        if ps.fingerprint is not None:
            # A queued or resumed Auto-sort must not follow a replacement plan.
            from mediamaster.organize.autosort import recheck

            checked = recheck(db, ps, ctx.job_id)
            if checked is None:
                stats.skipped += 1
                _report(ctx, item, "skipped", "File, permissions or plan changed since preview.")
                continue
            ps = checked
        plan = db.get(PlanRow, ps.plan.id)
        m = db.get(MediaFile, ps.m.id)
        if plan is None or m is None or m.state != "planned":
            stats.skipped += 1
            _report(ctx, item, "skipped", "The file is no longer waiting to be sorted.")
            continue
        # the source and the target: a writer refuses a claimed path on either side (P3-M3)
        claim = _claimed_by_other(ctx, plan.src) or _claimed_by_other(ctx, plan.dst)
        if claim is not None:
            stats.failed += 1
            stats.errors.append(f"{m.path}: {claim}")
            _report(ctx, item, "refused", claim)
            continue
        if ctx is not None and item is not None:
            ctx.current(plan.src)
        try:
            _apply_one(ch, plan, m, allowed, fallback, ps.sidecars)
            stats.applied += 1
            applied.append(_event(m, plan))
            _report(ctx, item, "done")
        except FileExistsError as exc:
            if not os.path.lexists(plan.dst):  # a folder race, not a file at the destination
                db.rollback()
                plan.status, plan.reason = "failed", _plain(exc)
                m.state, m.state_reason = "failed", _plain(exc)
                db.commit()
                stats.failed += 1
                stats.errors.append(f"{m.path}: {_plain(exc)}")
                failed.append(_event(m, plan, _plain(exc)))
                _report(ctx, item, "failed", _plain(exc))
                continue
            # Something appeared at the destination after planning: never overwrite; both
            # files are kept as a duplicate pair, as the plan stage does (SPEC §13 rule 1).
            db.rollback()
            plan.action, plan.status, plan.reason = "none", "duplicate", DUP_AT_APPLY
            m.duplicate_of = db.scalar(select(MediaFile.id).where(MediaFile.path == plan.dst))
            m.state, m.state_reason = "skipped", DUP_AT_APPLY
            db.commit()
            stats.failed += 1
            stats.errors.append(f"{m.path}: {EXISTS}")
            _report(ctx, item, "refused", EXISTS)
        except (OSError, ApplyError) as exc:
            db.rollback()
            msg = _plain(exc)
            plan.status, plan.reason = "failed", msg
            m.state, m.state_reason = "failed", msg
            db.commit()
            stats.failed += 1
            stats.errors.append(f"{m.path}: {msg}")
            failed.append(_event(m, plan, msg))
            _report(ctx, item, "failed", msg)


def _claimed_by_other(ctx, path: str) -> str | None:
    """Phase 10: a path another running job claims cannot be changed (plan §3.4)."""
    from mediamaster.activity.runner import runner

    if ctx is None:
        return None
    other = runner.claimed_by(path, ctx.job_id)
    if other is None:
        return None
    return f"In use by a running job: {other}. Wait or stop it."


# --- sort as a job (Phase 10 part 2, plan §3.8) ------------------------------------------------


def _sort_items(planned: list[PlannedSort]) -> list[tuple[int | None, str, int]]:
    out = []
    for ps in planned:
        try:
            size = os.stat(ps.plan.src).st_size
        except OSError:
            size = 0
        out.append((ps.m.id, ps.plan.src, size))
    return out


def start_sort_job(db: Session, planned: list[PlannedSort], *, kind: str = "sort", who: str = "you",
                   trigger: str = "user", title: str | None = None, file_ids: list[int] | None = None,
                   request_nfo: bool = False, fingerprints: list[str] | None = None) -> dict:
    """Start the plan as a job: one item per planned step, locks on the folders it touches. Returns
    the job object at once (the caller waits or answers 202)."""
    from mediamaster.activity.keys import keys_for
    from mediamaster.activity.runner import runner

    plan_ids = [ps.plan.id for ps in planned]
    keys = keys_for(db, [p for ps in planned for p in (ps.plan.src, ps.plan.dst)])
    params = {"plan_ids": plan_ids, "kind": kind, "trigger": trigger, "file_ids": file_ids,
              "request_nfo": request_nfo, "fingerprints": fingerprints}
    n = len(planned)
    label = title or (f"Sorting {n} file" + ("" if n == 1 else "s") if kind == "sort"
                      else f"Sorting {n} files automatically")
    return runner.start(kind, label, who, items=_sort_items(planned), params=params, lock_keys=keys,
                        run=lambda ctx: _run_sort(ctx, plan_ids, kind, trigger, request_nfo, fingerprints))


def _run_sort(ctx, plan_ids: list[int], kind: str, trigger: str, request_nfo: bool = False,
              fingerprints: list[str] | None = None) -> dict:
    """The job body: rebuild the plan's steps from its plan rows (the same rows the preview showed)
    and apply them, one item at a time."""
    from types import SimpleNamespace

    from mediamaster.db import new_session

    with new_session() as db:
        planned: list[PlannedSort] = []
        # Load pairs together. Keep a slot for every item (including a
        # vanished plan) so a resumed job still uses the original sequence.
        for i in range(0, len(plan_ids), 500):
            batch = plan_ids[i:i + 500]
            rows = db.execute(select(PlanRow, MediaFile)
                              .join(MediaFile, MediaFile.id == PlanRow.media_file_id)
                              .where(PlanRow.id.in_(batch)))
            by_id = {p.id: (p, m) for p, m in rows}
            for pid in batch:
                if pid in by_id:
                    planned.append(PlannedSort(*by_id[pid], None, None))
                else:
                    planned.append(PlannedSort(SimpleNamespace(id=pid), SimpleNamespace(id=-1), None, []))
        if fingerprints is not None:
            for ps, stamp in zip(planned, fingerprints, strict=True):
                ps.fingerprint = stamp
        stats = apply_plans(db, planned=planned, kind=kind, trigger=trigger, ctx=ctx, request_nfo=request_nfo)
        return stats.to_dict()


def _resume_sort(ctx) -> dict:
    """After a restart: the same plan, for the items still pending (each one is checked again when
    it runs: its identity, its target and its lock)."""
    from mediamaster.db import new_session
    from mediamaster.models import Job

    with new_session() as db:
        job = db.get(Job, ctx.job_id)
        import json as _json

        p = _json.loads(job.params) if job is not None and job.params else {}
    return _run_sort(ctx, list(p.get("plan_ids", [])), p.get("kind", "sort"), p.get("trigger", "user"),
                     p.get("request_nfo", False), p.get("fingerprints"))


def _register_resumers() -> None:
    from mediamaster.activity.runner import runner

    runner.resumers["sort"] = _resume_sort
    runner.resumers["sort_auto"] = _resume_sort


_register_resumers()


def _plain(exc: Exception) -> str:
    if isinstance(exc, FileExistsError):
        return EXISTS
    if isinstance(exc, PermissionError):
        return "mediaMaster may not write there."
    if isinstance(exc, OSError) and exc.errno == 18:
        return ("The destination is on another drive, so a hard link is not possible. "
                "Choose copy as the fallback in Settings, or use move.")
    if isinstance(exc, FileNotFoundError):
        return "The file is no longer where it was found."
    return str(exc) or exc.__class__.__name__


def _apply_one(ch: Change, plan: PlanRow, m: MediaFile, allowed: list[Path], fallback: str,
               sidecars: list[tuple[Path, Path]] | None = None) -> None:
    db = ch.db
    src, dst = Path(plan.src), Path(plan.dst)
    roots = libraries.roots(db)
    reason = _check_one(plan, m, allowed, running=True, roots=roots)
    if reason is not None:
        raise ApplyError(reason)
    source_root = libraries._home(roots, plan.src)
    dest_root = libraries._home(roots, plan.dst)
    if source_root is not None and source_root.category == "other":
        from mediamaster.organize.plan import compute_target, naming_config
        target = compute_target(db, m, naming_config(db))
        if target.error or target.dst != dst or target.action != "move" or plan.action != "move":
            raise ApplyError("Other's match or destination changed. Rescan before sorting.")
        fallback = "fail"
    # Check sidecar paths too, including stale plans and symlinked parents.
    if sidecars is None:
        sidecars = _sidecar_moves(plan, allowed)
    for sp, dp in sidecars:
        if (not libraries.is_allowed(sp, allowed) or not libraries.is_allowed(dp, allowed)
                or libraries._home(roots, str(sp.resolve())) != source_root
                or libraries._home(roots, str(dp.resolve())) != dest_root):
            raise ApplyError("A sidecar crosses a library boundary.")
    # A locked sidecar holds its video back, before anything is journaled (P3-I8): the pair moves together.
    for sp, _dp in (sidecars if sidecars is not None else _sidecar_moves(plan, allowed)):
        if is_locked(str(sp)) is not None or is_locked(str(_dp)) is not None:
            raise ApplyError(f"Locked: {sp.name} is locked, so the file was left in place.")
    st = os.stat(src)
    _makedirs(ch, m.id, dst.parent, allowed)
    j = _journal(ch, m.id, plan.action, str(src), str(dst), st.st_size, st.st_mtime)
    try:
        ran = _do(plan.action, src, dst, fallback)
    except (OSError, ApplyError) as exc:
        j.status, j.error = "failed", _plain(exc)
        db.commit()
        raise
    except BaseException as exc:  # Stopped in the middle of a copy: the step did not finish
        from mediamaster.activity.runner import Stopped

        if isinstance(exc, Stopped):
            j.status, j.error = "failed", "Stopped before this step finished."
            db.commit()
        raise
    j.op, j.status = ran, "done"
    db.commit()
    moved = ran == "move"
    from mediamaster.activity.runner import Stopped

    for sp, dp in (sidecars if sidecars is not None else _sidecar_moves(plan, allowed)):
        if not sp.exists() or os.path.lexists(dp) or not libraries.is_allowed(dp, allowed):
            continue
        _makedirs(ch, m.id, dp.parent, allowed)
        sst = os.stat(sp)
        sj = _journal(ch, m.id, plan.action, str(sp), str(dp), sst.st_size, sst.st_mtime)
        try:
            sj.op = _do(plan.action, sp, dp, fallback)
            sj.status = "done"
            if moved:
                row = db.scalar(select(MediaFile).where(MediaFile.path == str(sp)))
                if row is not None:
                    row.path = str(dp)
                    row.unit_path = str(dst)
        except (OSError, ApplyError) as exc:  # the video is sorted; a sidecar never undoes that
            sj.status, sj.error = "failed", _plain(exc)
        except Stopped:  # a stop during a sidecar's copy (C-M3): the row is failed, the video settled
            sj.status, sj.error = "failed", "Stopped before this file was finished."
            db.commit()
            plan.status, plan.reason = "applied", None
            _settle_sorted(db, m, str(dst) if moved else None)
            db.commit()
            raise
        db.commit()
    plan.status, plan.reason = "applied", None
    _settle_sorted(db, m, str(dst) if moved else None)
    db.commit()
    if moved:
        _remove_empty_dirs(ch, m.id, src.parent, allowed)


def _settle_sorted(db: Session, m: MediaFile, moved_to: str | None) -> None:
    """DB state of a sorted file (also after a revert of its Undo)."""
    m.state, m.state_reason, m.updated_at = "applied", None, utcnow()
    if moved_to is not None:
        m.path = moved_to
        m.unit_path = moved_to
        m.unit_kind = "file"
        root = libraries.containing_root(db, moved_to)
        lib_rule = db.scalar(select(WatchRule).where(WatchRule.library_id == root.id)) if root else None
        if lib_rule is not None:
            m.watch_rule_id = lib_rule.id


# --- undo and revert (SPEC §4.6; Phase 8 History) ------------------------------------------
#
# One engine reverses journal rows: Undo of a file, Undo of a batch, History's Revert /
# Restore of a change and "Put this file back" / "Restore this file". Its plan step checks
# each file and lists the operations (the preview); its run step does exactly those, file by
# file, newest first. One refused file never stops the others.
#
#   move              → move the file back (rename_noreplace: never over another file)
#   copy/hardlink/sym → remove the app's own copy (executor.remove_own_copy: only while the
#                       original is still in place)
#   quarantine        → check size, mtime and fingerprint, then move it back from quarantine
#   uncopy/...        → (reverting an Undo) make the copy / link again
#   delete            → refused: it was deleted permanently
#   mkdir / rmdir     → folders follow the files: missing folders are made again (journaled),
#                       folders the original batch made are removed once empty (journaled)

SORT_FILE_OPS = ("move", "copy", "hardlink", "symlink")
REMOVE_OF = {"copy": "uncopy", "hardlink": "unhardlink", "symlink": "unsymlink"}
REDO_OF = {v: k for k, v in REMOVE_OF.items()}

OUTSIDE = "The original folder is outside your folders."
CHANGED = "The file changed after it was sorted, so it cannot be put back."
OCCUPIED = "Something else now sits where the file was."
ORIGINAL_GONE = "The original is gone, so the sorted file is the only copy; it was left in place."
Q_GONE = "The quarantine copy is gone, so it cannot be restored."
Q_CHANGED = "The file in quarantine changed since it was removed, so it was not restored."
Q_OCCUPIED = "Something already sits at the original place; nothing was overwritten."
DELETED = "It was deleted permanently, so it can't be restored."
NOT_BACK = "This step can't be reverted."
# Phase 9 (Compress restore): the compressed file that took the original's name.
NEW_CHANGED = ("The compressed file was changed after mediaMaster made it, so it was left alone. "
               "The original stays in quarantine.")
NEW_OUTSIDE = "The compressed file is outside your folders, so it was left alone."
NO_ORIGINAL = ("The original was cleared from quarantine, so the compressed file was kept (it is the "
               "only copy).")
CHANGED_MEANWHILE = ("This file was restored or cleared by something else while this waited, so nothing was "
                     "done.")


NOTHING_TO_REVERT = ("Nothing to revert: each file of this change was changed again by a later change, "
                     "so its later change is the one to revert.")


def _supersede_after_move_revert(db: Session, g: "_Group", batch: str, batches: set[str]) -> None:
    """R2-I2 (plan §5.5): reverting a file's move (or its quarantine) supersedes the file's later
    move, quarantine and restore rows, so their reverts are no longer offered and a later revert cannot
    move the file back into the place the revert left. A restore's revert has its own rule (revive)."""
    from mediamaster.restore import follow

    if g.kind == "restore" or not g.first_id or not g.inv:
        return
    first = db.get(JournalOp, g.first_id)
    if first is None or first.uid is None or first.op not in ("move", "quarantine"):
        return
    follow.supersede_by_revert(db, first.uid, max(i.j.id for i in g.inv), batch, batches | {batch})


class RevertRefused(ApplyError):
    """Every file was refused: nothing ran. `refused` lists each file and why."""

    def __init__(self, refused: list[dict]) -> None:
        first = refused[0]["reason"] if refused else "There is nothing to put back."
        super().__init__(first)
        self.refused = refused


def _moved_sidecar_still_there(view: "_View", here: str) -> bool:
    """A sidecar (.nfo, artwork, subtitles) that was only moved goes back with its video even when a media
    server rewrote it since: moving it back loses nothing. The video itself must be unchanged."""
    from mediamaster.pipeline.media_types import SIDECAR_EXTENSIONS

    return Path(here).suffix.lower() in SIDECAR_EXTENSIONS and view.exists(here)


def _unchanged(path: Path, size: int | None, mtime: float | None) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if os.path.islink(path):
        return True
    return (size is None or st.st_size == size) and (mtime is None or abs(st.st_mtime - mtime) < 1e-3)


class _View:
    """The filesystem as it will be after the groups planned so far ("Revert both").

    With a `base`, a group-local overlay (Phase 9): a later row of the same group sees what the
    group's earlier reversals did (removing the compressed file frees the original's name). It
    is merged into the base only when the group is not refused."""

    def __init__(self, base: _View | None = None) -> None:
        self.arrived: dict[str, tuple[int | None, float | None]] = {}
        self.left: set[str] = set()
        self.base = base

    def exists(self, p: str) -> bool:
        if p in self.arrived:
            return True
        if p in self.left:
            return False
        return self.base.exists(p) if self.base is not None else os.path.lexists(p)

    def unchanged(self, p: str, size: int | None, mtime: float | None) -> bool:
        if p in self.arrived:
            a_size, a_mtime = self.arrived[p]
            return (size is None or a_size is None or a_size == size) and (
                mtime is None or a_mtime is None or abs(a_mtime - mtime) < 1e-3)
        if p in self.left:
            return False
        return self.base.unchanged(p, size, mtime) if self.base is not None else _unchanged(Path(p), size, mtime)

    def real(self, p: str) -> bool:
        if p in self.arrived or p in self.left:
            return False
        return self.base.real(p) if self.base is not None else True

    def apply(self, inv: _Inverse) -> None:
        if inv.leave:
            self.left.add(inv.leave)
            self.arrived.pop(inv.leave, None)
        if inv.arrive:
            self.arrived[inv.arrive] = (inv.j.size, inv.j.mtime)
            self.left.discard(inv.arrive)


@dataclass
class _Inverse:
    j: JournalOp
    op: str  # the journal op written for it ("" when it cannot be reversed)
    src: str  # where the file is now (preview "From")
    dst: str  # where it goes (preview "To"; "" for a removal)
    preview: str
    arrive: str | None = None  # a file arrives here (parents may need making)
    leave: str | None = None  # a file leaves here (its folders may be left empty)


@dataclass
class _Group:
    batch: str
    kind: str  # the kind of the change these rows belong to
    fid: int | None
    inv: list[_Inverse] = field(default_factory=list)
    nfo: list[JournalOp] = field(default_factory=list)
    refused: str | None = None
    path: str = ""
    first_id: int = 0
    unit: int | None = None  # Phase 9: the compress job these rows belong to

    def steps(self) -> list[Step]:
        will = "refused" if self.refused else "ok"
        return [Step(i.preview, i.src, i.dst, i.j.size, will, self.refused) for i in self.inv]


def _parents_allowed(p: Path, allowed: list[Path]) -> bool:
    d = p.parent
    while not d.exists():
        if not libraries.is_allowed(d, allowed):
            return False
        d = d.parent
    return libraries.is_allowed(p, allowed)


PUT_BACK_OPS = ("setting", "match", "lock")  # Phase 10 part 4: the import's database rows (plan §6.8)
SETTING_CHANGED = "This setting was changed again, so it is left as it is"


def _inverse_put_back(j: JournalOp) -> tuple[_Inverse, str | None]:
    """A row of an import that put a value in: its reversal writes the previous value back. A setting
    is put back only while the current value still equals what the import wrote (plan §6.8)."""
    from sqlalchemy.orm import object_session

    from mediamaster.backup import rules as R

    inv = _Inverse(j, j.op, j.dst, j.src, "putback")
    db = object_session(j)
    if j.op == "setting":
        key, want = R.setting_parts(j.dst)
        if db is not None and R.dumps(R.current(db, key)) != R.dumps(want):
            return inv, SETTING_CHANGED
    elif j.op == "lock" and db is not None:
        if not R.applied_now(db, j.op, j.src, j.dst, j.media_file_id, j.uid is None):
            return inv, "This lock has changed since then."
        if j.media_file_id is not None:
            media = db.get(MediaFile, j.media_file_id)
            if not media or media.uid != j.uid or media.path != j.src:
                return inv, "The file at this path has changed."
    return inv, None


def _put_back(db: Session, j: JournalOp) -> None:
    """Write the previous value of a put-back row (journaled by the caller)."""
    from mediamaster.backup import rules as R

    _, reason = _inverse_put_back(j)
    if reason:
        raise ApplyError(reason)
    try:
        if j.op == "setting":
            key, prev = R.setting_parts(j.src)
            R.write(db, key, prev)
        elif j.op == "match":
            R.write_match(db, j.media_file_id, json.loads(j.src))
        else:  # lock: the previous state is in hash
            R.set_lock(db, j.src, folder=j.uid is None, locked=j.hash == "locked")
    except R.RuleRefused as exc:
        raise ApplyError(str(exc)) from None


def _swap_locked(j: JournalOp, here: str) -> bool:
    """A scan may have followed a manual move that has no journal step.
    Use its live identity to veto a revert, never to delete an unjournaled path.
    """
    from sqlalchemy.orm import object_session

    db = object_session(j)
    if is_locked(here, db) is not None:
        return True
    if db is None or not j.uid:
        return False
    path = db.scalar(select(MediaFile.path).where(
        MediaFile.uid == j.uid, MediaFile.gone_at.is_(None), MediaFile.path != here))
    return bool(path and is_locked(path, db) is not None)


def _inverse(j: JournalOp, allowed: list[Path], view: _View) -> tuple[_Inverse, str | None]:
    """How to reverse one journal row, and why it would be refused (None: it can run)."""
    if j.op in PUT_BACK_OPS:
        return _inverse_put_back(j)
    redo = j.undoes is not None  # this row was itself a reversal: reversing it re-does
    if j.op == "movedir":  # plan §8.2: the folder goes back; refused while anything inside is locked
        inv = _Inverse(j, "movedir", j.dst, j.src, "movedir", arrive=j.src, leave=j.dst)
        if not view.exists(j.dst) or view.exists(j.src):
            return inv, OCCUPIED
        if not _parents_allowed(Path(j.src), allowed):
            return inv, OUTSIDE
        from mediamaster.db import new_session
        from mediamaster.filemgr.locks import locked_inside_by_inode, locks_under

        with new_session() as db:
            below = locks_under(db, j.dst)
            by_inode = None if below else locked_inside_by_inode(db, j.dst)  # R6-M4
        if below or by_inode is not None:
            name = Path((below or [by_inode])[0].path).name
            return inv, f"Something inside is locked: {name}. Unlock it first."
        return inv, None
    # R6-B1: move and swap_in check where the file is now (their branches below), not the journal's paths.
    if j.op not in ("mkdir", "rmdir", "nfo", "unnfo", "move", "swap_in") and (
            (j.src and is_locked(j.src) is not None) or (j.dst and is_locked(j.dst) is not None)):
        return _Inverse(j, j.op, j.dst, j.src, "putback", leave=j.dst), LOCKED
    if j.op == "move":
        # Phase 10 part 4 (plan §5.3): the file is where its chain says it is now, which is its
        # dst unless a later move, rename or folder rename took it elsewhere.
        from sqlalchemy.orm import object_session

        from mediamaster.restore import follow

        db = object_session(j)
        here = (follow.here_for(db, j) if db is not None else j.dst) or j.dst
        # The original place is the change's src rewritten through later folder renames (§5.4, P4-M2):
        # a folder renamed since goes back under its new name, never its old one.
        home = follow.original_place(db, j) if db is not None else j.src
        inv = _Inverse(j, "move", here, home, "move" if redo else "putback",
                       arrive=home, leave=here)
        if not _parents_allowed(Path(home), allowed):
            return inv, OUTSIDE
        if is_locked(here) is not None or is_locked(home) is not None:  # R6-B1, rule L1
            return inv, LOCKED
        if not view.unchanged(here, j.size, j.mtime) and not _moved_sidecar_still_there(view, here):
            return inv, CHANGED
        if view.exists(home):
            return inv, OCCUPIED
        return inv, None
    if j.op in REMOVE_OF:
        inv = _Inverse(j, REMOVE_OF[j.op], j.dst, j.src, "putback", leave=j.dst)
        if not view.unchanged(j.dst, j.size, j.mtime):
            return inv, CHANGED
        if j.op in ("copy", "hardlink") and not view.exists(j.src):
            return inv, ORIGINAL_GONE
        return inv, None
    if j.op in REDO_OF:
        inv = _Inverse(j, REDO_OF[j.op], j.src, j.dst, REDO_OF[j.op], arrive=j.dst)
        if not view.exists(j.src):
            return inv, "The original is gone, so it cannot be sorted again."
        if not _parents_allowed(Path(j.dst), allowed):
            return inv, "The destination is outside your folders."
        if view.exists(j.dst):
            return inv, EXISTS
        return inv, None
    if j.op == "quarantine":
        # Phase 10 part 4 (plan §5.4, §5.6): the original place is rewritten through the folder
        # renames made since (a folder renamed while its file was in quarantine).
        from sqlalchemy.orm import object_session

        from mediamaster.restore import follow

        db = object_session(j)
        target = follow.original_place(db, j) if db is not None else j.src
        inv = _Inverse(j, "restore", j.dst, target, "restore", arrive=target, leave=j.dst)
        if not j.dst or not view.exists(j.dst):
            return inv, Q_GONE
        if not _parents_allowed(Path(target), allowed):
            return inv, OUTSIDE
        if not view.unchanged(j.dst, j.size, j.mtime):
            return inv, Q_CHANGED
        if j.hash and view.real(j.dst) and not os.path.islink(j.dst):
            from mediamaster.duplicates.hashing import fingerprint

            try:
                if fingerprint(Path(j.dst)) != j.hash:
                    return inv, Q_CHANGED
            except OSError:
                return inv, Q_GONE
        if view.exists(target):
            return inv, Q_OCCUPIED
        return inv, None
    if j.op == "swap_in":  # Phase 9: remove the compressed file that took the original's name
        from sqlalchemy.orm import object_session

        from mediamaster.restore import follow

        db = object_session(j)
        here = (follow.here_for(db, j) if db is not None else j.dst) or j.dst
        inv = _Inverse(j, "swap_out", here, "", "swap_out", leave=here)
        if not libraries.is_allowed(Path(here), allowed):
            return inv, NEW_OUTSIDE
        if _swap_locked(j, here):
            return inv, LOCKED
        if not view.exists(here):
            # Already gone: nothing to remove, and the original can come back (Phase 9 fix
            # pass; refusing here left the original in quarantine with no way back).
            return inv, None
        if not view.unchanged(here, j.size, j.mtime):
            return inv, NEW_CHANGED
        if j.hash and view.real(here) and not os.path.islink(here):
            from mediamaster.duplicates.hashing import fingerprint

            try:
                if fingerprint(Path(here)) != j.hash:
                    return inv, NEW_CHANGED
            except OSError:
                return inv, NEW_CHANGED
        return inv, None
    if j.op == "delete":
        return _Inverse(j, "", "", j.src, "restore"), DELETED
    return _Inverse(j, "", j.dst, j.src, "putback"), NOT_BACK


def _busy_for_revert(db: Session, paths: list[str], job_id: int | None) -> str | None:
    """A lock or a claim by another running job on one of the paths refuses the step (plan §8.1: the
    planner checks them, and the job checks them again when it runs). `job_id` is the asking job: its
    own claims do not count."""
    from mediamaster.activity.runner import runner
    from mediamaster.filemgr.locks import is_locked

    for p in paths:
        if not p:
            continue
        if is_locked(p, db) is not None:
            return LOCKED
        busy = runner.claimed_by(p, job_id)
        if busy:
            return f"In use by a running job: {busy}. Wait or stop it."
    return None


def plan_revert(db: Session, ops: list[JournalOp], allowed: list[Path] | None = None,
                job_id: int | None = None) -> list[_Group]:
    """Group rows per file (per batch and media file; rows without a file stand alone),
    newest group first, and check each one. Changes nothing."""
    from mediamaster.history import kind_of_batch

    allowed = allowed if allowed is not None else libraries.allowed_roots(db)
    buckets: dict[tuple, list[JournalOp]] = {}
    for j in ops:
        if j.unit is not None:  # Phase 9: one compress job's rows (images have no media file)
            key = (j.batch, "u", j.unit)
        elif j.media_file_id is not None:
            key = (j.batch, j.media_file_id)
        else:
            key = (j.batch, "op", j.id)
        buckets.setdefault(key, []).append(j)
    ordered = sorted(buckets.values(), key=lambda js: max(j.id for j in js), reverse=True)
    view = _View()
    kinds: dict[str, str] = {}
    groups: list[_Group] = []
    for js in ordered:
        js.sort(key=lambda j: j.id, reverse=True)
        batch = js[0].batch
        if batch not in kinds:
            kinds[batch] = kind_of_batch(db, batch)
        g = _Group(batch, kinds[batch], js[0].media_file_id, first_id=min(j.id for j in js),
                   unit=js[0].unit)
        main = None
        local = _View(view)  # group-local overlay (Phase 9)
        for j in js:
            if j.op == "nfo":
                g.nfo.append(j)
                continue
            if j.op in ("mkdir", "rmdir", "unnfo"):
                continue  # folders follow the files
            inv, reason = _inverse(j, allowed, local)
            if reason is None and j.op not in ("lock", "match", "setting"):  # database rows touch no file
                reason = _busy_for_revert(db, [inv.src, inv.dst], job_id)  # R6-B1: where the step acts
            local.apply(inv)
            g.inv.append(inv)
            if reason and g.refused is None:
                g.refused = reason
            # The file the group is about: the video's own row (quarantine before its
            # subtitle move to the keeper), else the oldest row (the video, then sidecars).
            if main is None or (inv.j.op == "quarantine") > (main.j.op == "quarantine") or (
                    (inv.j.op == "quarantine") == (main.j.op == "quarantine") and j.id < main.j.id):
                main = inv
        if not g.inv:
            continue
        g.path = main.arrive or main.j.src or main.dst
        if not g.refused and any(i.op == "swap_out" for i in g.inv) and not any(
                i.op == "restore" for i in g.inv):
            g.refused = NO_ORIGINAL  # never remove the compressed file without its original
        if not g.refused:
            for inv in g.inv:
                view.apply(inv)
        groups.append(g)
    return groups


_REVIVED: dict[int, set[str]] = {}  # id(db session) → batches whose rows came back


def _restore_prior(db: Session, j: JournalOp) -> None:
    """Undoing a reversal row brings the row it reversed back into effect."""
    if j.undoes is not None:
        orig = db.get(JournalOp, j.undoes)
        if orig is not None and orig.status == "undone":
            orig.status, orig.undone_at = "done", None
            sizes.mark_revived(orig)  # the size hook does not count it again (P2-I3)
            _REVIVED.setdefault(id(db), set()).add(orig.batch)


def _make_parents(ch: Change, g: _Group, p: Path, allowed: list[Path],
                  made: list[tuple[JournalOp, JournalOp | None]]) -> None:
    """Make the missing folders above p (journaled). Each one made is appended to `made`
    with the rmdir row it reverses, so a failed group can take them away again."""
    db = ch.db
    missing = []
    d = p.parent
    while not d.exists():
        missing.append(d)
        d = d.parent
    for m in reversed(missing):
        if not libraries.is_allowed(m, allowed):
            raise ApplyError(OUTSIDE)
        gone = db.scalar(select(JournalOp).where(JournalOp.batch == g.batch, JournalOp.op == "rmdir",
                                                 JournalOp.src == str(m), JournalOp.status == "done"))
        row = ch.journal(g.fid, "mkdir", "", str(m), undoes=gone.id if gone else None)
        try:
            os.mkdir(m)
        except OSError as exc:
            row.status, row.error = "failed", _plain(exc)
            db.commit()
            raise
        row.status = "done"
        if gone is not None:
            gone.status, gone.undone_at = "undone", utcnow()
        db.commit()
        made.append((row, gone))


def _remove_left_folders(ch: Change, g: _Group, left: list[str], allowed: list[Path]) -> None:
    """Folders the original batch made, and quarantine folders, that a file left empty."""
    db = ch.db
    made = {j.dst: j for j in db.scalars(select(JournalOp).where(
        JournalOp.batch == g.batch, JournalOp.op == "mkdir", JournalOp.status == "done"))}
    stops = {a.resolve() for a in allowed}
    cands: set[Path] = set()
    for lp in left:
        d = Path(lp).parent
        while d != d.parent and d not in stops:
            cands.add(d)
            if d.name == TRASH_DIR:
                break
            d = d.parent
    for d in sorted(cands, key=lambda x: len(x.parts), reverse=True):
        mk = made.get(str(d))
        in_quarantine = TRASH_DIR in d.parts
        if mk is None and not in_quarantine:
            continue
        try:
            if not d.is_dir() or d.is_symlink() or any(d.iterdir()):
                continue
        except OSError:
            continue
        row = ch.journal(g.fid, "rmdir", str(d), "", undoes=mk.id if mk else None)
        try:
            os.rmdir(d)
        except OSError as exc:
            row.status, row.error = "failed", str(exc)
            db.commit()
            continue
        row.status = "done"
        if mk is not None:
            mk.status, mk.undone_at = "undone", utcnow()
            _restore_prior(db, mk)
        db.commit()


def _aside_of(g: _Group, j: JournalOp, here: str) -> str:
    """Phase 9: where this Restore sets the compressed file aside ("" when it is already gone).
    `here` is where the compressed file is now (Phase 10 part 4: its chain, §5.6)."""
    from mediamaster.compress import swap

    q = next((i.j for i in g.inv if i.j.op == "quarantine"), None)
    return swap.aside_path(q, here, j.unit) if q is not None and os.path.lexists(here) else ""


def _swap_out(j: JournalOp, g: _Group, allowed: list[Path], aside: str, here: str) -> None:
    """Phase 9: reverse a `swap_in` by setting the compressed file aside in quarantine (a
    rename beside the original's quarantine copy), only while it is unchanged since the swap
    and the group's original is still whole in quarantine. Nothing is removed here: the file
    set aside is removed last, once the original is back at its path (swap.drop_asides), and
    put back if the original cannot come back (_roll_back). The group holds QUARANTINE_LOCK."""
    q = next((i.j for i in g.inv if i.j.op == "quarantine"), None)
    if q is None:
        raise ApplyError(NO_ORIGINAL)
    if _swap_locked(j, here):
        raise ApplyError(LOCKED)
    if not aside:
        return  # already gone (planned that way): nothing to set aside
    if not libraries.is_allowed(Path(here), allowed):
        raise ApplyError(NEW_OUTSIDE)
    if executor.compressed_output_problem(here, j.size, j.mtime, j.hash) is not None:
        raise ApplyError(NEW_CHANGED)
    if executor.quarantine_copy_problem(q.dst, q.size, q.mtime, q.hash) is not None:
        raise ApplyError(executor.ORIGINAL_NOT_SAFE)
    rename_noreplace(Path(here), Path(aside))  # never over another file


def _undo_step(j: JournalOp, src: Path, dst: Path, allowed: list[Path]) -> None:
    """Reverse one journal row on disk (src / dst are the row's own paths)."""
    if j.op == "movedir":
        rename_noreplace(dst, src)  # the folder back; its rows and locks are rewritten by _run_steps
    elif j.op in ("move", "quarantine"):
        rename_noreplace(dst, src)  # never replaces a file that now sits at the old place
    elif j.op in REMOVE_OF:
        # this app made it; removed only while unchanged and the original is in place
        executor.remove_own_copy(j.op, j.src, j.dst, j.size, j.mtime, allowed)
    elif j.op in REDO_OF:
        _do(REDO_OF[j.op], src, dst, "fail")  # never overwrites
    elif j.op == "mkdir":
        try:
            os.rmdir(dst)
        except OSError:
            pass  # not empty (something else lives there now): leave it
    elif j.op == "rmdir":
        src.mkdir(parents=True, exist_ok=True)
    else:
        raise ApplyError(NOT_BACK)


ROLLED_BACK = "Put back as it was, because another step for this file failed."


class _GroupFailed(ApplyError):
    """A step of one file's group failed; `got` counts what is still put back after the
    rollback (only when the rollback itself could not run)."""

    def __init__(self, message: str, got: dict) -> None:
        super().__init__(message)
        self.got = got


def _counts_of_steps(invs: list[_Inverse]) -> dict:
    ops = [i.op for i in invs]
    return {"put_back": sum(o in ("move", "uncopy", "unhardlink", "unsymlink", *PUT_BACK_OPS) for o in ops),
            "restored": sum(o == "restore" for o in ops),
            "redone": sum(o in REDO_OF.values() for o in ops)}


def _roll_back(ch: Change, g: _Group, done: list[tuple], made: list[tuple],
               allowed: list[Path]) -> list[_Inverse]:
    """A step of this file failed: reverse the steps already done for it, newest first,
    each journaled before it runs, so the file ends as it was. Returns the steps that could
    not be reversed (the file is then partly put back, and the rows say so)."""
    db = ch.db
    stuck: list[_Inverse] = []
    for inv, j, row, made_st in reversed(done):
        if inv.op == "swap_out":  # Phase 9: the compressed file set aside goes back to its place
            rb_src, rb_dst = row.dst, row.src
        else:
            rb_src, rb_dst = (j.dst, "") if inv.op in REDO_OF.values() else (j.src, j.dst)
        rb = ch.journal(g.fid, "rollback", rb_src, rb_dst, j.size, j.mtime, undoes=row.id)
        try:
            back = Path(j.dst)
            if inv.op == "restore":
                ok = TRASH_DIR in back.parts and libraries.inside_roots(back.parent)
            else:
                ok = libraries.is_allowed(back, allowed)
            if not ok:
                raise ApplyError("The place it came from is outside your folders.")
            if inv.op == "swap_out":
                if row.dst:  # it was set aside (it was not already gone)
                    rename_noreplace(Path(row.dst), Path(row.src))
            elif inv.op in ("move", "restore"):
                rename_noreplace(j.src, j.dst)  # back to where it was; never over another file
            elif inv.op in REMOVE_OF.values():
                _do(j.op, Path(j.src), Path(j.dst), "fail")  # make the app's copy again
                revive_path(db, j.dst, j.uid)  # fix pass I (R7-I2): its row, marked gone by the Undo, is live again
            elif inv.op in REDO_OF.values():
                executor.remove_own_copy(inv.op, j.src, j.dst, made_st[0] if made_st else None,
                                         made_st[1] if made_st else None, allowed)
                mark_removed_path(db, j.dst)  # fix pass I (R7-I2)
            else:
                raise ApplyError(NOT_BACK)
        except (OSError, ApplyError, executor.RemovalRefused) as exc:
            rb.status = "failed"
            rb.error = (OCCUPIED if isinstance(exc, FileExistsError) else _plain(exc)) + \
                " This file is only partly put back."
            db.commit()
            stuck.append(inv)
            continue
        if inv.leave and inv.arrive:
            r = db.scalar(select(MediaFile).where(MediaFile.path == inv.arrive))
            if r is not None:
                r.path = inv.leave
                if r.unit_path == inv.arrive:
                    r.unit_path = inv.leave
        rb.status = "done"
        row.status, row.error = "rolled_back", ROLLED_BACK
        j.status, j.undone_at = "done", None
        db.commit()
    for mk, gone in reversed(made):
        d = Path(mk.dst)
        try:
            if not d.is_dir() or d.is_symlink() or any(d.iterdir()):
                continue
        except OSError:
            continue
        rr = ch.journal(g.fid, "rmdir", str(d), "", undoes=mk.id)
        try:
            os.rmdir(d)
        except OSError as exc:
            rr.status, rr.error = "failed", _plain(exc)
            db.commit()
            continue
        rr.status = "done"
        mk.status = "rolled_back"
        if gone is not None:
            gone.status, gone.undone_at = "done", None
        db.commit()
    return stuck


def _run_group(ch: Change, g: _Group, allowed: list[Path]) -> dict:
    """Reverse one file's rows, newest first. All or nothing per file: when a step fails,
    the steps already done for this file are rolled back (journaled).

    Phase 9 (second review): a compress group runs under executor.QUARANTINE_LOCK, so no purge
    and no other Restore of the file can interleave with it, and starts only while every row
    it reverses is still done as planned (read again under the lock)."""
    if g.kind != "compress":
        return _run_steps(ch, g, allowed)
    db = ch.db
    db.commit()  # no write transaction is held while waiting for the lock
    with executor.QUARANTINE_LOCK:
        db.expire_all()
        if any(db.get(JournalOp, inv.j.id).status != "done" for inv in g.inv):
            raise ApplyError(CHANGED_MEANWHILE)
        return _run_steps(ch, g, allowed)


def _run_steps(ch: Change, g: _Group, allowed: list[Path]) -> dict:
    db = ch.db
    m = db.get(MediaFile, g.fid) if g.fid is not None else None
    main_inv = min(g.inv, key=lambda i: i.j.id)
    main = main_inv.j
    left: list[str] = []
    arrived: list[str] = []
    done: list[tuple] = []  # (inv, original row, reversal row, (size, mtime) of what it made)
    made: list[tuple] = []  # folders made for this file
    for inv in g.inv:  # newest first
        j = db.get(JournalOp, inv.j.id)
        prev = j.status
        row = None
        try:
            if inv.arrive:
                _make_parents(ch, g, Path(inv.arrive), allowed, made)
            # Journaled before it runs (SPEC §13 rule 5): the original row says "undoing"
            # while the step is in flight, and the new row in this change says what is done.
            j.status = "undoing"
            db.commit()
            if j.op in PUT_BACK_OPS:  # Phase 10 part 4: the reversal writes the previous value (journaled first)
                if j.op == "lock":
                    row = ch.journal(g.fid, j.op, j.src, j.hash, hash=j.dst, undoes=j.id, uid=j.uid)
                else:
                    row = ch.journal(g.fid, j.op, inv.src, inv.dst, j.size, j.mtime, undoes=j.id, uid=j.uid)
                _put_back(db, j)
            elif j.op == "swap_in":  # Phase 9: set aside (src = its place, dst = where it waits)
                here = inv.src  # Phase 10 part 4: where the compressed file is now (its chain)
                aside = _aside_of(g, j, here)
                row = ch.journal(g.fid, "aside", here, aside, j.size, j.mtime, hash=j.hash, undoes=j.id,
                                 unit=j.unit)
                _swap_out(j, g, allowed, aside, here)
            else:
                row = ch.journal(g.fid, inv.op, inv.src if inv.op in ("move", "restore", "movedir") else j.src,
                                 inv.dst if inv.op in ("move", "restore", "movedir") else j.dst,
                                 j.size, j.mtime, hash=j.hash, undoes=j.id, unit=j.unit)
                if inv.op == "move" or (inv.op == "restore" and j.op == "quarantine"):
                    # Phase 10 part 4: from where the file is now, to where it goes (plan §5.3, §5.4)
                    _undo_step(j, Path(inv.dst), Path(inv.src), allowed)
                else:
                    _undo_step(j, Path(j.src), Path(j.dst), allowed)
                if j.op in REMOVE_OF:
                    mark_removed_path(db, j.dst)  # fix pass I (R7-I2): the copy the app removed has no live row
                elif j.op in REDO_OF:
                    revive_path(db, j.dst, j.uid)
        except (OSError, ApplyError, executor.RemovalRefused) as exc:
            j.status = prev  # nothing was changed by the failed step
            msg = OCCUPIED if isinstance(exc, FileExistsError) else (
                str(exc) if isinstance(exc, (ApplyError, executor.RemovalRefused)) else _plain(exc))
            if row is not None:
                row.status, row.error = "failed", msg
            else:
                ch.journal(g.fid, inv.op or "restore", inv.src, inv.dst, j.size, status="failed", error=msg,
                           unit=j.unit)
            db.commit()
            stuck = _roll_back(ch, g, done, made, allowed)
            raise _GroupFailed(msg, _counts_of_steps(stuck)) from None
        made_st = None
        if inv.op in REDO_OF.values():
            try:
                st = os.lstat(j.dst)
                made_st = (st.st_size, st.st_mtime)
            except OSError:
                pass
        if inv.leave and inv.arrive and inv.op == "movedir":
            from mediamaster.filemgr.rename import move_rows

            move_rows(db, inv.leave, inv.arrive)  # plan §8.2: rows and locks below the folder
        elif inv.op == "restore" and g.kind == "remove" and inv.arrive:
            from mediamaster.restore.follow import follow_rows

            follow_rows(db, j.uid, j.src, inv.arrive)
            if m is not None and m.state_reason == "Moved to quarantine.":
                m.state_reason = None
        elif inv.leave and inv.arrive:
            r = db.scalar(select(MediaFile).where(MediaFile.path == inv.leave))
            if r is not None:
                r.path = inv.arrive
                if r.unit_path == inv.leave:
                    r.unit_path = inv.arrive
        j.status, j.undone_at = "undone", utcnow()
        row.status = "done"
        db.commit()
        done.append((inv, j, row, made_st))
        if inv.leave:
            left.append(inv.leave)
        if inv.arrive:
            arrived.append(inv.arrive)
    # Every step of this file ran: rows they reversed come back into effect.
    for _mk, gone in made:
        if gone is not None:
            _restore_prior(db, gone)
    for _inv, j, _row, _st in done:
        _restore_prior(db, j)
    db.commit()
    for nj in g.nfo:  # Phase 7: NFO files this app wrote; never fatal to the undo
        if g.kind in ("sort", "sort_auto"):
            _undo_nfo(db, nj, main.dst, allowed, ch)
    if g.kind == "compress":  # Phase 9: the original is back; the compressed file set aside goes
        from mediamaster.compress import swap

        swap.drop_asides(db, ch, g.unit)
    _remove_left_folders(ch, g, left, allowed)
    # DB state follows the files.
    if g.kind in ("sort", "sort_auto") and m is not None:
        if main.op == "move":
            m.path = main.src
            m.unit_path = main.src
            owner = _owning_rule(db, main.src)
            if owner is not None:
                m.watch_rule_id = owner.id
        plan = db.scalar(select(PlanRow).where(PlanRow.media_file_id == m.id))
        if plan is not None:
            plan.status, plan.src = "held", m.path
            plan.reason = "Put back by Undo; it stays here until you sort it."
        m.state, m.state_reason = "planned", "Put back by Undo; it stays here until you sort it."
        db.commit()
    elif g.kind == "undo" and m is not None:
        plan = db.scalar(select(PlanRow).where(PlanRow.media_file_id == m.id))
        if plan is not None:
            plan.status, plan.reason = "applied", None
        _settle_sorted(db, m, main.src if main.op == "move" else None)
        db.commit()
    elif g.kind == "duplicates":
        restored = [i.arrive for i in g.inv if i.op == "restore" and i.arrive]
        executor.after_restore(db, g.batch, restored + [i.arrive for i in g.inv
                                                        if i.op == "move" and i.arrive])
    elif g.kind == "compress":  # Phase 9: the original is back; rows follow
        from mediamaster.compress import swap

        swap.after_restore(db, g)
    return _counts_of_steps(g.inv)


def _mark_item(ctx, g, state: str, reason: str | None = None) -> None:
    """The revert job's item for this file (listed by the route as `g.inv[0].src`) follows its outcome,
    so the job's items are all settled when its body returns (runner._finish: `stopped` is not a
    normal end)."""
    if ctx is None:
        return
    from mediamaster.activity.runner import runner

    runner.mark_item(ctx.job_id, g.inv[0].src, state, reason)


def revert_ops(db: Session, ops: list[JournalOp], *, kind: str, preview: bool = False,
               token: str | None = None, trigger: str = "user", title: str | None = None,
               job_id: int | None = None, ctx=None) -> dict:
    """Plan, then preview or run, the reversal of these journal rows as one change. As a job (`job_id`,
    `ctx`), the plan is made by the job and a pause or stop is taken between files; the change is
    finished either way, so the steps done stay in History."""
    from mediamaster.history import change_of, check_token, preview_payload

    allowed = libraries.allowed_roots(db)
    ops = [j for j in ops if j.status == "done"]  # a later change owns the file now (R2-I2)
    groups = plan_revert(db, ops, allowed, job_id=job_id)
    if not groups:  # every file of the change has a later change (superseded rows are not offered)
        raise RevertRefused([{"path": "", "reason": NOTHING_TO_REVERT, "op_id": None}])
    steps = [s for g in groups for s in g.steps()]
    if preview:
        return preview_payload(steps, title=title)
    check_token(db, steps, token)
    refused = [{"path": g.path, "reason": g.refused, "op_id": g.first_id} for g in groups if g.refused]
    ran: set[tuple[str, int | None]] = set()  # (batch, file) of the groups whose revert ran
    if len(refused) == len(groups):
        raise RevertRefused(refused)
    ch = Change(db, uuid.uuid4().hex, kind, trigger, title)
    _REVIVED.pop(id(db), None)
    out = {"put_back": 0, "restored": 0, "redone": 0}
    batches = {j.batch for j in ops}
    from mediamaster.activity.runner import Stopped

    try:
        for g in groups:
            if g.refused:
                for inv in g.inv:
                    ch.journal(g.fid, inv.op or "restore", inv.src, inv.dst, inv.j.size, status="refused",
                               error=g.refused, unit=inv.j.unit)
                continue
            if ctx is not None:
                ctx.checkpoint()  # a pause or a stop is taken between files
            try:
                got = _run_group(ch, g, allowed)
                ran.add((g.batch, g.fid))  # only a file whose revert ran brings its rows back (P4-M1)
                _supersede_after_move_revert(db, g, ch.batch, batches)
                _mark_item(ctx, g, "done")
            except ApplyError as exc:
                db.rollback()
                refused.append({"path": g.path, "reason": str(exc), "op_id": g.first_id})
                got = getattr(exc, "got", None) or {}
                _mark_item(ctx, g, "failed", str(exc))
                if g.kind == "compress":  # Phase 9: a Restore that stopped partway is not "done"
                    from mediamaster.compress import swap

                    swap.reconcile(db, g.unit)
            for k, v in got.items():
                out[k] += v
    except Stopped:  # a stop leaves the steps done so far in History; any other fault is left as it was
        # R2-M3: a stop before every planned file ran leaves the change partial (plan §3.4)
        planned = sum(1 for g in groups if not g.refused)
        ch.finish(title, status="partial" if len(ran) < planned else None)
        raise
    row = ch.finish(title)
    # A change none of whose files is still in effect is reverted (by this change).
    from mediamaster.history import mark_reverted

    mark_reverted(db, batches, row.id if row else None)
    # Phase 10 part 4 (plan §5.5): reverting a restore brings the rows it superseded back in effect.
    from mediamaster.restore import follow

    # R3-M6: the rows a revert superseded are marked with that revert's batch, so reverting a revert brings
    # them back too (any kind of change); only the files whose revert ran (P4-M1)
    for b in batches:
        follow.revive(db, b, fids={fid for bb, fid in ran if bb == b})
    # Changes whose rows came back into effect (an Undo was reverted) are live again.
    back = _REVIVED.pop(id(db), set())
    for b in back - batches:
        cs = change_of(db, b)
        if cs is not None and cs.reverted_at is not None:
            cs.reverted_at, cs.reverted_by = None, None
    db.commit()
    return {"preview": False, "status": row.status if row else "failed",
            "change_id": row.id if row else None, "batch": ch.batch, **out,
            "refused": refused[:200]}


def _latest_sort_op(db: Session, file_id: int) -> JournalOp | None:
    """The file's newest sort operation still in effect (reversal rows carry `undoes`)."""
    return db.scalar(select(JournalOp).where(
        JournalOp.media_file_id == file_id, JournalOp.status == "done",
        JournalOp.op.in_(SORT_FILE_OPS), JournalOp.undoes.is_(None),
        ~JournalOp.batch.like("dup-%")).order_by(JournalOp.id.desc()))


def undo_file(db: Session, file_id: int, *, preview: bool = False, token: str | None = None,
              trigger: str = "user", job_id: int | None = None, ctx=None) -> dict:
    """Undo the latest applied batch of operations for one file (SPEC §4.6). Recorded as an
    `undo` change; folders the sort made are removed once empty."""
    from mediamaster import history

    last = _latest_sort_op(db, file_id)
    if last is None:
        raise ApplyError("There is nothing to undo for this file.")
    ops = list(db.scalars(select(JournalOp).where(JournalOp.media_file_id == file_id,
                                                  JournalOp.batch == last.batch,
                                                  JournalOp.status == "done")))
    # History's rules (window, kind, backfilled, overlap): raises HistoryRefused.
    history.guard(db, history.change_of(db, last.batch), ops)
    res = revert_ops(db, ops, kind="undo", preview=preview, token=token, trigger=trigger, job_id=job_id, ctx=ctx)
    if not res["preview"]:
        moved = res["put_back"] + res["restored"] + res["redone"]
        if res["refused"] and not moved:
            raise ApplyError(res["refused"][0]["reason"])  # nothing moved: 409
        res["undone"] = len(ops) if not res["refused"] else moved
    res["batch"] = last.batch
    return res


def crossed_library_ops(db: Session) -> tuple[list[JournalOp], list[int]]:
    """The journal rows of every video mediaMaster sorted from one library folder into another and that
    still sits where the sort put it, with its sidecars: what `put_back_crossed` reverts."""
    from mediamaster.organize import libraries

    rs = libraries.roots(db)
    ops: list[JournalOp] = []
    fids: list[int] = []
    moves = db.execute(select(JournalOp.media_file_id, JournalOp.batch, JournalOp.src, JournalOp.dst)
                       .join(MediaFile, MediaFile.id == JournalOp.media_file_id)
                       .where(JournalOp.op == "move", JournalOp.status == "done", MediaFile.path == JournalOp.dst,
                              MediaFile.role == "video", MediaFile.gone_at.is_(None))).all()
    for fid, batch, src, dst in moves:
        if fid in fids or not libraries.crosses_library(rs, src, dst):
            continue
        last = _latest_sort_op(db, fid)
        if last is None or last.batch != batch:
            continue  # sorted again since: the latest sort decides
        fids.append(fid)
        ops.extend(db.scalars(select(JournalOp).where(JournalOp.media_file_id == fid, JournalOp.batch == batch,
                                                      JournalOp.status == "done")))
    return ops, fids


def put_back_crossed(db: Session, *, preview: bool = False, token: str | None = None, trigger: str = "user",
                     job_id: int | None = None, ctx=None) -> dict:
    """By default, a file is never moved out of its library. Files sorted across libraries
    before the rule go back where they were, as ONE `undo` change (History can revert it). History's
    last-N window does not apply: it limits everyday Undo, and this corrects moves the rule forbids."""
    ops, fids = crossed_library_ops(db)
    if not ops:
        return {"preview": preview, "files": 0, "put_back": 0, "refused": [], "ops": [], "total_ops": 0}
    res = revert_ops(db, ops, kind="undo", preview=preview, token=token, trigger=trigger, job_id=job_id, ctx=ctx)
    res["files"] = len(fids)
    return res


def _undo_nfo(db: Session, j: JournalOp, video_dst: str, allowed: list[Path],
              ch: Change | None = None) -> None:
    """Remove an NFO this app wrote, through the executor, only while it is unchanged; a
    changed one is kept and the row says why; a tvshow.nfo that other sorted episodes still
    use is handed to one of them."""
    from mediamaster.organize import nfo

    if nfo.hand_over(db, j, video_dst):  # tvshow.nfo: other episodes still use it
        db.commit()
        return
    j.status = "undoing"
    db.commit()
    row = ch.journal(j.media_file_id, "unnfo", j.dst, "", j.size, j.mtime, undoes=j.id) if ch else None
    keep = None
    try:
        executor.remove_own_nfo(j.dst, j.size, j.mtime, allowed, nfo.MARKER)
    except executor.RemovalRefused as exc:
        keep = str(exc)
    if keep is not None:
        j.status, j.error = "kept", keep
        if row is not None:
            row.status, row.error = "kept", keep
    else:
        j.status = "undone"
        if row is not None:
            row.status = "done"
    j.undone_at = utcnow()
    db.commit()


def _owning_rule(db: Session, path: str) -> WatchRule | None:
    best = None
    for r in db.scalars(select(WatchRule)):
        if Path(path).is_relative_to(r.path) and (best is None or len(r.path) > len(best.path)):
            best = r
    return best


def undo_batch(db: Session, batch: str, *, preview: bool = False, token: str | None = None,
               trigger: str = "user", job_id: int | None = None, ctx=None) -> dict:
    """Undo every file of one batch, as one `undo` change, under History's rules (window,
    kind, backfilled, overlap: raises HistoryRefused)."""
    from mediamaster import history

    ops = list(db.scalars(select(JournalOp).where(JournalOp.batch == batch, JournalOp.status == "done")))
    history.guard(db, history.change_of(db, batch))
    try:
        res = revert_ops(db, ops, kind="undo", preview=preview, token=token, trigger=trigger, job_id=job_id, ctx=ctx)
    except RevertRefused as exc:
        return {"preview": False, "undone_files": 0, "errors": [r["reason"] for r in exc.refused][:20],
                "refused": exc.refused[:200]}
    if res["preview"]:
        return res
    res["undone_files"] = res["put_back"] + res["redone"]
    res["errors"] = [r["reason"] for r in res["refused"]][:20]
    return res
