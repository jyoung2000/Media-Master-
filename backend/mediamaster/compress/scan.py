"""The Compress scan (plan §1.3, §6.5): walks the library roots, ffprobes videos (headers
only, at low priority, at most 2 at a time), reads image names and sizes, and writes one
`compress_candidates` row per file with a verdict and the reason in plain words.

Never follows symlinks; skips `.mediamaster-trash`, folders starting with `.` and the app's
own `.mm-compress.part` / `.mm-partial` files. An unchanged file (size and mtime) is not
probed again. A `.mm-compress.part` that no job row records is counted as "leftover" and
left alone (the app never sweeps folders). Changes no file."""

from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path

from sqlalchemy import Integer, case, cast, func, select, update
from sqlalchemy.orm import Session

from mediamaster.compress import (
    ACTIVE,
    HEIC_EXTS,
    IMAGE_EXTS,
    OTHER_IMAGE_EXTS,
    PART_SUFFIX,
    RECENT_SECONDS,
    VIDEO_EXTS,
    codec_of,
    commands,
    images,
    min_saving,
    picture,
    probe as probemod,
)
from mediamaster.activity.runner import Stopped
from mediamaster.models import CompressCandidate, CompressJob, utcnow
from mediamaster.organize import libraries
from mediamaster.pipeline.media_types import VIDEO_EXTENSIONS

log = logging.getLogger(__name__)

WORDS = {
    "unsupported": "This kind of file is not handled.",
    "heic": "HEIC is already compressed with HEVC; nothing to gain without losing quality.",
    "link": "This is a link, not a file.",
    "hardlink": ("Another name shares this file's data (a hard link), so compressing it would not free "
                 "space and would split the two."),
    "recent": "Changed in the last 15 minutes; it may still be written.",
    "unreadable": "ffprobe could not read this file.",
    "no_video": "No real video track.",
    "hdr": "HDR or Dolby Vision video is left alone in this version.",
    "interlaced": "Interlaced video is left alone.",
    "extra_video": ("This file has cover art or a second video track, which compressing would drop, so it is "
                    "left alone."),
    "restored": "Restored by you; left alone until the file changes.",
}
# Pictures the optimizer cannot leave as they are: the reason code and its words (images.problem).
PICTURE_WORDS = {code: images.WORDS[code] for code in ("trailing", "no_end", "thumbnail", "unreadable",
                                                       "too_many", "adobe", "png_meta")}
ALREADY = {"hevc": "HEVC", "av1": "AV1", "vp9": "VP9"}
HDR_TRC = ("smpte2084", "arib-std-b67")
DOVI_TAGS = ("dvh1", "dvhe", "dva1", "dvav")
SKIPPED_STATES = ("skipped", "not_worth_it", "failed", "restored")


class ScanRefused(Exception):
    pass


# --- facts ---------------------------------------------------------------------------------


def probe_facts(path: str, size: int) -> dict:
    """One ffprobe (headers only) → the facts the verdict and the estimate use."""
    from mediamaster.media import _low_priority, tool

    ffprobe = tool("ffprobe")
    if ffprobe is None:
        return {"error": "ffprobe is not installed"}
    try:
        cp = subprocess.run(commands.probe_argv(ffprobe, path), capture_output=True, timeout=30,
                            preexec_fn=_low_priority, check=False)
    except subprocess.TimeoutExpired:
        return {"error": "ffprobe took too long"}
    if cp.returncode != 0:
        return {"error": "ffprobe could not read this file"}
    try:
        data = json.loads(cp.stdout or b"{}")
    except ValueError:
        return {"error": "ffprobe could not read this file"}
    return facts_of(data, size)


def _num(v, cast=float):
    try:
        return cast(v)
    except (TypeError, ValueError):
        return None


