"""Pure functions that build ffmpeg / ffprobe argv lists and parse `-progress` output
(plan §6.1 – §6.4, §6.6, §6.7). No I/O, so they are unit-tested as text.

Only forms that work in both ffmpeg 4.4 (Jalon's PC) and 6.1 (the cloud copy) are used:
`-default_mode passthrough` for every Matroska output (4.4's default `infer` would mark a
first track default), an explicit `-disposition` per audio and subtitle stream (ffmpeg ≥ 5
sets a first-of-type default when the source has none), `0:V:0` (skips cover art), never
`-map 0` (MP4 chapter / timecode data tracks break the muxer), and never a bitrate target.
"""

from __future__ import annotations

from mediamaster.compress import LEGACY_EXTS, PART_SUFFIX

# Quality values (plan §6.2: starting values, not tuned).
QUALITY = {
    "transparent": {"hevc_qsv": 20, "hevc_nvenc": 22, "libx265": 19, "av1": 24},
    "balanced": {"hevc_qsv": 23, "hevc_nvenc": 24, "libx265": 21, "av1": 27},
    "smaller": {"hevc_qsv": 26, "hevc_nvenc": 27, "libx265": 24, "av1": 31},
}

# Encoder variant → the encoder it uses, the codec it makes and its bit depth.
VARIANTS = {
    "qsv10": ("hevc_qsv", "hevc", 10),
    "qsv8": ("hevc_qsv", "hevc", 8),
    "qsv10_cqp": ("hevc_qsv", "hevc", 10),
    "qsv8_cqp": ("hevc_qsv", "hevc", 8),
    "nvenc": ("hevc_nvenc", "hevc", 10),
    "x265_10": ("libx265", "hevc", 10),
    "x265_8": ("libx265", "hevc", 8),
    "av1_qsv": ("av1_qsv", "av1", 10),
    "svt_crf": ("libsvtav1", "av1", 10),
    "svt_cqp": ("libsvtav1", "av1", 10),
}

DISPOSITION_FLAGS = ("default", "forced", "hearing_impaired", "visual_impaired", "comment",
                     "original", "dub")
_FORMATS = {".mkv": "matroska", ".mp4": "mp4", ".m4v": "mp4", ".mov": "mov"}
BASE = ["-hide_banner", "-nostdin", "-v", "error"]


def quality(encoder: str, preset: str) -> int:
    fam = "av1" if encoder in ("libsvtav1", "av1_qsv") else encoder
    return QUALITY.get(preset, QUALITY["transparent"])[fam]


def video_args(variant: str, q: int) -> list[str]:
    """The video encoder arguments of one ladder variant at quality q."""
    q = str(q)
    if variant == "qsv10":
        return ["-c:v", "hevc_qsv", "-preset", "slow", "-global_quality", q, "-pix_fmt", "p010le",
                "-profile:v", "main10"]
    if variant == "qsv8":
        return ["-c:v", "hevc_qsv", "-preset", "slow", "-global_quality", q, "-pix_fmt", "nv12"]
    if variant == "qsv10_cqp":
        return ["-c:v", "hevc_qsv", "-preset", "slow", "-q:v", q, "-pix_fmt", "p010le",
                "-profile:v", "main10"]
    if variant == "qsv8_cqp":
        return ["-c:v", "hevc_qsv", "-preset", "slow", "-q:v", q, "-pix_fmt", "nv12"]
    if variant == "nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", q,
                "-b:v", "0", "-spatial-aq", "1", "-temporal-aq", "1", "-rc-lookahead", "32",
                "-pix_fmt", "p010le"]
    if variant in ("x265_10", "x265_8"):
        pix = "yuv420p10le" if variant == "x265_10" else "yuv420p"
        return ["-c:v", "libx265", "-preset", "fast", "-crf", q, "-pix_fmt", pix,
                "-x265-params", "log-level=error"]
    if variant == "av1_qsv":
        return ["-c:v", "av1_qsv", "-preset", "slow", "-global_quality", q, "-pix_fmt", "p010le"]
    if variant == "svt_crf":
        return ["-c:v", "libsvtav1", "-preset", "6", "-crf", q, "-pix_fmt", "yuv420p10le"]
    if variant == "svt_cqp":  # ffmpeg before 5.1 has no -crf for libsvtav1
        return ["-c:v", "libsvtav1", "-preset", "6", "-rc", "cqp", "-qp", q, "-pix_fmt", "yuv420p10le"]
    raise ValueError(f"unknown encoder variant {variant}")


def output_ext(src_ext: str, video_codec: str | None) -> str | None:
    """The output extension for a source, or None when it is not handled (plan §6.3)."""
    ext = src_ext.lower()
    if ext in (".mkv", ".mp4", ".m4v", ".mov"):
        return ext
    if ext in (".avi", ".wmv", ".flv"):
        return ".mkv"
    if ext == ".webm":
        return ".mkv" if (video_codec or "") == "vp8" else None
    return None


