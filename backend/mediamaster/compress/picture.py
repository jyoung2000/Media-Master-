"""The picture's format, as ffprobe reports it (plan §6.5, §6.6; Jalon's request of
2026-11-29T17:35Z: compression must not lose frames, frame rate or picture quality).

Pure functions, no I/O: chroma layout and bit depth from the pixel format, the colour tags a
file carries (stream fields, with the first decoded frame's values where the stream says
nothing, because that is what ffmpeg hands the encoder), the display rotation, and the
frame-rate fields. Used by the scan (what the encoder cannot keep is skipped), the encode
(what it must carry) and the verification (what must come out the same)."""

from __future__ import annotations

import re

# ffprobe field → ffmpeg output option.
COLOUR_OPTION = {"color_primaries": "-color_primaries", "color_transfer": "-color_trc",
                 "color_space": "-colorspace", "color_range": "-color_range"}
COLOUR_LABEL = {"color_primaries": "primaries", "color_transfer": "transfer", "color_space": "matrix",
                "color_range": "range"}
# Values both ffmpeg 4.4 and 6.1 accept for those options (others are not passed; the
# verification still compares them).
COLOUR_VALUES = {
    "color_primaries": {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "film", "bt2020", "smpte428",
                        "smpte431", "smpte432"},
    "color_transfer": {"bt709", "gamma22", "gamma28", "smpte170m", "smpte240m", "linear", "log100", "log316",
                       "iec61966-2-4", "bt1361e", "iec61966-2-1", "bt2020-10", "bt2020-12", "smpte2084",
                       "smpte428", "arib-std-b67"},
    "color_space": {"bt709", "fcc", "bt470bg", "smpte170m", "smpte240m", "ycgco", "bt2020nc", "bt2020c",
                    "smpte2085"},
    "color_range": {"tv", "pc"},
}
_UNSET = (None, "", "unknown", "unspecified", "reserved", "N/A")
_ALPHA = re.compile(r"^(yuva|gbrap|ya\d|rgba|bgra|argb|abgr)")


def chroma_of(pix_fmt: str | None) -> str | None:
    """"4:2:0", "4:2:2", "4:4:4", "4:1:1", "4:1:0", "4:4:0", "gray", or None (unknown)."""
    p = (pix_fmt or "").lower()
    if not p:
        return None
    if p.startswith(("yuv420", "yuvj420", "yuva420", "nv12", "nv21", "p010", "p012", "p016")):
        return "4:2:0"
    if p.startswith(("yuv422", "yuvj422", "yuva422", "nv16", "nv20", "p210", "p216", "y210", "yuyv422",
                     "uyvy422", "yvyu422")):
        return "4:2:2"
    if p.startswith(("yuv444", "yuvj444", "yuva444", "nv24", "nv42", "gbr", "rgb", "bgr", "argb", "abgr",
                     "0rgb", "0bgr", "x2rgb", "x2bgr", "p410", "p416", "ayuv", "vuya", "xyz")):
        return "4:4:4"
    if p.startswith(("yuv411", "uyyvyy411")):
        return "4:1:1"
    if p.startswith("yuv410"):
        return "4:1:0"
    if p.startswith(("yuv440", "yuvj440")):
        return "4:4:0"
    if p.startswith(("gray", "ya8", "ya16", "monow", "monob")):
        return "gray"
    return None


def depth_of(pix_fmt: str | None, bits_per_raw_sample=None) -> int | None:
    """Bits per sample of a pixel format ("yuv420p10le" → 10, "p010le" → 10, "nv12" → 8)."""
    p = (pix_fmt or "").lower()
    m = re.search(r"(\d+)(le|be)$", p)  # only the 4:2:0 and grey formats get this far in a verdict
    if m:
        return int(m.group(1)[-2:]) if p.startswith("p") else int(m.group(1))  # p010le → 10
    if p in ("yuv420p", "yuvj420p", "yuv422p", "yuvj422p", "yuv444p", "yuvj444p", "yuv411p", "yuv410p",
             "yuv440p", "yuvj440p", "nv12", "nv21", "nv16", "nv24", "gray", "yuva420p", "yuva422p", "yuva444p",
             "yuyv422", "uyvy422", "rgb24", "bgr24", "gbrp", "rgba", "bgra", "argb", "abgr", "0rgb", "rgb0",
             "bgr0", "0bgr", "pal8", "ya8"):
        return 8
    try:
        return int(bits_per_raw_sample) if bits_per_raw_sample not in (None, "", "N/A") else None
    except (TypeError, ValueError):
        return None


def has_alpha(stream: dict) -> bool:
    """A transparency layer: an alpha pixel format, or VP8 / VP9 alpha in WebM side data."""
    if _ALPHA.match((stream.get("pix_fmt") or "").lower()):
        return True
    return str((stream.get("tags") or {}).get("alpha_mode") or (stream.get("tags") or {}).get("ALPHA_MODE")
               or "") == "1"


def _set(v):
    return None if v in _UNSET else str(v)


def colour_of(stream: dict | None, frame: dict | None = None) -> dict:
    """The colour tags a file carries: the first decoded frame's value, else the stream's
    (a VP8 stream says nothing at stream level, while its decoder reports BT.601, and that is
    what ffmpeg gives the encoder). Unknown values are None."""
    s, f = stream or {}, frame or {}
    return {k: _set(f.get(k)) or _set(s.get(k)) for k in COLOUR_OPTION}


