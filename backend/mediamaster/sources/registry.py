"""Build provider instances and run the Settings "Test" action."""

from __future__ import annotations

from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.sources.base import NoKey, NotBuilt, SourceError
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.config_store import get_credentials
from mediamaster.sources.kitsu import KitsuProvider
from mediamaster.sources.scheduler import BACKGROUND, Scheduler
from mediamaster.sources.tmdb import TmdbProvider
from mediamaster.sources.tvmaze import TvmazeProvider


def _tmdb_key() -> str | None:
    with new_session() as db:
        return get_credentials(db, "tmdb").get("api_key")


def build_provider(source: str, scheduler: Scheduler, lane: int = BACKGROUND):
    settings = get_settings()
    if source == "tmdb":
        return TmdbProvider(scheduler, _tmdb_key, settings.tmdb_base_url, lane)
    if source == "tvmaze":
        return TvmazeProvider(scheduler, settings.tvmaze_base_url, lane)
    if source == "kitsu":
        return KitsuProvider(scheduler, settings.kitsu_base_url, lane)
    raise NotBuilt(source, f"{SOURCES[source].name} is not built yet; it arrives in a later "
                           "version of mediamaster.")


_OK = {
    "tmdb": "TMDB answered and accepted the key.",
    "tvmaze": "TVmaze answered. No key needed.",
    "kitsu": "Kitsu answered. No key needed.",
}


async def run_test(source: str, scheduler: Scheduler) -> dict:
    """One request through the scheduler (interactive lane, never waits out a pause)."""
    sdef = SOURCES[source]
    try:
        if source == "local":
            raise NotBuilt(source, "The local anime dataset is downloaded by a later version "
                                   "of mediamaster; it needs no network once it is there.")
        if source == "anidb":
            with new_session() as db:
                if not get_credentials(db, "anidb").get("client"):
                    raise NoKey(source, "AniDB needs the client name you registered there.")
        provider = build_provider(source, scheduler)
        await provider.test()
    except SourceError as exc:
        return {"ok": False, "result": exc.code, "message": exc.message}
    except ValueError as exc:  # malformed key text etc.
        return {"ok": False, "result": "error", "message": str(exc)}
    return {"ok": True, "result": "ok", "message": _OK.get(source, f"{sdef.name} answered.")}
