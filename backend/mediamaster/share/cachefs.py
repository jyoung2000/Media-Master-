"""Removing the share cache's own files.

mediaMaster removes files in one place only (duplicates/executor.py). The share cache (prepared
videos, stills, poster cards, under <config>/share-cache) is cleaned through its guarded helpers,
which refuse anything outside the cache folder. Media files are never touched here.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from . import config

log = logging.getLogger("mediamaster.share")
SUFFIXES = (".sup", ".vtt", ".mp4", ".jpg", ".jpeg", ".png", ".webp", ".log", ".json", ".txt", ".part", ".tmp")


def discard(path: Path) -> bool:
    """Remove one cache file (or the link to a source file made for a subtitle burn-in)."""
    from mediamaster.duplicates.executor import RemovalRefused, discard_app_file, discard_app_link

    base = config.cache_dir()
    try:
        if path.is_symlink():
            return discard_app_link(path, base)
        if not path.exists():
            return False
        return discard_app_file(path, base, SUFFIXES)
    except RemovalRefused as exc:
        log.warning("share cache: %s", exc)
        return False


def discard_tree(folder: Path) -> None:
    """Remove a share's cache folder: its files, then the empty folders."""
    base = config.cache_dir().resolve()
    try:
        rp = folder.resolve()
    except OSError:
        return
    if rp == base or not rp.is_relative_to(base):
        log.warning("share cache: refusing to clear %s", folder)
        return
    if not folder.is_dir():
        return
    for cur, dirs, files in os.walk(folder, topdown=False):
        for f in files:
            discard(Path(cur) / f)
        for d in dirs:
            p = Path(cur) / d
            if p.is_symlink():
                discard(p)
            else:
                try:
                    p.rmdir()
                except OSError:
                    pass
    try:
        folder.rmdir()
    except OSError:
        pass