def full_range(stream: dict | None, frame: dict | None = None) -> bool:
    """PC levels (0-255): tagged so, or a "J" pixel format (yuvj420p: MJPEG, many phones)."""
    c = colour_of(stream, frame)
    if c["color_range"]:
        return c["color_range"] == "pc"
    pix = ((frame or {}).get("pix_fmt") or (stream or {}).get("pix_fmt") or "").lower()
    return pix.startswith("yuvj")


def colour_for_compare(stream: dict | None, frame: dict | None = None) -> dict:
    """colour_of, with the range always stated: an untagged range is what players assume
    (limited, or full for a J pixel format)."""
    c = colour_of(stream, frame)
    c["color_range"] = "pc" if full_range(stream, frame) else "tv"
    return c


def rotation_of(stream: dict | None) -> int:
    """Display rotation in degrees, 0 – 359 (the display matrix, else 4.4's rotate tag)."""
    s = stream or {}
    for sd in s.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                return int(round(float(sd["rotation"]))) % 360
            except (TypeError, ValueError):
                pass
    tag = (s.get("tags") or {}).get("rotate")
    try:
        return (-int(tag)) % 360 if tag not in (None, "") else 0
    except (TypeError, ValueError):
        return 0


def rate_of(text) -> float | None:
    """"24000/1001" → 23.976; None for 0/0, 0/1 or nonsense."""
    try:
        n, _, d = str(text or "").partition("/")
        v = float(n) / float(d or 1)
    except (ValueError, ZeroDivisionError):
        return None
    return v if v > 0 else None


def encoder_fps(stream: dict | None) -> str | None:
    """The source's average frame rate as "num/den" for the encoder's rate control (else its
    r_frame_rate); None when neither is a sane whole-number fraction."""
    for key in ("avg_frame_rate", "r_frame_rate"):
        text = str((stream or {}).get(key) or "")
        if re.fullmatch(r"\d{1,9}/\d{1,9}", text) and 1 <= (rate_of(text) or 0) <= 1000:
            return text
    return None


def constant_rate(stream: dict | None) -> str | None:
    """r_frame_rate as "num/den" when it is a sane rate equal to avg_frame_rate (as numbers:
    "48/2" equals "24/1"), else None (variable rate, or a field missing)."""
    r, avg = (str((stream or {}).get(k) or "") for k in ("r_frame_rate", "avg_frame_rate"))
    if not (re.fullmatch(r"\d{1,9}/\d{1,9}", r) and re.fullmatch(r"\d{1,9}/\d{1,9}", avg)):
        return None
    rn, rd = (int(x) for x in r.split("/"))
    an, ad = (int(x) for x in avg.split("/"))
    if not rd or not ad or rn * ad != an * rd or not 1 <= rn / rd <= 1000:
        return None
    return r


def steady(pts_text: str, time_base: str | None, rate: str) -> bool:
    """The packets' timestamps (packet_pts_argv output) in presentation order are one frame
    interval of `rate` apart, each less than half an interval off; False for a missing timestamp,
    fewer than two packets or an unknown time base."""
    tb, fps = rate_of(time_base), rate_of(rate)
    if not tb or not fps:
        return False
    try:
        pts = sorted(int(x.strip().rstrip(",")) for x in pts_text.split() if x.strip())
    except ValueError:  # N/A: a packet without a timestamp
        return False
    if len(pts) < 2:
        return False
    step = 1 / fps
    return all(abs((b - a) * tb - step) < step / 2 for a, b in zip(pts, pts[1:]))


def fps_words(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


def sar_of(stream: dict | None) -> str:
    """Sample (pixel) aspect ratio; unknown counts as square, which is what players assume."""
    s = str((stream or {}).get("sample_aspect_ratio") or "")
    return "1:1" if s in ("", "0:1", "N/A", "1:1") else s


def field_order_of(stream: dict | None) -> str:
    f = str((stream or {}).get("field_order") or "")
    return "progressive" if f in ("", "unknown", "progressive") else f


FORMAT_WORDS = {
    "alpha": "This video has a transparent layer (alpha), which the compressed file can't keep, so it is left alone.",
    "eight_bit": ("This video has 10-bit colour, but this ffmpeg can only make 8-bit HEVC, which would lose colour "
                  "precision, so it is left alone."),
    "captions": ("This video carries closed captions inside the picture, which compressing would drop, so it is "
                 "left alone."),
}


def format_skip(facts: dict, out_depth: int | None) -> tuple[str, str] | None:
    """(reason_code, words) when the encoder could not keep this picture as it is: a
    transparent layer, chroma other than 4:2:0 (the output is 4:2:0), more than 10 bits, a
    10-bit source when only an 8-bit encoder works, closed captions in the video stream.
    `out_depth` None (encoder not probed yet) leaves the 8-bit rule to the job."""
    if facts.get("alpha"):
        return "alpha", FORMAT_WORDS["alpha"]
    chroma = facts.get("chroma")
    if chroma not in ("4:2:0", "gray"):
        if chroma is None:
            return "pix_fmt", (f"This video's picture format ({facts.get('pix_fmt') or 'unknown'}) can't be kept "
                               "exactly, so it is left alone.")
        detail = "full" if chroma == "4:4:4" else "more"
        return "chroma", (f"This video keeps {detail} colour detail ({chroma}) than the compressed file would "
                          f"(4:2:0), so it is left alone.")
    depth = facts.get("depth") or 8
    if depth > 10:
        return "deep", (f"This video has {depth}-bit colour; the compressed file can hold at most 10 bits, so it is "
                        "left alone.")
    if out_depth is not None and depth > out_depth:
        return "eight_bit", FORMAT_WORDS["eight_bit"]
    if facts.get("captions"):
        return "captions", FORMAT_WORDS["captions"]
    return None
