"""Range-seekable watch renditions. Only prepared, authorized shares are used."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from . import cachefs, config, db, discord, media, series, tracks

log = logging.getLogger("mediamaster.share")
_lock = threading.Lock()
_pending: set[tuple[str, str]] = set()
_failed: dict[tuple[str, str], float] = {}


def _source(s: dict, item: str) -> tuple[Path, Path, dict]:
    folder = media.cache_dir(s["token"])
    if item == "main" and s["kind"] == "video" and s["status"] == "ready":
        try:
            return media.served_path(s), folder, s
        except media.Gone:
            raise HTTPException(404) from None
    if s["kind"] == "series" and item.isascii() and item.isdecimal() and len(item) <= 8:
        i = int(item)
        src = series.asset(s, i)
        return src, folder / str(i), series.read(s["token"])[i]
    raise HTTPException(404)


def _saver_size(w: int, h: int) -> tuple[int, int]:
    return media.fit_long(w, h, 854 if max(w, h) > 960 else 640 if max(w, h) > 640 else 426)


def _files(s: dict, item: str):
    src, folder, info = _source(s, item)
    w, h = info.get("width") or 0, info.get("height") or 0
    yield "full", src, (w, h)
    if item == "main" and discord.oversized(s) and discord.available(s):
        yield "light", discord.playback_path(s), discord.output_size(s)
    saver = folder / "saver.mp4"
    if saver.is_file():
        yield "saver", saver, _saver_size(w, h)


def asset(s: dict, item: str, quality: str) -> Path:
    for key, path, _ in _files(s, item):
        if key == quality:
            return path
    raise HTTPException(404)


def options(s: dict, item: str) -> dict:
    from . import card

    _, folder, info = _source(s, item)
    duration = max(1, info.get("duration") or 0)
    choices = []
    for key, path, (w, h) in _files(s, item):
        try:
            size = path.stat().st_size
        except OSError:
            if key == "full":
                raise HTTPException(404) from None
            continue
        choices.append(dict(id=key, label=card.resolution(w, h) or "Original",
                            width=w, height=h, bps=round(size * 8 / duration)))
    choices.sort(key=lambda x: -x["bps"])
    # Reuse a validated full-duration Discord file when it's already small enough.
    small = any(c["id"] == "saver" or (c["id"] == "light" and c["bps"] < 1_100_000)
                for c in choices)
    waiting = False
    manifest = tracks.read(folder)
    if (not small or manifest is None) and media.LOOP is not None:
        key = (s["token"], str(int(item)) if item != "main" else item)
        with _lock:
            if key in _pending:
                waiting = True
            elif len(_pending) < 8 and _failed.get(key, 0) <= time.monotonic():
                _pending.add(key)
                media.enqueue((key[0], "watch:" + key[1]))
                waiting = True
    return {"choices": choices, "pending": waiting, "tracks": manifest}


async def prepare(token: str, item: str) -> None:
    """Serialize with other share jobs; a failed optional encode never breaks the master."""
    key = (token, item)
    tmp = None
    try:
        s = db.get_live(token)
        if not s:
            return
        src, folder, info = _source(s, item)
        dst = folder / "saver.mp4"
        if tracks.read(folder) is None:
            try:
                await tracks.prepare(s, info, folder)
            except Exception as exc:
                log.warning("Optional audio/subtitles unavailable (%s)", type(exc).__name__)
                with _lock:
                    _failed[key] = time.monotonic() + 600
        if (dst.is_file() or (item == "main" and discord.oversized(s) and discord.available(s)
                and discord.playback_path(s).stat().st_size * 8 / max(1, info.get("duration") or 0) < 1_100_000)):
            return
        tmp = folder / "saver.part.mp4"
        original = await media.probe(src)
        video = media.video_stream(original)
        if not video:
            raise media.JobError("Missing video")
        w, h = media.display_dims(video)
        tw, th = _saver_size(w, h)
        duration = info.get("duration") or media.duration(original, video)
        if not duration or not media.alive(token):
            return
        budget = int(src.stat().st_size * 8 / duration * .58)
        rate = min(850000, max(64000, budget - 64000))
        for hw in ([True, False] if config.HWACCEL == "vaapi" else [False]):
            args = ["-loglevel", "error", "-xerror"]
            if hw:
                args += ["-hwaccel", "vaapi", "-hwaccel_device", config.VAAPI_DEVICE,
                         "-hwaccel_output_format", "vaapi"]
            args += ["-i", str(src), "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1",
                     "-map_chapters", "-1"]
            if hw:
                args += ["-vf", f"scale_vaapi=w={tw}:h={th}:format=nv12,setsar=1",
                         "-c:v", "h264_vaapi", "-rc_mode", "VBR"]
            else:
                args += ["-vf", f"scale={tw}:{th}:flags=fast_bilinear,setsar=1,format=yuv420p",
                         "-c:v", "libx264", "-preset", config.X264_PRESET, "-threads", "4"]
            args += ["-b:v", str(rate), "-maxrate", str(int(rate * 1.25)), "-bufsize", str(rate * 2),
                     "-g", "72", "-fps_mode", "vfr", "-c:a", "aac", "-b:a", "64k", "-ac", "2",
                     "-movflags", "+faststart", "-f", "mp4", str(tmp)]
            try:
                await media.ffmpeg(token, args, 0, folder / "ffmpeg.log")
                probe = await media.probe(tmp)
                v = media.validate_video(video, probe, duration)
                if (media.display_dims(v) != (tw, th) or v["codec_name"] != "h264"
                        or abs(media.duration(probe, v) - duration) > 1
                        or (media.streams(original, "audio") and not media.streams(probe, "audio"))):
                    raise media.JobError("Incomplete watch rendition")
                if media.alive(token):
                    tmp.replace(dst)
                return
            except media.JobError:
                if not hw or not media.alive(token):
                    raise
    except Exception as exc:
        log.warning("Optional watch quality unavailable (%s)", type(exc).__name__)
        with _lock:
            if len(_failed) >= 256:
                _failed.clear()
            _failed[key] = time.monotonic() + 600
    finally:
        with _lock:
            _pending.discard(key)
        if tmp is not None:
            cachefs.discard(tmp)

def track(s: dict, item: str, name: str) -> tuple[Path, str]:
    _, folder, _ = _source(s, item)
    manifest = tracks.read(folder) or {}
    for kind in ("audio", "subs"):
        if any(t["id"] == name and not t["base"] for t in manifest.get(kind, [])):
            path = folder / name
            return path, tracks.TYPES[path.suffix]
    raise HTTPException(404)
