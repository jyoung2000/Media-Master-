"""Pure functions that build ffmpeg / ffprobe argv lists and parse `-progress` output
(plan §6.1 – §6.4, §6.6, §6.7). No I/O, so they are unit-tested as text.

Only forms that work in both ffmpeg 4.4 (Jalon's PC) and 6.1 (the cloud copy) are used:
`-default_mode passthrough` for every Matroska output (4.4's default `infer` would mark a
first track default), an explicit `-disposition` per audio and subtitle stream (ffmpeg ≥ 5
sets a first-of-type default when the source has none), `0:V:0` (skips cover art), never
`-map 0` (MP4 chapter / timecode data tracks break the muxer), and never a bitrate target.

Frames and their timing are kept as they are (Jalon's request of 2026-11-29T17:35Z):
`-vsync passthrough` (`-fps_mode passthrough` where the probe finds it) so ffmpeg never
duplicates or drops a frame to fit a constant rate (MP4's default did, for variable-rate
video), and `-enc_time_base:v -1` so the encoder keeps the input's time base (4.4 otherwise
rounds every timestamp to 1/frame rate). Exception: an MP4 / MOV output of a source whose
rate is constant (picture.constant_rate) is encoded at that rate, `-vsync cfr -r <rate>`
(4.4's MOV muxer gets no duration for the last packet under passthrough and wrote a bogus
one: avg 1.849 fps instead of 24 measured on the PC). Verification still compares every
frame and timestamp, so a frame the constant rate would drop or duplicate fails the job. `-noautorotate` keeps the stored picture and its
rotation tag (by default ffmpeg turns the pixels and drops the tag). The colour tags are
passed explicitly, and full-range (PC levels) video is converted without a level change.
"""

from __future__ import annotations

from mediamaster.compress import LEGACY_EXTS, PART_SUFFIX

# Quality values per preset (plan §6.2). No preset accepts a visible change: every result,
# whatever the preset or encoder, must pass the same measured picture check (compress.quality)
# or it is discarded and the original left as it was. A preset only says how hard the encoder
# tries to save space; on grainy video "smaller" is refused more often.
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


def video_args(variant: str, q: int, fps: str | None = None, *, fast: bool = False) -> list[str]:
    """The video encoder arguments of one ladder variant at quality q. `fps` ("5760/217",
    picture.encoder_fps) tells libx265 the source's real average frame rate: ffmpeg hands the
    encoder r_frame_rate, which for variable-rate video is the rate every timestamp fits (120
    for a 24 + 30 fps clip), and libx265's rate control then gave each frame too few bits
    (measured SSIM 0.911 / PSNR 35.7 dB instead of 0.930 / 37.8 dB). It changes no timestamp."""
    # Compensate for superfast's lower quality on noisy full-range and VFR
    # material. Keep all quality choices distinct and the verification gate fixed.
    if fast and variant in ("x265_10", "x265_8"):
        q -= 1
    qsv = "veryfast" if fast else "slow"
    svt = "10" if fast else "6"
    q = str(q)
    if variant == "qsv10":
        return ["-c:v", "hevc_qsv", "-preset", qsv, "-global_quality", q, "-pix_fmt", "p010le",
                "-profile:v", "main10"]
    if variant == "qsv8":
        return ["-c:v", "hevc_qsv", "-preset", qsv, "-global_quality", q, "-pix_fmt", "nv12"]
    if variant == "qsv10_cqp":
        return ["-c:v", "hevc_qsv", "-preset", qsv, "-q:v", q, "-pix_fmt", "p010le",
                "-profile:v", "main10"]
    if variant == "qsv8_cqp":
        return ["-c:v", "hevc_qsv", "-preset", qsv, "-q:v", q, "-pix_fmt", "nv12"]
    if variant == "nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p2" if fast else "p7", "-tune", "hq", "-rc", "vbr", "-cq", q,
                "-b:v", "0", "-spatial-aq", "1", "-temporal-aq", "1", "-rc-lookahead", "8" if fast else "32",
                "-pix_fmt", "p010le"]
    if variant in ("x265_10", "x265_8"):
        pix = "yuv420p10le" if variant == "x265_10" else "yuv420p"
        return ["-c:v", "libx265", "-preset", "superfast" if fast else "fast", "-crf", q, "-pix_fmt", pix,
                "-x265-params", "log-level=error" + (f":fps={fps}" if fps else "")]
    if variant == "av1_qsv":
        return ["-c:v", "av1_qsv", "-preset", qsv, "-global_quality", q, "-pix_fmt", "p010le"]
    if variant == "svt_crf":
        return ["-c:v", "libsvtav1", "-preset", svt, "-crf", q, "-pix_fmt", "yuv420p10le"]
    if variant == "svt_cqp":  # ffmpeg before 5.1 has no -crf for libsvtav1
        return ["-c:v", "libsvtav1", "-preset", svt, "-rc", "cqp", "-qp", q, "-pix_fmt", "yuv420p10le"]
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


