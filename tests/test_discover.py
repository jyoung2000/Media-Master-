"""Discovery uses the real app and encrypted settings, with offline v3 managers."""

import json
from copy import deepcopy

import httpx
import pytest

from test_arr import API, PRESETS, Managers, release, seed

FIND = API + "/discover/"
MOVIE = FIND + "radarr/51"
SERIES = FIND + "sonarr/42"
FILM = {"tmdbId": 51, "title": "Drift", "year": 2021, "status": "released"}
SHOW = {"tvdbId": 42, "title": "Night Train", "seriesType": "anime", "year": 2023,
        "seasons": [{"seasonNumber": n} for n in (0, 1, 2)]}


class Catalog(Managers):
    def __init__(self):
        super().__init__()
        self.profiles = deepcopy(PRESETS)
        low, group, disabled = self.profiles[0]["items"]
        low["quality"]["resolution"] = 720
        for item in group["items"]:
            item["quality"]["resolution"] = 1080
        disabled["quality"]["resolution"] = 2160
        self.films = {}
        self.shows = []
        self.failed = None
        self.bad_receipt = False

    def response(self, service, path, params, body=None):
        if path in ("movie", "series") and body is not None:
            self.writes.append((service, path, body))
            if path == "movie":
                self.films[51] = {**FILM, **body, "id": 21, "hasFile": False, "isAvailable": True}
                return {"id": 21, "tmdbId": 52} if self.bad_receipt else self.films[51]
            self.shows = [{**SHOW, **body, "id": 11}]
            return self.shows[0]
        if path == "series/lookup":
            assert params["term"] in ("Night", "tvdb:42")
            return self.shows or [SHOW]
        if path == "movie/lookup":
            assert params["term"] == "Drift"
            return [{**FILM, "remotePoster": "https://manager.test/media.jpg?apikey=private"}]
        if path == "movie/lookup/tmdb":
            assert params["tmdbId"] == "51"
            return FILM
        if path == "rootfolder":
            return [{"path": "/movies" if service == "radarr" else "/shows", "accessible": True},
                    {"path": "/offline", "accessible": False}]
        if path == "qualityprofile":
            if service == "radarr":
                return [dict(p, language={"name": "Original"}) for p in self.profiles]
            return self.profiles
        return super().response(service, path, params, body)


@pytest.fixture
def catalog(client, admin, monkeypatch):
    fake = Catalog()

    def respond(transport, request):
        assert request.url.host == "manager.test"
        assert request.headers["X-Api-Key"] == "private-key"
        service, _, path = request.url.path.lstrip("/").partition("/api/v3/")
        if (service, path) == fake.failed:
            return httpx.Response(503, text="private-key: manager.test unavailable")
        body = json.loads(request.content) if request.method == "POST" else None
        answer = fake.response(service, path, request.url.params, body)
        return httpx.Response(201 if body else 200, json=answer)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    for service in ("sonarr", "radarr"):
        result = client.put(f"{API}/settings/{service}", json={"url": f"http://manager.test/{service}",
                                                               "api_key": "private-key"})
        assert result.status_code == 200, result.text
    return fake


def details(client, url):
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert "private" not in response.text and "manager.test" not in response.text
    return response.json()


def add_body(client, url, scope):
    data = details(client, url)
    return {"revision": data["revision"], "root": data["roots"][0], "profile_id": 1, "scope": scope}


def test_discover_auth(client):
    for url in (FIND + "radarr?term=Drift", MOVIE):
        assert client.get(url).status_code == 401
    for url in (SERIES, SERIES + "/search"):
        assert client.post(url, json={}).status_code == 401


def test_lookup_and_partial_outage(client, catalog):
    catalog.failed = ("sonarr", "series/lookup")
    failure = client.get(FIND + "sonarr?term=Night")
    assert failure.status_code == 502
    assert "private" not in failure.text and "manager.test" not in failure.text
    film, = details(client, FIND + "radarr?term=Drift")
    assert film["external_id"] == 51 and not film["in_library"] and film["poster"] is None
    catalog.failed = None
    show, = details(client, FIND + "sonarr?term=Night")
    assert show["seasons"] == [1, 2]
    for url, folder in ((MOVIE, "/movies"), (SERIES, "/shows")):
        data = details(client, url)
        assert data["roots"] == [folder] and data["revision"] and not data["items"]
        assert [(p["id"], p["name"]) for p in data["profiles"]] == [(1, "HD"), (2, "UHD")]
        assert data["profiles"][0]["resolutions"] == [720, 1080]
        assert data["profiles"][0]["language"] == ("Original" if url == MOVIE else None)
        assert set(data["languages"]) == {"English", "Japanese", "Spanish"}
    assert not catalog.writes


