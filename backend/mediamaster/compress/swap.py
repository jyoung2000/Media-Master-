"""The journaled swap (plan §2.3), the queue's plan step (`plan_jobs`, used for the preview
and the run), the DB follow-up after a swap and after a restore (§3.5), and the purge of
compress originals (§3.3), which shares Phase 8's purge loop (`history.purge_rows`).

Swap order, the original recoverable at every instant:
1. journal `quarantine` → rename_noreplace(original, quarantine path) → row done;
2. journal `swap_in` (size, mtime, fingerprint of the new file) → rename_noreplace(.part,
   final path) → row done.
If step 2 fails, the original is put back (journaled `rollback`). Any other error after
step 1, and a crash between the two, are settled from the disk (`settle`): at once by the
service, or at startup by compress.service.recover.

The rule that keeps a user's original safe (fix pass after the Phase 9 review): an original
leaves quarantine for good only when the compressed file that replaces it is provably in
place (its `swap_in` row done, the file there unchanged since the swap) and the job is done
(`originals`, `replacement_problem`). Until then it stays in quarantine, restorable.

Second review: the purge and a Restore could still interleave (each checked the other's file,
then removed its own). Now every removal of an original from quarantine or of a compressed file
takes `executor.QUARANTINE_LOCK` and re-checks its precondition under it, immediately before the
removal; the swap and `settle` hold it while they move the two files; a Restore sets the
compressed file aside in quarantine (`aside_path`) and removes it last, once the original is
back at its path (`drop_asides`). docs/plans/phase9-plan.md §2.1 lists every caller."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session, aliased

from mediamaster.compress import ACTIVE, PART_SUFFIX, human, keep_days, plural
from mediamaster.duplicates import executor
from mediamaster.history import NOT_RUN, UNCLEAR, Change, Step
from mediamaster.filemgr.identity import ORIG_PREFIX, uid_at
from mediamaster.filemgr.locks import LockSnapshot, is_locked
from mediamaster.models import ChangeSet, CompressCandidate, CompressJob, JournalOp, LibraryRoot, MediaFile, utcnow
from mediamaster.organize import libraries
from mediamaster.organize.apply import ApplyError, rename_noreplace

ROLLED_BACK = "Put back as it was, because the new file could not take its place."
ALREADY_QUEUED = "Already in the queue."
NOT_REPLACED = "No compressed file took its place, so the original stays in quarantine."
NEW_GONE = ("The compressed file that replaced it is gone, so the original stays in quarantine (restore it "
            "from History).")
NEW_CHANGED = ("The compressed file that replaced it was changed since the swap, so the original stays in "
               "quarantine.")
PARTLY_RESTORED = ("The restore stopped partway: the original could not be put back where it was. It is whole "
                   "in quarantine; restore it again from History.")
ASIDE_SUFFIX = ".mm-aside"


class SwapFailed(Exception):
    pass


# --- the plan step (preview and run) --------------------------------------------------------


def out_ext_of(c: CompressCandidate) -> str:
    """The output extension; the source's own spelling when only its case differs (a file
    named IMG_0001.JPG or Movie.MKV keeps its name)."""
    real = Path(c.path).suffix
    ext = c.out_ext or real
    return real if ext.lower() == real.lower() else ext


def out_path_of(c: CompressCandidate) -> str:
    p = Path(c.path)
    return str(p.with_name(p.stem + out_ext_of(c)))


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
    locks = LockSnapshot(db)  # both precheck and swap still read live locks
    op = "compress" if kind == "video" else "optimize"
    steps, refused = [], []
    for cid, c in zip(ids, cands):
        why = None
        if c is None:
            steps.append(Step(op, "", "", None, "refused", "There is no such file."))
            refused.append({"id": cid, "reason": "There is no such file.", "path": None, "name": None})
            continue
        if c.kind != kind:
            why = "This is not a video." if kind == "video" else "This is not an image."
        elif c.gone:
            why = "The file is no longer there; scan again."
        elif not libraries.is_allowed(Path(c.path), allowed):
            why = "This file is outside your folders."
        elif locks.check(c.path) is not None:
            why = "Locked: unlock it first."
        elif c.id in active:  # queued already (its own job claims the file, so this comes first)
            why = "Already in the queue."
        elif (holder := _claimed_by_other(c.path)) is not None:  # a running job's claim (A-B1)
            why = f"In use by a running job: {holder}."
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
            refused.append({"id": c.id, "reason": why, "path": c.path, "name": Path(c.path).name})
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


def _claimed_by_other(path: str) -> str | None:
    """The title of the running job that claims this path (a paused sort keeps its claims), or None (A-B1)."""
    from mediamaster.activity.runner import runner

    return runner.claimed_by(path)


def create_jobs(db: Session, kind: str, steps: list[Step], cands: list, *, preset: str,
                codec: str) -> tuple[list[int], list[dict]]:
    """Queue the files the plan step found ready: (job ids, refused). One file has at most
    one active job: each file is claimed with a conditional update (ready → queued) in the
    same transaction as its job, so a second request for the same file finds it claimed."""
    out, refused = [], []
    now = utcnow()
    db.commit()
    # Claim and insert together in bounded transactions. Returning the winning
    # IDs handles concurrent requests without rolling back unrelated winners.
    for i in range(0, len(steps), 250):
        batch = [(s, c) for s, c in zip(steps[i:i + 250], cands[i:i + 250])
                 if s.will == "ok" and c is not None]
        if not batch:
            continue
        won = set(db.scalars(update(CompressCandidate).where(
            CompressCandidate.id.in_([c.id for _, c in batch]),
            CompressCandidate.kind == kind, CompressCandidate.gone.is_(False),
            CompressCandidate.state == "ready").values(state="queued").returning(CompressCandidate.id)))
        jobs = []
        for s, c in batch:
            if c.id not in won:
                refused.append({"id": c.id, "reason": ALREADY_QUEUED, "path": c.path, "name": Path(c.path).name})
                continue
            won.remove(c.id)
            jobs.append(CompressJob(kind=kind, candidate_id=c.id, path=c.path, out_path=s.dst, status="queued",
                                    preset=preset if kind == "video" else None, codec=codec if kind == "video" else None,
                                    src_codec=c.codec, src_bytes=c.size, src_mtime=c.mtime, created_at=now))
        db.add_all(jobs)
        db.flush()
        out.extend(j.id for j in jobs)
        db.commit()
    return out, refused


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
    the plain words (nothing lost: the original is at its path or whole in quarantine).

    Everything that can fail without moving a file (stat and fingerprint of both files) runs
    before step 1. Any other error after step 1 (a database error, an unexpected exception)
    propagates; the caller settles the job from the disk (`settle`), never by deleting."""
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
    if is_locked(str(src), db) is not None:
        raise SwapFailed("Locked: unlock it first.")
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    target = executor._trash_target(src, root, today)
    if not libraries.inside_roots(target.parent.parent):
        raise SwapFailed("The quarantine folder would be outside the folders mediaMaster may use.")
    try:
        st = os.lstat(src)
        fp = fingerprint(src)
    except OSError as exc:
        raise SwapFailed(f"The original could not be read ({exc.strerror or exc}); nothing was moved.") from None
    try:  # before anything moves (review defect 1: this used to run after step 1)
        pst = os.lstat(part)
        if not stat.S_ISREG(pst.st_mode):
            raise SwapFailed("The new file is not a regular file, so nothing was moved.")
        pfp = fingerprint(part)
    except OSError as exc:
        raise SwapFailed(f"The new file could not be read ({exc.strerror or exc}); nothing was moved.") from None
    fid = _fid(db, str(src))
    if is_locked(str(src), db) is not None:
        raise SwapFailed("Locked: unlock it first.")
    job.status = "swapping"
    db.commit()  # no write transaction is held while waiting for the lock
    with executor.QUARANTINE_LOCK:  # no purge or Restore of this file runs between the renames
        return _swap_locked(db, ch, job, src, part, final, target, st, fp, pst, pfp, fid)


