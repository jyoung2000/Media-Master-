"""Key/value settings persisted in the `setting` table (JSON values)."""

import json
from typing import Any

from sqlalchemy.orm import Session

from mediamaster.models import Setting, utcnow

DEFAULTS: dict[str, Any] = {
    "dry_run": True,  # SPEC §13.4
}


def get_setting(db: Session, key: str) -> Any:
    row = db.get(Setting, key)
    if row is None:
        return DEFAULTS.get(key)
    return json.loads(row.value)


def set_setting(db: Session, key: str, value: Any) -> None:
    row = db.get(Setting, key)
    encoded = json.dumps(value)
    if row is None:
        db.add(Setting(key=key, value=encoded, updated_at=utcnow()))
    else:
        row.value = encoded
        row.updated_at = utcnow()
