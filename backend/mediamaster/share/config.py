"""Settings for the share engine (jShare built in), read from mediaMaster.

The engine modules (media.py, metadata.py, card.py) came from jShare and read `config.X`.
Fixed values are plain attributes; values that live in mediaMaster's database or settings
(the public base URL, the TMDB / OMDb keys, the library roots) are read on access through a
module `__getattr__`, cached for a short time, so a change in Settings applies without a restart.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

SITE_NAME = "mediaMaster"
THEME_COLOR = "#54eda1"
X264_PRESET = os.environ.get("MEDIAMASTER_SHARE_X264_PRESET", "veryfast")
VAAPI_DEVICE = os.environ.get("MEDIAMASTER_SHARE_VAAPI_DEVICE", "/dev/dri/renderD128")
MAX_JOBS = 1
PREVIEW_SECONDS = 8
INFO_CARD = True
CARD_VERSION = 3
VIDEO_THUMB = "frame-16x9.jpg"
THUMB_SIZE = (1280, 720)
INSPECTION_SIZE = (800, 450)
TMDB_LANGUAGE = "en-US"
DEFAULT_EXPIRY_HOURS = 0  # 0 = never: a link made in mediaMaster is permanent unless asked otherwise
# Apple Messages prefers a small preview. Other video embeds use the full share.
SHORT_PREVIEW_BOTS = ("imessage", "applebot", "facebookexternalhit")
# mediaMaster's own event loop: the source scheduler (every network request) runs on it.
MAIN_LOOP = None

# quality -> (max short side in px or None, max bitrate bps, x264 crf)
QUALITIES = {
    "original": (None, 16_000_000, 20),
    "1080": (1080, 8_000_000, 22),
    "720": (720, 4_000_000, 23),
    "480": (480, 1_500_000, 24),
}
DEFAULT_QUALITY = "1080"

VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".wmv", ".flv", ".ts", ".m2ts", ".mts", ".mpg",
             ".mpeg", ".3gp", ".ogv"}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma", ".alac", ".aiff", ".aif"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp", ".tif", ".tiff", ".heic"}
BROWSER_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp"}


def kind_of(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    if ext in IMAGE_EXT:
        return "image"
    return None


def _settings():
    from mediamaster.config import get_settings

    return get_settings()


_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()
TTL = 30.0


def _cached(key: str, fn):
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < TTL:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (now, value)
    return value


def forget() -> None:
    """Drop cached values (after Settings changed)."""
    with _lock:
        _cache.clear()


def _db_value(fn):
    from mediamaster.db import new_session

    try:
        with new_session() as db:
            return fn(db)
    except Exception:  # noqa: BLE001 - no database yet (tests, start-up): fall back to the default
        return None


def _base_url() -> str:
    from mediamaster.settings_store import get_setting

    v = _db_value(lambda db: get_setting(db, "share_base_url")) or ""
    v = str(v).strip().rstrip("/")
    if v:
        return v
    port = _settings().share_port or 8643
    return f"http://localhost:{port}"


def _key(source: str) -> str:
    from mediamaster.sources.config_store import get_credentials

    data = _db_value(lambda db: get_credentials(db, source)) or {}
    return data.get("api_key") or data.get("read_token") or data.get("key") or ""


def _roots() -> list[Path]:
    from mediamaster.organize import libraries

    out = _db_value(lambda db: libraries.allowed_roots(db)) or []
    s = _settings()
    for p in str(s.browse_roots or "").replace(",", ":").split(":"):
        if p.strip():
            out.append(Path(p.strip()))
    out.append(Path(s.data_dir))
    return out


def _hwaccel() -> str:
    v = (_settings().share_hwaccel or "auto").lower()
    if v == "auto":
        return "vaapi" if os.path.exists(VAAPI_DEVICE) else "none"
    return "vaapi" if v == "vaapi" else "none"


def cache_dir() -> Path:
    s = _settings()
    d = Path(s.share_cache_dir) if s.share_cache_dir else Path(s.config_dir) / "share-cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def is_library_root(d: Path) -> bool:
    """A library folder itself (Movies, TV, ...), never a show or movie folder."""
    roots = _cached("roots", _roots)
    try:
        rd = d.resolve()
    except OSError:
        rd = d
    if any(rd == r or d == r for r in roots):
        return True
    return not any(r in rd.parents or r in d.parents for r in roots)


def __getattr__(name: str):  # PEP 562: values read from mediaMaster on access
    if name == "PUBLIC_BASE_URL":
        return _cached("base", _base_url)
    if name == "TMDB_API_KEY":
        return _cached("tmdb", lambda: _key("tmdb"))
    if name == "OMDB_API_KEY":
        return _cached("omdb", lambda: _key("omdb"))
    if name == "HWACCEL":
        return _cached("hw", _hwaccel)
    if name == "CACHE_DIR":
        return cache_dir()
    if name == "TMDB_BASE":
        return _settings().tmdb_base_url.rstrip("/")
    if name == "OMDB_BASE":
        return _settings().omdb_base_url
    raise AttributeError(name)
