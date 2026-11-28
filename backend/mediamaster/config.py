"""Process configuration read from the environment (prefix MEDIAMASTER_)."""

from functools import lru_cache
from pathlib import Path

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

    @property
    def db_path(self) -> Path:
        return self.config_dir / "mediamaster.db"

    @property
    def log_dir(self) -> Path:
        return self.config_dir / "logs"


@lru_cache
def get_settings() -> Settings:
    return Settings()
