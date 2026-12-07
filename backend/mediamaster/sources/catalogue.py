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
    setup_url: str = ""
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
            setup_url="https://www.themoviedb.org/settings/api",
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
            setup_url="https://thetvdb.com/api-information/signup",
            key_help="Needed for TVDB. Leave it empty if you do not use TVDB.",
        ),
        SourceDef(
            "tvmaze", "TVmaze", frozenset({T}), NumberingScheme.SEASONS,
            # Anime and TV share this queue; one request at a time, two seconds apart.
            # TVmaze documents at least 20/10s but may impose a stricter temporary cap.
            limits=((5, 10.0),), concurrency=1, setup_url="https://www.tvmaze.com/api",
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
            setup_url="https://www.omdbapi.com/apikey.aspx",
            key_help="Needed for OMDb. A free key (1,000 requests a day) comes from "
                     "omdbapi.com.",
        ),
        SourceDef(
            "trakt", "Trakt", frozenset({M, T}), NumberingScheme.SEASONS,
            limits=((150, 300.0),), built=True,
            requires=(CredentialField("api_key", "Trakt Client ID"),),
            setup_url="https://developer.trakt.tv/apps",
            key_help="Create a Trakt app and paste its Client ID, not its Client Secret.",
            attribution=Attribution("mediaMaster uses Trakt but is not endorsed or certified by Trakt.",
                                    "https://trakt.tv/"),
        ),
        SourceDef(
            "moviemeter", "MovieMeter", frozenset({M}), NumberingScheme.NONE,
            limits=((1, 2.0),), built=True,
            requires=(CredentialField("api_key", "MovieMeter key"),),
            setup_url="https://www.moviemeter.nl/site/registerclient",
            key_help="Request a MovieMeter API key for non-commercial movie lookups.",
            attribution=Attribution("Dutch movie data from MovieMeter.nl.", "https://www.moviemeter.nl/"),
        ),
        SourceDef(
            "imdb", "IMDb (local dataset)", frozenset({M, T}), NumberingScheme.SEASONS,
            limits=(), built=True, setup_url="https://data.imdb.com/non-commercial-datasets/",
            attribution=Attribution("Information courtesy of IMDb (https://www.imdb.com). Used with permission.",
                                    "https://www.imdb.com/"),
        ),
        SourceDef("imdb_download", "IMDb dataset download", frozenset(), NumberingScheme.NONE,
                  limits=((1, 5.0),), concurrency=1, built=True),
        SourceDef(
            "anime_scraper", "Anime scraper (TVmaze)", frozenset({A}), NumberingScheme.SEASONS,
            limits=((5, 10.0),), concurrency=1, built=True,
            setup_url="https://www.tvmaze.com/api",
            attribution=Attribution("Anime metadata from TVmaze, CC BY-SA 4.0.", "https://www.tvmaze.com/"),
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
            setup_url="https://github.com/manami-project/anime-offline-database",
            attribution=Attribution(
                "anime-offline-database by manami-project (ODbL).",
                "https://github.com/manami-project/anime-offline-database",
            ),
            built=True,
        ),
        SourceDef(
            "anilist", "AniList", frozenset({A}), NumberingScheme.ENTRIES,
            limits=((15, 60.0),), setup_url="https://docs.anilist.co/",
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
            setup_url="https://anidb.net/software/add",
            key_help="Needed for AniDB. The client name you registered there.",
        ),
        SourceDef(
            "jikan", "MyAnimeList", frozenset({A}), NumberingScheme.ENTRIES,
            limits=((1, 1.0), (30, 60.0)), setup_url="https://docs.api.jikan.moe/",
            attribution=Attribution(
                "MyAnimeList data through the Jikan API (unofficial).", "https://jikan.moe/"
            ),
            built=True,
        ),
        SourceDef(
            "kitsu", "Kitsu", frozenset({A}), NumberingScheme.ENTRIES,
            limits=((2, 1.0),), setup_url="https://kitsu.docs.apiary.io/",
            attribution=Attribution("Anime data from Kitsu.", "https://kitsu.app/"),
            built=True,
        ),
    ]
}

DEFAULT_ORDER: dict[str, list[tuple[str, bool]]] = {
    "movie": [("tmdb", True), ("omdb", False), ("imdb", False), ("moviemeter", False), ("trakt", False)],
    "tv": [("tmdb", True), ("tvmaze", True), ("tvdb", False), ("imdb", False), ("trakt", False)],
    "anime": [
        ("local", True), ("kitsu", True), ("tmdb", True),
        ("anilist", False), ("anidb", False), ("jikan", False), ("tvdb", False),
        ("anime_scraper", False),
    ],
}

# AniDB connection settings kept in the settings table (SPEC §5.3: host and port configurable).
ANIDB_DEFAULTS = {"host": "api.anidb.net", "port": 9001, "client": "", "clientver": "1"}
