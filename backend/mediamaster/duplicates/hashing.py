"""Fingerprints and full hashes (SPEC §8.1, §3.1 "Read little")."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

CHUNK = 1 << 20  # 1 MiB


def fingerprint(path: str | Path) -> str:
    """sha256 of the size, the first and the last 1 MiB: reads at most 2 MiB per file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        h.update(str(size).encode() + b"\0")
        h.update(f.read(CHUNK))
        if size > CHUNK:
            f.seek(max(CHUNK, size - CHUNK))
            h.update(f.read(CHUNK))
    return h.hexdigest()


def full_hash(path: str | Path, tick=None) -> str:
    """sha256 of the whole file; only for fingerprint collisions. `tick` (a job's checkpoint) is
    called after every 1 MiB, so Pause and Stop take effect while a large file is read (plan §3.4).
    The digest does not depend on the read size."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
            if tick is not None:
                tick()
    return h.hexdigest()


def stat_key(st: os.stat_result) -> str:
    """Do work once (SPEC §3.1): a fingerprint is valid for one (dev, inode, size, mtime)."""
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"
