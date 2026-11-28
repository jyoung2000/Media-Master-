"""After a file is sorted: media-server refresh and the optional webhook (SPEC §4.7).

- Media servers (Plex, Jellyfin, Emby): after files are sorted, each enabled server is
  asked to rescan only the folders that changed. Paths are translated with the server's
  "path as the server sees it" mapping (mediaMaster sees /data, Plex may see /mnt/user/data).
- Webhook: one POST per event kind (applied, needs_review, failed) per batch, JSON body.

Events are collected from worker threads and sent together after a short quiet period
(DEBOUNCE seconds), so sorting 500 files makes one refresh per server and one webhook call
per event kind, not 500. Nothing runs (and nothing is collected) while no server and no
webhook is set up. These are the user's own servers, not metadata sources, so they do not
go through the source scheduler (§5.7); they are bounded by the debounce instead.

Not live-verified: the endpoints below follow the servers' public API docs and are tested
against a local fake HTTP server only.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy.orm import Session

from mediamaster.config import get_settings
from mediamaster.settings_store import get_setting, set_setting
from mediamaster.sources.secrets import decrypt_json, encrypt_json, register_secret

log = logging.getLogger("mediamaster.post")

SERVERS = ("plex", "jellyfin", "emby")
SERVER_NAMES = {"plex": "Plex", "jellyfin": "Jellyfin", "emby": "Emby"}
EVENTS = ("applied", "needs_review", "failed")
SERVERS_KEY = "media_servers"
SERVER_SECRETS_KEY = "media_server_secrets"
WEBHOOK_KEY = "webhook"
WEBHOOK_SECRET_KEY = "webhook_secret"
DEBOUNCE = 2.0
TIMEOUT = 10.0
MAX_FILES_PER_CALL = 100
MAX_PATHS_PER_POST = 50  # Jellyfin / Emby: every folder is sent, in POSTs of this many
MAX_PLEX_PATHS = 10  # Plex: more changed folders than this per library are collapsed


class PostError(ValueError):
    pass


def client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The one HTTP client for media servers and the webhook (the user's own servers, not
    metadata sources: they never go through the source scheduler)."""
    return httpx.AsyncClient(timeout=TIMEOUT, transport=transport, follow_redirects=False)


# --- settings ----------------------------------------------------------------------------


def _cfg_dir():
    return get_settings().config_dir


def _secrets(db: Session, key: str) -> dict:
    token = get_setting(db, key)
    if not token:
        return {}
    data = decrypt_json(_cfg_dir(), token)
    for v in data.values():
        register_secret(v)
    return data


def _save_secrets(db: Session, key: str, data: dict) -> None:
    set_setting(db, key, encrypt_json(_cfg_dir(), {k: v for k, v in data.items() if v}))


def servers_config(db: Session) -> dict[str, dict]:
    """Per server: enabled, url, path_from, path_to, token (decrypted; never sent to the UI)."""
    stored = get_setting(db, SERVERS_KEY) or {}
    secrets = _secrets(db, SERVER_SECRETS_KEY)
    out = {}
    for kind in SERVERS:
        s = stored.get(kind) or {}
        out[kind] = {"enabled": bool(s.get("enabled")), "url": s.get("url") or "",
                     "path_from": s.get("path_from") or "", "path_to": s.get("path_to") or "",
                     "token": secrets.get(kind) or ""}
    return out


def webhook_config(db: Session) -> dict:
    w = get_setting(db, WEBHOOK_KEY) or {}
    return {"enabled": bool(w.get("enabled")),
            "events": [e for e in (w.get("events") or list(EVENTS)) if e in EVENTS],
            "url": _secrets(db, WEBHOOK_SECRET_KEY).get("url") or ""}


def _check_url(url: str, label: str) -> str:
    """Refuse an address that cannot be used (bad scheme, no host, port not a number …)."""
    url = (url or "").strip().rstrip("/")
    example = f"{label}: enter the full address, for example http://192.168.1.10:32400."
    if not url or any(ch.isspace() for ch in url):
        raise PostError(example)
    parts = urlsplit(url)
    try:
        port = parts.port  # raises ValueError for "host:port" or a port above 65535
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise PostError(f"{label}: that address has a port that is not a number from 1 to 65535. "
                        + example.split(": ", 1)[1]) from None
    if parts.scheme not in ("http", "https") or not parts.hostname or port == 0:
        raise PostError(example)
    return url