def _swap_locked(db: Session, ch: Change, job: CompressJob, src: Path, part: Path, final: Path, target: Path,
                 st: os.stat_result, fp: str, pst: os.stat_result, pfp: str,
                 fid: int | None) -> tuple[JournalOp, JournalOp]:
    file_uid = uid_at(db, str(src))  # plan §5.2: the original's own identity is orig-<uid>
    q = ch.journal(fid, "quarantine", str(src), str(target), st.st_size, st.st_mtime, hash=fp, unit=job.id,
                   uid=ORIG_PREFIX + file_uid if file_uid else None)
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
    # From here the original is in quarantine: an error that is not handled below is settled
    # from the disk by the caller (settle), which puts the original back or finishes the swap.
    s = ch.journal(fid, "swap_in", str(part), str(final), pst.st_size, pst.st_mtime, hash=pfp, unit=job.id,
                   uid=file_uid)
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


def _rows_of(db: Session, job: CompressJob) -> tuple[JournalOp | None, JournalOp | None]:
    """The job's latest `quarantine` and `swap_in` rows (of its own batch when it has one)."""
    rows = list(db.scalars(select(JournalOp).where(JournalOp.unit == job.id).order_by(JournalOp.id)))
    q = db.get(JournalOp, job.op_id) if job.op_id else None
    if q is None or q.unit != job.id:
        q = next((r for r in reversed(rows) if r.op == "quarantine"), None)
    s = next((r for r in reversed(rows) if r.op == "swap_in" and (q is None or r.batch == q.batch)), None)
    return q, s


