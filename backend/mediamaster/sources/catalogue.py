"""Static source catalogue (SPEC §5.3) and first-run defaults (§5.3 "Defaults on first run").

`limits` is the mediamaster rate: a list of (requests, seconds) windows, each at or
below half the published limit (§5.7 rule 1). The scheduler spaces requests by the
strictest window, so no window can ever be exceeded.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from mediamaster.sources.base import Attribution, Category, CredentialField, NumberingScheme

M, T, A = Category.MOVIE, Category.TV, Category.ANIME


@dataclass(frozen=True)
class SourceDef:
    id: str
    name: str
    categories: frozenset[Category]
    scheme: NumberingScheme
    limits: tuple[tuple[int, float], ...]
    requires: tuple[CredentialField, ...] = ()
    attribution: Attribution | None = None
    built: bool = False  # client exists in this version
    concurrency: int = 2  # §5.7 rule 2 default
    daily_cap: int | None = None  # §5.7 rule 6
    key_help: str = ""
    extra_settings: dict[str, str] = field(default_factory=dict)

    @property
    def needs_key(self) -> bool:
        return any(f.required for f in self.requires)

    @property
    def spacing(self) -> float:
        """Seconds between request starts at full rate (strictest window)."""
        return max((p / n for n, p in self.limits), default=0.0)

    def rate_text(self, factor: float = 1.0) -> str:
        n, p = min(self.limits, key=lambda w: w[0] / w[1]) if self.limits else (0, 1)
        eff = n * factor
        if p == 1:
            return f"{eff:g} per second"
        if p == 60:
            return f"{eff:g} per minute"
        return f"{eff:g} per {p:g} seconds"


SOURCES: dict[str, SourceDef] = {
    s.id: s
    for s in [
        SourceDef(
            "tmdb", "TMDB", frozenset({M, T, A}), NumberingScheme.SEASONS,
            limits=((20, 1.0),),
            requires=(CredentialField("api_key", "TMDB key"),),
            attribution=Attribution(
                "This product uses the TMDB API but is not endorsed or certified by TMDB.",
                "https://www.themoviedb.org/",
            ),
            built=True,
            key_help="Needed for TMDB. Free for personal use from themoviedb.org.",
        ),
        SourceDef(
            "tvdb", "TVDB", frozenset({T, A}), NumberingScheme.SEASONS,
            limits=((5, 1.0),),
            requires=(
                CredentialField("api_key", "TVDB key"),
                CredentialField("pin", "TVDB subscriber PIN", required=False),
            ),
            attribution=Attribution(
                "TV information and images are provided by TheTVDB.com, but we are not "
                "endorsed or certified by TheTVDB.com or its affiliates.",
                "https://thetvdb.com/",
            ),
            built=True,
            key_help="Needed for TVDB. Leave it empty if you do not use TVDB.",
        ),
        SourceDef(
            "tvmaze", "TVmaze", frozenset({T}), NumberingScheme.SEASONS,
            limits=((10, 10.0),),
            attribution=Attribution(
                "TV data from TVmaze, licensed CC BY-SA 4.0.", "https://www.tvmaze.com/"
            ),
            built=True,
        ),
        # OMDb: https://www.omdbapi.com/apikey.aspx (read 2026-11-28) lists "FREE! (1,000
        # daily limit)"; paid tiers and any per-second limit are not stated. Half the free
        # limit per §5.7 rule 1 (500 / day), and a low 1 / s since no rate is published.
        # Licence on the pages: "All content licensed under CC BY-NC 4.0".
        SourceDef(
            "omdb", "OMDb", frozenset({M}), NumberingScheme.NONE,
            limits=((1, 1.0),), daily_cap=500,
            requires=(CredentialField("api_key", "OMDb key"),),
            attribution=Attribution(
                "Movie data from the OMDb API, licensed CC BY-NC 4.0. Not endorsed by or "
                "affiliated with IMDb.com.",
                "https://www.omdbapi.com/",
            ),
            built=True,
            key_help="Needed for OMDb. A free key (1,000 requests a day) comes from "
                     "omdbapi.com.",
        ),
        # Phase 7: the optional speech model (SPEC §7) is one file from GitHub releases,
        # fetched only after the user turns spoken-language detection on. It is not a
        # metadata source (no categories); it goes through the scheduler like every download
        # (SPEC §5.7): one at a time, at most one request a minute, never retried in a loop.
        SourceDef(
            "speechmodel", "Speech model download", frozenset(), NumberingScheme.NONE,
            limits=((1, 60.0),), concurrency=1, built=True,
        ),
        SourceDef(
            "local", "Local anime dataset (works offline)", frozenset({A}),
            NumberingScheme.ENTRIES, limits=(),
            attribution=Attribution(
                "anime-offline-database by manami-project (ODbL).",
                "https://github.com/manami-project/anime-offline-database",
            ),
            built=True,
        ),
        SourceDef(
            "anilist", "AniList", frozenset({A}), NumberingScheme.ENTRIES,
            limits=((15, 60.0),),
            attribution=Attribution("Anime data from AniList.", "https://anilist.co/"),
            built=True,
        ),
        SourceDef(
            "anidb", "AniDB", frozenset({A}), NumberingScheme.ENTRIES,
            limits=((1, 4.0),), concurrency=1, daily_cap=200,
            requires=(
                CredentialField("client", "AniDB client name", secret=False),
                CredentialField("clientver", "AniDB client version", secret=False),
            ),
            attribution=Attribution("Anime data from AniDB.", "https://anidb.net/"),
            built=True,
            key_help="Needed for AniDB. The client name you registered there.",
        ),
        SourceDef(
            "jikan", "MyAnimeList", frozenset({A}), NumberingScheme.ENTRIES,
            limits=((1, 1.0), (30, 60.0)),
            attribution=Attribution(
                "MyAnimeList data through the Jikan API (unofficial).", "https://jikan.moe/"
            ),
            built=True,
        ),
        SourceDef(
            "kitsu", "Kitsu", frozenset({A}), NumberingScheme.ENTRIES,
            limits=((2, 1.0),),
            attribution=Attribution("Anime data from Kitsu.", "https://kitsu.app/"),
            built=True,
        ),
    ]
}

DEFAULT_ORDER: dict[str, list[tuple[str, bool]]] = {
    "movie": [("tmdb", True), ("omdb", False)],
    "tv": [("tmdb", True), ("tvmaze", True), ("tvdb", False)],
    "anime": [
        ("local", True), ("kitsu", True), ("tmdb", True),
        ("anilist", False), ("anidb", False), ("jikan", False), ("tvdb", False),
    ],
}

# AniDB connection settings kept in the settings table (SPEC §5.3: host and port configurable).
ANIDB_DEFAULTS = {"host": "api.anidb.net", "port": 9001, "client": "", "clientver": "1"}