def _check_prefix(p: str, label: str) -> str:
    p = (p or "").strip()
    if p and not p.startswith("/"):
        raise PostError(f"{label}: a path starts with /.")
    return p.rstrip("/") if len(p) > 1 else p


def save_servers(db: Session, body: dict) -> None:
    stored = get_setting(db, SERVERS_KEY) or {}
    secrets = _secrets(db, SERVER_SECRETS_KEY)
    for kind in SERVERS:
        if kind not in body:
            continue
        b = body[kind] or {}
        name = SERVER_NAMES[kind]
        cur = dict(stored.get(kind) or {})
        if "url" in b:
            cur["url"] = _check_url(b["url"], name) if (b["url"] or "").strip() else ""
        for k in ("path_from", "path_to"):
            if k in b:
                cur[k] = _check_prefix(b[k], name)
        if bool(cur.get("path_from")) != bool(cur.get("path_to")):
            raise PostError(f"{name}: fill in both paths of the mapping, or neither.")
        if b.get("token") is not None:
            tok = str(b["token"]).strip()
            if tok:
                secrets[kind] = tok
                register_secret(tok)
            else:
                secrets.pop(kind, None)
        if "enabled" in b:
            cur["enabled"] = bool(b["enabled"])
        if cur.get("enabled") and (not cur.get("url") or not secrets.get(kind)):
            raise PostError(f"{name}: enter its address and "
                            f"{'token' if kind == 'plex' else 'API key'} before switching it on.")
        stored[kind] = cur
    set_setting(db, SERVERS_KEY, stored)
    _save_secrets(db, SERVER_SECRETS_KEY, secrets)


def save_webhook(db: Session, body: dict) -> None:
    w = dict(get_setting(db, WEBHOOK_KEY) or {})
    secret = _secrets(db, WEBHOOK_SECRET_KEY)
    if body.get("url") is not None:
        u = str(body["url"]).strip()
        if u:
            secret["url"] = _check_url(u, "Webhook")
            register_secret(secret["url"])
        else:
            secret.pop("url", None)
    if "events" in body:
        ev = [e for e in body["events"] or [] if e in EVENTS]
        w["events"] = ev
    if "enabled" in body:
        w["enabled"] = bool(body["enabled"])
    if w.get("enabled") and not secret.get("url"):
        raise PostError("Webhook: enter its address before switching it on.")
    if w.get("enabled") and not w.get("events", list(EVENTS)):
        raise PostError("Webhook: pick at least one event.")
    set_setting(db, WEBHOOK_KEY, w)
    _save_secrets(db, WEBHOOK_SECRET_KEY, secret)


# --- media servers -----------------------------------------------------------------------


def server_path(path: str, cfg: dict) -> str:
    """mediaMaster's path → the path as the server sees it."""
    a, b = cfg.get("path_from") or "", cfg.get("path_to") or ""
    if not a:
        return path
    a_ = a.rstrip("/")
    if a == "/" or path == a_ or path.startswith(a_ + "/"):
        return (b.rstrip("/") + path[len(a_):]) or "/"
    return path


def _jf_headers(kind: str, token: str) -> dict:
    if kind == "jellyfin":
        return {"Authorization": f'MediaBrowser Client="mediaMaster", Token="{token}"'}
    return {"X-Emby-Token": token}


def _base(kind: str, url: str) -> str:
    return url + ("/emby" if kind == "emby" and not url.endswith("/emby") else "")


def _json(r: httpx.Response, name: str) -> dict:
    try:
        body = r.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise PostError(f"Something answered at that address, but not {name}; check the address.")
    return body


def _collapse(paths: list[str], root: str) -> list[str] | None:
    """Fewer folders covering the same files: parents, never above the library root.
    None = refresh the whole library."""
    cur = sorted(set(paths))
    while len(cur) > MAX_PLEX_PATHS:
        nxt = sorted({str(PurePosixPath(p).parent) for p in cur})
        if any(p == root or not p.startswith(root + "/") for p in nxt):
            return None
        cur = nxt
    return cur