def part_name(final: str) -> str:
    return final + PART_SUFFIX


def disposition(stream: dict) -> str:
    d = stream.get("disposition") or {}
    flags = [f for f in DISPOSITION_FLAGS if d.get(f)]
    return "+".join(flags) if flags else "0"


def encode_argv(ffmpeg: str, src: str, part: str, *, src_ext: str, out_ext: str,
                video_args: list[str], codec: str, audio: list[dict], subs: list[dict]) -> list[str]:
    """The encode command (plan §6.3). `audio` / `subs` are the source's ffprobe streams in
    order, for their dispositions. `-y` is safe only because the app created `part` itself
    with O_EXCL under a name it recorded first."""
    fmt = _FORMATS[out_ext.lower()]
    mkv = fmt == "matroska"
    a = [ffmpeg, *BASE, "-y"]
    if src_ext.lower() in LEGACY_EXTS:
        a += ["-fflags", "+genpts"]  # AVI carries no timestamps
    a += ["-i", src, "-map", "0:V:0", "-map", "0:a?", "-map", "0:s?"]
    if mkv:
        a += ["-map", "0:t?"]
    a += ["-map_metadata", "0", "-map_chapters", "0", *video_args]
    if not mkv and codec == "hevc":
        a += ["-tag:v", "hvc1"]
    a += ["-c:a", "copy", "-c:s", "copy"]
    if mkv:
        a += ["-c:t", "copy"]
    for i, s in enumerate(audio):
        a += [f"-disposition:a:{i}", disposition(s)]
    for i, s in enumerate(subs):
        a += [f"-disposition:s:{i}", disposition(s)]
    a += ["-default_mode", "passthrough"] if mkv else ["-movflags", "+faststart"]
    a += ["-progress", "pipe:1", "-f", fmt, part]
    return a


def sample_argv(ffmpeg: str, src: str, start: float, length: float, video_args: list[str]) -> list[str]:
    """One Test sample, encoded to a pipe (stdout) so nothing is written (plan §6.7)."""
    return [ffmpeg, *BASE, "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", src, "-map", "0:V:0",
            *video_args, "-an", "-sn", "-dn", "-progress", "pipe:2", "-f", "matroska", "pipe:1"]


def vmaf_sample_argv(ffmpeg: str, src: str, start: float, length: float, video_args: list[str],
                     out: str) -> list[str]:
    return [ffmpeg, *BASE, "-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", src, "-map", "0:V:0",
            *video_args, "-an", "-sn", "-dn", "-f", "matroska", out]


def vmaf_argv(ffmpeg: str, sample: str, src: str, start: float, length: float) -> list[str]:
    return [ffmpeg, "-hide_banner", "-nostdin", "-v", "info", "-i", sample, "-ss", f"{start:.3f}",
            "-t", f"{length:.3f}", "-i", src, "-lavfi", "[0:v][1:v]libvmaf", "-f", "null", "-"]


def probe_argv(ffprobe: str, path: str, chapters: bool = False) -> list[str]:
    a = [ffprobe, "-v", "error", "-show_format", "-show_streams"]
    if chapters:
        a.append("-show_chapters")
    return a + ["-of", "json", path]


def packets_argv(ffprobe: str, path: str) -> list[str]:
    return [ffprobe, "-v", "error", "-count_packets", "-select_streams", "V:0", "-show_entries",
            "stream=nb_read_packets", "-of", "csv=p=0", path]


def streamhash_argv(ffmpeg: str, path: str) -> list[str]:
    return [ffmpeg, "-v", "error", "-nostdin", "-i", path, "-map", "0:a?", "-map", "0:s?", "-c", "copy",
            "-f", "streamhash", "-hash", "md5", "-"]


def probe_encode_argv(ffmpeg: str, video: list[str]) -> list[str]:
    """The encoder probe: a real 1-second encode of a test pattern (plan §6.1)."""
    return [ffmpeg, *BASE, "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=24:d=1", *video, "-f", "null", "-"]


def parse_progress(text: str) -> dict:
    """`-progress` key=value lines → frame, fps, out_time (seconds), speed, progress.
    `out_time_us` is used, else `out_time_ms` (microseconds in both versions)."""
    raw: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.strip().partition("=")
        if sep:
            raw[k.strip()] = v.strip()
    out: dict = {}
    try:
        if "frame" in raw:
            out["frame"] = int(raw["frame"])
        if "fps" in raw:
            out["fps"] = float(raw["fps"])
        us = raw.get("out_time_us") or raw.get("out_time_ms")
        if us not in (None, "", "N/A"):
            out["out_time"] = max(0.0, int(us) / 1_000_000)
        if raw.get("speed") not in (None, "", "N/A"):
            out["speed"] = float(raw["speed"].rstrip("x"))
    except ValueError:
        pass
    if "progress" in raw:
        out["progress"] = raw["progress"]
    return out
