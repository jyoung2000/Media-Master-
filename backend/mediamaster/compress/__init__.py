"""Phase 9: Compress (plan docs/plans/phase9-plan.md).

Video is re-encoded to HEVC (AV1 opt-in) at near-transparent quality; audio, subtitles,
attachments and chapters are copied bit for bit and checked per file. PNG and JPEG images
are optimized with identical pixels. Never call the video part "lossless".

This module holds constants and settings accessors only and imports nothing heavy (the
image libraries load inside compress.images, on first use)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from mediamaster.settings_store import get_setting

PART_SUFFIX = ".mm-compress.part"
LABEL_VIDEO = "Compress video (audio and subtitles untouched)"
LABEL_IMAGES = "Optimize images (lossless)"

# Source extension → handled (the prompt's §2). The output extension depends on the codec
# (commands.output_ext): containers that cannot hold HEVC become .mkv.
VIDEO_EXTS = (".mkv", ".mp4", ".m4v", ".mov", ".avi", ".wmv", ".flv", ".webm")
LEGACY_EXTS = (".avi", ".wmv", ".flv", ".webm")
IMAGE_EXTS = (".png", ".jpg", ".jpeg")
HEIC_EXTS = (".heic", ".heif")
# Picture types a library may hold that are not handled: listed as "unsupported" images.
OTHER_IMAGE_EXTS = (".gif", ".bmp", ".webp", ".tif", ".tiff", ".avif", ".jxl")

PRESETS = ("transparent", "balanced", "smaller")
CODECS = ("hevc", "av1")
RECENT_SECONDS = 15 * 60
MAX_PIXELS = 50_000_000
ACTIVE = ("queued", "running", "verifying", "swapping")
FINISHED = ("done", "failed", "skipped", "not_worth_it", "cancelled", "restored")


def setting(db: Session, key: str):
    return get_setting(db, key)


def keep_days(db: Session) -> int:
    try:
        value = int(get_setting(db, "compress_keep_originals_days"))
        return -1 if value == -1 else max(7, min(365, value))
    except (TypeError, ValueError):
        return 7


def min_saving(db: Session, kind: str) -> int:
    key = "compress_min_saving" if kind == "video" else "compress_image_min_saving"
    try:
        return max(1, min(90, int(get_setting(db, key))))
    except (TypeError, ValueError):
        return 10 if kind == "video" else 3


def preset_of(db: Session, preset: str | None = None) -> str:
    p = preset or get_setting(db, "compress_preset") or "transparent"
    return p if p in PRESETS else "transparent"


def codec_of(db: Session, codec: str | None = None) -> str:
    c = codec or get_setting(db, "compress_codec") or "hevc"
    return c if c in CODECS else "hevc"


def human(n: int | float | None) -> str:
    """Bytes in plain words, decimal units ("4.2 GB")."""
    n = float(n or 0)
    for unit, size in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if abs(n) >= size:
            return f"{n / size:.1f} {unit}"
    return f"{int(n)} bytes"


def plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"
