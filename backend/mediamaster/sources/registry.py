"""Build provider instances and run the Settings "Test" action."""

from __future__ import annotations

from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.sources.base import NoKey, NotBuilt, SourceError
from mediamaster.sources.anidb import AniDBProvider
from mediamaster.sources.anilist import AniListProvider
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.config_store import get_anidb, get_credentials
from mediamaster.sources.jikan import JikanProvider
from mediamaster.sources.anime_scraper import AnimeScraperProvider
from mediamaster.sources.moviemeter import MovieMeterProvider
from mediamaster.sources.trakt import TraktProvider
from mediamaster.sources.kitsu import KitsuProvider
from mediamaster.sources.omdb import OmdbProvider
from mediamaster.sources.scheduler import BACKGROUND, Scheduler
from mediamaster.sources.tmdb import TmdbProvider
from mediamaster.sources.tvdb import TvdbProvider
from mediamaster.sources.tvmaze import TvmazeProvider


def _api_key(source: str) -> str | None:
    with new_session() as db:
        return get_credentials(db, source).get("api_key")


def _tmdb_key() -> str | None:
    with new_session() as db:
        return get_credentials(db, "tmdb").get("api_key")


def _omdb_key() -> str | None:
    with new_session() as db:
        return get_credentials(db, "omdb").get("api_key")


def _tvdb_creds() -> dict:
    with new_session() as db:
        return get_credentials(db, "tvdb")


def _anidb_config() -> dict:
    with new_session() as db:
        return get_anidb(db)


def build_provider(source: str, scheduler: Scheduler, lane: int = BACKGROUND, trial: dict | None = None):
    """`trial`: credentials typed in Settings but not saved; only Test passes them (they are never stored)."""
    settings = get_settings()
    if trial:
        key = trial.get("api_key")
        if source == "tmdb":
            return TmdbProvider(scheduler, lambda: key, settings.tmdb_base_url, lane)
        if source == "omdb":
            return OmdbProvider(scheduler, lambda: key, settings.omdb_base_url, lane)
        if source == "tvdb":
            return TvdbProvider(scheduler, lambda: {**_tvdb_creds(), **trial}, settings.tvdb_base_url, lane)
        if source == "moviemeter":
            return MovieMeterProvider(scheduler, lambda: key, settings.moviemeter_base_url, lane)
        if source == "trakt":
            return TraktProvider(scheduler, lambda: key, settings.trakt_base_url, lane)
        if source == "anidb":
            return AniDBProvider(scheduler, lambda: {**_anidb_config(), **trial}, lane)
    if source == "tmdb":
        return TmdbProvider(scheduler, _tmdb_key, settings.tmdb_base_url, lane)
    if source == "anime_scraper":
        return AnimeScraperProvider(scheduler, settings.tvmaze_base_url, lane)
    if source == "tvmaze":
        return TvmazeProvider(scheduler, settings.tvmaze_base_url, lane)
    if source == "kitsu":
        return KitsuProvider(scheduler, settings.kitsu_base_url, lane)
    if source == "anilist":
        return AniListProvider(scheduler, settings.anilist_base_url, lane)
    if source == "jikan":
        return JikanProvider(scheduler, settings.jikan_base_url, lane)
    if source == "tvdb":
        return TvdbProvider(scheduler, _tvdb_creds, settings.tvdb_base_url, lane)
    if source == "omdb":
        return OmdbProvider(scheduler, _omdb_key, settings.omdb_base_url, lane)
    if source == "anidb":
        return AniDBProvider(scheduler, _anidb_config, lane)
    if source == "moviemeter":
        return MovieMeterProvider(scheduler, lambda: _api_key(source), settings.moviemeter_base_url, lane)
    if source == "trakt":
        return TraktProvider(scheduler, lambda: _api_key(source), settings.trakt_base_url, lane)
    if source == "imdb":
        from mediamaster.sources.imdb import ImdbProvider, index_path

        return ImdbProvider(index_path())
    if source == "local":
        from mediamaster.sources.local import LocalAnimeProvider

        return LocalAnimeProvider(new_session)
    raise NotBuilt(source, f"{SOURCES[source].name} is not built yet; it arrives in a later "
                           "version of mediamaster.")


_OK = {
    "tmdb": "TMDB answered and accepted the key.",
    "tvmaze": "TVmaze answered. No key needed.",
    "anime_scraper": "The anime source answered. No key needed.",
    "kitsu": "Kitsu answered. No key needed.",
    "anilist": "AniList answered. No key needed.",
    "jikan": "Jikan (MyAnimeList) answered. No key needed.",
    "tvdb": "TVDB answered and accepted the key.",
    "anidb": "AniDB answered and accepted the client name.",
    "omdb": "OMDb answered and accepted the key.",
    "moviemeter": "MovieMeter answered and accepted the key.",
    "trakt": "Trakt answered and accepted the Client ID.",
    "imdb": "The local IMDb index is ready. No key needed.",
}


async def run_test(source: str, scheduler: Scheduler, trial: dict | None = None) -> dict:
    """One request through the scheduler (interactive lane, never waits out a pause). With `trial` the
    typed, unsaved credentials are tried instead of the saved ones."""
    sdef = SOURCES[source]
    try:
        if source == "local":
            from mediamaster.anime.datasets import dataset_status

            with new_session() as db:
                st = dataset_status(db)
            if not st["ready"]:
                return {"ok": False, "result": "not_ready", "message": st["message"]}
            return {"ok": True, "result": "ok", "message": st["message"]}
        if source == "anidb" and not (trial or {}).get("client"):
            with new_session() as db:
                if not get_credentials(db, "anidb").get("client"):
                    raise NoKey(source, "AniDB needs the client name you registered there.")
        if trial is not None and not any(str(v).strip() for v in trial.values()):
            raise NoKey(source, "Type the key first.")
        provider = build_provider(source, scheduler, trial=trial)
        await provider.test()
    except SourceError as exc:
        return {"ok": False, "result": exc.code, "message": exc.message}
    except ValueError as exc:  # malformed key text etc.
        return {"ok": False, "result": "error", "message": str(exc)}
    msg = _OK.get(source, f"{sdef.name} answered.")
    if trial is not None:
        msg += " It is not saved yet: press Save to keep it."
    return {"ok": True, "result": "ok", "message": msg}
