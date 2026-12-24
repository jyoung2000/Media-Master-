"""Share rows as plain dicts (the engine from jShare works on dicts), stored in mediaMaster's
database (`share` table, migration 0017)."""

from __future__ import annotations

import json
import time

from sqlalchemy import delete as sql_delete, select, update as sql_update

from mediamaster.db import new_session
from mediamaster.events import bus
from mediamaster.models import Share

FIELDS = {
    "kind", "src_path", "src_size", "src_mtime", "file_uid", "fingerprint", "title", "expires_at", "status",
    "progress", "error", "mode", "width", "height", "duration", "size", "thumb_w", "thumb_h", "preview",
    "options", "views", "meta",
}
_COLS = [c.name for c in Share.__table__.columns]


def _row(r: Share | None) -> dict | None:
    if r is None:
        return None
    d = {c: getattr(r, c) for c in _COLS}
    d["options"] = json.loads(d.get("options") or "{}")
    d["meta"] = json.loads(d["meta"]) if d.get("meta") else None
    return d


def create(token: str, kind: str, src_path: str, title: str, expires_at: float | None, options: dict,
           **extra) -> dict:
    with new_session() as db:
        db.add(Share(token=token, kind=kind, src_path=src_path, title=title, created_at=time.time(),
                     expires_at=expires_at, status="queued", options=json.dumps(options),
                     **{k: v for k, v in extra.items() if k in FIELDS}))
        db.commit()
    bus.publish("shares", {})
    return get(token)


def get(token: str) -> dict | None:
    with new_session() as db:
        return _row(db.get(Share, token))


def get_live(token: str) -> dict | None:
    """A share that exists and has not expired."""
    s = get(token)
    if not s or (s["expires_at"] and s["expires_at"] < time.time()):
        return None
    return s


def all_shares(path: str | None = None, uid: str | None = None) -> list[dict]:
    stmt = select(Share).order_by(Share.created_at.desc())
    if path is not None:
        matches = Share.src_path == path
        if uid:
            matches |= Share.file_uid == uid
        stmt = stmt.where(matches)
    with new_session() as db:
        return [_row(r) for r in db.scalars(stmt)]


def for_uid(uid: str) -> list[dict]:
    with new_session() as db:
        return [_row(r) for r in db.scalars(select(Share).where(Share.file_uid == uid))]


def update(token: str, **fields) -> None:
    bad = set(fields) - FIELDS
    if bad:
        raise ValueError(f"unknown fields {bad}")
    for k in ("options", "meta"):
        if k in fields and fields[k] is not None and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k])
    with new_session() as db:
        r = db.get(Share, token)
        if r is None:
            return
        for k, v in fields.items():
            setattr(r, k, v)
        if not db.is_modified(r):
            return
        db.commit()
    # Client lists are authenticated. Never put a share token or a path on the bus.
    bus.publish("shares", {})


def add_view(token: str) -> None:
    with new_session() as db:
        result = db.execute(sql_update(Share).where(Share.token == token).values(views=Share.views + 1))
        db.commit()
    if result.rowcount:
        bus.publish("share_views", {})


def delete(token: str) -> None:
    with new_session() as db:
        r = db.get(Share, token)
        if r is not None:
            db.delete(r)
            db.commit()
            bus.publish("shares", {})


def revoke(tokens: list[str]) -> list[str]:
    """Revoke the displayed selection in one commit. Only return stored cache keys."""
    with new_session() as db:
        removed = []
        for i in range(0, len(tokens), 500):
            stmt = sql_delete(Share).where(Share.token.in_(tokens[i:i + 500])).returning(Share.token)
            removed.extend(db.scalars(stmt))
        db.commit()
    if removed:
        bus.publish("shares", {})
    return removed


def expired_tokens() -> list[str]:
    with new_session() as db:
        return list(db.scalars(select(Share.token).where(Share.expires_at.is_not(None),
                                                         Share.expires_at < time.time())))


def pending_tokens() -> list[str]:
    with new_session() as db:
        return list(db.scalars(select(Share.token).where(Share.status.in_(("queued", "processing")))
                               .order_by(Share.created_at)))