async def refresh_server(client: httpx.AsyncClient, kind: str, cfg: dict, folders: list[str]) -> str:
    """Ask one server to rescan these folders; every folder is covered (never dropped).
    Returns a plain-words result; raises PostError."""
    paths = sorted({server_path(f, cfg) for f in folders})
    url, token = cfg["url"], cfg["token"]
    n = len(paths)
    many = f"{n} folder{'s' if n != 1 else ''}"
    if kind == "plex":
        headers = {"X-Plex-Token": token, "Accept": "application/json"}
        r = await client.get(f"{url}/library/sections", headers=headers)
        _raise_for(r, "Plex")
        sections = []
        for d in ((_json(r, "Plex").get("MediaContainer") or {}).get("Directory") or []):
            for loc in d.get("Location") or []:
                if loc.get("path"):
                    sections.append((str(d.get("key")), loc["path"].rstrip("/") or "/"))
        by_section: dict[tuple[str, str], list[str]] = {}
        missing = []
        for p in paths:
            hit = max((s for s in sections if p == s[1] or p.startswith(s[1].rstrip("/") + "/")),
                      key=lambda s: len(s[1]), default=None)
            if hit is None:
                missing.append(p)
            else:
                by_section.setdefault(hit, []).append(p)
        calls = whole = 0
        for (key, root), ps in by_section.items():
            todo = _collapse(ps, root)
            if todo is None:
                rr = await client.get(f"{url}/library/sections/{key}/refresh", headers=headers)
                _raise_for(rr, "Plex")
                calls, whole = calls + 1, whole + 1
                continue
            for p in todo:
                rr = await client.get(f"{url}/library/sections/{key}/refresh",
                                      params={"path": p}, headers=headers)
                _raise_for(rr, "Plex")
                calls += 1
        if missing and not by_section:
            raise PostError(f"No Plex library holds {missing[0]}; check the path mapping.")
        msg = f"asked Plex to rescan {many} ({calls} refresh{'es' if calls != 1 else ''}"
        msg += f", {whole} of them whole libraries)" if whole else ")"
        if missing:
            msg += f"; {len(missing)} folder{'s are' if len(missing) != 1 else ' is'} in no Plex library, e.g. {missing[0]}"
        return msg
    for i in range(0, n, MAX_PATHS_PER_POST):
        body = {"Updates": [{"Path": p, "UpdateType": "Created"} for p in paths[i:i + MAX_PATHS_PER_POST]]}
        r = await client.post(f"{_base(kind, url)}/Library/Media/Updated", json=body,
                              headers=_jf_headers(kind, token))
        _raise_for(r, SERVER_NAMES[kind])
    return f"asked {SERVER_NAMES[kind]} to rescan {many}"


async def test_server(client: httpx.AsyncClient, kind: str, cfg: dict) -> str:
    if not cfg.get("url") or not cfg.get("token"):
        raise PostError("Enter the address and the " + ("token" if kind == "plex" else "API key")
                        + ", then save, then Test.")
    if kind == "plex":
        r = await client.get(f"{cfg['url']}/library/sections",
                             headers={"X-Plex-Token": cfg["token"], "Accept": "application/json"})
        _raise_for(r, "Plex")
        n = len(((_json(r, "Plex").get("MediaContainer") or {}).get("Directory") or []))
        return f"Plex answered; it has {n} librar{'ies' if n != 1 else 'y'}."
    r = await client.get(f"{_base(kind, cfg['url'])}/System/Info", headers=_jf_headers(kind, cfg["token"]))
    _raise_for(r, SERVER_NAMES[kind])
    return f"{SERVER_NAMES[kind]} answered ({_json(r, SERVER_NAMES[kind]).get('ServerName') or 'server'})."


def failure_words(exc: BaseException, name: str) -> str:
    """Any failure of a call to a media server or the webhook, in plain words."""
    if isinstance(exc, PostError):
        return str(exc)
    return f"{name} could not be reached at that address."


def _raise_for(r: httpx.Response, name: str) -> None:
    if r.status_code in (401, 403):
        raise PostError(f"{name} refused the {'token' if name == 'Plex' else 'API key'}.")
    if r.status_code >= 400:
        raise PostError(f"{name} answered with error {r.status_code}.")


# --- webhook ------------------------------------------------------------------------------


def webhook_body(event: str, items: list[dict]) -> dict:
    return {"app": "mediamaster", "event": event, "count": len(items),
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "files": items[:MAX_FILES_PER_CALL], "truncated": len(items) > MAX_FILES_PER_CALL}


