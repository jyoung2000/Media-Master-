"""Credentials at rest (SPEC §5.6): Fernet with a key file in /config, plus log redaction."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

_lock = threading.Lock()
_fernets: dict[Path, Fernet] = {}

# Values that must never appear in a log line. Filled when credentials are loaded.
_known_secrets: set[str] = set()

_QUERY_SECRET = re.compile(r"(?i)\b(api_key|apikey|key|token|pin|access_token)=([^&\s\"']+)")
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]+")


def key_path(config_dir: Path) -> Path:
    return config_dir / "secret.key"


def _fernet(config_dir: Path) -> Fernet:
    path = key_path(config_dir)
    with _lock:
        f = _fernets.get(path)
        if f is not None and path.exists():
            return f
        if not path.exists():
            config_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(Fernet.generate_key())
        f = Fernet(path.read_bytes().strip())
        _fernets[path] = f
        return f


def encrypt_json(config_dir: Path, data: dict) -> str:
    return _fernet(config_dir).encrypt(json.dumps(data).encode()).decode()


def decrypt_json(config_dir: Path, token: str) -> dict:
    try:
        return json.loads(_fernet(config_dir).decrypt(token.encode()))
    except (InvalidToken, ValueError):
        # Key file replaced or data damaged: treat as "not set" rather than failing.
        return {}


def register_secret(value: str | None) -> None:
    if value and len(value) >= 4:
        _known_secrets.add(value)


def redact(text: str) -> str:
    text = _QUERY_SECRET.sub(lambda m: f"{m.group(1)}=***", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} ***", text)
    for s in _known_secrets:
        if s in text:
            text = text.replace(s, "***")
    return text


class RedactingFilter(logging.Filter):
    """Handler filter: scrubs secrets from every record before it is written."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging
            return True
        clean = redact(msg)
        if clean != msg:
            record.msg, record.args = clean, None
        return True