def _is_journaled(path: str, j: JournalOp | None) -> bool:
    """The file at `path` is the one row `j` recorded (size, mtime, fingerprint)."""
    return j is not None and os.path.lexists(path) and \
        executor.quarantine_copy_problem(path, j.size, j.mtime, j.hash) is None


def settle(db: Session, job: CompressJob) -> str:
    """Settle a job left `swapping` (mediaMaster stopped, or an error between the renames)
    from the disk. Only renames; nothing is deleted. Returns:

    - "back": the original is at its path (it never left, or it was put back now, journaled
      `rollback`). The job can be queued again or failed; its .part may still be there.
    - "done": both renames ran and the file at the final path is the journaled new file; the
      rows are settled and the caller finishes the job as done.
    - "unclear": the disk does not say; nothing is touched. While the original is whole in
      quarantine its row is `done`, so History can restore it (and the purge never takes it:
      the job is not done)."""
    db.commit()
    with executor.QUARANTINE_LOCK:  # it moves the original; no purge or Restore runs meanwhile
        return _settle_locked(db, job)


def _settle_locked(db: Session, job: CompressJob) -> str:
    q, s = _rows_of(db, job)
    if q is None or q.status in ("failed", "rolled_back"):
        return "back"
    src, target, final, part = q.src, q.dst, job.out_path, job.part_path
    at_src, at_q, at_final = os.path.lexists(src), os.path.lexists(target), os.path.lexists(final)
    at_part = bool(part) and os.path.lexists(part)
    cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == q.batch))
    ch = Change(db, q.batch, "compress")
    ch.id = cs.id if cs else None

    def not_run(r: JournalOp | None) -> None:
        if r is not None and r.status == "pending":
            r.status, r.error = "failed", NOT_RUN

    if at_q and not at_src and not at_final:
        # The original is in quarantine and nothing took its name: put it back.
        rb = ch.journal(q.media_file_id, "rollback", target, src, q.size, q.mtime, hash=q.hash, undoes=q.id,
                        unit=job.id)
        try:
            rename_noreplace(target, src)
        except (OSError, ApplyError) as exc:
            rb.status, rb.error = "failed", f"{exc}. The original stays whole in quarantine at {target}."
            q.status, q.error = "done", None
            not_run(s)
            db.commit()
            return "unclear"
        rb.status = "done"
        q.status, q.error = "rolled_back", ROLLED_BACK
        not_run(s)
        db.commit()
        return "back"
    if at_q and not at_part and _is_journaled(final, s):
        # Both renames ran: the journaled new file is at the final path.
        for r in (q, s):
            if r.status == "pending":
                r.status, r.error = "done", None
        db.commit()
        return "done"
    if not at_q and at_src and q.status == "pending":
        not_run(q)  # step 1 never ran: the original is where it was
        not_run(s)
        db.commit()
        return "back"
    if not at_q and at_src and q.status == "done" and _is_journaled(src, q):
        # The original is back at its path and nothing of it is in quarantine: a rollback ran
        # and mediaMaster stopped, or the database failed, before its rows were written
        # (second review, defect 3: this was called unclear and Restore then answered 409).
        for rb in db.scalars(select(JournalOp).where(JournalOp.unit == job.id, JournalOp.op == "rollback",
                                                     JournalOp.undoes == q.id, JournalOp.status == "pending")):
            rb.status, rb.error = "done", None
        q.status, q.error = "rolled_back", ROLLED_BACK
        not_run(s)
        db.commit()
        return "back"
    # Unclear. The original stays restorable while it is provably whole in quarantine.
    if at_q and executor.quarantine_copy_problem(target, q.size, q.mtime, q.hash) is None:
        q.status, q.error = "done", None
    elif q.status == "pending":
        q.status, q.error = "failed", UNCLEAR
    if s is not None and s.status == "pending":
        s.status, s.error = "failed", UNCLEAR
    db.commit()
    return "unclear"


