"""The install id (Phase 10 part 4, plan §6.2): a random hex id kept in the `setting` table under
`install_id`, made on first need. A backup holds it; the device and inode of a file are trusted
only when the backup's id is this install's id (plan §6.5)."""

from __future__ import annotations

import secrets

from sqlalchemy.orm import Session

from mediamaster.settings_store import get_setting, set_setting

SETTING_KEY = "install_id"


def install_id(db: Session) -> str:
    """This install's id. Made and stored on the first call; the same id on every later call."""
    value = get_setting(db, SETTING_KEY)
    if isinstance(value, str) and value:
        return value
    set_setting(db, SETTING_KEY, secrets.token_hex(16))
    db.commit()
    return get_setting(db, SETTING_KEY)
