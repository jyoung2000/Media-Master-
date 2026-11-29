"""Video verification (plan §6.6). Every check must pass before the swap; the result is
None (passed) or (status, plain words), status `failed` or `not_worth_it`.

1. The output's first video stream is the codec asked for (ffmpeg's exit code was checked
   before this runs).
2. Same layout: the ordered audio, subtitle and attachment streams, each as (type, codec,
   channels, language, default, forced, attachment file name). A missing language, "" and
   "und" are equal. Data streams (MP4 chapter and timecode tracks) are ignored.
   Same number of video streams, cover art (attached pictures) included: the encode maps
   the main picture only, so a dropped cover or second video track fails here (the scan
   skips such files; this catches one scanned before that rule).
3. Same chapter count; duration within max(2 s, 1 %); video packet count within 1 %.
4. Audio and subtitle stream hashes equal (setting compress_verify_hashes). A source with no
   audio and no subtitle stream has nothing to hash (and ffmpeg would hash the video
   instead); the layout check has already proven the output has none either.
5. At least the minimum saving."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable

from mediamaster.compress import commands

FIELDS = ("type", "codec", "channels", "language", "default", "forced", "file name")
CODEC_NAMES = {"hevc": "HEVC", "av1": "AV1"}

Run = Callable[[list[str], float], tuple[int, bytes]]


def _run(argv: list[str], timeout: float) -> tuple[int, bytes]:
    from mediamaster.media import _low_priority

    try:
        cp = subprocess.run(argv, capture_output=True, timeout=timeout, preexec_fn=_low_priority, check=False)
    except subprocess.TimeoutExpired:
        return 124, b""
    return cp.returncode, cp.stdout or b""


def layout(info: dict) -> list[tuple]:
    out = []
    for s in info.get("streams") or []:
        t = s.get("codec_type")
        if t not in ("audio", "subtitle", "attachment"):
            continue
        d = s.get("disposition") or {}
        tags = s.get("tags") or {}
        lang = tags.get("language")
        out.append((t, s.get("codec_name"), s.get("channels"), None if lang in (None, "", "und") else lang,
                    int(d.get("default") or 0), int(d.get("forced") or 0),
                    tags.get("filename") if t == "attachment" else None))
    return out


def compare_layout(src: dict, out: dict) -> str | None:
    a, b = layout(src), layout(out)
    if len(a) != len(b):
        return (f"The audio or subtitle tracks came out different ({len(b)} tracks instead of "
                f"{len(a)}).")
    for i, (x, y) in enumerate(zip(a, b), 1):
        for name, u, v in zip(FIELDS, x, y):
            if u != v:
                return f"The audio or subtitle tracks came out different (track {i}: {name})."
    return None


def video_count(info: dict) -> int:
    """Video streams, cover art (attached pictures) included."""
    return sum(1 for s in info.get("streams") or [] if s.get("codec_type") == "video")


def has_copied_streams(info: dict) -> bool:
    """True when the source has an audio or subtitle stream (what the stream hash covers)."""
    return any(s.get("codec_type") in ("audio", "subtitle") for s in info.get("streams") or [])


def first_video(info: dict) -> dict | None:
    return next((s for s in info.get("streams") or [] if s.get("codec_type") == "video"
                 and not (s.get("disposition") or {}).get("attached_pic")), None)


def duration_of(info: dict) -> float:
    try:
        return float((info.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        return 0.0


def saving_words(src_bytes: int, out_bytes: int, minimum: int) -> str | None:
    """None when the output is at least `minimum` % smaller, else the plain words."""
    if src_bytes <= 0:
        return "The original is empty."
    pct = (src_bytes - out_bytes) * 100 / src_bytes
    if pct >= minimum:
        return None
    if pct < 0:
        return f"The new file is bigger than the original, so it was not kept (less than {minimum}% smaller)."
    return f"The new file is only {int(pct)}% smaller (less than {minimum}%)."


def verify_video(ffmpeg: str, ffprobe: str, src: str, part: str, *, src_info: dict, codec: str,
                 verify_hashes: bool, min_saving: int, src_bytes: int, out_bytes: int,
                 run: Run = _run) -> tuple[str, str] | None:
    timeout = 120 + max(src_bytes, out_bytes) / 20e6  # long files take longer to read
    rc, out = run(commands.probe_argv(ffprobe, part, chapters=True), 60)
    if rc != 0:
        return "failed", "ffprobe could not read the new file."
    try:
        out_info = json.loads(out or b"{}")
    except ValueError:
        return "failed", "ffprobe could not read the new file."
    v = first_video(out_info)
    if v is None or v.get("codec_name") != codec:
        return "failed", f"The new file's picture is not {CODEC_NAMES.get(codec, codec)}."
    va, vb = video_count(src_info), video_count(out_info)
    if va != vb:
        return "failed", (f"The cover art or a second video track would be lost ({vb} video streams instead "
                          f"of {va}).")
    why = compare_layout(src_info, out_info)
    if why:
        return "failed", why
    a, b = len(src_info.get("chapters") or []), len(out_info.get("chapters") or [])
    if a != b:
        return "failed", f"The chapters came out different ({b} instead of {a})."
    da, db = duration_of(src_info), duration_of(out_info)
    if abs(da - db) > max(2.0, da * 0.01):
        return "failed", f"The new file's length is different ({db:.1f} s instead of {da:.1f} s)."
    pa, pb = _packets(ffprobe, src, run, timeout), _packets(ffprobe, part, run, timeout)
    if pa is None or pb is None:
        return "failed", "ffprobe could not count the frames."
    if abs(pa - pb) > pa * 0.01:
        return "failed", f"The new file has a different number of frames ({pb} instead of {pa})."
    if verify_hashes and has_copied_streams(src_info):
        ra, ha = run(commands.streamhash_argv(ffmpeg, src), timeout)
        rb, hb = run(commands.streamhash_argv(ffmpeg, part), timeout)
        if ra != 0 or rb != 0:
            return "failed", "The audio and subtitle checksums could not be made."
        if ha != hb:
            return "failed", "The copied audio or subtitles are not bit-identical."
    why = saving_words(src_bytes, out_bytes, min_saving)
    if why:
        return "not_worth_it", why
    return None


def _packets(ffprobe: str, path: str, run: Run, timeout: float) -> int | None:
    rc, out = run(commands.packets_argv(ffprobe, path), timeout)
    if rc != 0:
        return None
    try:
        return int(out.decode().strip().split(",")[0].split()[0])
    except (ValueError, IndexError):
        return None