def facts_of(data: dict, size: int) -> dict:
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    duration = _num(fmt.get("duration")) or _num((v or {}).get("duration")) or 0.0
    a_rate = sum(_num(a.get("bit_rate"), int) or 0 for a in audio)
    v_rate = _num((v or {}).get("bit_rate"), int)
    if not v_rate and duration > 0:
        v_rate = max(0, int(size * 8 / duration) - a_rate)
    side = [x.get("side_data_type", "") for x in (v or {}).get("side_data_list") or []]
    dovi = any("DOVI" in t or "Dolby Vision" in t for t in side) or \
        ((v or {}).get("codec_tag_string") or "").lower() in DOVI_TAGS
    fr = (v or {}).get("avg_frame_rate") or (v or {}).get("r_frame_rate") or "0/1"
    try:
        n, d = fr.split("/")
        fps = float(n) / float(d) if float(d) else 0.0
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    return {
        "error": None,
        "has_video": v is not None,
        "container": (fmt.get("format_name") or "").split(",")[0] or None,
        "codec": (v or {}).get("codec_name"),
        "pix_fmt": (v or {}).get("pix_fmt"),
        "width": (v or {}).get("width"),
        "height": (v or {}).get("height"),
        "duration": duration,
        "bitrate": v_rate or None,
        "audio_bitrate": a_rate,
        "fps": round(fps, 3),
        "color_transfer": (v or {}).get("color_transfer"),
        "field_order": (v or {}).get("field_order"),
        "dovi": dovi,
        # Video streams besides the main picture: cover art (MP4 attached pictures, Matroska
        # image attachments, which ffprobe lists as video) and second video tracks.
        "extra_video": max(0, sum(1 for s in streams if s.get("codec_type") == "video") - (1 if v else 0)),
        # What the encoder must keep (picture.format_skip): chroma layout, bits, a transparent
        # layer, closed captions carried inside the video stream.
        "chroma": picture.chroma_of((v or {}).get("pix_fmt")),
        "depth": picture.depth_of((v or {}).get("pix_fmt"), (v or {}).get("bits_per_raw_sample")),
        "alpha": picture.has_alpha(v or {}),
        "captions": bool(int((v or {}).get("closed_captions") or 0)),
    }


# --- the rough estimate (plan §6.5) ---------------------------------------------------------

FACTORS = {"h264": (0.55, 0.45, 0.35), "legacy": (0.40, 0.32, 0.25), "other": (0.60, 0.50, 0.40)}
LEGACY_CODECS = ("mpeg4", "msmpeg4v1", "msmpeg4v2", "msmpeg4v3", "msmpeg4", "wmv1", "wmv2", "wmv3",
                 "vc1", "mpeg2video", "vp8", "flv1", "flv")
_PI = {"transparent": 0, "balanced": 1, "smaller": 2}


def factor(codec: str | None, preset: str) -> float:
    fam = "h264" if codec == "h264" else "legacy" if codec in LEGACY_CODECS else "other"
    return FACTORS[fam][_PI.get(preset, 0)]


def est_saving(c: CompressCandidate, preset: str) -> int | None:
    if c.kind != "video" or c.state != "ready" or not c.video_bytes:
        return None
    return int(c.video_bytes * (1 - factor(c.codec, preset)))


def est_saving_sql(preset: str):
    """The same estimate as a SQL expression, for totals and sorting over the whole set."""
    i = _PI.get(preset, 0)
    vb = func.coalesce(CompressCandidate.video_bytes, 0)
    return cast(case(
        (CompressCandidate.codec == "h264", vb * (1 - FACTORS["h264"][i])),
        (CompressCandidate.codec.in_(LEGACY_CODECS), vb * (1 - FACTORS["legacy"][i])),
        else_=vb * (1 - FACTORS["other"][i])), Integer)  # truncated per row, as est_saving does


# --- verdicts ---------------------------------------------------------------------------------


def state_of(c: CompressCandidate, active: str | None = None) -> str:
    """The API state from the verdict (and an active job, when there is one)."""
    if active:
        return "queued" if active == "queued" else "running"
    if c.verdict in ("ready", "unsupported", "done"):
        return c.verdict
    return {"not_worth_it": "not_worth_it", "failed_before": "failed", "restored": "restored"}.get(
        c.reason_code or "", "skipped")


def _strip(s: str | None) -> str:
    return (s or "").strip().rstrip(".")


