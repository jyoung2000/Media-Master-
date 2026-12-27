"""Private, authenticated connections to the two *arr managers. No redirects with API keys."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy.orm import Session

from mediamaster.config import get_settings
from mediamaster.history import record
from mediamaster.models import JournalOp, SourceCredential, utcnow
from mediamaster.sources.secrets import decrypt_json, encrypt_json, register_secret

Service = Literal["sonarr", "radarr"]
NAMES = {"sonarr": "Sonarr", "radarr": "Radarr"}


def connection(db: Session, service: Service) -> dict:
    row = db.get(SourceCredential, service)
    return decrypt_json(get_settings().config_dir, row.data) if row else {}


def save(db: Session, service: Service, url: str, key: str) -> dict:
    url = url.strip().rstrip("/")
    key = key.strip()
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in ("http", "https") and parsed.hostname
                 and parsed.username is None and not parsed.query and not parsed.fragment
                 and "\\" not in url and not any(c.isspace() for c in url)
                 and parsed.port != 0)
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(422, "Enter the server URL without credentials, query or fragment.")
    old = connection(db, service)
    if not key and old.get("url") == url:
        key = old.get("api_key", "")
    if not key or not key.isascii() or not key.isprintable():
        raise HTTPException(422, "Enter the API key for this server.")
    config = {"url": url, "api_key": key}
    with connect(service, config) as manager:
        status = manager.read("system/status", dict)
        if str(status.get("appName", "")).lower() != service:
            raise HTTPException(422, f"Expected a {manager.name} server at this URL.")
        profiles = manager.profiles()
    data = encrypt_json(get_settings().config_dir, config)
    db.merge(SourceCredential(source_id=service, data=data, updated_at=utcnow()))
    action = "Updated" if old else "Connected"
    name = NAMES[service]
    record(db, "connection", f"{action} {name}", [
        JournalOp(op="connection", src=name, dst=action)] if config != old else [])
    return {"url": url, "profiles": len(profiles)}


class Manager:
    def __init__(self, service: Service, http: httpx.Client):
        self.service = service
        self.name = NAMES[service]
        self.http = http

    def read(self, path: str, shape: type = list, **params):
        response = self.http.get(path, params=params, timeout=90 if path == "release" else 12)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, shape) or (shape is list and not all(isinstance(x, dict) for x in data)):
            raise ValueError("Unexpected response")
        return data

    def send(self, path: str, body: dict) -> None:
        self.http.post(path, json=body).raise_for_status()

    def profiles(self):
        return {p["id"]: p for p in self.read("qualityprofile")}


@contextmanager
def connect(service: Service, config: dict):
    name = NAMES[service]
    if not config.get("api_key") or not config.get("url"):
        raise HTTPException(409, f"Connect {name} in Settings first.")
    register_secret(config["api_key"])
    try:
        with httpx.Client(base_url=config["url"] + "/api/v3/",
                          headers={"X-Api-Key": config["api_key"]},
                          follow_redirects=False, trust_env=False, timeout=20) as http:
            yield Manager(service, http)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            message = f"{name} refused the API key. Check Settings."
        elif exc.request.method == "POST" and exc.request.url.path.endswith("/release"):
            message = f"{name} refused the release ({status}). Check its queue before searching again."
        else:
            message = f"{name} returned HTTP {status}. Check the server URL and its logs."
        raise HTTPException(502, message) from None
    except httpx.RequestError as exc:
        detail = "Check its queue before retrying." if exc.request.method == "POST" else "Check the server URL."
        raise HTTPException(502, f"Could not reach {name}. {detail}") from None
    except (ValueError, KeyError, TypeError, AttributeError, httpx.InvalidURL):
        raise HTTPException(502, f"Unexpected response from {name}. Check its API v3 URL and version.") from None
