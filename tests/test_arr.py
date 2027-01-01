"""API through the real app, SQLite and encrypted store, with offline *arr HTTP responses."""

import json

import httpx
import pytest

from mediamaster.arr.library import Item
from mediamaster.arr.releases import candidates
from mediamaster.db import new_session
from mediamaster.filemgr.locks import set_folder_lock
from mediamaster.models import Identity, Match, MediaFile, PlanRow, SourceCredential, utcnow

API = "/api/v1/arr"
PRESETS = [
    {"id": 1, "name": "HD", "upgradeAllowed": True,
     "items": [{"quality": {"id": 1}, "allowed": True},
               {"items": [{"quality": {"id": 2}}, {"quality": {"id": 3}}], "allowed": True},
               {"quality": {"id": 4}, "allowed": False}]},
    {"id": 2, "name": "UHD", "upgradeAllowed": True,
     "items": [{"quality": {"id": 1}, "allowed": False},
               {"quality": {"id": 2}, "allowed": False},
               {"quality": {"id": 4}, "allowed": True}]},
]
SHOW = {"id": 11, "tvdbId": 42, "title": "Night Train", "qualityProfileId": 1}
MOVIE = {"id": 21, "tmdbId": 51, "title": "Drift", "year": 2021, "collection": {"tmdbId": 50},
         "qualityProfileId": 1, "hasFile": True, "movieFile": {
             "id": 7, "quality": {"quality": {"id": 1, "name": "HDTV-720p"}}}}
SEARCH = {"identity_id": 1, "key": "s:11:102:S01E02", "state": "missing", "profile_id": 1,
          "audio": "Japanese", "subtitles": "English"}


def seed():
    with new_session() as db:
        for i, (title, kind, ext) in enumerate([("Night Train", "series", "tv/41"),
                                                 ("Drift", "movie", "movie/51")], start=1):
            cat = "tv" if i == 1 else "movie"
            path = "/library/" + title + "/" + title + (".S01E01.mkv" if i == 1 else ".mkv")
            db.add(Identity(id=i, category=cat, kind=kind, title=title, source="tmdb", ext_id=ext,
                            year=2021, external_ids='{"tvdb":"42"}' if i == 1 else "{}"))
            db.add(MediaFile(id=i, path=path, unit_path=path, unit_kind="file", role="video", dev=1, inode=i,
                             size=1024, mtime=1, state="applied", category=cat))
            db.flush()
            db.add(Match(media_file_id=i, identity_id=i, season=1 if i == 1 else None,
                         episodes="[1, 3]" if i == 1 else "[]", score=100, method="test", decided_by="user"))
        db.commit()


def episode(n):
    return {"id": 100 + n, "seasonNumber": 1, "episodeNumber": n, "title": f"Chapter {n}",
            "airDateUtc": "2099-01-02T00:00:00Z" if n == 5 else "2020-01-01T00:00:00Z",
            "hasFile": n == 1, "episodeFile": MOVIE["movieFile"] if n == 1 else None}


def release(**changes):
    return {"title": "Night.Train.S01E02.ENG.SUBS", "guid": "private-indexer-id", "indexerId": 33,
            "size": 2345000000, "approved": True, "downloadAllowed": True, "indexer": "Offline",
            "quality": {"quality": {"id": 2, "name": "WEBDL-1080p"}},
            "languages": [{"name": "Japanese"}], "mappedSeriesId": 11,
            "mappedEpisodeInfo": [{"id": 102}], **changes}


