"""Key/value settings persisted in the `setting` table (JSON values)."""

import json
from typing import Any

from sqlalchemy.orm import Session

from mediamaster.models import Setting, utcnow

DEFAULTS: dict[str, Any] = {
    "bulk_confirm": True,
    "dry_run": True,  # SPEC §13.4
    "hardlink_fallback": "fail",  # SPEC §4.6: copy | fail
    "anime_layout": "seasons",  # SPEC §4.9: seasons | entries
    # SPEC §5.7 rule 10: off = anime needs no network at all (episode titles left out).
    "anime_episode_titles": True,
    # Which series numbering the anime Series → Season layout follows (SPEC §5.5 mapping).
    "anime_season_source": "tmdb",  # tmdb | tvdb
    # SPEC §8.5 quarantine (called trash before Phase 8): removed duplicates move to
    # <data>/.mediamaster-trash/<date>/ so History can restore them. On by default since
    # Phase 8 (migration 0009 switches it on for existing installs too).
    "duplicate_trash": True,
    "quarantine_enabled": True,  # Only an explicit opt-out can enable permanent removal.
    "duplicate_trash_days": 7,
    "duplicate_scan_staging": False,  # §8.2: scopes are library roots, optionally staging
    "duplicate_editions": False,  # §8.1: different editions are not duplicates unless opted in
    # §8.3 keeper ranking: the order is the weight; preferences fill the codec / language steps.
    "duplicate_rank": {"order": ["resolution", "source", "hdr", "codec", "audio",
                                 "audio_language", "subtitle_language", "bitrate", "size"],
                       "codec": "hevc", "audio_language": "eng", "subtitle_language": "eng"},
    # Phase 7 (both on by default; a saved choice always wins): NFO files beside sorted media
    # (still nothing is written while Preview mode is on), and spoken-language detection for
    # untagged audio tracks (downloads its model once, on first start, when no choice is saved).
    "nfo_write": True,
    # Phase 8: how many recent changes History can revert (1 – 50).
    "history_keep": 10,
    "speech_detect": True,
    # Phase 9: Compress (plan docs/plans/phase9-plan.md §4.3).
    "compress_codec": "hevc",  # hevc | av1 (only when the probe finds an AV1 encoder)
    "compress_preset": "transparent",  # transparent | balanced | smaller
    "compress_min_saving": 10,  # percent, 1 – 90
    "compress_window": {"always": True, "start": "01:00", "end": "06:00"},
    "compress_verify_hashes": True,
    "compress_keep_originals_days": 7,  # -1 = manual only
    "compress_images": True,
    "compress_image_min_saving": 3,  # percent, 1 – 90
    "naming": {"preset": "plain", "movie": None, "tv": None, "colon": " - "},
}


ROLLBACK_DAYS = 7


def _retention(key: str, value: Any) -> Any:
    if key == "quarantine_enabled":
        return value is not False
    if key == "duplicate_trash_days" or (key == "compress_keep_originals_days" and value != -1):
        return max(ROLLBACK_DAYS, int(value))
    return value


def quarantine_enabled(db: Session) -> bool:
    """Read the current policy even in long-lived removal jobs. Fail closed on unknown values."""
    from sqlalchemy import select

    return db.scalar(select(Setting.value).where(Setting.key == "quarantine_enabled")) != "false"


def get_setting(db: Session, key: str) -> Any:
    if key == "duplicate_permanent":
        return not quarantine_enabled(db)
    if key == "duplicate_trash":
        return quarantine_enabled(db)
    row = db.get(Setting, key)
    if row is None:
        return DEFAULTS.get(key)
    return _retention(key, json.loads(row.value))


def set_setting(db: Session, key: str, value: Any) -> None:
    row = db.get(Setting, key)
    encoded = json.dumps(_retention(key, value))
    if row is None:
        db.add(Setting(key=key, value=encoded, updated_at=utcnow()))
    else:
        row.value = encoded
        row.updated_at = utcnow()
