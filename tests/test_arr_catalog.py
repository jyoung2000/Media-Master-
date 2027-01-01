"""Exercise the v3 title endpoints with offline HTTP responses."""

from contextlib import contextmanager

import httpx
import pytest
from fastapi import HTTPException

from mediamaster.arr.catalog import existing, lookup, resolve
from mediamaster.arr.client import Manager

POSTER = "https://artworks.thetvdb.com/banners/v4/series/42/posters/az-1.jpg"
MOVIE = {"id": 0, "tmdbId": 52, "title": "Drift", "year": 2021, "status": "released",
         "images": [{"coverType": "poster", "url": "/MediaCover/1/poster.jpg?apikey=private",
                     "remoteUrl": "https://image.tmdb.org/t/p/original/abc.jpg"}]}
SHOW = {"id": 11, "tvdbId": 42, "tmdbId": 73, "imdbId": "tt0123456", "title": "Night Train", "year": 2018,
        "seriesType": "anime", "remotePoster": POSTER, "overview": "An overnight trip.",
        "seasons": [{"seasonNumber": s} for s in (3, 1, 3, 0, 2)], "status": "continuing",
        "path": "/tv/private/", "images": [{"url": "/MediaCover/11/poster.jpg?apikey=private"}]}


@contextmanager
def manager(service, endpoint, query, payload):
    def respond(request):
        assert request.method == "GET"
        assert request.url.path == f"/api/v3/{endpoint}"
        assert dict(request.url.params) == query
        return httpx.Response(200, json=payload)

    with httpx.Client(base_url="https://manager.test/api/v3/", transport=httpx.MockTransport(respond)) as http:
        yield Manager(service, http)


def test_series_public_fields():
    with manager("sonarr", "series/lookup", {"term": "Night & day"}, [SHOW]) as server:
        assert lookup(server, " Night & day ") == [{
            "service": "sonarr", "external_id": 42, "title": "Night Train", "year": 2018,
            "tmdb_id": 73, "imdb_id": "tt0123456",
            "overview": "An overnight trip.", "poster": POSTER, "in_library": True,
            "seasons": [1, 2, 3], "series_type": "anime", "status": "continuing",
        }]


def test_search_order_and_limit():
    rows = [MOVIE, {**MOVIE, "title": "Duplicate"}, {"tmdbId": 72, "title": " "},
            *[dict(MOVIE, tmdbId=x) for x in (0, -3, False, "23", None, *range(1, 25))]]
    with manager("radarr", "movie/lookup", {"term": "Drift"}, rows) as server:
        items = lookup(server, "Drift")
    assert [r["external_id"] for r in items] == [52, *range(1, 20)]
    assert items[0] == {"service": "radarr", "external_id": 52, "title": "Drift",
                        "tmdb_id": 52, "imdb_id": None,
                        "year": 2021, "overview": "", "poster": "https://image.tmdb.org/t/p/original/abc.jpg",
                        "in_library": False, "seasons": [], "series_type": "standard", "status": "released"}


@pytest.mark.parametrize("poster", [
    "https://image.tmdb.org/t/p/a.jpg?apikey=secret", "https://image.tmdb.org.evil.test/p.jpg",
    "http://artworks.thetvdb.com/a.jpg", "https://image.tmdb.org@other.test/a.jpg",
    "https://other.test@image.tmdb.org/a.jpg", "https://image.tmdb.org/../private.jpg",
    "https://image.tmdb.org/a.jpg#secret", "//image.tmdb.org/a.jpg", {"url": "secret"},
])
def test_covers_and_optional_metadata(poster):
    row = dict(SHOW, remotePoster=poster, seriesType=[], seasons=[{}, None, {"seasonNumber": True}],
               year=0, status=[], overview={}, images=[None, *SHOW["images"], {"coverType": "banner", "url": POSTER}])
    with manager("sonarr", "series/lookup", {"term": "Night"}, [row]) as server:
        item, = lookup(server, "Night")
    assert item["year"] is None and item["poster"] is None and item["seasons"] == []
    assert item["series_type"] == "standard" and item["overview"] == item["status"] == ""


def test_resolve_by_provider_id():
    with manager("sonarr", "series/lookup", {"term": "tvdb:42"}, [SHOW]) as server:
        assert resolve(server, 42)["seasons"] == [1, 2, 3]
    with manager("radarr", "movie/lookup/tmdb", {"tmdbId": "52"}, MOVIE) as server:
        assert resolve(server, 52)["title"] == "Drift"


def test_new_series_without_internal_id():
    row = {"tvdbId": 42, "title": "Night Train", "imdbId": "tt1234?apikey=private", "tmdbId": False}
    with manager("sonarr", "series/lookup", {"term": "tvdb:42"}, [row]) as server:
        item = resolve(server, 42)
    assert not item["in_library"]
    assert item["imdb_id"] is None and item["tmdb_id"] is None


@pytest.mark.parametrize("rows", [
    [], [SHOW, SHOW], [dict(SHOW, tvdbId=43)], [dict(SHOW, title=None)], {}, [None],
])
def test_exact_selection_rejected(rows):
    with manager("sonarr", "series/lookup", {"term": "tvdb:42"}, rows) as server:
        with pytest.raises(HTTPException) as conflict:
            resolve(server, 42)
    assert conflict.value.status_code == 409
    assert "private" not in conflict.value.detail


@pytest.mark.parametrize("service,endpoint,field,record", [
    ("sonarr", "series", "tvdbId", SHOW), ("radarr", "movie", "tmdbId", dict(MOVIE, id=99)),
])
def test_existing_requires_exact_unique_library_record(service, endpoint, field, record):
    key = record[field]
    params = {field: str(key)}
    with manager(service, endpoint, params, []) as server:
        assert existing(server, key) is None
    with manager(service, endpoint, params, [record]) as server:
        assert existing(server, key) == record
    for rows in ([record, record], [dict(record, id=0)], [dict(record, id=True)],
                 [{**record, field: key + 1}], [{}], {}, [None]):
        with manager(service, endpoint, params, rows) as server:
            with pytest.raises(HTTPException) as conflict:
                existing(server, key)
        assert conflict.value.status_code == 409
        assert "private" not in conflict.value.detail
