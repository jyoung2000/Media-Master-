#!/usr/bin/env python3
"""Download the speech model with mediaMaster's own code path (scheduler download, pinned
sha256, member extraction) into MODELS_DIR. Used by the Phase 7 check to fill a cache outside
the repo; a ready copy is reused (no network). Prints one JSON line with the outcome.

Usage: fetch_speech_model.py MODELS_DIR
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path


async def main(models_dir: Path) -> dict:
    cfg = Path(tempfile.mkdtemp(prefix="mm-fetch-"))
    os.environ["MEDIAMASTER_CONFIG_DIR"] = str(cfg)
    from mediamaster.config import get_settings
    from mediamaster.db import dispose_db, init_db, new_session
    from mediamaster.sources.scheduler import Scheduler
    from mediamaster.speech import model

    settings = get_settings()
    init_db(settings.db_path)
    sched = Scheduler(new_session)
    t0 = time.monotonic()
    try:
        outcome = await model.ensure(sched, models_dir, settings.speech_model_url)
    finally:
        await sched.close()
        dispose_db()
    files = model.model_files(models_dir)
    return {"outcome": outcome, "seconds": round(time.monotonic() - t0, 1),
            "ready": model.is_ready(models_dir),
            "kept_bytes": sum(p.stat().st_size for p in files.values() if p.exists())}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    d = Path(sys.argv[1])
    d.mkdir(parents=True, exist_ok=True)
    try:
        print(json.dumps(asyncio.run(main(d))))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"outcome": "failed", "error": getattr(exc, "message", None) or str(exc)}))
        sys.exit(1)
