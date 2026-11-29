"""Phase 10 part 2 fixtures: generated files in tmp_path (Linux). Byte-identical files come from a
seed, so a test can compare trees by sha256 before and after a job."""

from __future__ import annotations

import hashlib
import os
import random
from pathlib import Path


def make_file(path: Path, size: int, seed: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    path.write_bytes(bytes(rng.getrandbits(8) for _ in range(min(size, 4096))) + b"\0" * max(0, size - 4096))
    return path


def tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for dirpath, _d, names in os.walk(root):
        for n in names:
            p = Path(dirpath) / n
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return dict(sorted(out.items()))
