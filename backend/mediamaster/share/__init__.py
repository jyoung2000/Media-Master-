"""Share links (jShare built into mediaMaster).

Right-click a file, Share: a link with a player page, movie/show info and Discord/iMessage
embeds. Links name the file by its identity, so they keep working after Compress, sort, move
and rename. See web.py (routes), media.py (preparing), locate.py (following the file).
"""

from __future__ import annotations

import logging

log = logging.getLogger("mediamaster.share")


def start(settings, loop=None) -> None:
    """`loop` is mediaMaster's event loop: online lookups go through its source scheduler."""
    from . import config, media, web

    config.MAIN_LOOP = loop
    try:
        media.start()
        web.start_public(settings.share_port, settings.host)
    except Exception:  # noqa: BLE001 - sharing never stops mediaMaster from starting
        log.exception("share links could not start")


def stop() -> None:
    from . import media, web

    from . import config

    web.stop_public()
    media.stop()
    config.MAIN_LOOP = None
