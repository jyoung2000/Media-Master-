"""A synthetic TMDB + TVmaze for offline identify tests (synthetic, not live-verified).

The real TmdbProvider and TvmazeProvider run unchanged on top of the real Scheduler; only
the HTTP transport is replaced by an httpx.MockTransport that answers from a small
catalogue of real titles (names, years and IDs only; episode lists are made up). Search
behaves like a plain keyword search: every query word must appear in a title.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import httpx

TMDB = "https://api.themoviedb.org/3"
TVMAZE = "https://api.tvmaze.com"


@dataclass
class Movie:
    id: int
    title: str
    year: int
    original: str | None = None
    alt: list[str] = field(default_factory=list)
    imdb: str | None = None
    runtime: int = 110
    popularity: float = 10.0


@dataclass
class Series:
    id: int
    title: str
    year: int
    seasons: dict[int, int]
    countries: list[str] = field(default_factory=lambda: ["US"])
    original: str | None = None
    alt: list[str] = field(default_factory=list)
    imdb: str | None = None
    tvdb: int | None = None
    tvmaze: int | None = None
    titles: dict[tuple[int, int], str] = field(default_factory=dict)
    daily_from: str | None = None  # season 1 airs daily from this date
    popularity: float = 10.0
    ended: bool = True

    def episodes(self) -> list[dict]:
        out = []
        start = dt.date(self.year, 1, 7)
        n = 0
        for s in sorted(self.seasons):
            for e in range(1, self.seasons[s] + 1):
                if self.daily_from and s == max(self.seasons):
                    air = dt.date.fromisoformat(self.daily_from) + dt.timedelta(days=e - 1)
                else:
                    air = start + dt.timedelta(days=7 * n)
                    n += 1
                out.append({"season_number": s, "episode_number": e,
                            "name": self.titles.get((s, e), f"Episode {e}"),
                            "air_date": air.isoformat(), "runtime": 45})
        return out


def _fold(t: str) -> list[str]:
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower().replace("'", "")
    return [w for w in re.split(r"[^a-z0-9]+", t) if w and w not in ("the", "a", "an", "and")]


def _hit(query: str, names: list[str | None]) -> bool:
    q = _fold(query)
    if not q:
        return False
    for n in names:
        if n and all(w in _fold(n) for w in q):
            return True
    return False


class World:
    def __init__(self, movies: list[Movie], series: list[Series]) -> None:
        self.movies = {m.id: m for m in movies}
        self.series = {s.id: s for s in series}
        self.calls: list[str] = []

    # --- TMDB ---------------------------------------------------------------------------
    def _tmdb(self, path: str, params: dict) -> tuple[int, object]:
        if path == "/configuration":
            return 200, {"images": {}}
        if path == "/search/movie":
            year = params.get("year")
            res = [m for m in self.movies.values()
                   if _hit(params.get("query", ""), [m.title, m.original, *m.alt])
                   and (not year or str(m.year) == year)]
            res.sort(key=lambda m: -m.popularity)
            return 200, {"page": 1, "results": [
                {"id": m.id, "title": m.title, "original_title": m.original or m.title,
                 "release_date": f"{m.year}-06-01", "popularity": m.popularity} for m in res[:20]],
                "total_results": len(res)}
        if path == "/search/tv":
            year = params.get("first_air_date_year")
            res = [s for s in self.series.values()
                   if _hit(params.get("query", ""), [s.title, s.original, *s.alt])
                   and (not year or str(s.year) == year)]
            res.sort(key=lambda s: -s.popularity)
            return 200, {"page": 1, "results": [
                {"id": s.id, "name": s.title, "original_name": s.original or s.title,
                 "first_air_date": f"{s.year}-01-07", "origin_country": s.countries,
                 "popularity": s.popularity} for s in res[:20]], "total_results": len(res)}
        m = re.fullmatch(r"/find/(.+)", path)
        if m:
            val, src = m.group(1), params.get("external_source")
            if src == "imdb_id":
                return 200, {"movie_results": [{"id": x.id} for x in self.movies.values() if x.imdb == val],
                             "tv_results": [{"id": x.id} for x in self.series.values() if x.imdb == val]}
            if src == "tvdb_id":
                return 200, {"movie_results": [],
                             "tv_results": [{"id": x.id} for x in self.series.values() if str(x.tvdb) == val]}
            return 200, {"movie_results": [], "tv_results": []}
        m = re.fullmatch(r"/movie/(\d+)", path)
        if m:
            mv = self.movies.get(int(m.group(1)))
            if mv is None:
                return 404, {"status_code": 34, "status_message": "not found"}
            return 200, {"id": mv.id, "title": mv.title, "original_title": mv.original or mv.title,
                         "release_date": f"{mv.year}-06-01", "status": "Released", "runtime": mv.runtime,
                         "imdb_id": mv.imdb, "external_ids": {"imdb_id": mv.imdb},
                         "alternative_titles": {"titles": [{"title": a} for a in mv.alt]}}
        m = re.fullmatch(r"/tv/(\d+)", path)
        if m:
            s = self.series.get(int(m.group(1)))
            if s is None:
                return 404, {"status_code": 34, "status_message": "not found"}
            eps = s.episodes()
            body = {"id": s.id, "name": s.title, "original_name": s.original or s.title,
                    "first_air_date": f"{s.year}-01-07", "status": "Ended" if s.ended else "Returning Series",
                    "origin_country": s.countries, "episode_run_time": [45],
                    "number_of_episodes": len(eps), "number_of_seasons": len([k for k in s.seasons if k > 0]),
                    "seasons": [{"season_number": n, "episode_count": c} for n, c in sorted(s.seasons.items())],
                    "external_ids": {"imdb_id": s.imdb, "tvdb_id": s.tvdb},
                    "alternative_titles": {"results": [{"title": a} for a in s.alt]}}
            for part in (params.get("append_to_response") or "").split(","):
                sm = re.fullmatch(r"season/(\d+)", part)
                if sm:
                    n = int(sm.group(1))
                    body[part] = {"season_number": n,
                                  "episodes": [e for e in eps if e["season_number"] == n]}
            return 200, body
        return 404, {"status_code": 34}

    # --- TVmaze -------------------------------------------------------------------------
    def _maze_show(self, s: Series, embed: bool) -> dict:
        body = {"id": s.tvmaze, "name": s.title, "premiered": f"{s.year}-01-07",
                "status": "Ended" if s.ended else "Running", "runtime": 45,
                "externals": {"thetvdb": s.tvdb, "imdb": s.imdb}}
        if embed:
            body["_embedded"] = {"episodes": [
                {"season": e["season_number"], "number": e["episode_number"], "name": e["name"],
                 "airdate": e["air_date"], "runtime": 45}
                for e in s.episodes() if e["season_number"] > 0]}
        return body

    def _tvmaze(self, path: str, params: dict) -> tuple[int, object]:
        if path == "/search/shows":
            res = [s for s in self.series.values() if s.tvmaze and _hit(params.get("q", ""), [s.title, *s.alt])]
            return 200, [{"score": 0.9, "show": self._maze_show(s, False)} for s in res[:10]]
        m = re.fullmatch(r"/shows/(\d+)", path)
        if m:
            s = next((x for x in self.series.values() if x.tvmaze == int(m.group(1))), None)
            if s is None:
                return 404, {"name": "Not Found"}
            return 200, self._maze_show(s, params.get("embed") == "episodes")
        return 404, {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        params = dict(request.url.params)
        self.calls.append(f"{request.url.host}{request.url.path}")
        if url.startswith(TMDB):
            status, body = self._tmdb(request.url.path.removeprefix("/3"), params)
        elif url.startswith(TVMAZE):
            status, body = self._tvmaze(request.url.path, params)
        else:
            status, body = 404, {}
        return httpx.Response(status, json=body)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


# --- the catalogue -----------------------------------------------------------------------

CATALOGUE = Path(__file__).resolve().parent / "corpus" / "catalogue.json"


def load_world(path: Path = CATALOGUE) -> World:
    data = json.loads(path.read_text())
    movies = [Movie(**m) for m in data["movies"]]
    series = []
    for s in data["series"]:
        s = dict(s)
        s["seasons"] = {int(k): v for k, v in s["seasons"].items()}
        s["titles"] = {tuple(int(x) for x in k.split("x")): v for k, v in s.get("titles", {}).items()}
        series.append(Series(**s))
    return World(movies, series)