def judge(db: Session, c: CompressCandidate, *, ext: str, is_link: bool, nlink: int, unchanged: bool,
          now: float, facts: dict | None, out_depth: int | None = None) -> tuple[str, str | None, str | None]:
    """(verdict, reason_code, reason), first match wins (plan §6.5). `out_depth` is the bit
    depth of the encoder a job would use (None before the first probe: the job checks)."""
    if c.kind == "video" and ext not in VIDEO_EXTS:
        return "unsupported", "unsupported", WORDS["unsupported"]
    if c.kind == "image":
        if ext in HEIC_EXTS:
            return "skipped", "heic", WORDS["heic"]
        if ext not in IMAGE_EXTS:
            return "unsupported", "unsupported", WORDS["unsupported"]
    if is_link:
        return "skipped", "link", WORDS["link"]
    if nlink > 1:
        return "skipped", "hardlink", WORDS["hardlink"]
    if unchanged and c.last_status:
        # Known outcome for exactly this file (size and mtime): do the work once.
        known = remembered(db, c)
        if known[0]:
            return known
    if now - c.mtime < RECENT_SECONDS:
        return "skipped", "recent", WORDS["recent"]
    if c.kind == "image":
        problem_code = (facts or {}).get("picture")  # not whole: the job would drop bytes, or cannot tell
        if problem_code in PICTURE_WORDS:
            return "skipped", problem_code, PICTURE_WORDS[problem_code]
        return "ready", None, None
    f = facts or {}
    if f.get("error"):
        return "skipped", "unreadable", WORDS["unreadable"]
    if not f.get("has_video") or not f.get("duration"):
        return "skipped", "no_video", WORDS["no_video"]
    codec = f.get("codec") or ""
    if codec in ALREADY:
        return "skipped", "already", f"Already {ALREADY[codec]}: already efficient."
    if f.get("color_transfer") in HDR_TRC or f.get("dovi"):
        return "skipped", "hdr", WORDS["hdr"]
    if (f.get("field_order") or "unknown") not in ("progressive", "unknown"):
        return "skipped", "interlaced", WORDS["interlaced"]
    if f.get("extra_video"):
        return "skipped", "extra_video", WORDS["extra_video"]
    skip = picture.format_skip(f, out_depth)
    if skip:
        return "skipped", skip[0], skip[1]
    out = commands.output_ext(ext, codec)
    if out is None:
        return "unsupported", "unsupported", WORDS["unsupported"]
    if out != ext.lower():
        p = Path(c.path)
        target = p.with_name(p.stem + out)
        if os.path.lexists(target):
            return "skipped", "name_taken", f"A file named {target.name} is already there."
    return "ready", None, None


def remembered(db: Session, c: CompressCandidate) -> tuple[str | None, str | None, str | None]:
    """The verdict a remembered outcome (last_status) gives an unchanged file."""
    if c.last_status == "done":
        return "done", "done", None
    if c.last_status == "not_worth_it":
        return "skipped", "not_worth_it", (f"Tried before: the result was not at least "
                                           f"{min_saving(db, c.kind)}% smaller.")
    if c.last_status == "failed":
        return "skipped", "failed_before", (f"Failed before: {_strip(c.last_error)}. It is tried "
                                            "again when the file changes.")
    if c.last_status == "restored":
        return "skipped", "restored", WORDS["restored"]
    if c.last_status == "skipped" and c.reason_code:
        return "skipped", c.reason_code, c.reason
    return None, None, None


def apply_facts(c: CompressCandidate, f: dict | None, ext: str) -> None:
    """`ext` is the lower-cased extension; `out_ext` keeps the source's own spelling unless the
    container changes (IMG_0001.JPG stays IMG_0001.JPG, Movie.AVI becomes Movie.mkv)."""
    real = Path(c.path).suffix
    if c.kind == "image":
        c.codec = "png" if ext == ".png" else "jpeg" if ext in (".jpg", ".jpeg") else ext.lstrip(".")
        c.container, c.out_ext = c.codec, real
        return
    f = f or {}
    c.container, c.codec, c.pix_fmt = f.get("container"), f.get("codec"), f.get("pix_fmt")
    c.width, c.height, c.duration = f.get("width"), f.get("height"), f.get("duration") or None
    c.bitrate = f.get("bitrate")
    c.video_bytes = min(c.size, int((c.bitrate or 0) * (c.duration or 0) / 8)) if c.bitrate else None
    out = commands.output_ext(ext, c.codec)
    c.out_ext = real if out is None or out == real.lower() else out


# --- the walk ---------------------------------------------------------------------------------


