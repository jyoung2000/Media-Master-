"""Request authentication: session cookie or X-Api-Key header."""

import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from mediamaster.config import get_settings
from mediamaster.db import get_db, new_session
from mediamaster.models import User, UserSession, utcnow
from mediamaster.security import new_token, token_hash, tokens_match
from mediamaster.settings_store import get_setting, set_setting

COOKIE_NAME = "mm_session"
API_KEY_HEADER = "X-Api-Key"
API_KEY_SETTING = "api_key_hash"


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    via: str  # "cookie" or "api_key"
    token_hash: str | None = None


def create_session(db: Session, user: User, response: Response) -> None:
    settings = get_settings()
    now = utcnow()
    db.execute(delete(UserSession).where(UserSession.expires_at <= now))
    token = new_token()
    max_age = int(timedelta(days=settings.session_days).total_seconds())
    db.add(
        UserSession(
            token_hash=token_hash(token),
            user_id=user.id,
            created_at=now,
            expires_at=now + timedelta(seconds=max_age),
        )
    )
    db.commit()
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax")


def rotate_api_key(db: Session) -> str:
    """Create a new API key; only its hash is stored. Returns the raw key once."""
    key = new_token()
    set_setting(db, API_KEY_SETTING, token_hash(key))
    db.commit()
    return key


def _principal(request: Request, db: Session) -> Principal | None:
    api_key = request.headers.get(API_KEY_HEADER)
    if api_key:
        stored = get_setting(db, API_KEY_SETTING)
        if stored and tokens_match(api_key, stored):
            user = db.scalars(select(User).order_by(User.id).limit(1)).first()
            if user is not None:
                return Principal(user.id, user.username, "api_key")
        return None
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    th = token_hash(token)
    row = db.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.token_hash == th, UserSession.expires_at > utcnow())
    ).first()
    if row is None:
        return None
    _, user = row
    return Principal(user.id, user.username, "cookie", th)


def require_auth(request: Request, db: Annotated[Session, Depends(get_db)]) -> Principal:
    principal = _principal(request, db)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    return principal


def require_auth_brief(request: Request) -> Principal:
    """Like require_auth, but releases the DB connection before returning.

    For long-lived responses (SSE) so an open stream never holds a pooled connection.
    """
    with new_session() as db:
        principal = _principal(request, db)
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    return principal


AuthDep = Annotated[Principal, Depends(require_auth)]
StreamAuthDep = Annotated[Principal, Depends(require_auth_brief)]
DbDep = Annotated[Session, Depends(get_db)]


class LoginThrottle:
    """Per-client limit on failed logins: `limit` failures per `window` seconds."""

    def __init__(self, limit: int = 5, window: float = 300.0) -> None:
        self.limit = limit
        self.window = window
        self._fails: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque[float]:
        q = self._fails.setdefault(key, deque())
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def retry_after(self, key: str) -> int:
        now = time.monotonic()
        with self._lock:
            q = self._recent(key, now)
            if len(q) < self.limit:
                if not q:
                    self._fails.pop(key, None)
                return 0
            return max(1, int(self.window - (now - q[0])) + 1)

    def fail(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._recent(key, now).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


login_throttle = LoginThrottle()