async def send_webhook(client: httpx.AsyncClient, url: str, event: str, items: list[dict]) -> None:
    r = await client.post(url, json=webhook_body(event, items))
    if r.status_code >= 400:
        raise PostError(f"The webhook answered with error {r.status_code}.")


# --- the notifier ---------------------------------------------------------------------------


class Notifier:
    """Collects events from any thread and sends them after DEBOUNCE quiet seconds."""

    def __init__(self, session_factory: Callable[[], Session], *, debounce: float | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._sf = session_factory
        self._debounce = DEBOUNCE if debounce is None else debounce
        self._transport = transport
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._pending: dict[str, dict[int, dict]] = {e: {} for e in EVENTS}
        self._handle: asyncio.TimerHandle | None = None
        self._task: asyncio.Task | None = None
        self.active = False
        self.status: dict[str, dict] = {}  # kind / "webhook" → last result

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def reload(self) -> None:
        """Re-read whether anything is set up (cheap; called after settings change)."""
        with self._sf() as db:
            s = servers_config(db)
            w = webhook_config(db)
        self.active = any(c["enabled"] for c in s.values()) or w["enabled"]

    def record(self, event: str, items: list[dict]) -> None:
        if not self.active or not items or self._loop is None or self._loop.is_closed():
            return
        with self._lock:
            bucket = self._pending[event]
            for it in items:
                bucket[it["id"]] = it
        self._loop.call_soon_threadsafe(self._arm)

    def _arm(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
        self._handle = self._loop.call_later(self._debounce, self._fire)

    def _fire(self) -> None:
        self._handle = None
        if self._task is not None and not self._task.done():
            self._arm()  # still sending the previous batch; try again after it
            return
        self._task = self._loop.create_task(self.flush())

    def _take(self) -> dict[str, list[dict]]:
        with self._lock:
            out = {e: list(b.values()) for e, b in self._pending.items() if b}
            self._pending = {e: {} for e in EVENTS}
        return out

    async def flush(self) -> dict:
        """Send one batch. Each server and the webhook is tried on its own: one failure is
        recorded in its status and never stops the others, and this never raises."""
        batch = self._take()
        if not batch:
            return {}
        result: dict[str, Any] = {}
        try:
            s, w = await asyncio.to_thread(self._load)
        except Exception:  # noqa: BLE001 - settings unreadable: nothing can be sent
            log.exception("media-server / webhook settings could not be read")
            return {}

        def note(key: str, ok: bool, msg: str) -> None:
            self.status[key] = {"ok": ok, "message": msg, "at": time.time()}
            result[key] = self.status[key]
            if not ok:
                log.warning("%s: %s", key, msg)

        try:
            async with client(self._transport) as http:
                applied = batch.get("applied") or []
                folders = sorted({str(PurePosixPath(it["dst"]).parent) for it in applied if it.get("dst")})
                if folders:
                    for kind, cfg in s.items():
                        if not cfg.get("enabled"):
                            continue
                        try:
                            note(kind, True, await refresh_server(http, kind, cfg, folders))
                        except Exception as exc:  # noqa: BLE001 - one server never stops the rest
                            note(kind, False, failure_words(exc, SERVER_NAMES[kind]))
                if w.get("enabled") and w.get("url"):
                    for event, items in batch.items():
                        if event not in w.get("events", EVENTS):
                            continue
                        try:
                            await send_webhook(http, w["url"], event, items)
                            note("webhook", True, f"sent {event} ({len(items)})")
                        except Exception as exc:  # noqa: BLE001
                            note("webhook", False, failure_words(exc, "The webhook"))
        except Exception:  # noqa: BLE001 - e.g. the client itself could not be made
            log.exception("sending media-server refresh / webhook failed")
        return result

    def _load(self) -> tuple[dict, dict]:
        with self._sf() as db:
            return servers_config(db), webhook_config(db)

    async def stop(self) -> None:
        if self._handle is not None:
            self._handle.cancel()
            self._handle = None
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


_notifier: Notifier | None = None


def set_notifier(n: Notifier | None) -> None:
    global _notifier
    _notifier = n


def get_notifier() -> Notifier | None:
    return _notifier


def record(event: str, items: list[dict]) -> None:
    """Thread-safe; a no-op unless the app runs a notifier with something set up."""
    n = _notifier
    if n is not None:
        n.record(event, items)