def reconcile(db: Session, job_id: int | None) -> None:
    """A done job whose compressed file is, by its rows, no longer in place (a Restore that
    stopped partway: the compressed file was set aside, the original did not go back) is not
    done any more. It becomes failed in plain words; its original stays in quarantine,
    restorable from History, and the purge never takes it.

    Second review, defect 5: a done job whose original is back by its rows (its `quarantine`
    row undone by a `restore` row that is done: mediaMaster stopped right after the original's
    rename) is finished as restored: the job, the candidate and the media file follow, and the
    compressed file the Restore set aside is removed (`drop_asides`)."""
    job = db.get(CompressJob, job_id) if job_id is not None else None
    if job is None or job.status != "done":
        return
    q, s = _rows_of(db, job)
    if q is None:
        return
    if q.status == "undone":
        r = db.scalar(select(JournalOp).where(JournalOp.undoes == q.id, JournalOp.op == "restore",
                                              JournalOp.status == "done").order_by(JournalOp.id.desc()))
        if r is not None:
            cs = db.scalar(select(ChangeSet).where(ChangeSet.batch == r.batch))
            ch = Change(db, r.batch, cs.kind if cs is not None else "restore")
            ch.id = cs.id if cs is not None else None
            drop_asides(db, ch, job.id)
            follow_restore(db, job, q, s)
        return
    if (s is not None and s.status == "done") or q.status != "done":
        return
    job.status, job.error, job.finished_at = "failed", PARTLY_RESTORED, utcnow()
    cand = db.get(CompressCandidate, job.candidate_id)
    if cand is not None:
        cand.verdict, cand.state, cand.reason_code, cand.reason = "skipped", "failed", "failed_before", PARTLY_RESTORED
    db.commit()
    from mediamaster.events import bus

    bus.publish("compress", {"type": "totals"})


def reconcile_all(db: Session) -> int:
    """At startup, after Phase 8's recovery: reconcile every done job whose swap_in row is not
    done (`reconcile`: a Restore that stopped partway, or one that brought the original back
    and stopped before its rows followed)."""
    S = aliased(JournalOp)
    ids = list(db.scalars(select(CompressJob.id).where(
        CompressJob.status == "done", CompressJob.op_id.is_not(None),
        ~exists().where(S.unit == CompressJob.id, S.op == "swap_in", S.status == "done"))))
    for jid in ids:
        reconcile(db, jid)
    return len(ids)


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
        cand.out_ext = Path(final).suffix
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
    follow_restore(db, job, q, s)


def follow_restore(db: Session, job: CompressJob | None, q: JournalOp, s: JournalOp | None) -> None:
    """The original of `q` is back at its path: the media_file row, the job and the candidate
    follow (after a Restore, and at startup for one that stopped before its rows did)."""
    if s is None and job is not None:
        s = db.scalar(select(JournalOp).where(JournalOp.unit == job.id, JournalOp.batch == q.batch,
                                              JournalOp.op == "swap_in").order_by(JournalOp.id.desc()))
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
            ext = Path(original).suffix
            out = commands.output_ext(ext, cand.codec) if cand.kind == "video" else ext
            cand.out_ext = ext if out is None or out.lower() == ext.lower() else out
            cand.verdict, cand.state, cand.reason_code = "skipped", "restored", "restored"
            cand.reason = WORDS["restored"]
            cand.last_status, cand.last_size, cand.last_mtime, cand.last_error = "restored", st.st_size, st.st_mtime, None
            cand.test = None
    db.commit()
    from mediamaster.events import bus

    bus.publish("compress", {"type": "totals"})


