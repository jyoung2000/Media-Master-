"""Source links for a file (Phase 10 part 3, plan §8.8). Built on the server from stored IDs only,
https only. A value read from a response or a file is never passed through.

The builders are in this one module, one function per source (the plan asked for them in each
provider module; see session-notes.md, Deviations). Templates are in docs/providers.md. The ids
are checked against a pattern before they go into a URL."""

from __future__ import annotations

import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from mediamaster.models import Identity, Match, MediaFile

_NUM = re.compile(r"^[0-9]{1,12}$")
_ALNUM = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_IMDB = re.compile(r"^tt[0-9]{1,10}$")


def _ok(pattern: re.Pattern, value) -> str | None:
    s = str(value).strip() if value is not None else ""
    return s if s and pattern.match(s) else None


def tmdb_movie(i) -> str | None:
    v = _ok(_NUM, i)
    return f"https://www.themoviedb.org/movie/{v}" if v else None


def tmdb_series(i) -> str | None:
    v = _ok(_NUM, i)
    return f"https://www.themoviedb.org/tv/{v}" if v else None


def tmdb_episode(i, season, episode) -> str | None:
    v = _ok(_NUM, i)
    if not v or not isinstance(season, int) or not isinstance(episode, int) or season < 0 or episode < 0:
        return None
    return f"https://www.themoviedb.org/tv/{v}/season/{season}/episode/{episode}"


def tvmaze_series(i) -> str | None:
    v = _ok(_NUM, i)
    return f"https://www.tvmaze.com/shows/{v}" if v else None


def tvmaze_episode(episode_id) -> str | None:
    v = _ok(_NUM, episode_id)
    return f"https://www.tvmaze.com/episodes/{v}" if v else None


def tvdb_series(i) -> str | None:
    v = _ok(_NUM, i)
    return f"https://thetvdb.com/dereferrer/series/{v}" if v else None


def imdb_title(i) -> str | None:
    v = _ok(_IMDB, i)
    return f"https://www.imdb.com/title/{v}/" if v else None


def anilist_anime(i) -> str | None:
    v = _ok(_NUM, i)
    return f"https://anilist.co/anime/{v}" if v else None


def anidb_anime(i) -> str | None:
    v = _ok(_NUM, i)
    return f"https://anidb.net/anime/{v}" if v else None


def mal_anime(i) -> str | None:
    v = _ok(_NUM, i)
    return f"https://myanimelist.net/anime/{v}" if v else None


def kitsu_anime(i) -> str | None:
    v = _ok(_NUM, i)
    return f"https://kitsu.app/anime/{v}" if v else None


SERIES_LABELS = {"tmdb": "TMDB", "tvmaze": "TVmaze", "tvdb": "TVDB", "imdb": "IMDb", "anilist": "AniList",
                 "anidb": "AniDB", "mal": "MyAnimeList", "kitsu": "Kitsu"}


def _ids(identity: Identity | None) -> dict:
    if identity is None:
        return {}
    try:
        raw = json.loads(identity.external_ids or "{}")
    except (TypeError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _series_url(source: str, value) -> str | None:
    return {"tmdb": tmdb_series, "tvmaze": tvmaze_series, "tvdb": tvdb_series, "imdb": imdb_title,
            "anilist": anilist_anime, "anidb": anidb_anime, "mal": mal_anime, "kitsu": kitsu_anime}.get(
        source, lambda _v: None)(value)


def links_for(db: Session, m: MediaFile) -> list[dict]:
    """Links for a file: the episode or movie, the series, and every other known id (plan §8.8)."""
    match = db.scalar(select(Match).where(Match.media_file_id == m.id))
    identity = db.get(Identity, match.identity_id) if match is not None and match.identity_id else None
    ids = _ids(identity)
    out: list[dict] = []
    seen: set[str] = set()

    def add(label: str, url: str | None, kind: str) -> None:
        if url and url.startswith("https://") and url not in seen:
            seen.add(url)
            out.append({"label": label, "url": url, "kind": kind})

    season, episodes = (match.season if match else None), []
    try:
        episodes = json.loads(match.episodes) if match and match.episodes else []
    except (TypeError, ValueError):
        episodes = []
    episode = next((e for e in episodes if isinstance(e, int)), None)
    if identity is not None and identity.kind == "movie":
        add("TMDB", tmdb_movie(ids.get("tmdb")), "movie")
        add("IMDb", imdb_title(ids.get("imdb")), "movie")
    elif identity is not None:
        if episode is not None and season is not None:
            add("TMDB", tmdb_episode(ids.get("tmdb"), season, episode), "episode")
        for src, label in SERIES_LABELS.items():
            if src == "tmdb" and episode is not None:
                continue
            url = _series_url(src, ids.get(src))
            add(label, url, "series")
    for src, label in SERIES_LABELS.items():
        if identity is not None and identity.kind == "movie" and src not in ("tmdb", "imdb"):
            add(label, _series_url(src, ids.get(src)), "movie")
    return out
