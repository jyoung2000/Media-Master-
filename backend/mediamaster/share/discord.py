"""Full-length Discord playback and a small video track for link inspection.

Both derivatives come from the prepared share, never the untrimmed source.
The browser and download URLs keep their original video and quality.
"""
from __future__ import annotations

import logging
import math
from pathlib import Path

from . import cachefs, config, db, media

log = logging.getLogger("mediamaster.share")
# The proxy has a file-size limit. Separately, the metadata crawler may try
# to download the entire file within a few seconds before posting the card.
MAX_BYTES = 490 * 1024 * 1024
PROBE_THRESHOLD = 32 * 1024 * 1024
failed: set[str] = set()
INDEX = "discord-card-v3.mp4"


def oversized(s: dict) -> bool:
    return s["kind"] == "video" and (s.get("size") or 0) > MAX_BYTES


def invalidate(token: str) -> None:
    failed.discard(token)
    for name in ("discord.mp4", "discord-index.mp4", "discord-card-v2.mp4", INDEX):
        cachefs.discard(media.cache_dir(token) / name)


def available(s: dict) -> bool:
    return not oversized(s) or playback_path(s).is_file()


def use_poster_track(s: dict) -> bool:
    return ((s.get("size") or 0) > PROBE_THRESHOLD or bool((s.get("meta") or {}).get("card"))
            or bool((s.get("options") or {}).get("background_version")))


def needs_preparation(s: dict) -> bool:
    if s["kind"] != "video":
        return False
    out = media.cache_dir(s["token"])
    m = s.get("meta") or {}
    return (not available(s) or not (out / config.VIDEO_THUMB).is_file()
            or (use_poster_track(s) and not (out / INDEX).is_file())
            or bool(m.get("matched") and config.INFO_CARD and s["options"].get("card", True)
                    and m.get("frame_card") != config.CARD_VERSION))


def output_size(s: dict) -> tuple[int, int]:
    w, h = s["width"], s["height"]
    if not oversized(s):
        return w, h
    rate = MAX_BYTES * 8 / max(1, s.get("duration") or 0)
    longest = 1920 if rate >= 4_000_000 else 1280 if rate >= 1_500_000 else 960 if rate >= 900_000 else 768
    return media.fit_long(w, h, longest)


def playback_path(s: dict) -> Path:
    if oversized(s):
        return media.cache_dir(s["token"]) / "discord.mp4"
    return media.served_path(s)


def _encode_args(s: dict, src: Path, dst: Path, hw: bool, factor: float) -> list[str]:
    dur = s.get("duration") or 0
    if not math.isfinite(dur) or dur <= 0:
        raise media.JobError("Missing video duration for Discord.")
    budget = int(MAX_BYTES * 8 * factor / dur)
    audio = 128000 if budget >= 1200000 else 80000 if budget >= 450000 else 48000
    video = min(8_000_000, budget - audio)
    if video < 64000:
        raise media.JobError("Video is too long to fit Discord's inline player.")
    w, h = output_size(s)
    args = ["-loglevel", "error", "-xerror"]
    if hw:
        args += ["-hwaccel", "vaapi", "-hwaccel_device", config.VAAPI_DEVICE, "-hwaccel_output_format", "vaapi"]
    args += ["-i", str(src), "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1"]
    if hw:
        args += ["-vf", f"scale_vaapi=w={w}:h={h}:format=nv12,setsar=1", "-c:v", "h264_vaapi", "-rc_mode", "VBR"]
    else:
        args += ["-vf", f"scale={w}:{h}:flags=fast_bilinear,setsar=1,format=yuv420p",
                 "-c:v", "libx264", "-preset", config.X264_PRESET]
    return args + ["-b:v", str(video), "-maxrate", str(int(video * 1.3)), "-bufsize", str(video * 2),
                   "-g", "96", "-fps_mode", "vfr", "-c:a", "aac", "-b:a", str(audio), "-ac", "2",
                   "-movflags", "+faststart", "-f", "mp4", str(dst)]


async def _encode(s: dict, src: Path, dst: Path, log_path: Path) -> None:
    tmp = dst.with_suffix(".part.mp4")
    info = await media.probe(src)
    has_audio = bool(media.streams(info, "audio"))
    expected = s["duration"]
    factor = 0.90
    hardware = config.HWACCEL == "vaapi"
    try:
        for attempt in range(2):
            args = _encode_args(s, src, tmp, hardware, factor)
            try:
                await media.ffmpeg(s["token"], args, 0, log_path)
                size = tmp.stat().st_size
                if size > MAX_BYTES:
                    factor *= MAX_BYTES / size * 0.90
                    raise media.JobError("Discord rendition exceeded the file-size budget.")
                check = await media.probe(tmp)
                video = media.validate_video(media.video_stream(info) or {}, check, expected)
                if (video["codec_name"] != "h264" or media.display_dims(video) != output_size(s)
                        or (has_audio and not media.streams(check, "audio"))
                        or abs(media.duration(check, video) - expected) > 1):
                    raise media.JobError("Discord rendition did not preserve the full share.")
                tmp.replace(dst)
                return
            except media.JobError:
                if attempt or not db.get_live(s["token"]):
                    raise
                hardware = False
    finally:
        cachefs.discard(tmp)


async def _index_track(s: dict, dst: Path, log_path: Path) -> None:
    """Fast-start poster track for Discordbot's non-range metadata GET."""
    tmp = dst.with_suffix(".part.mp4")
    dur = s["duration"]
    # Discord sizes the card from this track and can extract its own thumbnail.
    # Keep the same artwork as og:image, even for a frame chosen later in the timeline.
    poster = dst.parent / "card.jpg" if (s.get("meta") or {}).get("card") else media.video_thumb(dst.parent)
    w, h = config.INSPECTION_SIZE
    try:
        source = ["-framerate", "1", "-i", str(poster)]
        args = ["-loglevel", "error", *source, "-map", "0:V:0", "-an", "-map_metadata", "-1",
                "-map_chapters", "-1", "-vf", f"scale={w}:{h},setsar=1,format=yuv420p,tpad=stop_mode=clone:stop=-1",
                "-t", str(dur), "-c:v", "libx264", "-preset", "veryfast", "-g", "600", "-crf", "20",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-f", "mp4", str(tmp)]
        await media.ffmpeg(s["token"], args, 0, log_path)
        check = await media.probe(tmp)
        if not media.video_stream(check) or abs(media.duration(check) - dur) > 1:
            raise media.JobError("Incomplete Discord metadata track.")
        tmp.replace(dst)
    finally:
        cachefs.discard(tmp)


async def prepare(s: dict) -> None:
    """Run on the single share worker. Publish only validated, complete files."""
    if s["kind"] != "video" or not (use_poster_track(s) or oversized(s)):
        return
    out = media.cache_dir(s["token"])
    dst = playback_path(s)
    if oversized(s) and not dst.is_file():
        await _encode(s, media.served_path(s), dst, out / "ffmpeg.log")
    track = out / INDEX
    if use_poster_track(s) and not track.is_file() and db.get_live(s["token"]):
        await _index_track(s, track, out / "ffmpeg.log")
        cachefs.discard(out / "discord-index.mp4")
        cachefs.discard(out / "discord-card-v2.mp4")


async def prepare_safely(s: dict) -> None:
    """An inline encoding failure must never take the watch page offline."""
    try:
        await prepare(s)
    except Exception as exc:
        log.warning("Discord preparation failed (%s). Browser playback remains available.", type(exc).__name__)
        if oversized(s) and not available(s) and db.get_live(s["token"]):
            failed.add(s["token"])
