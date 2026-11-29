"""The journaled swap (plan §2.3), the queue's plan step (`plan_jobs`, used for the preview
and the run), the DB follow-up after a swap and after a restore (§3.5), and the purge of
compress originals (§3.3), which shares Phase 8's purge loop (`history.purge_rows`).

Swap order, the original recoverable at every instant:
1. journal `quarantine` → rename_noreplace(original, quarantine path) → row done;
2. journal `swap_in` (size, mtime, fingerprint of the new file) → rename_noreplace(.part,
   final path) → row done.
If step 2 fails, the original is put back (journaled `rollback`). A crash between the two
is handled at startup (compress.service.recover)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediamaster.compress import ACTIVE, PART_SUFFIX, human, keep_days, plural
from mediamaster.duplicates import executor
from mediamaster.history import Change, Step
from mediamaster.models import ChangeSet, CompressCandidate, CompressJob, JournalOp, LibraryRoot, MediaFile, utcnow
from mediamaster.organize import libraries
from mediamaster.organize.apply import ApplyError, rename_noreplace

ROLLED_BACK = "Put back as it was, because the new file could not take its place."


class SwapFailed(Exception):
    pass


# --- the plan step (preview and run) --------------------------------------------------------


def out_path_of(c: CompressCandidate) -> str:
    p = Path(c.path)
    return str(p.with_name(p.stem + (c.out_ext or p.suffix)))


def _active_ids(db: Session) -> set[int]:
    return set(db.scalars(select(CompressJob.candidate_id).where(CompressJob.status.in_(ACTIVE))))


def plan_jobs(db: Session, *, kind: str, candidate_ids: list[int] | None = None, all_: bool = False,
              q: str | None = None) -> tuple[list[Step], list[CompressCandidate | None], list[dict]]:
    """Check each file now and list what would be queued. Changes nothing."""
    if all_:
        query = select(CompressCandidate).where(CompressCandidate.kind == kind, CompressCandidate.state == "ready",
                                                CompressCandidate.gone.is_(False))
        if q:
            query = query.where(CompressCandidate.path.contains(q, autoescape=True))
        cands: list[CompressCandidate | None] = list(db.scalars(query.order_by(CompressCandidate.id)))
        ids = [c.id for c in cands]
    else:
        ids = list(dict.fromkeys(candidate_ids or []))
        rows = {c.id: c for c in db.scalars(select(CompressCandidate).where(CompressCandidate.id.in_(ids)))}
        cands = [rows.get(i) for i in ids]
    allowed = libraries.allowed_roots(db)
    active = _active_ids(db)
    op = "compress" if kind == "video" else "optimize"
    steps, refused = [], []
    for cid, c in zip(ids, cands):
        why = None
        if c is None:
            steps.append(Step(op, "", "", None, "refused", "There is no such file."))
            refused.append({"id": cid, "reason": "There is no such file."})
            continue
        if c.kind != kind:
            why = "This is not a video." if kind == "video" else "This is not an image."
        elif c.gone:
            why = "The file is no longer there; scan again."
        elif not libraries.is_allowed(Path(c.path), allowed):
            why = "This file is outside your folders."
        elif c.id in active:
            why = "Already in the queue."
        elif c.state == "done":
            why = "This file was already compressed."
        elif c.state != "ready":
            why = f"This file can't be compressed: {c.reason or 'it is not ready'}"
        else:
            try:
                st = os.lstat(c.path)
                if st.st_size != c.size or abs(st.st_mtime - c.mtime) >= 1e-3:
                    why = "The file changed since the scan; scan again."
            except OSError:
                why = "The file is no longer there; scan again."
        if why:
            refused.append({"id": c.id, "reason": why})
        steps.append(Step(op, c.path, out_path_of(c), c.size, "refused" if why else "ok", why))
    return steps, cands, refused


def preview_extra(db: Session, kind: str, steps: list[Step], cands: list, preset: str) -> dict:
    from mediamaster.compress.scan import est_saving

    ok = [(s, c) for s, c in zip(steps, cands) if s.will == "ok" and c is not None]
    n = len(ok)
    noun = plural(n, "video", "videos") if kind == "video" else plural(n, "image", "images")
    est = sum(est_saving(c, preset) or 0 for _s, c in ok) if kind == "video" else None
    return {"title": f"{'Compress' if kind == 'video' else 'Optimize'} {noun}",
            "bytes": sum(s.size or 0 for s, _c in ok), "est_saving_bytes": est,
            "container_changes": sum(1 for s, _c in ok if s.dst != s.src),
            "keep_originals_days": keep_days(db)}


def create_jobs(db: Session, kind: str, steps: list[Step], cands: list, *, preset: str, codec: str) -> list[int]:
    out = []
    now = utcnow()
    for s, c in zip(steps, cands):
        if s.will != "ok" or c is None:
            continue
        j = CompressJob(kind=kind, candidate_id=c.id, path=c.path, out_path=s.dst, status="queued",
                        preset=preset if kind == "video" else None, codec=codec if kind == "video" else None,
                        src_codec=c.codec, src_bytes=c.size, src_mtime=c.mtime, created_at=now)
        db.add(j)
        c.state = "queued"
        db.flush()
        out.append(j.id)
    db.commit()
    return out


# --- the swap ----------------------------------------------------------------------------------


def _root_of(db: Session, path: str) -> LibraryRoot | None:
    rp = Path(path).parent.resolve() / Path(path).name
    best = None
    for r in db.scalars(select(LibraryRoot)):
        base = Path(r.path).resolve()
        if rp.is_relative_to(base) and rp != base and (best is None or len(str(base)) > len(best[1])):
            best = (r, str(base))
    return best[0] if best else None


def _fid(db: Session, path: str) -> int | None:
    return db.scalar(select(MediaFile.id).where(MediaFile.path == path))


def swap(db: Session, ch: Change, job: CompressJob) -> tuple[JournalOp, JournalOp]:
    """Original to quarantine, then the new file takes the final name. Raises SwapFailed with
    the plain words (nothing lost: the original is at its path or whole in quarantine)."""
    from mediamaster.duplicates.hashing import fingerprint

    src, part, final = Path(job.path), Path(job.part_path or ""), Path(job.out_path)
    allowed = libraries.allowed_roots(db)
    for p in (src, part, final):
        if not libraries.is_allowed(p, allowed):
            raise SwapFailed("This file is outside your folders.")
    root = _root_of(db, job.path)
    if root is None:
        raise SwapFailed("This file is outside your folders.")
    if final != src and os.path.lexists(final):
        raise SwapFailed(f"A file named {final.name} is already there, so nothing was replaced.")
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    target = executor._trash_target(src, root, today)
    if not libraries.inside_roots(target.parent.parent):
        raise SwapFailed("The quarantine folder would be outside the folders mediaMaster may use.")
    st = os.lstat(src)
    fp = fingerprint(src)
    fid = _fid(db, str(src))
    job.status = "swapping"
    db.commit()
    q = ch.journal(fid, "quarantine", str(src), str(target), st.st_size, st.st_mtime, hash=fp, unit=job.id)
    job.op_id, job.batch, job.change_id = q.id, ch.batch, ch.id
    db.commit()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)  # the app's own area (as Phase 8)
        rename_noreplace(src, target)  # same drive as the library: a rename, never a copy
    except (OSError, ApplyError) as exc:
        q.status, q.error = "failed", str(exc)
        db.commit()
        if getattr(exc, "errno", None) == 18:  # EXDEV
            raise SwapFailed("The quarantine folder is on another drive, so nothing was moved.") from None
        raise SwapFailed(f"The original could not be moved to quarantine ({exc}).") from None
    q.status = "done"
    db.commit()
    pst = os.lstat(part)
    pfp = fingerprint(part)
    s = ch.journal(fid, "swap_in", str(part), str(final), pst.st_size, pst.st_mtime, hash=pfp, unit=job.id)
    try:
        rename_noreplace(part, final)
    except (OSError, ApplyError) as exc:
        s.status, s.error = "failed", str(exc)
        db.commit()
        rb = ch.journal(fid, "rollback", str(target), str(src), st.st_size, st.st_mtime, hash=fp, undoes=q.id,
                        unit=job.id)
        try:
            rename_noreplace(target, src)
        except (OSError, ApplyError) as exc2:
            rb.status = "failed"
            rb.error = f"{exc2}. The original stays whole in quarantine at {target}."
            db.commit()
            raise SwapFailed(f"Something appeared at {final.name} during the swap and the original could not "
                             f"be put back; it is whole in quarantine and can be restored from History.") from None
        rb.status = "done"
        q.status, q.error = "rolled_back", ROLLED_BACK
        db.commit()
        raise SwapFailed(f"A file named {final.name} appeared during the swap; the original was put back and "
                         "nothing was replaced.") from None
    s.status = "done"
    db.commit()
    return q, s


def after_swap(db: Session, job: CompressJob, cand: CompressCandidate | None, codec: str) -> None:
    """DB follow-up (plan §3.5): the media_file row and the candidate follow the new file."""
    final = job.out_path
    try:
        st = os.stat(final)
    except OSError:
        return
    m = db.scalar(select(MediaFile).where(MediaFile.path == job.path))
    if m is not None and (final == job.path or db.scalar(select(MediaFile.id).where(MediaFile.path == final)) is None):
        if m.unit_path == m.path:
            m.unit_path = final
        m.path = final
        m.size, m.mtime, m.dev, m.inode = st.st_size, st.st_mtime, st.st_dev, st.st_ino
        m.fingerprint = m.full_hash = m.fingerprint_key = m.media_info = m.probe_key = None
        m.updated_at = utcnow()
    if cand is not None:
        if final != cand.path:
            other = db.scalar(select(CompressCandidate).where(CompressCandidate.path == final,
                                                              CompressCandidate.id != cand.id))
            if other is not None:
                db.delete(other)
                db.flush()
            cand.path = final
        cand.size, cand.mtime = st.st_size, st.st_mtime
        cand.codec = codec
        cand.out_ext = Path(final).suffix.lower()
        cand.verdict, cand.state, cand.reason_code, cand.reason = "done", "done", "done", None
        cand.last_status, cand.last_size, cand.last_mtime, cand.last_error = "done", st.st_size, st.st_mtime, None
        cand.test = None
    job.out_bytes = st.st_size
    db.commit()


def after_restore(db: Session, g) -> None:
    """History restored one compress job's file (apply._run_group, g.kind == "compress"):
    the original is back at its path; the media_file row, the job and the candidate follow."""
    job = db.get(CompressJob, g.unit) if g.unit is not None else None
    q = next((i.j for i in g.inv if i.j.op == "quarantine"), None)
    s = next((i.j for i in g.inv if i.j.op == "swap_in"), None)
    if q is None:
        db.commit()
        return
    original, final = q.src, (s.dst if s is not None else (job.out_path if job else q.src))
    try:
        st = os.stat(original)
    except OSError:
        db.commit()
        return
    m = db.scalar(select(MediaFile).where(MediaFile.path == final))
    if m is not None and (final == original or db.scalar(select(MediaFile.id).where(MediaFile.path == original)) is None):
        if m.unit_path == m.path:
            m.unit_path = original
        m.path = original
        m.size, m.mtime, m.dev, m.inode = st.st_size, st.st_mtime, st.st_dev, st.st_ino
        m.fingerprint = m.full_hash = m.fingerprint_key = m.media_info = m.probe_key = None
        m.gone_at, m.updated_at = None, utcnow()
    if job is not None:
        job.status = "restored"
        cand = db.get(CompressCandidate, job.candidate_id)
        if cand is not None:
            if cand.path != original:
                other = db.scalar(select(CompressCandidate).where(CompressCandidate.path == original,
                                                                  CompressCandidate.id != cand.id))
                if other is not None:
                    db.delete(other)
                    db.flush()
                cand.path = original
            from mediamaster.compress import commands
            from mediamaster.compress.scan import WORDS

            cand.size, cand.mtime = st.st_size, st.st_mtime
            cand.codec = job.src_codec or cand.codec
            ext = Path(original).suffix.lower()
            cand.out_ext = commands.output_ext(ext, cand.codec) if cand.kind == "video" else ext
            cand.verdict, cand.state, cand.reason_code = "skipped", "restored", "restored"
            cand.reason = WORDS["restored"]
            cand.last_status, cand.last_size, cand.last_mtime, cand.last_error = "restored", st.st_size, st.st_mtime, None
            cand.test = None
    db.commit()
    from mediamaster.events import bus

    bus.publish("compress", {"type": "totals"})


# --- titles -------------------------------------------------------------------------------------


def run_title(db: Session, batch: str) -> str:
    """"Compressed 12 videos, saved 4.2 GB" / "Optimized 340 images, saved 120 MB"."""
    rows = db.execute(select(CompressJob.kind, CompressJob.src_bytes, CompressJob.out_bytes).where(
        CompressJob.batch == batch, CompressJob.op_id.is_not(None),
        CompressJob.status.in_(("done", "restored")))).all()
    if not rows:
        swaps = db.scalar(select(func.count()).select_from(JournalOp).where(
            JournalOp.batch == batch, JournalOp.op == "swap_in", JournalOp.status == "done")) or 0
        return f"Compressed {plural(swaps, 'file', 'files')}"
    saved = sum(max(0, (a or 0) - (b or 0)) for _k, a, b in rows)
    videos = sum(1 for k, _a, _b in rows if k == "video")
    images = len(rows) - videos
    if videos and images:
        return f"Compressed {plural(videos, 'video', 'videos')} and optimized {plural(images, 'image', 'images')}, saved {human(saved)}"
    if images:
        return f"Optimized {plural(images, 'image', 'images')}, saved {human(saved)}"
    return f"Compressed {plural(videos, 'video', 'videos')}, saved {human(saved)}"


def purge_title(n: int) -> str:
    return f"Cleared {plural(n, 'compressed original', 'compressed originals')} from quarantine"


# --- purge of compress originals (plan §3.3) ----------------------------------------------------


def originals(db: Session, *, job_ids: list[int] | None = None, kind: str | None = None,
              older_than: datetime | None = None) -> list[JournalOp]:
    """Compress `quarantine` rows still done (the original still in quarantine)."""
    q = (select(JournalOp).join(ChangeSet, ChangeSet.batch == JournalOp.batch)
         .where(ChangeSet.kind == "compress", JournalOp.op == "quarantine", JournalOp.status == "done"))
    if job_ids is not None:
        q = q.where(JournalOp.unit.in_(job_ids))
    if kind:
        q = q.where(JournalOp.unit.in_(select(CompressJob.id).where(CompressJob.kind == kind)))
    rows = list(db.scalars(q.order_by(JournalOp.id)))
    if older_than is not None:
        out = []
        for j in rows:
            when = j.created_at
            if when is not None and when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            if when is not None and when < older_than:
                out.append(j)
        rows = out
    return rows


def _mark_purged(db: Session):
    def after(j: JournalOp) -> None:
        if j.unit is not None:
            job = db.get(CompressJob, j.unit)
            if job is not None:
                job.purged_at = utcnow()
                db.commit()
    return after


def purge_originals(db: Session, *, preview: bool | None, token: str | None, job_ids: list[int] | None = None,
                    kind: str | None = None, now: datetime | None = None, trigger: str = "user",
                    automatic: bool = False, ch: Change | None = None) -> dict:
    """"Purge now" (ignores the day limit) or the automatic purge (older than
    compress_keep_originals_days). Same loop as Phase 8's cleanup (history.purge_rows)."""
    from mediamaster.history import purge_rows

    now = now or utcnow()
    older = None
    if automatic:
        days = keep_days(db)
        if days < 0:
            return {"preview": False, "deleted": 0, "failed": 0, "bytes": 0, "change_id": None}
        older = now - timedelta(days=days)
    cands = originals(db, job_ids=job_ids, kind=kind, older_than=older)
    if automatic and not cands:
        return {"preview": False, "deleted": 0, "failed": 0, "bytes": 0, "change_id": None}
    n = len(cands)
    size = sum(j.size or 0 for j in cands)
    out = purge_rows(db, cands, preview=preview, token=token, trigger=trigger,
                     preview_title=f"Delete {plural(n, 'original', 'originals')} from quarantine",
                     title=purge_title, extra={"bytes": size}, ch=ch, after=_mark_purged(db))
    if not out.get("preview"):
        from mediamaster.events import bus

        bus.publish("compress", {"type": "totals"})
    return out


def next_purge_at(db: Session, run_at: tuple[int, int] = (3, 30)) -> str | None:
    """When the nightly maintenance will next clear an original (null when keep is -1, nothing
    waits, or preview mode is on)."""
    from mediamaster.settings_store import get_setting

    days = keep_days(db)
    if days < 0 or get_setting(db, "dry_run"):
        return None
    oldest = db.scalar(select(func.min(JournalOp.created_at)).join(ChangeSet, ChangeSet.batch == JournalOp.batch)
                       .where(ChangeSet.kind == "compress", JournalOp.op == "quarantine", JournalOp.status == "done"))
    if oldest is None:
        return None
    if oldest.tzinfo is None:
        oldest = oldest.replace(tzinfo=UTC)
    due = (oldest + timedelta(days=days)).astimezone()  # local time, like the maintenance timer
    now = datetime.now().astimezone()
    t = max(due, now)
    run = t.replace(hour=run_at[0], minute=run_at[1], second=0, microsecond=0)
    if run < t:
        run += timedelta(days=1)
    return run.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def part_of(final: str) -> str:
    return final + PART_SUFFIX


def test_json(c: CompressCandidate) -> dict | None:
    try:
        return json.loads(c.test) if c.test else None
    except ValueError:
        return None