class Managers:
    def __init__(self):
        self.writes = []
        self.queue = []
        self.releases = [release()]
        self.films = {51: MOVIE, 52: {**MOVIE, "id": 22, "tmdbId": 52, "hasFile": False,
                                     "movieFile": None, "title": "Drift II", "year": 2022}}
        self.shows = [SHOW]

    def response(self, service, path, params, body=None):
        if body is not None:
            self.writes.append((service, path, body))
            if path == "movie":
                self.films[53] = {**body, "id": 23, "hasFile": False}
            return {}
        if path == "system/status":
            return {"appName": service.capitalize()}
        if path == "qualityprofile":
            return PRESETS
        if path == "language":
            return [{"name": s} for s in ("English", "Japanese", "Spanish", "Unknown")]
        if path == "rootfolder":
            return [{"path": "/movies"}]
        if path == "series":
            assert params["tvdbId"] == "42"
            return self.shows
        if path == "episode":
            assert params["seriesId"] == "11" and params["includeEpisodeFile"] == "true"
            return [episode(n) for n in range(1, 6)]
        if path == "queue/details":
            return self.queue
        if path == "release":
            assert ("episodeId" if service == "sonarr" else "movieId") in params
            return self.releases
        if path == "movie":
            tid = int(params["tmdbId"])
            return [self.films[tid]] if tid in self.films else []
        if path == "collection":
            assert params["tmdbId"] == "50"
            return [{"tmdbId": 50, "title": "Drift Collection", "movies": [
                {"tmdbId": tid, "title": name, "year": 1970 + tid, "isExisting": tid in self.films,
                 "isExcluded": tid == 54}
                for tid, name in enumerate(["Drift", "Drift II", "Drift III", "Drift IV"], 51)]}]
        if path == "movie/lookup/tmdb":
            assert params["tmdbId"] == "53"
            return {"tmdbId": 53, "title": "Drift III", "year": 2023}
        raise AssertionError(path)


@pytest.fixture
def managers(client, admin, monkeypatch):
    seed()
    fake = Managers()

    def respond(transport, request):
        assert request.headers["X-Api-Key"] == "offline-test-only"
        assert request.url.host == "manager.test"
        service, _, path = request.url.path.lstrip("/").partition("/api/v3/")
        answer = fake.response(service, path, request.url.params, json.loads(request.content)
                               if request.method == "POST" else None)
        return httpx.Response(200, json=answer)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    for service in ("sonarr", "radarr"):
        result = client.put(f"{API}/settings/{service}", json={"url": f"http://manager.test/{service}/",
                                                               "api_key": "offline-test-only"})
        assert result.status_code == 200, result.text
        assert "offline-test-only" not in result.text
    return fake


def test_auth(client):
    assert client.get(API + "/settings").status_code == 401
    assert client.post(API + "/folder-titles", json={"folder": "/library"}).status_code == 401
    assert client.post(API + "/library", json={"file_id": 1}).status_code == 401
    assert client.post(API + "/request", json={"ticket": "bad", "index": 0}).status_code == 401


def test_connections(client, managers):
    with new_session() as db:
        assert "offline-test-only" not in db.get(SourceCredential, "sonarr").data
    assert client.get(API + "/settings").json()["sonarr"] == "http://manager.test/sonarr"
    assert client.get(API + "/options/sonarr").json()["languages"] == ["English", "Japanese", "Spanish"]
    for url in ("http://other.test", "http://user:pass@manager.test", "file:///key"):
        assert client.put(API + "/settings/sonarr", json={"url": url}).status_code == 422
    assert client.delete(API + "/settings/sonarr").status_code == 200
    assert client.post(API + "/library", json={"file_id": 1}).status_code == 409
    logs = client.get("/api/v1/history?kind=connection").json()["items"]
    assert [c["title"] for c in logs] == ["Disconnected Sonarr", "Connected Radarr", "Connected Sonarr"]
    for c in logs:
        detail = client.get(f"/api/v1/history/{c['id']}")
        assert not c["revertible"] and "offline-test-only" not in detail.text and "manager.test" not in detail.text


def test_folder_titles(client, admin):
    # Browsing a library needs no Sonarr/Radarr connection or network access.
    seed()
    with new_session() as db:
        src = db.get(MediaFile, 1).path
        db.add(PlanRow(media_file_id=1, action="hardlink", src=src,
                       dst="/shows/A_100%/Season 1/E1.mkv", status="applied"))
        for i, path in enumerate(["/library/Night Train/Season 2/E3.mkv",
                                  "/shows/AX1000/Film.mkv", "/shows/A_100%/Gone.mkv"], 3):
            db.add(MediaFile(id=i, path=path, unit_path=path, unit_kind="file", role="video",
                             dev=1, inode=i, size=2000, mtime=1, state="applied",
                             gone_at=utcnow() if i == 5 else None))
            db.flush()
            db.add(Match(media_file_id=i, identity_id=1 if i == 3 else 2,
                         score=100, method="test", decided_by="user"))
        db.commit()

    def titles(folder):
        result = client.post(API + "/folder-titles", json={"folder": folder})
        assert result.status_code == 200
        return result.json()["titles"]

    show = {"identity_id": 1, "title": "Night Train", "year": 2021, "kind": "series"}
    film = {"identity_id": 2, "title": "Drift", "year": 2021, "kind": "movie"}
    assert titles("/library/") == [film, show]
    assert titles("/library/Night Train") == titles("/shows/A_100%") == [show]
    assert titles("/shows/a_100%") == titles("/library/Night") == []
    assert client.post(API + "/folder-titles", json={"folder": ""}).status_code == 422


