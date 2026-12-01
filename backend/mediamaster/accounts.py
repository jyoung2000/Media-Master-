"""The one account: its default, and the mark that says it is still the default.

A new install signs in with **admin / admin** (user request 2026-11-30) so the app can be opened
without setting anything up first. That is a known-weak default, so it is marked as such while it
lasts: `GET /setup` reports it, Settings shows a warning, and the log says so at start-up. The
mark is cleared the moment the username or the password is changed, either in Settings or by the
first-run wizard, and a restart never puts the default back.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from mediamaster.models import User
from mediamaster.security import hash_password
from mediamaster.settings_store import get_setting, set_setting

log = logging.getLogger(__name__)

DEFAULT_USERNAME = "admin"
DEFAULT_PASSWORD = "admin"
DEFAULT_FLAG = "default_credentials"

WARNING = ("The sign-in is still the default admin / admin. Change the username and password in "
           "Settings.")


def using_default(db: Session) -> bool:
    """True while the sign-in has never been changed."""
    return bool(get_setting(db, DEFAULT_FLAG))


def mark_changed(db: Session) -> None:
    """The sign-in is the user's own now; the caller commits."""
    set_setting(db, DEFAULT_FLAG, False)


def the_account(db: Session) -> User | None:
    """The single account, or None before it is made."""
    return db.scalars(select(User).order_by(User.id).limit(1)).first()


def ensure_default_account(db: Session) -> bool:
    """Make the default account when there is none. Returns True when it was just made.

    Called at start-up. A database that already has an account is left exactly as it is, so a
    changed password is never overwritten by a restart.
    """
    if (db.scalar(select(func.count()).select_from(User)) or 0) > 0:
        return False
    db.add(User(username=DEFAULT_USERNAME, password_hash=hash_password(DEFAULT_PASSWORD)))
    set_setting(db, DEFAULT_FLAG, True)
    db.commit()
    return True


def warn_if_default(db: Session) -> None:
    if using_default(db):
        log.warning(WARNING)
