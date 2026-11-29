"""Video verification (plan §6.6). Every check must pass before the swap; the result is
None (passed) or (status, plain words), status `failed` or `not_worth_it`. Jalon's request of
2026-11-29T17:35Z ("Ensure compression doesnt lose fps or video quality") replaced the old 1 %
frame and length tolerances: frames, timing and picture format must come out the same, and the
picture must pass a measured check, whatever the encoder.

1. The output's first video stream is the codec asked for (ffmpeg's exit code was checked
   before this runs).
2. Same layout: the ordered audio, subtitle and attachment streams, each as (type, codec,
   channels, language, default, forced, attachment file name). A missing language, "" and
   "und" are equal. Data streams (MP4 chapter and timecode tracks) are ignored.
   Same number of video streams, cover art (attached pictures) included. Same chapter count.
3. The picture keeps its format: width, height, pixel aspect ratio, field order, chroma
   (4:2:0), no fewer bits, the colour tags (primaries, transfer, matrix, range; or none in
   both), the display rotation, closed captions.
4. The frame rate fields: r_frame_rate equal; avg_frame_rate equal within rounding (checked
   once the frame count is known, step 6: the last frame's duration is the encoder's).
5. At least the minimum saving (else `not_worth_it`; checked before the slow steps).
6. One comparison run (compress.quality) decodes both files once: the same number of decoded
   frames (not container packets: an AVI's placeholder packets decode to nothing), the video
   track's length within one frame interval, every frame at its own time (within half the
   shortest frame interval: variable-rate video keeps its timestamps), then the picture: SSIM
   and PSNR, average and worst frame, above the thresholds.
7. Audio and subtitle stream hashes equal (setting compress_verify_hashes). A source with no
   audio and no subtitle stream has nothing to hash (and ffmpeg would hash the video
   instead); the layout check has already proven the output has none either."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable

from mediamaster.compress import commands, picture, quality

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


def picture_words(src_v: dict, src_frame: dict | None, out_v: dict) -> str | None:
    """None when the new picture keeps the original's format (check 3), else plain words."""
    sw, sh, ow, oh = src_v.get("width"), src_v.get("height"), out_v.get("width"), out_v.get("height")
    if (sw, sh) != (ow, oh):
        return f"The picture size would change ({ow}x{oh} instead of {sw}x{sh})."
    a, b = picture.sar_of(src_v), picture.sar_of(out_v)
    if a != b:
        return f"The pixel shape would change (aspect ratio {b} instead of {a})."
    a, b = picture.field_order_of(src_v), picture.field_order_of(out_v)
    if a != b:
        return f"The field order would change ({b} instead of {a})."
    src_pix = (src_frame or {}).get("pix_fmt") or src_v.get("pix_fmt")
    a, b = picture.chroma_of(src_pix), picture.chroma_of(out_v.get("pix_fmt"))
    if b != "4:2:0" or a not in ("4:2:0", "gray"):
        return f"The colour detail would change ({b or 'unknown'} instead of {a or 'unknown'})."
    da = picture.depth_of(src_pix, src_v.get("bits_per_raw_sample")) or 8
    db = picture.depth_of(out_v.get("pix_fmt"), out_v.get("bits_per_raw_sample")) or 8
    if db < da:
        return f"The colour depth would drop ({db}-bit instead of {da}-bit)."
    ca, cb = picture.colour_for_compare(src_v, src_frame), picture.colour_for_compare(out_v)
    for key, label in picture.COLOUR_LABEL.items():
        if ca[key] != cb[key]:
            return (f"The colour information would change ({label}: {cb[key] or 'none'} instead of "
                    f"{ca[key] or 'none'}).")
    a, b = picture.rotation_of(src_v), picture.rotation_of(out_v)
    if a != b:
        return f"The picture's rotation would change ({b}° instead of {a}°)."
    if int(src_v.get("closed_captions") or 0) and not int(out_v.get("closed_captions") or 0):
        return "The closed captions inside the picture would be lost."
    return None