def test_folder_titles_deduplicate_provider_ids_only(client, admin):
    seed()
    with new_session() as db:
        for i, tvdb in [(3, 42), (4, 64)]:
            path = f"/library/TV/{i}/Pilot.mkv"
            db.add(Identity(id=i, title="Night Train", year=2021, kind="series", category="tv",
                            source="tvmaze", ext_id=str(i), external_ids=json.dumps({"tvdb": tvdb})))
            db.add(MediaFile(id=i, path=path, unit_path=path, unit_kind="file", role="video",
                             dev=1, inode=i, size=2000, mtime=1, state="applied"))
            db.flush()
            db.add(Match(media_file_id=i, identity_id=i, score=100, method="test", decided_by="user"))
        db.commit()
    titles = client.post(API + "/folder-titles", json={"folder": "/library"}).json()["titles"]
    assert [t["identity_id"] for t in titles] == [2, 1, 4]


def test_missing(client, managers):
    managers.queue = [{"episodeId": 104}]
    for selection in ({"folder": "/library/Night Train"}, {"file_id": 1}, {"identity_id": 1}):
        data = client.post(API + "/library", json=selection).json()
        assert [x["state"] for x in data["items"]] == ["owned", "missing", "local", "queued", "upcoming"]
        assert data["items"][0]["quality"] == "HDTV-720p"
    assert client.post(API + "/library", json={"folder": "/library"}).status_code == 409
    managers.shows = [{**SHOW, "tvdbId": 43}]
    assert client.post(API + "/library", json={"file_id": 1}).status_code == 409
    assert not managers.writes


def test_search_and_confirm(client, managers):
    managers.releases += [release(title="No subtitle information"), release(rejected=True),
                          release(fullSeason=True), release(approved=False), release(mappedSeriesId=12),
                          release(mappedEpisodeInfo=[{"id": 102}, {"id": 103}]),
                          release(languages=[{"name": "English"}]), release(downloadAllowed=False)]
    for changes in ({"profile_id": 2}, {"subtitles": "Spanish"}):
        assert not client.post(API + "/search", json={**SEARCH, **changes}).json()["releases"]
    response = client.post(API + "/search", json=SEARCH)
    assert response.status_code == 200 and "private-indexer-id" not in response.text
    assert len(response.json()["releases"]) == 1
    assert not managers.writes
    confirm = {"index": 0, "ticket": response.json()["ticket"]}
    assert client.post(API + "/request", json=confirm).status_code == 200
    assert client.post(API + "/request", json=confirm).status_code == 409
    assert managers.writes == [("sonarr", "release", {"guid": "private-indexer-id", "indexerId": 33})]
    log = client.get("/api/v1/history?kind=external").json()
    assert log["total"] == 1 and not log["items"][0]["revertible"]
    entry = client.get(f"/api/v1/history/{log['items'][0]['id']}")
    assert "Sonarr" in entry.text and "private-indexer-id" not in entry.text and confirm["ticket"] not in entry.text


def test_recheck_before_grab(client, managers):
    ticket = client.post(API + "/search", json=SEARCH).json()["ticket"]
    managers.queue = [{"episodeId": 102}]
    assert client.post(API + "/request", json={"ticket": ticket, "index": 0}).status_code == 409
    assert not managers.writes


def test_upgrades(client, managers):
    managers.releases = [release(mappedMovieId=21), release(mappedMovieId=22),
                         release(mappedMovieId=21, quality=MOVIE["movieFile"]["quality"])]
    body = {**SEARCH, "identity_id": 2, "key": "m:51", "state": "owned"}
    results = client.post(API + "/search", json=body).json()
    assert len(results["releases"]) == 1
    with new_session() as db:
        set_folder_lock(db, "/library/Drift", True)
        db.commit()
    assert client.post(API + "/request", json={"ticket": results["ticket"], "index": 0}).status_code == 409
    assert not managers.writes


