"""Source order, switches and credentials (SPEC §5.1, §5.6)."""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy.orm import Session

from mediamaster.config import get_settings
from mediamaster.models import SourceCredential, utcnow
from mediamaster.settings_store import get_setting, set_setting
from mediamaster.sources.catalogue import ANIDB_DEFAULTS, DEFAULT_ORDER, SOURCES
from mediamaster.sources.secrets import decrypt_json, encrypt_json, register_secret

ORDER_KEY = "sources.order"
ANIDB_KEY = "sources.anidb"
CATEGORIES = ("movie", "tv", "anime")


def get_order(db: Session) -> dict[str, list[tuple[str, bool]]]:
    stored = get_setting(db, ORDER_KEY) or {}
    out: dict[str, list[tuple[str, bool]]] = {}
    for cat in CATEGORIES:
        rows = [(str(i), bool(e)) for i, e in stored.get(cat, [])
                if i in SOURCES and cat in SOURCES[i].categories]
        seen = {i for i, _ in rows}
        # Sources added in later versions join at the end, switched off.
        for sid, enabled in DEFAULT_ORDER[cat]:
            if sid not in seen:
                rows.append((sid, enabled if not stored else False))
        out[cat] = rows
    return out


def set_order(db: Session, category: str, rows: list[tuple[str, bool]]) -> None:
    current = get_order(db)
    ids = [i for i, _ in rows]
    if sorted(ids) != sorted(i for i, _ in current[category]) or len(set(ids)) != len(ids):
        raise ValueError("The list must contain each source for this category exactly once.")
    if not any(on and SOURCES[sid].built for sid, on in rows):
        label = {"movie": "Movies", "tv": "TV", "anime": "Anime"}.get(category, category)
        raise ValueError(f"Keep at least one source switched on for {label}.")
    current[category] = rows
    set_setting(db, ORDER_KEY, {c: [[i, e] for i, e in r] for c, r in current.items()})


def get_anidb(db: Session) -> dict:
    return {**ANIDB_DEFAULTS, **(get_setting(db, ANIDB_KEY) or {})}


def _config_dir() -> Path:
    return get_settings().config_dir


def get_credentials(db: Session, source: str) -> dict[str, str]:
    """Decrypted credentials. TMDB falls back to TMDB_API_KEY from the environment/.env."""
    if source == "anidb":
        a = get_anidb(db)
        return {"client": a["client"], "clientver": str(a["clientver"])} if a["client"] else {}
    row = db.get(SourceCredential, source)
    data = decrypt_json(_config_dir(), row.data) if row else {}
    if source == "tmdb" and not data.get("api_key"):
        env = get_settings().tmdb_api_key or os.environ.get("TMDB_API_KEY")
        if env:
            data = {**data, "api_key": env}
    for v in data.values():
        register_secret(v)
    return {k: v for k, v in data.items() if v}


def credential_source(db: Session, source: str) -> str | None:
    """'stored', 'environment' or None — for the "Entered" tag without revealing values."""
    if source == "anidb":
        return "stored" if get_anidb(db)["client"] else None
    row = db.get(SourceCredential, source)
    if row and decrypt_json(_config_dir(), row.data).get("api_key"):
        return "stored"
    if source == "tmdb" and (get_settings().tmdb_api_key or os.environ.get("TMDB_API_KEY")):
        return "environment"
    return None


def set_credentials(db: Session, source: str, fields: dict[str, str | int | None]) -> None:
    sdef = SOURCES[source]
    allowed = {f.name for f in sdef.requires}
    if source == "anidb":
        allowed |= {"host", "port"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"Unknown field for {sdef.name}: {', '.join(sorted(unknown))}.")
    if source == "anidb":
        a = get_anidb(db)
        for k, v in fields.items():
            if v is None:
                continue
            if k == "port":
                port = int(v)
                if not 1 <= port <= 65535:
                    raise ValueError("The AniDB port must be between 1 and 65535.")
                a[k] = port
            else:
                a[k] = str(v).strip()
        set_setting(db, ANIDB_KEY, a)
        return
    row = db.get(SourceCredential, source)
    data = decrypt_json(_config_dir(), row.data) if row else {}
    for k, v in fields.items():
        if v is None:
            continue
        v = str(v).strip()
        if v:
            data[k] = v
            register_secret(v)
        else:
            data.pop(k, None)  # an empty value clears the field
    token = encrypt_json(_config_dir(), data)
    if row is None:
        db.add(SourceCredential(source_id=source, data=token, updated_at=utcnow()))
    else:
        row.data, row.updated_at = token, utcnow()