def aside_path(q: JournalOp, final: str, unit: int | None) -> str:
    """Where a Restore sets the compressed file aside: beside the original's quarantine copy,
    so on the same drive as the library (a rename, never a copy)."""
    return str(Path(q.dst).with_name(f"{Path(final).name}.{unit}{ASIDE_SUFFIX}"))


def drop_asides(db: Session, ch: Change, unit: int | None) -> int:
    """Once the original is back at its path (its `quarantine` row undone): remove the
    compressed file a Restore of this job set aside in quarantine (`aside` rows still done
    whose file is there, an earlier Restore that stopped partway included). Each removal is
    journaled `swap_out` in `ch` before it runs and goes through
    `executor.remove_compressed_output` under QUARANTINE_LOCK, which re-checks right before the
    removal that the file set aside is the journaled compressed file and that the original is
    whole at its path. A refusal keeps the file (row `kept`, with the reason). Returns how many
    went."""
    if unit is None:
        return 0
    from mediamaster.history import trash_bases

    n = 0
    db.commit()  # no write transaction is held while waiting for the lock
    with executor.QUARANTINE_LOCK:
        db.expire_all()
        q = db.scalar(select(JournalOp).where(JournalOp.unit == unit, JournalOp.op == "quarantine")
                      .order_by(JournalOp.id.desc()))
        if q is None or q.status != "undone":
            return 0  # by its rows the original is not back
        bases = trash_bases(db)
        for a in list(db.scalars(select(JournalOp).where(JournalOp.unit == unit, JournalOp.op == "aside",
                                                         JournalOp.status == "done", JournalOp.dst != "")
                                 .order_by(JournalOp.id))):
            if not os.path.lexists(a.dst):
                continue
            d = ch.journal(a.media_file_id, "swap_out", a.dst, "", a.size, a.mtime, hash=a.hash, unit=unit,
                           uid=a.uid)
            try:
                executor.remove_compressed_output(a.dst, a.size, a.mtime, a.hash, (q.src, q.size, q.mtime, q.hash),
                                                  bases)
            except (OSError, executor.RemovalRefused) as exc:
                d.status, d.error = "kept", f"{exc} It stays in quarantine at {a.dst}."
                db.commit()
                continue
            d.status = "done"
            db.commit()
            n += 1
    return n


def part_removable(db: Session, job: CompressJob) -> bool:
    """A job's recorded .part may be removed (it is never the only copy): the job never moved
    its original, or the original is provably at its path (put back, or step 1 never ran), or
    it is provably whole in quarantine with its row done (restorable). Otherwise (an unclear
    swap) the .part stays. Callers ask under QUARANTINE_LOCK, right before the removal."""
    if job.op_id is None:
        return True
    q, _s = _rows_of(db, job)
    if q is None:
        return True
    if q.status in ("failed", "rolled_back", "pending"):
        return _is_journaled(q.src, q)
    if q.status == "done":
        return _is_journaled(q.dst, q)
    return False


def discard_part(db: Session, job: CompressJob, allowed: list) -> bool:
    """Remove the job's recorded .part through the executor, under QUARANTINE_LOCK and only
    while `part_removable`. False when it was kept."""
    if not job.part_path:
        return True
    db.commit()
    with executor.QUARANTINE_LOCK:
        db.expire_all()
        if not part_removable(db, job):
            return False
        executor.discard_compress_part(job.part_path, job.part_path, allowed)
        return True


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


def _purgeable():
    """Compress `quarantine` rows still done whose job is done and whose `swap_in` row (same
    job, same batch) is done: by the journal, a compressed file replaced the original."""
    S = aliased(JournalOp)
    return (select(JournalOp).join(ChangeSet, ChangeSet.batch == JournalOp.batch)
            .join(CompressJob, CompressJob.id == JournalOp.unit)
            .where(ChangeSet.kind == "compress", JournalOp.op == "quarantine", JournalOp.status == "done",
                   CompressJob.status == "done", CompressJob.op_id == JournalOp.id,
                   exists().where(S.unit == JournalOp.unit, S.batch == JournalOp.batch, S.op == "swap_in",
                                  S.status == "done")))


