"""Title discovery through manager lookups, independent of local file matches."""

from __future__ import annotations

import re

from fastapi import HTTPException

from mediamaster.arr.client import Manager

_PROVIDERS = {"radarr": ("movie", "tmdbId"), "sonarr": ("series", "tvdbId")}
# Only public image paths. Never pass through manager-relative covers, credentials,
# signed queries, or arbitrary origins embedded in a remote result.
_POSTER = re.compile(
    r"https://(?:image\.tmdb\.org|artworks\.thetvdb\.com|www\.thetvdb\.com|thetvdb\.com)"
    r"/[a-z0-9_./-]+\.(?:jpg|jpeg|png|webp)", re.ASCII | re.IGNORECASE,
)


def _positive(value) -> bool:
    return type(value) is int and 0 < value <= 2_147_483_647


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _poster(row: dict) -> str | None:
    candidates = [row.get("remotePoster")]
    images = row.get("images")
    if isinstance(images, list):
        for image in images:
            if isinstance(image, dict) and image.get("coverType") == "poster":
                candidates.extend((image.get("remoteUrl"), image.get("url")))
    for url in candidates:
        if isinstance(url, str) and len(url) <= 1024 and ".." not in url and _POSTER.fullmatch(url):
            return url
    return None


def public_title(manager: Manager, row: dict) -> dict | None:
    _, field = _PROVIDERS[manager.service]
    external_id = row.get(field)
    title = _text(row.get("title"))
    if not _positive(external_id) or not title:
        return None
    imdb = _text(row.get("imdbId"))
    tmdb = row.get("tmdbId")
    year = row.get("year")
    seasons = row.get("seasons")
    numbers = set()
    if manager.service == "sonarr" and isinstance(seasons, list):
        numbers = {s["seasonNumber"] for s in seasons
                   if isinstance(s, dict) and _positive(s.get("seasonNumber"))}
    kind = row.get("seriesType") if manager.service == "sonarr" else None
    return {
        "service": manager.service, "external_id": external_id, "title": title,
        "imdb_id": imdb if re.fullmatch(r"tt[0-9]+", imdb) else None,
        "tmdb_id": tmdb if _positive(tmdb) else None,
        "year": year if type(year) is int and 1000 <= year <= 9999 else None,
        "overview": _text(row.get("overview"))[:2000], "poster": _poster(row),
        "in_library": _positive(row.get("id")), "seasons": sorted(numbers),
        "series_type": kind if kind in ("anime", "daily") else "standard",
        "status": _text(row.get("status")),
    }


def lookup(manager: Manager, term: str) -> list[dict]:
    endpoint, _ = _PROVIDERS[manager.service]
    results = {}
    for row in manager.read(f"{endpoint}/lookup", term=term.strip()):
        item = public_title(manager, row)
        if item:
            results.setdefault(item["external_id"], item)
            if len(results) == 20:
                break
    return list(results.values())


def resolve(manager: Manager, external_id: int) -> dict:
    """Refetch the precise selection before an add. Never accept client metadata."""
    conflict = HTTPException(409, f"Could not verify this title in {manager.name}. Search again.")
    if not _positive(external_id):
        raise conflict
    try:
        if manager.service == "radarr":
            row = manager.read("movie/lookup/tmdb", dict, tmdbId=external_id)
        else:
            rows = manager.read("series/lookup", term=f"tvdb:{external_id}")
            if len(rows) != 1:
                raise conflict
            row = rows[0]
    except ValueError:
        raise conflict from None
    item = public_title(manager, row)
    if not item or item["external_id"] != external_id:
        raise conflict
    return item


def existing(manager: Manager, external_id: int) -> dict | None:
    """Only a valid empty list means this title can be added to the library."""
    endpoint, field = _PROVIDERS[manager.service]
    conflict = HTTPException(409, f"Could not verify the {manager.name} library entry. Refresh and try again.")
    if not _positive(external_id):
        raise conflict
    try:
        rows = manager.read(endpoint, **{field: external_id})
    except ValueError:
        raise conflict from None
    if not rows:
        return None
    if (len(rows) != 1 or not _positive(rows[0].get("id"))
            or not _positive(rows[0].get(field)) or rows[0][field] != external_id):
        raise conflict
    return rows[0]
