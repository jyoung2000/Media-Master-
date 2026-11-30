"""The values an import puts back, read and written one at a time (Phase 10 part 4, plan §6.6, §6.8).

- a `setting` row's key is a setting key, or `root:<library_root id>:<flag>` for a library flag
  (`new_titles`, `organize_in_place`, `deletions_allowed`), which lives in the `library_root` column;
- the routing rules are written only by `write_routing`, which refuses any destination that is not
  one of this install's folders of the rule's category (an import never adds a library folder, I9);
- a `match` row holds the file's match as JSON (`null` for none); `lock` rows hold "locked" or
  "unlocked" (the previous state in `hash`).

Every function here changes the database only. The caller journals the row first (SPEC §13)."""

from __future__ import annotations

import json
import os
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.filemgr.locks import set_file_lock, set_folder_lock
from mediamaster.models import Identity, LibraryRoot, Lock, Match, MediaFile, utcnow
from mediamaster.organize import libraries
from mediamaster.settings_store import get_setting, set_setting

ROOT_FLAGS = ("new_titles", "organize_in_place", "deletions_allowed")
ROOT_FLAG_LABELS = {"new_titles": "new titles go here", "organize_in_place": "tidy in place",
                    "deletions_allowed": "deletions allowed"}
ROUTING = "routing_rules"
FOLDER_LOCKS = "folder_locks"
NOT_A_FOLDER = "A routing rule's folder is not one of your folders, so it was not written."


class RuleRefused(Exception):
    """A value that may not be written. `str(exc)` is the words for the user."""


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def root_key(root_id: int, flag: str) -> str:
    return f"root:{root_id}:{flag}"


def parse_root_key(key: str) -> tuple[int, str] | None:
    parts = key.split(":")
    if len(parts) == 3 and parts[0] == "root" and parts[1].isdigit() and parts[2] in ROOT_FLAGS:
        return int(parts[1]), parts[2]
    return None


def setting_text(key: str, value: Any) -> str:
    """The `src` or `dst` of a `setting` row: the key, a tab, the value as JSON (plan §5.2)."""
    return f"{key}\t{dumps(value)}"


def setting_parts(text: str) -> tuple[str, Any]:
    key, _sep, value = text.partition("\t")
    return key, json.loads(value)


def current(db: Session, key: str) -> Any:
    """The value a setting key holds now (a library flag reads its column)."""
    parsed = parse_root_key(key)
    if parsed is not None:
        row = db.get(LibraryRoot, parsed[0])
        return None if row is None else bool(getattr(row, parsed[1]))
    return get_setting(db, key)


def write(db: Session, key: str, value: Any) -> None:
    """Write one setting or library flag. Raises RuleRefused for a value that may not be written."""
    parsed = parse_root_key(key)
    if parsed is not None:
        row = db.get(LibraryRoot, parsed[0])
        if row is None or type(value) is not bool:
            raise RuleRefused("That folder's setting is not there any more, so it was not changed.")
        setattr(row, parsed[1], value)
        db.flush()
        return
    if key == ROUTING:
        write_routing(db, value)
        return
    set_setting(db, key, value)


def write_routing(db: Session, rules: Any) -> None:
    """The one writer of the routing rules. A rule whose folder is not one of this install's folders
    of its category is refused, so an import can never add a library folder (plan I9)."""
    if not isinstance(rules, list):
        raise RuleRefused(NOT_A_FOLDER)
    folders = {(r.category, os.path.normpath(r.path)) for r in libraries.roots(db)}
    for rule in rules:
        if not isinstance(rule, dict):
            raise RuleRefused(NOT_A_FOLDER)
        if (rule.get("category"), os.path.normpath(str(rule.get("path") or ""))) not in folders:
            raise RuleRefused(NOT_A_FOLDER)
    set_setting(db, ROUTING, rules)


def folder_lock_paths(db: Session) -> list[str]:
    return sorted(db.scalars(select(Lock.path).where(Lock.kind == "folder")))


# --- matches ---------------------------------------------------------------------------------


def match_now(db: Session, fid: int | None) -> dict | None:
    """The file's match in the backup's shape (plan §6.2), or None."""
    from mediamaster.backup.export import _match  # the export's shape, read here

    row = db.get(MediaFile, fid) if fid is not None else None
    return None if row is None else _match(db, row)


def write_match(db: Session, fid: int, match: dict | None) -> None:
    """Put a file's match back: `None` removes the match; otherwise the identity is found or made,
    and the file's match row points at it."""
    row = db.get(Match, fid)
    if match is None:
        if row is not None:
            db.delete(row)
            db.flush()
        return
    media = db.get(MediaFile, fid)
    source = str(match["source"])
    ext = match.get("external_ids") or {}
    ext_id = str(ext.get(source) or next(iter(ext.values()), "") or match.get("title") or "")
    category = media.category if media is not None and media.category in ("movie", "tv", "anime") else "movie"
    ident = db.scalar(select(Identity).where(Identity.source == source, Identity.ext_id == ext_id))
    if ident is None:
        ident = Identity(category=category, kind="movie" if category == "movie" else "series",
                         source=source, ext_id=ext_id, title=str(match.get("title") or ext_id),
                         year=match.get("year"), external_ids=dumps(ext), updated_at=utcnow())
        db.add(ident)
        db.flush()
    episodes = [int(e) for e in (match.get("episodes") or [])]
    if row is None:
        db.add(Match(media_file_id=fid, identity_id=ident.id, season=match.get("season"),
                     episodes=dumps(episodes), score=100, method="backup", decided_by="backup"))
    else:
        row.identity_id, row.season, row.episodes = ident.id, match.get("season"), dumps(episodes)
        row.score, row.method, row.decided_by = 100, "backup", "backup"
    db.flush()


def match_key(match: dict | None) -> str:
    """Equal matches compare equal (the fields the backup holds, in one order)."""
    if match is None:
        return "null"
    keep = {k: match.get(k) for k in ("source", "external_ids", "title", "year", "season", "episodes", "absolute")}
    return dumps(keep)


# --- locks -----------------------------------------------------------------------------------


def lock_text(locked: bool) -> str:
    return "locked" if locked else "unlocked"


def lock_held(db: Session, path: str, folder: bool) -> bool:
    kind = "folder" if folder else "file"
    return db.scalar(select(Lock.id).where(Lock.path == path, Lock.kind == kind)) is not None


def set_lock(db: Session, path: str, *, folder: bool, locked: bool) -> None:
    if folder:
        set_folder_lock(db, path, locked)
    else:
        set_file_lock(db, path, locked)
    db.flush()


# --- settling (History's pending rows, plan §6.8) --------------------------------------------


def applied_now(db: Session, op: str, src: str, dst: str, fid: int | None, folder: bool) -> bool:
    """Whether the database already shows the value a row's `dst` holds."""
    if op == "setting":
        key, want = setting_parts(dst)
        return dumps(current(db, key)) == dumps(want)
    if op == "match":
        return match_key(match_now(db, fid)) == match_key(json.loads(dst))
    if op == "lock":
        return lock_text(lock_held(db, src, folder)) == dst
    return False