def rate_words(src_v: dict, out_v: dict, frames: int | None = None) -> str | None:
    """Check 4. r_frame_rate equal (the rate every timestamp fits, the same for the same
    timestamps); with `frames` known (after the comparison), avg_frame_rate within rounding:
    frames over a length that includes the last frame's duration, which the encoder assigns,
    so one frame's worth (1 / (frames − 1)) or 0.2 %, whichever is more. A field a container
    does not fill is left to the per-frame timing check."""
    checks = [("r_frame_rate", 0.001, "frame rate")]
    if frames:
        checks.append(("avg_frame_rate", max(0.002, 1 / max(1, frames - 1)), "average frame rate"))
    for key, tol, what in checks:
        a, b = picture.rate_of(src_v.get(key)), picture.rate_of(out_v.get(key))
        if a and b and abs(a - b) > max(0.001, a * tol):
            return f"The {what} would change ({picture.fps_words(b)} fps instead of {picture.fps_words(a)} fps)."
    return None


def timing_words(m: quality.Measure) -> str | None:
    """Check 7, frames and timing, from the comparison run's per-frame timestamps."""
    na, nb = len(m.src_pts), len(m.out_pts)
    if na != nb:
        return f"The new file has a different number of frames ({nb} instead of {na})."
    if na == 0:
        return "The new file could not be compared with the original."
    if m.no_pts:
        return "The frame timing could not be read, so it can't be shown to be the same."
    a, b = sorted(m.src_pts), sorted(m.out_pts)
    a0, b0 = a[0], b[0]
    gaps = [y - x for x, y in zip(a, a[1:]) if y > x]
    step = (a[-1] - a0) / (na - 1) if na > 1 else 0
    la, lb = (a[-1] - a0) / 1e6, (b[-1] - b0) / 1e6
    if na > 1 and abs(la - lb) * 1e6 > step + 1000:
        return f"The video track's length would change ({lb:.3f} s instead of {la:.3f} s)."
    tol = max(1500, min(gaps) / 2) if gaps else 1500  # microseconds; containers round to 1 ms
    for i, (x, y) in enumerate(zip(a, b)):
        if abs((x - a0) - (y - b0)) > tol:
            return (f"The frame timing would change (frame {i + 1} at {(y - b0) / 1e6:.3f} s instead of "
                    f"{(x - a0) / 1e6:.3f} s).")
    return None


Compare = Callable[[str, str], "quality.Measure"]


def verify_video(ffmpeg: str, ffprobe: str, src: str, part: str, *, src_info: dict, codec: str,
                 verify_hashes: bool, min_saving: int, src_bytes: int, out_bytes: int,
                 run: Run = _run, src_frame: dict | None = None, compare: Compare | None = None,
                 scores: dict | None = None) -> tuple[str, str] | None:
    """`src_frame`: the original's first decoded frame (picture.colour_of). `compare(fmt,
    range)` runs the comparison (the service passes one that Cancel can stop and that writes
    VMAF's log in the config folder). `scores` receives the measured scores (plan §5.7)."""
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
    sv = first_video(src_info) or {}
    why = picture_words(sv, src_frame, v) or rate_words(sv, v)
    if why:
        return "failed", why
    why = saving_words(src_bytes, out_bytes, min_saving)
    if why:
        return "not_worth_it", why
    rng = "pc" if picture.full_range(sv, src_frame) else "tv"
    fmt = v.get("pix_fmt") or "yuv420p"
    m = compare(fmt, rng) if compare else quality.measure(ffmpeg, src, part, fmt=fmt, rng=rng, timeout=timeout * 4)
    if not m.ok:
        return "failed", "The new file could not be compared with the original, so it was not kept."
    why = timing_words(m) or rate_words(sv, v, len(m.src_pts))
    if why:  # frame n no longer meets frame n, so the picture scores would mean nothing
        return "failed", why
    if scores is not None:
        scores.update(m.scores())
    why = quality.gate(m.raw())
    if why:
        return "failed", why
    if verify_hashes and has_copied_streams(src_info):
        ra, ha = run(commands.streamhash_argv(ffmpeg, src), timeout)
        rb, hb = run(commands.streamhash_argv(ffmpeg, part), timeout)
        if ra != 0 or rb != 0:
            return "failed", "The audio and subtitle checksums could not be made."
        if ha != hb:
            return "failed", "The copied audio or subtitles are not bit-identical."
    return None
