"""Library roots (Movies / TV / Anime folders) and the folder browser (SPEC §4.9)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.config import get_settings
from mediamaster.models import LibraryRoot, WatchRule
from mediamaster.pipeline.media_types import VIDEO_EXTENSIONS

LIBRARY_RESCAN_MINUTES = 7 * 24 * 60  # SPEC §3.1: library disks stay asleep; weekly


class FolderError(ValueError):
    pass


def browse_roots() -> list[Path]:
    return [p.resolve() for p in get_settings().browse_root_paths]


def inside_roots(path: Path) -> bool:
    rp = path.resolve()
    return any(rp == r or rp.is_relative_to(r) for r in browse_roots())


def browse(path: str | None) -> dict:
    """Folders only, inside the browse roots (SPEC §10 GET /fs/browse)."""
    roots = browse_roots()
    if not path:
        return {"path": None, "parent": None,
                "folders": [{"name": str(r), "path": str(r)} for r in roots if r.is_dir()]}
    p = Path(path)
    if not p.is_absolute():
        raise FolderError("Type a full path that starts with /.")
    rp = p.resolve()
    if not inside_roots(rp):
        raise FolderError("That folder is outside the folders mediaMaster may use.")
    if not rp.is_dir():
        raise FolderError("That folder does not exist.")
    folders = []
    try:
        with os.scandir(rp) as it:
            for e in it:
                if e.name.startswith(".") or not e.is_dir(follow_symlinks=False):
                    continue
                folders.append({"name": e.name, "path": str(rp / e.name)})
    except PermissionError as exc:
        raise FolderError("mediaMaster may not read that folder.") from exc
    folders.sort(key=lambda f: f["name"].casefold())
    parent = str(rp.parent) if rp not in roots and inside_roots(rp.parent) else None
    return {"path": str(rp), "parent": parent, "folders": folders[:1000],
            "truncated": len(folders) > 1000}


def validate_folder(raw: str) -> tuple[str, list[str]]:
    """Exists, writable, inside the browse roots. Returns (resolved path, warnings)."""
    raw = raw.strip()
    if not raw.startswith("/"):
        raise FolderError("Type a full path that starts with /.")
    p = Path(raw).resolve()
    from mediamaster.dataset_safety import protected

    if protected(p, ancestors=True):
        raise FolderError("Dataset storage is protected app data, not a media folder.")
    if not inside_roots(p):
        raise FolderError("That folder is outside the folders mediaMaster may use.")
    if not p.is_dir():
        raise FolderError("That folder does not exist.")
    if not os.access(p, os.W_OK | os.X_OK):
        raise FolderError("mediaMaster may not write to that folder.")
    return str(p), []


def check_not_nested(paths: dict[str, str]) -> None:
    items = [(k, Path(v)) for k, v in paths.items() if v]
    for i, (ka, a) in enumerate(items):
        for kb, b in items[i + 1:]:
            if a == b or a.is_relative_to(b) or b.is_relative_to(a):
                raise FolderError(f"The {LABELS[ka]} and {LABELS[kb]} folders may not be the "
                                  "same or inside each other.")


def filesystem_warnings(paths: dict[str, str]) -> list[str]:
    devs: dict[int, list[str]] = {}
    for k, v in paths.items():
        if v:
            try:
                devs.setdefault(os.stat(v).st_dev, []).append(LABELS[k])
            except OSError:
                pass
    if len(devs) > 1:
        return ["These folders are on different drives: " +
                " / ".join(", ".join(v) for v in devs.values()) +
                ". Moves between them become copies and hard links are not possible."]
    return []


LABELS = {"movie": "Movies", "tv": "TV", "anime": "Anime", "mixed": "Mixed", "other": "Other", "new": "New files"}


def roots(db: Session) -> list[LibraryRoot]:
    return list(db.scalars(select(LibraryRoot).order_by(LibraryRoot.id)))


def root_for(db: Session, category: str, near: str | None = None,
             target_id: int | None = None, *, available: list[LibraryRoot] | None = None) -> LibraryRoot | None:
    """The folder a title goes to (plan §7): the folder that holds `near` (a series already in one of
    the category's folders), else the folder marked new_titles, else the first folder."""
    rs = roots(db) if available is None else available
    if target_id is not None:
        for r in rs:
            if r.id == target_id and r.category in (category, "mixed"):
                return r
    if near:
        for r in rs:
            if r.category == category and Path(near).is_relative_to(r.path):
                return r
    cat = [r for r in rs if r.category == category]
    return next((r for r in cat if r.new_titles), None) or next(
        (r for r in cat if r.origin == "folders"), None) or next(iter(cat), None)


def containing_root(db: Session, path: str) -> LibraryRoot | None:
    for r in roots(db):
        if Path(path).is_relative_to(r.path):
            return r
    return None


def sync_library_rule(db: Session, root: LibraryRoot) -> WatchRule | None:
    """Organize in place = the root is scanned (weekly or on demand) as source and
    destination. The internal watch rule carries library_id and moves files."""
    rule = db.scalar(select(WatchRule).where(WatchRule.library_id == root.id))
    if not root.organize_in_place:
        if rule is not None:
            db.delete(rule)
        return None
    if rule is None:
        rule = WatchRule(path=root.path, library_id=root.id,
                         include_extensions=json.dumps(sorted(VIDEO_EXTENSIONS)),
                         ignore_patterns=json.dumps(["sample", "trailer", "extras", "featurettes"]))
        db.add(rule)
    rule.path = root.path
    rule.category_hint = "auto"
    rule.recursive = True
    rule.action_mode = "move"
    rule.target_library_id = None if root.category == "other" else root.id
    rule.stability_seconds = 60
    rule.rescan_minutes = 10 if root.category == "other" else LIBRARY_RESCAN_MINUTES
    rule.enabled = True
    db.flush()
    return rule


def allowed_roots(db: Session) -> list[Path]:
    """Every folder a write may touch: library roots and watch-rule folders (SPEC §13.3)."""
    out = [Path(r.path).resolve() for r in roots(db)]
    out += [Path(p).resolve() for p in db.scalars(select(WatchRule.path))]
    return out


def is_allowed(path: Path, allowed: list[Path]) -> bool:
    from mediamaster.dataset_safety import protected

    rp = path.resolve() if path.exists() or path.is_symlink() else path.parent.resolve() / path.name
    if protected(rp, ancestors=True, resolved=True):
        return False
    return any(rp == a or rp.is_relative_to(a) for a in allowed)
