"""ffprobe facts, thumbnails and stills (SPEC §3, UI_SPEC §3).

- ffprobe reads headers only; one short-lived subprocess per file, at low CPU and IO
  priority, at most 2 at a time; the result is cached on the row keyed on
  (device, inode, size, mtime) (SPEC §3.1 "do work once").
- Posters (one frame at 10% of the runtime, 320 px wide) are made the first time a row is
  shown; stills (start, 25%, 50%, 75%) only when the file is opened. One ffmpeg worker.
- Cache under /config/thumbs, capped at 300 MB, least recently used evicted first.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

THUMB_CAP_BYTES = 300 * 1024 * 1024
STILL_POINTS = (0.0, 0.25, 0.5, 0.75)
_probe_sem: asyncio.Semaphore | None = None
_ffmpeg_sem: asyncio.Semaphore | None = None
_sem_loop: asyncio.AbstractEventLoop | None = None
_inflight: dict[str, asyncio.Future] = {}
_writes_since_evict = 0

# Browser-playable containers and codecs (UI_SPEC §3: the play button only when the
# browser can play the format; the client asks canPlayType as well).
PLAYABLE = {"mp4": {"h264", "av1", "vp9", "hevc"}, "webm": {"vp8", "vp9", "av1"},
            "mov": {"h264"}, "matroska": {"h264", "vp9", "av1"}}


def _sems() -> tuple[asyncio.Semaphore, asyncio.Semaphore]:
    global _probe_sem, _ffmpeg_sem, _sem_loop
    loop = asyncio.get_running_loop()
    if _sem_loop is not loop:
        _probe_sem, _ffmpeg_sem, _sem_loop = asyncio.Semaphore(2), asyncio.Semaphore(1), loop
    return _probe_sem, _ffmpeg_sem  # type: ignore[return-value]


def _low_priority() -> None:  # runs in the child before exec
    try:
        os.nice(10)
    except OSError:
        pass
    import platform

    if platform.system() != "Linux" or platform.machine() != "x86_64":
        return
    try:  # idle IO class (ioprio_set; the syscall number is for x86_64 only)
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        IOPRIO_CLASS_IDLE, IOPRIO_WHO_PROCESS = 3, 1
        libc.syscall(251, IOPRIO_WHO_PROCESS, 0, IOPRIO_CLASS_IDLE << 13)  # x86_64 ioprio_set
    except Exception:  # noqa: BLE001 - best effort only
        pass


def tool(name: str) -> str | None:
    return shutil.which(name)


def probe_key(st: os.stat_result) -> str:
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{int(st.st_mtime * 1000)}"


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, preexec_fn=_low_priority,
                          check=False)


# (label height, the width of that class): a 2.39:1 film cropped to 3840x1600 is still 2160p.
_RES_CLASSES = ((2160, 3840), (1440, 2560), (1080, 1920), (720, 1280), (576, 1024), (480, 640))


def resolution_label(width: int | None, height: int | None) -> str | None:
    """Resolution class from width and height (10 % tolerance on either)."""
    w, h = int(width or 0), int(height or 0)
    if not w and not h:
        return None
    for label, cls_w in _RES_CLASSES:
        if h >= label * 0.9 or w >= cls_w * 0.9:
            return f"{label}p"
    return f"{h}p" if h else None


def _stream_rate(stream):
    tags = stream.get("tags") or {}
    for value in (stream.get("bit_rate"), tags.get("BPS"), tags.get("BPS-eng")):
        try:
            n = int(value)
            if 0 < n < 10**12:
                return n
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def _average_fps(stream):
    from fractions import Fraction
    try:
        rate = str(stream.get("avg_frame_rate"))
        if len(rate) < 28 and all(c in "0123456789/." for c in rate):
            fps = float(Fraction(rate))
            return round(fps, 3) if 1 <= fps <= 240 else None
    except (ZeroDivisionError, ValueError):
        pass
    return None


def summarize(data: dict) -> dict:
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not (s.get("disposition") or {}).get("attached_pic")), None)
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]

    def lang(s: dict) -> str | None:
        t = (s.get("tags") or {}).get("language")
        return None if t in (None, "und") else t

    try:
        duration = float(fmt.get("duration") or (v or {}).get("duration") or 0) or None
    except ValueError:
        duration = None
    height = (v or {}).get("height")
    res = resolution_label((v or {}).get("width"), height)
    container = (fmt.get("format_name") or "").split(",")[0]
    return {
        "duration": duration,
        "container": container,
        "width": (v or {}).get("width"), "height": height, "resolution": res,
        "video_codec": (v or {}).get("codec_name"),
        "fps": _average_fps(v or {}), "video_bitrate": _stream_rate(v or {}),
        "transfer": (v or {}).get("color_transfer"), "field_order": (v or {}).get("field_order"),
        "audio_bitrate": _stream_rate(audio[0]) if audio else None,
        "audio_profile": audio[0].get("profile") if audio else None,
        "track_roles": [[s.get("codec_type"), lang(s), (s.get("tags") or {}).get("title"),
                         sorted(k for k, val in (s.get("disposition") or {}).items() if val)]
                        for s in audio + subs],
        "audio_codecs": [a.get("codec_name") for a in audio],
        "channels": (audio[0].get("channels") if audio else None),
        "audio_langs": [x for x in (lang(a) for a in audio) if x],
        # The primary audio language is the FIRST audio track's own tag; None when that
        # track is untagged or "und", whatever later tracks say (SPEC §7: never guessed).
        "audio_primary": lang(audio[0]) if audio else None,
        "sub_langs": [x for x in (lang(s) for s in subs) if x],
        # SPEC §7: untagged / "und" tracks are flagged in the UI, never guessed.
        "audio_untagged": sum(1 for a in audio if lang(a) is None),
        # Phase 7: which audio tracks (0-based, in audio order) are untagged / "und", for the
        # opt-in speech detection worker.
        "audio_untagged_tracks": [i for i, a in enumerate(audio) if lang(a) is None],
        "sub_untagged": sum(1 for s in subs if lang(s) is None),
        "has_video": v is not None,
    }


def probe_sync(path: str) -> dict:
    ffprobe = tool("ffprobe")
    if ffprobe is None:
        return {"error": "ffprobe is not installed"}
    try:
        cp = _run([ffprobe, "-v", "error", "-print_format", "json", "-show_format",
                   "-show_streams", path], timeout=30)
    except subprocess.TimeoutExpired:
        return {"error": "ffprobe took too long"}
    if cp.returncode != 0:
        return {"error": "The file could not be read."}
    try:
        return summarize(json.loads(cp.stdout or b"{}"))
    except ValueError:
        return {"error": "The file could not be read."}


async def probe(path: str) -> dict:
    sem, _ = _sems()
    async with sem:
        return await asyncio.to_thread(probe_sync, path)


def browser_playable(info: dict, path: str) -> bool:
    if not info or info.get("error"):
        return False
    ext = Path(path).suffix.lower()
    container = "mp4" if ext in (".mp4", ".m4v") else "webm" if ext == ".webm" else \
        "mov" if ext == ".mov" else "matroska" if ext == ".mkv" else None
    if container is None:
        return False
    return (info.get("video_codec") or "") in PLAYABLE[container]


# --- thumbnails -----------------------------------------------------------------------


def thumbs_dir(config_dir: Path) -> Path:
    d = config_dir / "thumbs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def thumb_path(config_dir: Path, key: str, n: int | None) -> Path:
    h = hashlib.sha256(key.encode()).hexdigest()[:32]
    name = f"{h}-p.jpg" if n is None else f"{h}-{n}.jpg"
    return thumbs_dir(config_dir) / h[:2] / name


def _frame_sync(src: str, out: Path, at: float, width: int) -> bool:
    ffmpeg = tool("ffmpeg")
    if ffmpeg is None:
        return False
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp.jpg")
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{max(0.0, at):.3f}", "-i", src, "-frames:v", "1",
           "-vf", f"scale={width}:-2", "-q:v", "5", str(tmp)]
    try:
        cp = _run(cmd, timeout=30)
    except subprocess.TimeoutExpired:
        return False
    if cp.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        from mediamaster.duplicates.executor import discard_app_file

        discard_app_file(tmp, out.parent, (".tmp.jpg",))
        return False
    os.replace(tmp, out)
    return True


def evict(config_dir: Path, cap: int = THUMB_CAP_BYTES) -> int:
    """Delete least recently used thumbnails until the cache is under the cap."""
    d = thumbs_dir(config_dir)
    files = []
    total = 0
    for p in d.rglob("*.jpg"):
        try:
            st = p.stat()
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, p))
        total += st.st_size
    from mediamaster.duplicates.executor import discard_app_file

    removed = 0
    files.sort()
    for _mt, size, p in files:
        if total <= cap:
            break
        discard_app_file(p, d, (".jpg",))
        total -= size
        removed += 1
    return removed


async def frame(config_dir: Path, src: str, key: str, duration: float | None,
                n: int | None) -> Path | None:
    """Poster (n=None, 10% in, 320 px) or still n (0..3). Cached; one ffmpeg at a time."""
    global _writes_since_evict
    out = thumb_path(config_dir, key, n)
    if out.exists():
        try:
            os.utime(out)  # LRU: touch on use
        except OSError:
            pass
        return out
    fut = _inflight.get(str(out))
    if fut is not None:
        return await asyncio.shield(fut)
    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    _inflight[str(out)] = fut
    try:
        _, sem = _sems()
        async with sem:
            dur = duration or 0.0
            at = dur * 0.10 if n is None else dur * STILL_POINTS[n]
            if n == 0:
                at = min(0.5, dur / 2) if dur else 0.0
            ok = await asyncio.to_thread(_frame_sync, src, out, at, 320 if n is None else 480)
        result = out if ok else None
        if ok:
            _writes_since_evict += 1
            if _writes_since_evict >= 50:
                _writes_since_evict = 0
                await asyncio.to_thread(evict, config_dir)
        fut.set_result(result)
        return result
    except BaseException as exc:
        fut.set_exception(exc)
        fut.exception()
        raise
    finally:
        _inflight.pop(str(out), None)