def test_collection(client, managers):
    data = client.post(API + "/library", json={"file_id": 2}).json()
    assert [x["state"] for x in data["items"]] == ["owned", "missing", "untracked", "excluded"]
    body = {"identity_id": 2, "key": "m:53", "profile_id": 2, "root": "/movies"}
    for changes in ({"root": "/elsewhere"}, {"key": "m:54"}, {"key": "m:55"}):
        assert client.post(API + "/add-movie", json={**body, **changes}).status_code == 409
    assert client.post(API + "/add-movie", json=body).status_code == 200
    assert len(managers.writes) == 1
    service, path, sent = managers.writes[0]
    assert (service, path, sent["tmdbId"], sent["qualityProfileId"]) == ("radarr", "movie", 53, 2)
    assert not sent["monitored"] and not sent["addOptions"]["searchForMovie"]
    managers.releases = [release(mappedMovieId=23)]
    results = client.post(API + "/search", json={**SEARCH, "identity_id": 2, "key": "m:53"}).json()
    assert client.post(API + "/request", json={"ticket": results["ticket"], "index": 0}).status_code == 200
    assert managers.writes[-1][:2] == ("radarr", "release")
    managers.queue = [{"movieId": 23}]
    data = client.post(API + "/library", json={"file_id": 2}).json()
    assert data["items"][2]["state"] == "queued"


def test_read_only_upgrades_and_profile_scores():
    current = {**MOVIE["movieFile"], "customFormats": [{"id": 11}]}
    item = Item("m:51", "2021", "Drift", "owned", 1, 21, current)
    higher = release(mappedMovieId=21)
    profile = {**PRESETS[0], "upgradeAllowed": False}
    results = candidates(item, profile, [higher], "Japanese", "English")
    assert results[0][1] is None and not results[0][0]["requestable"]
    profile.update(upgradeAllowed=True, minUpgradeFormatScore=5,
                   formatItems=[{"format": 11, "score": 6}, {"format": 12, "score": 10},
                                {"format": 13, "score": 11}])
    same = {**higher, "quality": current["quality"]}
    releases = [{**same, "customFormats": [{"id": 12}]},
                {**same, "customFormats": [{"id": 13}]},
                {**higher, "approved": False, "rejected": True}]
    results = candidates(item, profile, releases, "Japanese", "English")
    assert len(results) == 2 and results[0][0]["score"] == 11
    assert results[0][1] and not results[1][1]


def test_unapproved_upgrade_cannot_be_requested(client, managers):
    managers.releases = [release(mappedMovieId=21, approved=False)]
    body = {**SEARCH, "identity_id": 2, "key": "m:51", "state": "owned"}
    results = client.post(API + "/search", json=body).json()
    assert results["ticket"] is None and not results["releases"][0]["requestable"]
    managers.releases.append(release(mappedMovieId=21))
    results = client.post(API + "/search", json=body).json()
    assert results["ticket"] and not results["releases"][1]["requestable"]
    assert client.post(API + "/request", json={"ticket": results["ticket"], "index": 1}).status_code == 409
    assert not managers.writes


def test_cross_source_local_copy(client, managers):
    with new_session() as db:
        db.add(Identity(id=3, category="tv", kind="series", title="Night Train", source="tvmaze",
                        ext_id="99", external_ids='{"tvdb":42}'))
        db.add(MediaFile(id=3, path="/extra/copy.mkv", unit_path="/extra", unit_kind="file",
                         role="video", dev=1, inode=3, size=300, mtime=1, state="applied", category="tv"))
        db.flush()
        db.add(Match(media_file_id=3, identity_id=3, season=1, episodes="[2]", score=90,
                     method="test", decided_by="user"))
        db.commit()
    data = client.post(API + "/library", json={"file_id": 1}).json()
    assert data["items"][1]["state"] == "local"
    assert client.post(API + "/search", json=SEARCH).status_code == 409
    assert not managers.writes


def test_changed_connection_invalidates_request(client, managers):
    ticket = client.post(API + "/search", json=SEARCH).json()["ticket"]
    assert client.delete(API + "/settings/sonarr").status_code == 200
    assert client.post(API + "/request", json={"ticket": ticket, "index": 0}).status_code == 409
    assert not managers.writes