@pytest.mark.parametrize("url,scope", [(MOVIE, "movie"), (SERIES, "firstSeason"), (SERIES, "all")])
def test_auto_add_once(client, catalog, url, scope):
    body = {**add_body(client, url, scope), "profile_id": 2}
    result = client.post(url, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["added"] and result.json()["automatic"]
    assert client.post(url, json=body).status_code == 409
    (service, path, sent), = catalog.writes
    assert sent["qualityProfileId"] == 2 and sent["rootFolderPath"] == body["root"] and sent["monitored"]
    options = sent["addOptions"]
    if url == MOVIE:
        assert (service, path, sent["tmdbId"]) == ("radarr", "movie", 51)
        assert options["searchForMovie"] and options["monitor"] == "movieOnly"
    else:
        assert (service, path, sent["tvdbId"], sent["seriesType"]) == ("sonarr", "series", 42, "anime")
        assert options["searchForMissingEpisodes"] and options["monitor"] == scope
        assert sent["monitorNewItems"] == ("all" if scope == "all" else "none")
    assert details(client, url)["title"]["in_library"]


def test_block_stale_or_unsafe_add(client, catalog):
    body = add_body(client, MOVIE, "movie")
    for patch in ({"root": "/offline"}, {"profile_id": 999}, {"audio": "English"},
                  {"subtitles": "English"}, {"scope": "all"}):
        assert client.post(MOVIE, json={**body, **patch}).status_code == 409
    catalog.profiles[0]["items"][0]["allowed"] = False
    assert client.post(MOVIE, json=body).status_code == 409
    fresh = add_body(client, MOVIE, "movie")
    assert client.delete(API + "/settings/radarr").status_code == 200
    config = {"url": "http://manager.test/radarr", "api_key": "private-key"}
    assert client.put(API + "/settings/radarr", json=config).status_code == 200
    assert client.post(MOVIE, json=fresh).status_code == 409
    assert not catalog.writes


def test_local_copy_arrives(client, catalog):
    body = add_body(client, MOVIE, "movie")
    seed()
    assert client.post(MOVIE, json=body).status_code == 409
    assert not catalog.writes


def test_wrong_add_receipt_never_retried(client, catalog):
    catalog.bad_receipt = True
    response = client.post(MOVIE, json=add_body(client, MOVIE, "movie"))
    assert response.status_code == 502
    assert len(catalog.writes) == 1


@pytest.mark.parametrize("url", [MOVIE, SERIES])
def test_manual_language_selection_and_request(client, catalog, url):
    body = {**add_body(client, url, "manual"), "audio": "English", "subtitles": "English"}
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["added"] and not response.json()["automatic"]
    (service, _, sent), = catalog.writes
    assert not sent["monitored"] and sent["addOptions"]["monitor"] == "none"
    assert not sent["addOptions"]["searchForMovie" if url == MOVIE else "searchForMissingEpisodes"]
    data = details(client, url)
    item = next(i for i in data["items"] if i["state"] == "missing")
    target = {"revision": data["revision"], "profile_id": 1, "key": item["key"], "subtitles": "English"}
    english = release(mappedMovieId=21, languages=[{"name": "English"}])
    catalog.releases = [english, release(mappedMovieId=21, title="Night.Train.JPN.English.Subtitles"),
                        {**english, "title": "Night.Train.untagged"}, {**english, "approved": False},
                        {**english, "approved": "false"}, {**english, "downloadAllowed": "false"}]
    search = url + "/search"
    if url == SERIES:
        owned = next(i for i in data["items"] if i["state"] == "owned")
        assert client.post(search, json={**target, "key": owned["key"]}).status_code == 409
    assert client.post(search, json={**target, "audio": "Made-up"}).status_code == 409
    assert len(client.post(search, json=target).json()["releases"]) == 2
    selected = client.post(search, json={**target, "audio": "English"})
    assert "private" not in selected.text
    result, = selected.json()["releases"]
    assert result["languages"] == ["English"] and result["title"] == english["title"]
    confirm = {"index": 0, "ticket": selected.json()["ticket"]}
    if url == SERIES:
        catalog.queue = [{"episodeId": 102}]
        assert client.post(API + "/request", json=confirm).status_code == 409
        assert len(catalog.writes) == 1
    else:
        assert client.post(API + "/request", json=confirm).status_code == 200
        assert client.post(API + "/request", json=confirm).status_code == 409
        assert catalog.writes[1:] == [(service, "release", {"guid": "private-indexer-id", "indexerId": 33})]
        log = client.get("/api/v1/history?kind=external")
        assert log.json()["total"] == 2 and "private" not in log.text and confirm["ticket"] not in log.text


def test_inconsistent_episode_never_grabbed(client, catalog, monkeypatch):
    body = add_body(client, SERIES, "manual")
    assert client.post(SERIES, json=body).status_code == 200
    original = catalog.response

    def respond(service, path, params, body=None):
        data = original(service, path, params, body)
        if path == "episode":
            data[1]["seriesId"] = 199
        return data

    monkeypatch.setattr(catalog, "response", respond)
    assert client.get(SERIES).status_code == 502
    assert len(catalog.writes) == 1