def _kind_of(ext: str, kinds: set[str]) -> str | None:
    if "video" in kinds and (ext in VIDEO_EXTS or ext in VIDEO_EXTENSIONS):
        return "video"
    if "image" in kinds and (ext in IMAGE_EXTS or ext in HEIC_EXTS or ext in OTHER_IMAGE_EXTS):
        return "image"
    return None


def scan(db: Session, kinds: set[str], *, on_progress: Callable[[int], None] | None = None,
         probe: Callable[[str, int], dict] = probe_facts, clock: Callable[[], float] = time.time,
         checkpoint: Callable[[], None] | None = None) -> dict:
    """Scan every library root for these kinds. Returns {seen, leftover_parts}. `checkpoint` runs before
    each file (the activity job's pause and stop point); a Stop keeps the rows found so far."""
    roots = libraries.roots(db)
    if not roots:
        raise ScanRefused("Add your folders in Settings first.")
    started = utcnow()
    recorded = {p for p in db.scalars(select(CompressJob.part_path).where(CompressJob.part_path.is_not(None)))}
    seen = leftover = 0
    last_tick = 0.0
    now = clock()
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="compress-probe") if "video" in kinds else None
    # The encoder's bit depth, when it is known (a 10-bit file with only an 8-bit encoder is
    # skipped); the scan never starts a probe itself.
    depth = probemod.out_depth(probemod.saved_or_none(db), codec_of(db))
    try:
        for root in roots:
            base = Path(root.path)
            if not base.is_dir():
                continue
            from mediamaster.dataset_safety import protected

            # A movie library often has just one video per folder. Batch across
            # folders so both probe slots stay busy and large folders stay bounded.
            entries = []
            for dirpath, dirs, files in os.walk(base, followlinks=False):
                if protected(dirpath):
                    dirs[:] = []
                    continue
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not protected(Path(dirpath) / d))
                for name in sorted(files):
                    if name.endswith(PART_SUFFIX):
                        if not protected(Path(dirpath) / name) and os.path.join(dirpath, name) not in recorded:
                            leftover += 1
                        continue
                    if name.endswith(".mm-partial"):
                        continue
                    ext = os.path.splitext(name)[1].lower()
                    kind = _kind_of(ext, kinds)
                    if kind is None or protected(Path(dirpath) / name):
                        continue
                    entries.append((os.path.join(dirpath, name), ext, kind))
                    if len(entries) == 64:
                        seen += _scan_dir(db, root.id, entries, now, pool, probe, started, depth, checkpoint)
                        entries = []
                        if on_progress and time.monotonic() - last_tick >= 1.0:
                            last_tick = time.monotonic()
                            on_progress(seen)
            if entries:
                seen += _scan_dir(db, root.id, entries, now, pool, probe, started, depth, checkpoint)
                if on_progress:
                    on_progress(seen)
            # Rows of this root the walk did not see are gone (kept for their history).
            db.execute(update(CompressCandidate).where(
                CompressCandidate.root_id == root.id, CompressCandidate.kind.in_(kinds),
                (CompressCandidate.scanned_at < started) | CompressCandidate.scanned_at.is_(None))
                .values(gone=True))
            db.commit()
    except Stopped:  # completed batches stay committed. Never publish unjudged rows as ready.
        db.rollback()
        raise
    finally:
        if pool is not None:
            pool.shutdown(wait=True)
    return {"seen": seen, "leftover_parts": leftover}