def originals(db: Session, *, job_ids: list[int] | None = None, kind: str | None = None,
              older_than: datetime | None = None) -> list[JournalOp]:
    """The originals a purge may consider: in quarantine, and by the journal replaced by a
    compressed file of a done job (`_purgeable`). The disk is checked per file at the purge
    (`replacement_problem`). Originals of a failed swap, a Restore that stopped partway or an
    unclear recovery are never among them: they stay in quarantine, restorable."""
    q = _purgeable()
    if job_ids is not None:
        q = q.where(JournalOp.unit.in_(job_ids))
    if kind:
        q = q.where(JournalOp.unit.in_(select(CompressJob.id).where(CompressJob.kind == kind)))
    if older_than is not None:
        q = q.where(JournalOp.created_at < older_than)
    rows = list(db.scalars(q.order_by(JournalOp.id)))
    return rows


def _current_path(db: Session, s: JournalOp) -> str:
    """Where the compressed file is now: followed by its chain (Phase 10 part 4, plan §5.3), through
    the moves, renames and folder renames the journal records for its uid (and legacy rows by path)."""
    from mediamaster.restore import follow

    return follow.chain(db, s).path


def replacement_problem(db: Session, q: JournalOp) -> str | None:
    """None when the compressed file that replaced this original is provably in place: the
    job is done, its swap_in row is done, and the file (where it is now) is unchanged since
    the swap (size, mtime, fingerprint). Otherwise why the original stays in quarantine."""
    job = db.get(CompressJob, q.unit) if q.unit is not None else None
    if job is None or job.status != "done":
        return NOT_REPLACED
    s = db.scalar(select(JournalOp).where(JournalOp.unit == q.unit, JournalOp.batch == q.batch,
                                          JournalOp.op == "swap_in").order_by(JournalOp.id.desc()))
    if s is None or s.status != "done":
        return NOT_REPLACED
    path = _current_path(db, s)
    if not os.path.lexists(path):
        return NEW_GONE
    if executor.quarantine_copy_problem(path, s.size, s.mtime, s.hash) is not None:
        return NEW_CHANGED
    return None


def _in_place(db: Session, q: JournalOp) -> bool:
    """Cheap form of `replacement_problem` for the totals: the compressed file is where the
    journal says (followed through moves) with the size and mtime its swap_in row recorded.
    The purge itself also compares the fingerprint."""
    s = db.scalar(select(JournalOp).where(JournalOp.unit == q.unit, JournalOp.batch == q.batch,
                                          JournalOp.op == "swap_in").order_by(JournalOp.id.desc()))
    if s is None or s.status != "done":
        return False
    try:
        st = os.lstat(_current_path(db, s))
    except OSError:
        return False
    return st.st_size == s.size and (s.mtime is None or abs(st.st_mtime - s.mtime) < 1e-3)


