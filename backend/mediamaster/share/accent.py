"""Category and colors shared by thumbnail, player and Discord metadata."""
from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import select

from mediamaster.models import LibraryRoot, MediaFile
from mediamaster.settings_store import get_setting

from . import config

DEFAULTS = {"movie": config.THEME_COLOR, "tv": "#63b5ff", "anime": "#ff686e", "other": "#bd96ff"}
KEY = "share_accents"
HEX = re.compile(r"#[0-9a-fA-F]{6}")


def palette(db) -> dict[str, str]:
    saved = get_setting(db, KEY) or {}
    colors = DEFAULTS.copy()
    for key in colors:
        value = saved.get(key) if isinstance(saved, dict) else None
        if isinstance(value, str) and HEX.fullmatch(value):
            colors[key] = value.lower()
    return colors


def _roots():
    rows = config._db_value(lambda db: db.execute(select(LibraryRoot.path, LibraryRoot.category)).all()) or []
    return sorted(((Path(p), k) for p, k in rows), key=lambda pair: len(pair[0].parts), reverse=True)


def classification(db, path: Path):
    # Snapshot a file classification when it exists. This also identifies anime
    # in a mixed library without guessing from language or animation genres.
    return db.scalar(select(MediaFile.category).where(MediaFile.path == str(path)))


def category(s: dict, meta: dict | None = None) -> str:
    path = Path(s.get("src_path") or "")
    root = next((key for p, key in config._cached("share_roots", _roots) if path.is_relative_to(p)), None)
    classified = (s.get("options") or {}).get("classified_as")
    m = (s.get("meta") or {}) if meta is None else meta
    kind = m.get("type") if m.get("matched") else None
    if "anime" in (root, classified, kind):
        return "anime"
    if kind in ("episode", "series", "tv") or s.get("kind") == "series":
        return "tv"
    if kind == "movie":
        return "movie"
    if s.get("kind") == "video":
        for key in (classified, root):
            if key in ("tv", "movie"):
                return key
    return "other"


def colors() -> dict[str, str]:
    return config._cached(KEY, lambda: config._db_value(palette) or DEFAULTS)


def color(s: dict, meta: dict | None = None) -> str:
    return colors()[category(s, meta)]


def ink(value: str) -> str:
    """Choose the more legible of black and white on an arbitrary accent."""
    def linear(channel):
        c = channel / 255
        return c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4

    rgb = bytes.fromhex(value[1:])
    lum = sum(w * linear(c) for w, c in zip((.2126, .7152, .0722), rgb))
    return "#000000" if lum > .179 else "#ffffff"


def stale(s: dict) -> bool:
    m = s.get("meta") or {}
    return (s["kind"] == "video" and bool(m.get("matched")) and config.INFO_CARD
            and s["options"].get("card", True)
            and (m.get("frame_card") != config.CARD_VERSION or
                 m.get("frame_accent", config.THEME_COLOR) != color(s)))