def _picture_problem(path: str, ext: str) -> str | None:
    """The reason code of a picture that is not whole (images.problem), None when it is. Only
    headers are read, with seeks and reads (no memory map: a file cut short while mapped kills the
    server with SIGBUS); a file that cannot be read is 'unreadable'. Kept in the candidate's facts,
    so an unchanged picture is not read again."""
    if ext not in IMAGE_EXTS:
        return None
    try:
        with open(path, "rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            if size == 0:
                return "unreadable"
            found = images.problem(images.FileSource(fh, size), ext)
    except (OSError, ValueError):
        return "unreadable"
    return found[0] if found else None


def _scan_dir(db: Session, root_id: int, entries: list[tuple[str, str, str]], now: float,
              pool, probe, started: datetime, depth: int | None = None,
              checkpoint: Callable[[], None] | None = None) -> int:
    paths = [e[0] for e in entries]
    rows = {c.path: c for c in db.scalars(select(CompressCandidate).where(CompressCandidate.path.in_(paths)))}
    work = []
    for path, ext, kind in entries:
        if checkpoint is not None:
            checkpoint()  # between files: may pause (blocks) or raise Stopped
        try:
            st = os.lstat(path)
        except OSError:
            continue
        is_link = stat.S_ISLNK(st.st_mode)
        c = rows.get(path)
        if c is None:
            c = CompressCandidate(kind=kind, path=path, size=st.st_size, mtime=st.st_mtime, verdict="ready",
                                  state="ready")
            db.add(c)
            unchanged = False
        else:
            unchanged = c.size == st.st_size and abs(c.mtime - st.st_mtime) < 1e-3 and c.kind == kind
            if not unchanged:
                c.last_status = c.last_size = c.last_mtime = c.last_error = None
                c.test = c.facts = None
                c.kind, c.size, c.mtime = kind, st.st_size, st.st_mtime
        c.root_id, c.gone, c.scanned_at = root_id, False, started
        work.append((c, ext, is_link, st.st_nlink, unchanged))
    # Videos that need facts: probed two at a time (SPEC §3.1), the rest judged at once.
    need = []
    for c, ext, is_link, nlink, unchanged in work:
        stale = c.facts is None or '"chroma"' not in c.facts  # facts from before the picture-format rules
        if c.kind == "video" and ext in VIDEO_EXTS and not is_link and nlink == 1 and stale \
                and not (unchanged and c.last_status) and now - c.mtime >= RECENT_SECONDS:
            need.append(c)
    for c, ext, is_link, nlink, unchanged in work:
        # A picture changed in the last 15 minutes is not read (it may still be written), as videos.
        if c.kind == "image" and (c.facts is None or '"picture"' not in c.facts) and not is_link and nlink == 1 \
                and now - c.mtime >= RECENT_SECONDS:
            c.facts = json.dumps({"picture": _picture_problem(c.path, ext) or "ok"})
    probed = {}
    if need and pool is not None:
        # Never pass session-bound objects to worker threads or queue a whole
        # library ahead of Stop. At most two probes may be outstanding.
        pending = {}
        for c in need:
            if len(pending) == 2:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    probed[pending.pop(future)] = future.result()
            if checkpoint is not None:
                checkpoint()
            pending[pool.submit(probe, c.path, c.size)] = c.path
        for future, path in pending.items():
            probed[path] = future.result()
        if checkpoint is not None:
            checkpoint()
    for c, ext, is_link, nlink, unchanged in work:
        f = probed.get(c.path)
        if f is not None:
            c.facts = json.dumps(f)
            apply_facts(c, f, ext)
        elif c.facts:
            f = json.loads(c.facts)
        if c.kind == "image":
            apply_facts(c, None, ext)
        verdict, code, reason = judge(db, c, ext=ext, is_link=is_link, nlink=nlink, unchanged=unchanged,
                                      now=now, facts=f, out_depth=depth)
        c.verdict, c.reason_code, c.reason = verdict, code, reason
    # The active jobs are read here, per batch, after its rows are written (second
    # review: read once at the start, a job that started or ended during the scan left a stale
    # state). The flush holds SQLite's write lock until the commit, so a worker's own state
    # change commits after this one and wins.
    db.flush()
    ids = [c.id for c, *_rest in work]
    active = dict(db.execute(select(CompressJob.candidate_id, CompressJob.status).where(
        CompressJob.status.in_(ACTIVE), CompressJob.candidate_id.in_(ids))).all()) if ids else {}
    for c, *_rest in work:
        c.state = state_of(c, active.get(c.id))
    db.commit()
    return len(work)


def counts(db: Session) -> dict:
    """Ready / skipped / unsupported per kind, over the rows still there."""
    out = {k: {"ready": 0, "skipped": 0, "unsupported": 0} for k in ("video", "image")}
    for kind, state, n in db.execute(select(CompressCandidate.kind, CompressCandidate.state, func.count())
                                     .where(CompressCandidate.gone.is_(False))
                                     .group_by(CompressCandidate.kind, CompressCandidate.state)):
        if kind not in out:
            continue
        if state == "ready":
            out[kind]["ready"] += n
        elif state == "unsupported":
            out[kind]["unsupported"] += n
        elif state in SKIPPED_STATES:
            out[kind]["skipped"] += n
    return out
