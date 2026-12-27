"""Auto-sort only the reviewed batch from the server's Left to sort listing."""
import hashlib
import json
import os
import stat
from collections import Counter
from pathlib import Path

from sqlalchemy import select

from mediamaster.activity.runner import runner
from mediamaster.filemgr.listing import listing_stmt
from mediamaster.filemgr.locks import LockSnapshot
from mediamaster.models import MediaFile, PlanRow
from mediamaster.organize import libraries, views
from mediamaster.organize.apply import PlannedSort, _check_one, sort_steps
from mediamaster.organize.plan import compute_target, naming_config, sidecar_targets

BATCH = 250


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _check_pair(src, dst, action, allowed, locks, job_id):
    for path in (src, dst):
        if (not path.is_absolute() or path.resolve() != path or not libraries.is_allowed(path, allowed)):
            raise ValueError("Unsafe path")
        if locks.check(str(path)) is not None:
            raise ValueError("Locked")
        if runner.claimed_by(str(path), job_id) is not None:
            raise ValueError("In use by another job")
    st = src.lstat()
    if not stat.S_ISREG(st.st_mode) or not st.st_size:
        raise ValueError("Not a regular, non-empty file")
    try:
        dst.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Destination exists")
    parent = dst.parent
    while not parent.exists():
        if parent.is_symlink() or parent in allowed or parent == parent.parent:
            raise ValueError("Missing or unsafe destination folder")
        parent = parent.parent
    if not parent.is_dir():
        raise ValueError("Invalid destination folder")
    if (not os.access(src, os.R_OK) or not os.access(parent, os.W_OK | os.X_OK)
            or (action == "move" and not os.access(src.parent, os.W_OK | os.X_OK))):
        raise PermissionError
    if action in ("hardlink", "move") and st.st_dev != parent.stat().st_dev:
        raise ValueError("Different drives")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def inspect_plan(db, m, plan, status, roots, allowed, locks, job_id=None):
    if status == "duplicate" or m.duplicate_of is not None or (plan and plan.status == "duplicate"):
        raise ValueError("Duplicate")
    if plan and plan.status == "held":
        raise ValueError("Held")
    home = libraries._home(roots, m.path)
    if home and not home.organize_in_place:
        raise ValueError("Permission: outbound sorting off for Other" if home.category == "other"
                         else "Permission: organize in place is off")
    if m.state != "planned" or not plan or plan.status != "planned":
        raise ValueError("Not planned")
    if plan.action not in ("move", "hardlink", "copy", "symlink") or plan.src != m.path:
        raise ValueError("Invalid or outdated plan")
    target = libraries._home(roots, plan.dst)
    if not target or target.category == "other":
        raise ValueError("Invalid destination library")
    src, dst = Path(plan.src), Path(plan.dst)
    identity = _check_pair(src, dst, plan.action, allowed, locks, job_id)
    if identity[:2] != (m.dev, m.inode):
        raise ValueError("File replaced since scan")
    reason = _check_one(plan, m, allowed, locks=locks, roots=roots)
    if reason:
        raise ValueError(reason)
    if home and home.category == "other":
        with db.no_autoflush:
            current = compute_target(db, m, naming_config(db))
        if current.error or current.dst != dst or current.action != "move" or plan.action != "move":
            raise ValueError("Other: match or move destination changed")
    sides = json.loads(plan.sidecars or "[]")
    paths = list(db.scalars(select(MediaFile.path).where(
        MediaFile.parent_id == m.id, MediaFile.role == "sidecar", MediaFile.gone_at.is_(None)
    ).order_by(MediaFile.id)))
    if sides != sidecar_targets(m, dst, paths):
        raise ValueError("Unsafe or outdated sidecars")
    pairs = []
    stamps = [identity]
    for a, z in sides:
        if (libraries._home(roots, a) != home or libraries._home(roots, z) != target
                or not Path(a).is_relative_to(src.parent)):
            raise ValueError("Unsafe sidecar path")
        pairs.append((Path(a), Path(z)))
        stamps.append(_check_pair(Path(a), Path(z), plan.action, allowed, locks, job_id))
    fingerprint = _digest([m.id, plan.id, plan.src, plan.dst, plan.action, sides, stamps,
                           home.id if home else None, target.id])
    return PlannedSort(plan, m, None, pairs), fingerprint, stamps


def recheck(db, ps, job_id):
    stmt, _, _ = listing_stmt(db, "left", None, for_sort=True)
    row = db.execute(stmt.with_only_columns(MediaFile, PlanRow, views.STATUS)
                     .where(PlanRow.id == ps.plan.id).execution_options(populate_existing=True)).first()
    if row is None:
        return None
    try:
        checked, stamp, _ = inspect_plan(db, *row, libraries.roots(db), libraries.allowed_roots(db),
                                         LockSnapshot(db), job_id)
    except (OSError, ValueError, RuntimeError, TypeError):
        return None
    return checked if stamp == ps.fingerprint else None


def _selected(mode, keys, m, group):
    if mode == "view":
        return True
    hit = (f"f:{m.id}" in keys or f"G:{group}" in keys
           or any(f"d:{p}" in keys for p in Path(m.path).parents))
    return hit if mode == "selected" else not hit


def build(db, body, filters):
    stmt, _, _ = listing_stmt(db, "left", body.q, folder=body.folder, filters=filters, recursive=True, for_sort=True)
    stmt = stmt.with_only_columns(MediaFile, PlanRow, views.STATUS, views._group_key_sql()).order_by(MediaFile.id)
    roots, allowed, locks = libraries.roots(db), libraries.allowed_roots(db), LockSnapshot(db)
    keys = set(body.keys)
    reasons = Counter()
    planned, fingerprints = [], []
    used = set()
    eligible = 0
    last = None
    for m, plan, status, group in db.execute(stmt.execution_options(yield_per=500)):
        if m.id == last or not _selected(body.mode, keys, m, group):
            continue
        last = m.id
        try:
            ps, stamp, identities = inspect_plan(db, m, plan, status, roots, allowed, locks)
            resources = [i[:2] for i in identities] + [plan.dst] + [str(z) for _, z in ps.sidecars]
            if len(set(resources)) != len(resources) or not used.isdisjoint(resources):
                raise ValueError("Duplicate source or destination")
            used.update(resources)
        except PermissionError:
            reasons["Permission denied"] += 1
        except FileNotFoundError:
            reasons["Missing file"] += 1
        except (OSError, RuntimeError, TypeError):
            reasons["Unsafe or inaccessible path"] += 1
        except ValueError as exc:
            reasons[str(exc)] += 1
        else:
            eligible += 1
            if len(planned) < BATCH:
                planned.append(ps)
                fingerprints.append(stamp)
    scope = body.model_dump(exclude={"preview", "preview_token", "file_ids"})
    payload = dict(preview=True, eligible=eligible, skipped=sum(reasons.values()), reasons=dict(reasons),
                   file_ids=[ps.m.id for ps in planned], ops=[s.public() for s in sort_steps(planned)],
                   preview_token=_digest([scope, fingerprints, reasons, eligible]))
    return payload, planned, fingerprints
