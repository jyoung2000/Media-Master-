"""Routing rules (SPEC §6.3): ordered predicates that pick a library root; first match wins.

A rule names a category and a destination folder and has any number of conditions, all
of which must hold:

- ``anime``: true / false (is the file anime),
- ``kids``: the title's certification is kids-rated (US: G, PG, TV-Y, TV-Y7, TV-G),
- ``uhd``: resolution class is 2160p or more, from ffprobe width and height (3840-wide
  cropped films count), else from the name,
- ``audio_in`` / ``audio_not_in``: the primary audio language = the first audio track's tag
  (ISO 639-3); unknown when that track is untagged, whatever later tracks say,
- ``collection``: the movie belongs to a collection.

Unknown facts never match: a file whose audio is untagged matches neither ``audio_in``
nor ``audio_not_in``, so it goes to the category's main folder rather than a guessed one.
No rule matching → the main folder of the category (the Folders card).
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.models import LibraryRoot, WatchRule
from mediamaster.organize import libraries
from mediamaster.organize.language import normalize
from mediamaster.settings_store import get_setting, set_setting

SETTING = "routing_rules"
CATEGORIES = ("movie", "tv", "anime")
KIDS_RATINGS = frozenset({"G", "PG", "TV-Y", "TV-Y7", "TV-Y7-FV", "TV-G"})
CONDITIONS = ("anime", "kids", "uhd", "audio_in", "audio_not_in", "collection")


class RuleError(ValueError):
    pass


def load(db: Session) -> list[dict]:
    return list(get_setting(db, SETTING) or [])


def needs_audio(rules: list[dict]) -> bool:
    return any(r.get("enabled", True) and (r.get("audio_in") or r.get("audio_not_in")) for r in rules)


def needs_resolution(rules: list[dict]) -> bool:
    return any(r.get("enabled", True) and r.get("uhd") for r in rules)


def _langs(v: Any, label: str) -> list[str]:
    if v in (None, "", []):
        return []
    items = v if isinstance(v, list) else re.split(r"[,\s]+", str(v))
    out = []
    for raw in items:
        if not str(raw).strip():
            continue
        code = normalize(str(raw))
        if code is None:
            raise RuleError(f"{label}: \"{raw}\" is not a language code (use eng, deu, jpn …).")
        if code not in out:
            out.append(code)
    return out


def validate(db: Session, raw: list[dict]) -> list[dict]:
    """Clean a list of rules from the API. Destination folders must be valid, must not be a
    main folder, and must not sit inside (or contain) another folder you picked."""
    main = {r.category: r.path for r in libraries.roots(db) if is_main(db, r)}
    # Watched folders (New files and any other watch rule that is not a library's own scan).
    watched = list(db.scalars(select(WatchRule.path).where(WatchRule.library_id.is_(None))))
    out: list[dict] = []
    seen_paths: dict[str, tuple[str, str]] = {}  # path → (category, first rule's name)
    for i, r in enumerate(raw, start=1):
        name = str(r.get("name") or "").strip() or f"Rule {i}"
        cat = r.get("category")
        if cat not in CATEGORIES:
            raise RuleError(f"{name}: choose Movies, TV or Anime.")
        if cat not in main:
            raise RuleError(f"{name}: choose a {libraries.LABELS[cat]} folder on the Folders card first.")
        try:
            path, _w = libraries.validate_folder(str(r.get("path") or ""))
        except libraries.FolderError as exc:
            raise RuleError(f"{name}: {exc}") from None
        for key, mpath in main.items():
            a, b = Path(path), Path(mpath)
            if a == b:
                raise RuleError(f"{name}: that is already your {libraries.LABELS[key]} folder.")
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise RuleError(f"{name}: the folder must not be inside your {libraries.LABELS[key]} "
                                "folder (or contain it), or tidying would move files back and forth.")
        for w in watched:
            a, b = Path(path), Path(w)
            if a == b or a.is_relative_to(b) or b.is_relative_to(a):
                raise RuleError(f"{name}: the folder must not be inside a watched folder ({w}) or "
                                "contain one; files would be sorted into the folder mediaMaster "
                                "is watching for new files.")
        for other, other_name in ((p, n) for p, (_c, n) in seen_paths.items()):
            a, b = Path(path), Path(other)
            if a != b and (a.is_relative_to(b) or b.is_relative_to(a)):
                raise RuleError(f"{name}: the folder must not be inside the folder of "
                                f"\"{other_name}\" (or contain it); give each rule its own folder.")
        if path in seen_paths and seen_paths[path][0] != cat:
            raise RuleError(f"{name}: one folder can hold only one category.")
        seen_paths.setdefault(path, (cat, name))
        rule = {
            "id": str(r.get("id") or uuid.uuid4().hex[:8]), "name": name[:60],
            "enabled": bool(r.get("enabled", True)), "category": cat, "path": path,
            "anime": r.get("anime") if r.get("anime") in (True, False) else None,
            "kids": bool(r.get("kids")), "uhd": bool(r.get("uhd")),
            "audio_in": _langs(r.get("audio_in"), name),
            "audio_not_in": _langs(r.get("audio_not_in"), name),
            "collection": bool(r.get("collection")),
        }
        if not any(rule[c] not in (None, False, []) for c in CONDITIONS):
            raise RuleError(f"{name}: add at least one condition, or every {libraries.LABELS[cat]} "
                            "file would go there.")
        out.append(rule)
    return out


def is_main(db: Session, root: LibraryRoot) -> bool:
    """The first folder per category is the one from the Folders card."""
    first = db.scalar(select(LibraryRoot.id).where(LibraryRoot.category == root.category)
                      .order_by(LibraryRoot.id))
    return first == root.id


def save(db: Session, rules: list[dict]) -> None:
    """Store the rules and make sure each destination has a library root row (organize in
    place off: a routing folder is not tidied on its own unless the user turns it on)."""
    set_setting(db, SETTING, rules)
    wanted = {r["path"]: r["category"] for r in rules}
    for path, cat in wanted.items():
        root = db.scalar(select(LibraryRoot).where(LibraryRoot.path == path))
        if root is None:
            db.add(LibraryRoot(category=cat, path=path, organize_in_place=False))
        elif not is_main(db, root):
            root.category = cat
    db.flush()


def facts_for(ident, parsed, media: dict, langs: dict | None) -> dict:
    from mediamaster.media import resolution_label

    ok = bool(media) and "error" not in media
    label = resolution_label(media.get("width"), media.get("height")) if ok else None
    res = label or getattr(parsed, "resolution", None)
    uhd: bool | None
    if res:
        m = re.match(r"(\d+)", str(res).lower().replace("4k", "2160"))
        uhd = bool(m) and int(m.group(1)) >= 2160
    else:
        uhd = None
    return {
        "anime": ident.category == "anime" if ident is not None else None,
        "certification": getattr(ident, "certification", None),
        "collection": getattr(ident, "collection", None),
        "uhd": uhd,
        # The first audio track only; unknown when it has no tag (never a later track).
        "audio": (langs or {}).get("primary"),
    }


def matches(rule: dict, category: str, f: dict) -> bool:
    if not rule.get("enabled", True) or rule.get("category") != category:
        return False
    if rule.get("anime") is not None and f["anime"] is not rule["anime"]:
        return False
    if rule.get("kids") and (f["certification"] or "").upper() not in KIDS_RATINGS:
        return False
    if rule.get("uhd") and f["uhd"] is not True:
        return False
    if rule.get("audio_in") and (f["audio"] is None or f["audio"] not in rule["audio_in"]):
        return False
    if rule.get("audio_not_in") and (f["audio"] is None or f["audio"] in rule["audio_not_in"]):
        return False
    if rule.get("collection") and not f["collection"]:
        return False
    return True


def pick_root(db: Session, rules: list[dict], category: str, facts: dict) -> tuple[LibraryRoot | None, dict | None]:
    for rule in rules:
        if matches(rule, category, facts):
            root = db.scalar(select(LibraryRoot).where(LibraryRoot.path == rule["path"]))
            if root is not None:
                return root, rule
    return None, None
