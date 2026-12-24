"""One revocable folder snapshot. Only the share token and numeric positions are public."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from functools import lru_cache
from pathlib import Path

from fastapi import HTTPException

from mediamaster.config import get_settings
from mediamaster.organize import libraries

from . import accent, cachefs, card, config, db, media

log = logging.getLogger("mediamaster.share")


def folder(session, path: str) -> Path:
    root = Path(path)
    allowed = libraries.allowed_roots(session) or [Path(get_settings().data_dir).resolve()]
    if not root.is_dir():
        raise HTTPException(404, "Choose a series folder.")
    if root.is_symlink() or not libraries.is_allowed(root, allowed) or root.resolve() in allowed:
        raise HTTPException(403, "Choose a series inside a library, below its root.")
    return root.resolve()


def _natural(name: str):
    return [int(part) if part.isdecimal() else part.casefold() for part in re.split(r"(\d+)", name)]


def snapshot(root: Path) -> list[dict]:
    """Take inventory once, before publishing. Never follow links or include hidden app data."""
    items = []
    for base, dirs, files in os.walk(root):
        parent = Path(base)
        dirs[:] = [d for d in dirs if not d.startswith(".") and not (parent / d).is_symlink()
                   and not getattr(parent / d, "is_junction", lambda: False)()]
        for name in files:
            p = parent / name
            if name.startswith(".") or config.kind_of(p) != "video" or p.is_symlink() or not p.is_file():
                continue
            if not libraries.is_allowed(p, [root]):
                continue
            st = p.stat()
            rel = p.relative_to(root)
            items.append({"file": rel.as_posix(), "size": st.st_size, "modified": st.st_mtime_ns,
                          "title": re.sub(r"[._]+", " ", p.stem).strip()[:200] or name,
                          "section": parent.name if parent != root else "", "status": "pending"})
    if not items:
        raise HTTPException(400, "No videos found in this folder or its subfolders.")
    items.sort(key=lambda e: (_natural(e["file"]), e["file"]))
    return items


def save(token: str, items: list[dict]) -> None:
    out = media.cache_dir(token)
    tmp = out / "episodes.part.json"
    tmp.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    tmp.replace(out / "episodes.json")


@lru_cache(maxsize=16)
def _cached_manifest(path: Path, mtime_ns: int, size: int) -> list[dict]:
    # Read-only, keyed by the atomically replaced manifest. Range requests should
    # not repeatedly parse every episode of a long series.
    return json.loads(path.read_bytes())


def read(token: str, *, writable: bool = False) -> list[dict]:
    try:
        path = media.cache_dir(token) / "episodes.json"
        if writable:
            return json.loads(path.read_bytes())
        st = path.stat()
        return _cached_manifest(path, st.st_mtime_ns, st.st_size)
    except (OSError, ValueError):
        raise HTTPException(404, "This series is unavailable.") from None


def public_list(s: dict) -> dict:
    items = read(s["token"])
    return {"status": s["status"], "episodes": [
        {key: item.get(key) for key in ("title", "section", "status", "duration", "thumb")}
        for item in items
    ]}


def _source(s: dict, item: dict) -> Path:
    root = Path(s["src_path"])
    p = root / item["file"]
    try:
        if p.resolve(strict=True) == p and p.is_relative_to(root) and libraries.is_allowed(p, [root]):
            st = p.stat()
            if p.is_file() and st.st_size == item["size"] and st.st_mtime_ns == item["modified"]:
                return p
    except (OSError, RuntimeError):
        pass
    raise media.Gone("Episode moved or changed")


def asset(s: dict, index: int, thumb: bool = False) -> Path:
    items = read(s["token"])
    if index < 0 or index >= len(items) or items[index]["status"] != "ready":
        raise HTTPException(404)
    out = media.cache_dir(s["token"]) / str(index)
    if thumb:
        return media.video_thumb(out)
    if items[index]["mode"] == "direct":
        try:
            return _source(s, items[index])
        except media.Gone:
            raise HTTPException(404) from None
    return out / "video.mp4"


async def prepare(s: dict) -> None:
    """Resume after restarts. Yield to other queued shares between episodes."""
    token = s["token"]
    out = media.cache_dir(token)
    items = read(token, writable=True)
    n = len(items)
    i = next((i for i, it in enumerate(items) if it["status"] == "pending"), n)
    if i < n:
        item = items[i]
        work = out / str(i)
        if not db.get_live(token):
            return
        db.update(token, status="processing", progress=i / n, error=None)
        try:
            src = _source(s, item)
            info = await media.probe(src)
            if not db.get_live(token):
                return
            work.mkdir(exist_ok=True)
            r = await media.do_video(s, info, work, work / "ffmpeg.log", src=src, span=(i / n, (i + .95) / n))
            served = src if r["mode"] == "direct" else work / "video.mp4"
            item.update(status="ready", mode=r["mode"], duration=r.get("duration"),
                        width=r.get("width"), height=r.get("height"), served_size=r.get("size"))
            try:
                await media.make_thumb(token, served, min((r.get("duration") or 0) * .15, 90),
                                       work, work / "ffmpeg.log", card.resolution(item["width"], item["height"]),
                                       accent.color(s))
                item["thumb"] = (work / "thumb.jpg").is_file()
            except (media.JobError, OSError):
                pass  # A missing poster should never block playback.
        except (media.Gone, media.JobError, OSError, ValueError) as exc:
            item["status"] = "error"
            cachefs.discard_tree(work)
            log.warning("Could not prepare episode %d (%s)", i + 1, type(exc).__name__)
        if not db.get_live(token):
            return
        await asyncio.to_thread(save, token, items)

    ready = [j for j, e in enumerate(items) if e["status"] == "ready"]
    failed = sum(e["status"] == "error" for e in items)
    options = {**s["options"], "ready": len(ready), "failed": failed,
               "cover": next((j for j in ready if items[j].get("thumb")), None)}
    if len(ready) + failed < n:
        db.update(token, progress=(len(ready) + failed) / n, options=options)
        media.enqueue(token)
        return
    db.update(token, status="ready" if ready else "error", options=options, progress=1,
              duration=sum(items[j].get("duration") or 0 for j in ready),
              error=None if ready else "No videos could be prepared. Check the source files and retry.")


def retry(token: str) -> None:
    items = read(token, writable=True)
    for item in items:
        if item["status"] == "error":
            item["status"] = "pending"
    save(token, items)