def quarantine_totals(db: Session, kind: str) -> dict:
    """The originals of `kind` in quarantine (their `quarantine` row done), split in two that
    add up to the quarantine summary's compress count: `reclaimable_*`, the ones a purge would
    clear now (the purge rule, `originals` and `_in_place`), and `held_*`, the rest (a swap or
    a Restore that did not finish, or a compressed file gone or changed since the swap). UI
    follow-up observations 1 and 2: held originals were in no total, and originals a purge
    refuses were counted as reclaimable."""
    rows = db.execute(select(JournalOp, CompressJob.src_bytes).join(ChangeSet, ChangeSet.batch == JournalOp.batch)
                      .join(CompressJob, CompressJob.id == JournalOp.unit)
                      .where(ChangeSet.kind == "compress", JournalOp.op == "quarantine", JournalOp.status == "done",
                             CompressJob.kind == kind)).all()
    from mediamaster.history import past_protection

    purgeable = set(db.scalars(_purgeable().with_only_columns(JournalOp.id).where(
        CompressJob.kind == kind, past_protection(utcnow()))))
    out = {"reclaimable_files": 0, "reclaimable_bytes": 0, "held_files": 0, "held_bytes": 0}
    for q, size in rows:
        key = "reclaimable" if q.id in purgeable and _in_place(db, q) else "held"
        out[f"{key}_files"] += 1
        out[f"{key}_bytes"] += int(size if size is not None else (q.size or 0))
    return out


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
                    automatic: bool = False, ch: Change | None = None, ids: list[int] | None = None,
                    ctx=None, checked: bool = False, plan_only: bool = False) -> dict:
    """"Purge now" (ignores the day limit) or the automatic purge (older than
    compress_keep_originals_days). Same loop as Phase 8's cleanup (history.purge_rows). `ids` are the
    rows of a job's plan (plan §3.8); each row is checked again when it runs (`replacement_problem`)."""
    from mediamaster.history import PROTECTED, protection_deadline, purge_rows, rows_by_id

    now = now or utcnow()
    older = None
    if automatic and ids is None:
        days = keep_days(db)
        if days < 0:
            return {"preview": False, "deleted": 0, "failed": 0, "bytes": 0, "change_id": None}
        older = now - timedelta(days=days)
    cands = rows_by_id(db, ids) if ids is not None else originals(db, job_ids=job_ids, kind=kind, older_than=older)
    # Per file: only while the compressed file that replaced it is there, unchanged.
    batches = {c.batch: c for c in db.scalars(select(ChangeSet).where(
        ChangeSet.batch.in_({j.batch for j in cands})))} if cands else {}
    hold = {}
    for j in cands:
        until = protection_deadline(j, batches.get(j.batch))
        if until is None or until > now:
            hold[j.id] = PROTECTED
        elif why := replacement_problem(db, j):
            hold[j.id] = why
    if automatic and ids is None:
        cands = [j for j in cands if j.id not in hold]  # skipped quietly; tried again next night
        if not cands:
            return {"preview": False, "deleted": 0, "failed": 0, "bytes": 0, "change_id": None}
    n = len(cands) - len(hold) if not automatic else len(cands)
    size = sum(j.size or 0 for j in cands if j.id not in hold)
    out = purge_rows(db, cands, preview=preview, token=token, trigger=trigger,
                     preview_title=f"Delete {plural(n, 'original', 'originals')} from quarantine",
                     title=purge_title, extra={"bytes": size}, ch=ch, after=_mark_purged(db), hold=hold,
                     recheck=lambda j: replacement_problem(db, j), ctx=ctx, checked=checked,
                     plan_only=plan_only, now=now)
    if plan_only:
        return out
    if not out.get("preview"):
        from mediamaster.events import bus

        bus.publish("compress", {"type": "totals"})
    return out


def start_purge_originals_job(db: Session, *, token: str | None, job_ids: list[int] | None = None,
                              kind: str | None = None, now: datetime | None = None, trigger: str = "user",
                              automatic: bool = False, who: str = "you") -> dict:
    """"Purge now" or the nightly purge of originals, as a quarantine_clear job (plan §3.8)."""
    from mediamaster.history import start_purge_job

    now = now or utcnow()
    return start_purge_job(
        db,
        lambda d: purge_originals(d, preview=False, token=None, job_ids=job_ids, kind=kind, now=now,
                                  trigger=trigger, automatic=automatic, plan_only=True),
        lambda d, ctx, ids: purge_originals(d, preview=False, token=None, ids=ids, now=now,
                                            trigger=trigger, ctx=ctx, checked=True),
        token=token, who=who, trigger=trigger,
        title="Deleting originals from quarantine")


def next_purge_at(db: Session, run_at: tuple[int, int] = (3, 30)) -> str | None:
    """When the nightly maintenance will next clear an original (null when keep is -1, nothing
    waits, or preview mode is on)."""
    from mediamaster.settings_store import get_setting

    days = keep_days(db)
    if days < 0 or get_setting(db, "dry_run"):
        return None
    oldest = db.scalar(_purgeable().with_only_columns(func.min(
        func.coalesce(ChangeSet.finished_at, JournalOp.created_at))).where(ChangeSet.status != "running"))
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
