"""Process configuration read from the environment (prefix MEDIAMASTER_)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "dist"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MEDIAMASTER_", env_file=".env", extra="ignore")

    config_dir: Path = Path("/config")
    data_dir: Path = Path("/data")
    host: str = "0.0.0.0"
    port: int = 8642
    frontend_dir: Path = _REPO_FRONTEND
    # Set true when served behind HTTPS so the session cookie is marked Secure.
    cookie_secure: bool = False
    session_days: int = 30
    sse_heartbeat_seconds: float = 15.0
    log_level: str = "INFO"
    # Folders the UI may browse and watch rules may point into (SPEC §4.9).
    # Separated by ":" or ","; empty means data_dir.
    browse_roots: str = ""
    # Periodic rescans of watch rules (SPEC §4.1). Off in tests.
    watch_enabled: bool = True
    # Share links (jShare built in): the public share pages listen on their own port so the
    # admin UI on `port` is never what a tunnel or proxy exposes. 0 = no public listener
    # (links are still prepared, e.g. in tests). The transcode cache lives under config_dir
    # unless this points elsewhere.
    share_port: int = 8643
    share_cache_dir: Path | None = None
    # none | vaapi | auto (auto = vaapi when /dev/dri/renderD128 exists, falling back to CPU).
    share_hwaccel: str = "auto"
    anime_threshold: int = 60
    # TMDB key from the environment or .env (MEDIAMASTER_TMDB_API_KEY or TMDB_API_KEY).
    # A key entered in Settings → API keys takes precedence. Never logged.
    tmdb_api_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("MEDIAMASTER_TMDB_API_KEY", "TMDB_API_KEY"),
        repr=False,
    )
    # Base URLs, overridable for tests and mirrors.
    tmdb_base_url: str = "https://api.themoviedb.org/3"
    tvmaze_base_url: str = "https://api.tvmaze.com"
    kitsu_base_url: str = "https://kitsu.app/api/edge"
    anilist_base_url: str = "https://graphql.anilist.co"
    jikan_base_url: str = "https://api.jikan.moe/v4"
    tvdb_base_url: str = "https://api4.thetvdb.com/v4"
    omdb_base_url: str = "https://www.omdbapi.com/"
    moviemeter_base_url: str = "https://www.moviemeter.nl/api"
    trakt_base_url: str = "https://api.trakt.tv"
    # Offline anime datasets (SPEC §5.5), downloaded into <config_dir>/datasets at runtime,
    # stream-parsed into SQLite, then the downloaded file is removed. Weekly refresh.
    datasets_auto: bool = True
    datasets_first_delay_seconds: float = 120.0
    # Phase 5, SPEC §8.2 / §3.1: scheduled duplicate scan of the library roots (weekly).
    duplicate_scan_hours: float = 168.0
    # Phase 7, SPEC §7: opt-in spoken-language detection. The model is downloaded only after
    # the user turns detection on, into <config_dir>/models unless this points elsewhere.
    speech_model_dir: Path | None = None
    speech_model_url: str = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                             "asr-models/sherpa-onnx-whisper-tiny.tar.bz2")
    # Seconds the worker waits after new work before it starts (lets a scan settle).
    speech_start_delay_seconds: float = 30.0
    # Phase 9: probe ffmpeg's encoders in a background thread at startup (off in tests; the
    # first call that needs a result probes then).
    compress_probe_at_start: bool = True
    # Encoder effort is independent of the quality preset and verification thresholds.
    preserve_libraries: bool = True
    review_external_subtitles: bool = True
    compress_speed: Literal["fast", "efficient"] = "efficient"

    anime_offline_db_url: str = ("https://github.com/manami-project/anime-offline-database/"
                                 "releases/latest/download/anime-offline-database.jsonl")
    anime_lists_url: str = ("https://raw.githubusercontent.com/Anime-Lists/anime-lists/"
                            "master/anime-list-master.xml")

    @property
    def browse_root_paths(self) -> list[Path]:
        raw = [p.strip() for p in self.browse_roots.replace(",", ":").split(":") if p.strip()]
        return [Path(p) for p in raw] if raw else [self.data_dir]

    @property
    def db_path(self) -> Path:
        return self.config_dir / "mediamaster.db"

    @property
    def models_dir(self) -> Path:
        return self.speech_model_dir or (self.config_dir / "models")

    @property
    def log_dir(self) -> Path:
        return self.config_dir / "logs"


@lru_cache
def get_settings() -> Settings:
    return Settings()