def timing_args(timing: str = "vsync", rate: str | None = None) -> list[str]:
    """Every frame passed with its own timestamp, in the input's time base (plan §6.3); with
    `rate` (a constant-rate source into MP4 / MOV) every frame at that constant rate, in the
    encoder's default time base 1/rate (the input's would make cfr duplicate every frame)."""
    opt = "-fps_mode" if timing == "fps_mode" else "-vsync"
    if rate:
        return [opt, "cfr", "-r", rate]
    return [opt, "passthrough", "-enc_time_base:v", "-1"]


def packet_pts_argv(ffprobe: str, path: str) -> list[str]:
    """Every video packet's timestamp (demux only, no decoding), for picture.steady."""
    return [ffprobe, "-v", "error", "-select_streams", "V:0", "-show_entries", "packet=pts", "-of", "csv=p=0",
            path]


def constant_rate_output(out_ext: str) -> bool:
    """MP4 / MOV: the outputs whose muxer needs the last frame's duration (plan §6.3)."""
    return _FORMATS.get(out_ext.lower()) in ("mp4", "mov")


def pix_fmt_of(video_args: list[str]) -> str | None:
    return video_args[video_args.index("-pix_fmt") + 1] if "-pix_fmt" in video_args else None


def picture_args(video_args: list[str], colour: dict | None, full: bool) -> list[str]:
    """The colour tags to carry (only values both ffmpeg versions accept), and for full-range
    video a conversion that keeps PC levels (by default the conversion to the encoder's pixel
    format squeezed them to TV levels: measured 30.7 dB instead of 42.8 dB on a fixture)."""
    from mediamaster.compress.picture import COLOUR_OPTION, COLOUR_VALUES

    a: list[str] = []
    if full:
        pix = pix_fmt_of(video_args)
        a += ["-vf", "scale=in_range=pc:out_range=pc" + (f",format={pix}" if pix else "")]
    for key, opt in COLOUR_OPTION.items():
        v = (colour or {}).get(key)
        if key == "color_range" and full:
            v = "pc"
        if v in COLOUR_VALUES[key]:
            a += [opt, v]
    return a


def encode_argv(ffmpeg: str, src: str, part: str, *, src_ext: str, out_ext: str,
                video_args: list[str], codec: str, audio: list[dict], subs: list[dict],
                timing: str = "vsync", colour: dict | None = None, full: bool = False,
                rate: str | None = None) -> list[str]:
    """The encode command (plan §6.3). `audio` / `subs` are the source's ffprobe streams in
    order, for their dispositions. `colour` is picture.colour_of(the source), `full` whether
    it is full range, `timing` "fps_mode" or "vsync" (probe), `rate` the source's constant
    rate (picture.constant_rate; used only for an MP4 / MOV output). `-y` is safe only because the
    app created `part` itself with O_EXCL under a name it recorded first."""
    fmt = _FORMATS[out_ext.lower()]
    mkv = fmt == "matroska"
    a = [ffmpeg, *BASE, "-y"]
    if src_ext.lower() in LEGACY_EXTS:
        a += ["-fflags", "+genpts"]  # AVI carries no timestamps
    a += ["-noautorotate", "-i", src, "-map", "0:V:0", "-map", "0:a?", "-map", "0:s?"]
    if mkv:
        a += ["-map", "0:t?"]
    a += ["-map_metadata", "0", "-map_chapters", "0", *picture_args(video_args, colour, full), *video_args,
          *timing_args(timing, None if mkv else rate)]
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


def sample_input(start: float, length: float) -> list[str]:
    """The input options of one Test sample; the comparison reads the original with the same
    ones, so it decodes exactly the frames the sample was made from."""
    return ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]


def sample_argv(ffmpeg: str, src: str, start: float, length: float, video_args: list[str], out: str, *,
                timing: str = "vsync", colour: dict | None = None, full: bool = False) -> list[str]:
    """One Test sample, encoded into the config folder (`out`), never next to the media, so it
    can be compared with the original (plan §6.7); it is removed right after."""
    return [ffmpeg, *BASE, "-y", *sample_input(start, length), "-noautorotate", "-i", src, "-map", "0:V:0",
            *picture_args(video_args, colour, full), *video_args, *timing_args(timing), "-an", "-sn", "-dn",
            "-progress", "pipe:2", "-f", "matroska", out]


def first_frame_argv(ffprobe: str, path: str) -> list[str]:
    """The first decoded frame's format and colour tags (what ffmpeg hands the encoder)."""
    return [ffprobe, "-v", "error", "-select_streams", "V:0", "-read_intervals", "%+#1", "-show_entries",
            "frame=pix_fmt,color_range,color_space,color_primaries,color_transfer", "-of", "json", path]


def probe_argv(ffprobe: str, path: str, chapters: bool = False) -> list[str]:
    a = [ffprobe, "-v", "error", "-show_format", "-show_streams"]
    if chapters:
        a.append("-show_chapters")
    return a + ["-of", "json", path]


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
