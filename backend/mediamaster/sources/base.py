"""Provider interface and shared types (SPEC §5.2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


class Category(StrEnum):
    MOVIE = "movie"
    TV = "tv"
    ANIME = "anime"


class Kind(StrEnum):
    MOVIE = "movie"
    SERIES = "series"


class NumberingScheme(StrEnum):
    SEASONS = "seasons"
    ENTRIES = "entries"
    NONE = "none"


@dataclass(frozen=True)
class CredentialField:
    name: str  # "api_key", "client", ...
    label: str
    secret: bool = True
    required: bool = True


@dataclass(frozen=True)
class Attribution:
    text: str
    url: str


@dataclass
class Candidate:
    source: str
    ext_id: str
    kind: Kind
    title: str
    year: int | None = None
    original_title: str | None = None
    alt_titles: list[str] = field(default_factory=list)
    popularity: float | None = None
    countries: list[str] = field(default_factory=list)  # ISO 3166-1, when the source says


@dataclass
class Details:
    source: str
    ext_id: str
    kind: Kind
    title: str
    year: int | None = None
    original_title: str | None = None
    alt_titles: list[str] = field(default_factory=list)
    status: str | None = None  # "ended" | "airing" | "unknown"
    runtime_minutes: int | None = None
    countries: list[str] = field(default_factory=list)
    episode_count: int | None = None
    season_count: int | None = None
    external_ids: dict[str, str] = field(default_factory=dict)
    certification: str | None = None  # US rating (G, PG-13, TV-Y7 …), when the source has it
    collection: str | None = None  # the movie's collection name, when it belongs to one


@dataclass
class EpisodeRef:
    season: int | None
    episode: int | None
    absolute: int | None
    title: str | None
    air_date: str | None
    runtime_minutes: int | None = None


class Provider(Protocol):
    id: str
    categories: set[Category]
    scheme: NumberingScheme
    requires: list[CredentialField]
    attribution: Attribution

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]: ...
    async def details(self, ext_id: str) -> Details: ...
    async def episodes(self, ext_id: str) -> list[EpisodeRef]: ...
    async def external_ids(self, ext_id: str) -> dict[str, str]: ...


# --- Errors. Every message is plain words; the UI shows them as they are. ---


class SourceError(Exception):
    code = "error"

    def __init__(self, source: str, message: str) -> None:
        super().__init__(message)
        self.source = source
        self.message = message


class NoKey(SourceError):
    code = "no_key"


class BadKey(SourceError):
    code = "bad_key"
    body: str | None = None  # the refusing answer's body, when the scheduler had one


class NotReachable(SourceError):
    code = "not_reachable"


class SourcePaused(SourceError):
    code = "paused"

    def __init__(self, source: str, message: str, until: float) -> None:
        super().__init__(source, message)
        self.until = until


class DailyCapReached(SourceError):
    code = "daily_cap"


class NotFound(SourceError):
    code = "not_found"


class NotBuilt(SourceError):
    code = "not_built"


def year_of(date: str | None) -> int | None:
    if date and len(date) >= 4 and date[:4].isdigit():
        return int(date[:4])
    return None
