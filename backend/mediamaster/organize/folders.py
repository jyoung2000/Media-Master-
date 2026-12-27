"""The Folders card (Phase 10 part 3, plan §7): several folders per category, each with its own
library scan rule, and the New files folders (watch rules). Saving checks every folder against every
other one, and against the routing folders and the watched folders, and names the two folders in
each message.

`key` is `lr:<id>` for a library folder and `wr:<id>` for a New files folder. A folder that is
removed is refused (409) while a job is running or queued in it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.models import LibraryRoot, WatchRule
from mediamaster.organize import libraries
from mediamaster.organize.libraries import FolderError
from mediamaster.pipeline.media_types import VIDEO_EXTENSIONS

REQUIRED = ("movie", "tv", "anime")
CATEGORIES = (*REQUIRED, "mixed", "other")
NEW_IGNORE = ["sample", "trailer", "extras", "featurettes"]


class Refused409(Exception):
    """Removing a folder while a job uses it."""


@dataclass
class Entry:
    key: str  # lr:<id>, wr:<id>, or "" for a folder not saved yet
    category: str  # movie | tv | anime | new
    path: str
    new_titles: bool = False
    id: int | None = None
    root_id: int | None = None  # the library_root row, for a library folder


def _labels(cat: str) -> str:
    return libraries.LABELS[cat]


def _entries_of_db(db: Session) -> dict[str, list[Entry]]:
    out: dict[str, list[Entry]] = {c: [] for c in (*CATEGORIES, "new")}
    for r in db.scalars(select(LibraryRoot).where(LibraryRoot.origin == "folders").order_by(LibraryRoot.id)):
        out[r.category].append(Entry(key=f"lr:{r.id}", category=r.category, path=r.path,
                                     new_titles=bool(r.new_titles), id=r.id, root_id=r.id))
    for w in db.scalars(select(WatchRule).where(WatchRule.library_id.is_(None)).order_by(WatchRule.id)):
        out["new"].append(Entry(key=f"wr:{w.id}", category="new", path=w.path, id=w.id))
    return out


def view(db: Session) -> dict:
    """GET /libraries: the lists per category, and the fields the older callers read."""
    ents = _entries_of_db(db)
    out: dict = {}
    for cat in CATEGORIES:
        out[cat] = [_view_row(db, e) for e in ents[cat]]
    out["new"] = [{"key": e.key, "id": e.id, "path": e.path} for e in ents["new"]]
    # the fields of the earlier shape, for callers until Part 6 (plan §7, I10)
    old = {"movie": "", "tv": "", "anime": "", "new": ""}
    libs = []
    for r in libraries.roots(db):
        rule = db.scalar(select(WatchRule).where(WatchRule.library_id == r.id))
        libs.append({"id": r.id, "category": r.category, "path": r.path,
                     "organize_in_place": r.organize_in_place, "deletions_allowed": r.deletions_allowed,
                     "scan_rule_id": rule.id if rule else None, "new_titles": bool(r.new_titles),
                     "origin": r.origin})
    for cat in CATEGORIES:
        if ents[cat]:
            old[cat] = ents[cat][0].path
    old["new"] = ents["new"][0].path if ents["new"] else ""
    new_rule = ents["new"][0] if ents["new"] else None
    out["folders"] = old
    out["libraries"] = libs
    out["new_rule_id"] = new_rule.id if new_rule else None
    out["warnings"] = libraries.filesystem_warnings(old)
    return out


def _view_row(db: Session, e: Entry) -> dict:
    r = db.get(LibraryRoot, e.root_id)
    rule = db.scalar(select(WatchRule).where(WatchRule.library_id == e.root_id)) if r else None
    return {"key": e.key, "id": e.id, "path": e.path, "new_titles": e.new_titles,
            "organize_in_place": bool(r.organize_in_place) if r else False,
            "deletions_allowed": bool(r.deletions_allowed) if r else False,
            "scan_rule_id": rule.id if rule else None}


def _wanted(raw, cat: str) -> list[dict]:
    """Accept a single path (the earlier shape), a list of paths or entries, or nothing."""
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    out = []
    for it in items:
        if isinstance(it, str):
            if it.strip():
                out.append({"path": it.strip(), "new_titles": None, "id": None})
        elif isinstance(it, dict) and str(it.get("path", "")).strip():
            key = str(it.get("key") or "")
            rid = it.get("id")
            if rid is None and key[:3] in ("lr:", "wr:"):
                rid = int(key[3:]) if key[3:].isdigit() else None
            out.append({"path": str(it["path"]).strip(), "new_titles": it.get("new_titles"), "id": rid})
        else:
            raise FolderError(f"{_labels(cat)}: each folder is a path that starts with /.")
    return out


def check(db: Session, wanted: dict[str, list[dict]]) -> dict[str, list[tuple[str, str]]]:
    """Validate the whole card (plan §7). Returns the resolved paths per category; raises
    FolderError with plain words that name both folders."""
    resolved: dict[str, list[tuple[str, str]]] = {c: [] for c in (*CATEGORIES, "new")}
    for cat in REQUIRED:
        if not wanted.get(cat):
            raise FolderError(f"Choose a {_labels(cat)} folder.")
    for cat in (*CATEGORIES, "new"):
        for w in wanted.get(cat, []):
            try:
                path, _w = libraries.validate_folder(w["path"])
            except FolderError as exc:
                raise FolderError(f"{_labels(cat)}: {exc}") from None
            resolved[cat].append((path, w.get("id")))
    flat = [(cat, p) for cat in (*CATEGORIES, "new") for p, _i in resolved[cat]]
    seen: dict[str, str] = {}
    for cat, p in flat:
        if p in seen and seen[p] == cat:
            raise FolderError(f"The {_labels(cat)} folder {p} is chosen twice.")
        if p in seen:
            raise FolderError(f"The folder {p} is chosen for both the {_labels(seen[p])} and the "
                              f"{_labels(cat)} folders. A folder belongs to one category.")
        seen[p] = cat
    # routing-rule folders and watched folders that are not one of the chosen folders
    others: list[tuple[str, str]] = []
    chosen_paths = {p for _c, p in flat}
    for r in db.scalars(select(LibraryRoot).where(LibraryRoot.origin == "routing")):
        if r.path not in chosen_paths or any(c in ("mixed", "other") and p == r.path for c, p in flat):
            others.append((f"routing folder of {_labels(r.category)}", r.path))
    for w in db.scalars(select(WatchRule).where(WatchRule.library_id.is_(None))):
        if w.path not in chosen_paths:
            others.append(("watched folder", w.path))
    for cat, p in flat:
        for label, other in others:
            op = Path(other)
            if Path(p) == op or Path(p).is_relative_to(op) or op.is_relative_to(p):
                raise FolderError(_pair_words(f"The {_labels(cat)} folder", p, label, other))
    for i, (ca, pa) in enumerate(flat):
        for cb, pb in flat[i + 1:]:
            a, b = Path(pa), Path(pb)
            if a.is_relative_to(b) or b.is_relative_to(a):
                raise FolderError(_pair_words(f"The {_labels(ca)} folder", pa,
                                              f"the {_labels(cb)} folder", pb))
    paths = {c: (resolved[c][0][0] if resolved[c] else "") for c in (*CATEGORIES, "new")}
    try:
        libraries.filesystem_warnings(paths)
    except Exception:  # pragma: no cover - warnings never fail a save
        pass
    return resolved


def _pair_words(a_label: str, a: str, b_label: str, b: str) -> str:
    if a == b:
        return f"{a_label} {a} is the same folder as {b_label} {b}. Folders may not be the same or inside each other."
    if Path(a).is_relative_to(Path(b)):
        return (f"{a_label} {a} is inside {b_label} {b}. "
                "Folders may not be the same or inside each other.")
    return (f"{b_label} {b} is inside {a_label} {a}. "
            "Folders may not be the same or inside each other.")


def save(db: Session, body: dict, busy_title) -> list[int]:
    """Write the card: library folders (library_root rows, new_titles, flags) and New files folders
    (watch rules). Returns the ids of the watch rules that changed. `busy_title(key)` names a job
    that uses a folder (None when none does). Raises FolderError (400) or Refused409."""
    wanted = {cat: _wanted(body.get(cat), cat) for cat in (*CATEGORIES, "new")}
    # Older clients only send the three dedicated categories and the inbox.
    for key in ("mixed", "other"):
        if key not in body:
            wanted[key] = [{"path": e.path, "id": e.id, "new_titles": e.new_titles}
                           for e in _entries_of_db(db)[key]]
    if any(w.get("new_titles") for w in wanted["other"]):
        raise FolderError("Other is a source for matched files, not a destination.")
    resolved = check(db, wanted)
    # Never wait for the runner mutex while holding SQLite's write lock.
    # A finishing scan needs that write lock before it can release the mutex.
    roots = libraries.roots(db)
    assignments, removed = [], []
    for cat in CATEGORIES:
        rows = [r for r in roots if r.origin == "folders" and r.category == cat]
        by_id = {r.id: r for r in rows}
        by_path = {r.path: r for r in rows}
        wanted_list = resolved[cat]
        flags = [w.get("new_titles") for w in wanted[cat]]
        if sum(1 for f in flags if f) > 1:
            raise FolderError(f"Only one {_labels(cat)} folder can take new titles.")
        pick = next((i for i, f in enumerate(flags) if f), 0)
        keep: set[int] = set()
        spare = [r for r in rows]
        for i, ((path, rid), _w) in enumerate(zip(wanted_list, wanted[cat])):
            row = by_id.get(rid) if rid in by_id else by_path.get(path)
            if row is None and spare:
                # a folder that changed its path keeps its row (its flags and rule)
                unmatched = [r for r in spare if r.path not in {p for p, _i in wanted_list}]
                row = unmatched[0] if unmatched else None
            if row is None:
                row = LibraryRoot(category=cat, path=path, organize_in_place=cat != "other", deletions_allowed=False,
                                  origin="folders", new_titles=False)
            elif row.path != path and row.id is not None:
                title = busy_title(f"lr:{row.id}")  # a folder whose path changes is removed and re-added
                if title is not None:
                    raise Refused409(f"In use by a running job: {title}.")
            if row in spare:
                spare.remove(row)
            assignments.append((row, path, cat != "other" and i == pick))
            if row.id is not None:
                keep.add(row.id)
        for row in rows:
            if row.id not in keep:
                key = f"lr:{row.id}"
                title = busy_title(key)
                if title is not None:
                    raise Refused409(f"In use by a running job: {title}.")
                removed.append(row)
    # New files folders
    existing = {w.path: w for w in db.scalars(select(WatchRule).where(WatchRule.library_id.is_(None)))}
    rules = []
    keep_rules: set[int] = set()
    for path, rid in resolved["new"]:
        w = existing.get(path)
        if w is None and rid is not None:
            w = db.get(WatchRule, rid)
            if w is not None and w.library_id is not None:
                w = None
        if w is None:
            w = WatchRule(path=path, include_extensions=json.dumps(sorted(VIDEO_EXTENSIONS)),
                          ignore_patterns=json.dumps(NEW_IGNORE))
        else:
            if w.path != path:
                title = busy_title(f"wr:{w.id}")
                if title is not None:
                    raise Refused409(f"In use by a running job: {title}.")
            keep_rules.add(w.id)
        rules.append((w, path))
    for w in existing.values():
        if w.id not in keep_rules:
            title = busy_title(f"wr:{w.id}")
            if title is not None:
                raise Refused409(f"In use by a running job: {title}.")

    for row, path, primary in assignments:
        row.path, row.new_titles = path, primary
        db.add(row)
        db.flush()
        libraries.sync_library_rule(db, row)
    for row in removed:
        rule = db.scalar(select(WatchRule).where(WatchRule.library_id == row.id))
        if rule is not None:
            db.delete(rule)
        db.delete(row)
    for w, path in rules:
        w.path = path
        db.add(w)
    for w in existing.values():
        if w.id not in keep_rules:
            db.delete(w)
    db.flush()
    return [w.id for w, _ in rules]
