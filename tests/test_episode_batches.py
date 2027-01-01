"""Exercise the real Activity runner, HTTP API and SQLite with an offline Sonarr."""

import json
from threading import Event

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from mediamaster.activity.runner import runner
from mediamaster.arr import batches
from mediamaster.db import new_session
from mediamaster.models import Job, JobItem, SourceCredential
from test_arr import API, SEARCH, release, seed
from test_discover import SERIES, SHOW, catalog, details  # noqa: F401 - shared pytest fixture

URL = API + "/episodes"
SECOND = "s:11:102:S01E02"
FOURTH = "s:11:104:S01E04"


@pytest.fixture
def selection(client, catalog, monkeypatch):
    seed()
    catalog.shows = [{**SHOW, "id": 11, "qualityProfileId": 1}]
    original = catalog.response
    catalog.searches = []

    def respond(service, path, params, body=None):
        if path == "release" and body is None:
            assert service == "sonarr"
            ep = int(params["episodeId"])
            catalog.searches.append(ep)
            mapping = [{"id": ep}]
            match = release(mappedEpisodeInfo=mapping, guid=f"private-{ep}")
            return [
                {**match, "guid": "wrong-season", "fullSeason": True},
                {**match, "guid": "wrong-series", "mappedSeriesId": 20},
                {**match, "guid": "wrong-episode", "mappedEpisodeInfo": [{"id": 1111}]},
                {**match, "guid": "multi", "mappedEpisodeInfo": mapping + [{"id": 777}]},
                {**match, "guid": "wrong-audio", "languages": [{"name": "English"}]},
                {**match, "guid": "wrong-subs", "title": "Night.Train.Spanish.SUBS"},
                {**match, "guid": "rejected", "approved": False},
                {**match, "guid": "lower-quality", "quality": {"quality": {"id": 1, "name": "SD"}}},
                match,
            ]
        return original(service, path, params, body)

    monkeypatch.setattr(catalog, "response", respond)
    opts = details(client, API + "/options/sonarr")
    assert opts["preset_revision"] == details(client, SERIES)["preset_revision"]
    return {"identity_id": 1, "profile_id": 1, "keys": [SECOND, FOURTH],
            "preset_revision": opts["preset_revision"], "request_id": "a" * 32,
            "audio": "Japanese", "subtitles": "English"}


def submit(client, body):
    response = client.post(URL, json=body)
    assert response.status_code == 202, response.text
    return response.json()["job"]["id"]


def finished(client, job_id, status="done"):
    assert runner.wait(job_id, timeout=12)["status"] == status
    view = details(client, f"{URL}/{job_id}")
    assert view["status"] == status
    return [row["state"] for row in view["items"]]


def test_auth(client):
    assert client.post(URL, json={}).status_code == 401
    assert client.get(URL + "/1").status_code == 401


@pytest.mark.parametrize("origin", ["files", "discover"])
def test_multi_confirm_once(client, catalog, selection, origin):
    if origin == "discover":
        selection.pop("identity_id")
        selection["external_id"] = 42
    job = submit(client, selection)
    assert finished(client, job) == ["accepted", "accepted"]
    assert submit(client, selection) == job
    assert catalog.searches == [102, 104]
    assert catalog.writes == [
        ("sonarr", "release", {"guid": f"private-{n}", "indexerId": 33}) for n in (102, 104)]
    assert client.post(URL, json={**selection, "profile_id": 2}).status_code == 409
    assert client.get("/api/v1/history?kind=external").json()["total"] == 2
    with new_session() as db:
        row = db.get(Job, job)
        assert "private" not in row.params + row.result and row.kind == batches.KIND
        with pytest.raises(HTTPException) as error:
            batches.progress(db, job, 99999)
        assert error.value.status_code == 404


def test_invalid_or_stale_selection(client, catalog, selection):
    for patch in ({"keys": []}, {"keys": [SECOND, SECOND]}, {"keys": [SECOND, "s:12:104:S01E04"]},
                  {"keys": ["m:51"]}, {"request_id": ""}, {"external_id": 42}, {"guid": "unsafe"},
                  {"identity_id": None}, {"profile_id": True}):
        assert client.post(URL, json={**selection, **patch}).status_code == 422
    for patch in ({"keys": ["s:11:102:S02E02"]}, {"profile_id": 99}, {"identity_id": 2},
                  {"audio": "Unknown"}, {"subtitles": "Invented"}, {"preset_revision": "b" * 64},
                  {"keys": ["s:11:101:S01E01", "s:11:105:S01E05"]}):
        assert client.post(URL, json={**selection, **patch}).status_code == 409
    assert not catalog.searches and not catalog.writes


def test_recheck_skips_local_queued_owned_and_upcoming(client, catalog, selection, monkeypatch):
    original = catalog.response

    def arrived(service, path, params, body=None):
        if path == "release" and not body:
            catalog.queue = [{"episodeId": 102}]
        return original(service, path, params, body)

    monkeypatch.setattr(catalog, "response", arrived)
    selection["keys"] = [f"s:11:10{i}:S01E0{i}" for i in range(1, 6)]
    job = submit(client, selection)
    assert finished(client, job) == ["skipped", "skipped", "skipped", "accepted", "skipped"]
    assert catalog.searches == [102, 104]
    assert [b["guid"] for _, _, b in catalog.writes] == ["private-104"]


def test_partial_no_match_never_relaxes_preferences(client, catalog, selection, monkeypatch):
    original = catalog.response

    def filtered(service, path, params, body=None):
        data = original(service, path, params, body)
        if path == "release" and not body and params["episodeId"] == "102":
            return data[:-2]  # every remaining release violates at least one rule
        return data

    monkeypatch.setattr(catalog, "response", filtered)
    assert finished(client, submit(client, selection)) == ["unmatched", "accepted"]
    assert [b["guid"] for _, _, b in catalog.writes] == ["private-104"]
    selection.update(request_id="b" * 32, profile_id=2)
    assert finished(client, submit(client, selection)) == ["unmatched", "unmatched"]
    assert len(catalog.writes) == 1


def test_changed_profile_blocks_grabs(client, catalog, selection, monkeypatch):
    original = catalog.response

    def change(service, path, params, body=None):
        if path == "release":
            catalog.profiles[0]["name"] = "Changed"
        return original(service, path, params, body)

    monkeypatch.setattr(catalog, "response", change)
    assert finished(client, submit(client, selection)) == ["skipped", "skipped"]
    assert not catalog.writes


def test_series_profile_or_server_changes_during_search(client, catalog, selection, monkeypatch):
    original = catalog.response

    def change(service, path, params, body=None):
        if path == "release" and not body:
            if params["episodeId"] == "102":
                catalog.shows[0]["qualityProfileId"] = 2
            else:
                with new_session() as db:
                    db.delete(db.get(SourceCredential, "sonarr"))
                    db.commit()
        return original(service, path, params, body)

    monkeypatch.setattr(catalog, "response", change)
    assert finished(client, submit(client, selection)) == ["skipped", "skipped"]
    assert catalog.searches == [102, 104] and not catalog.writes


def test_repeated_release_id_never_grabbed_twice(client, catalog, selection, monkeypatch):
    original = catalog.response

    def repeated(service, path, params, body=None):
        data = original(service, path, params, body)
        if path == "release" and not body:
            return [{**data[-1], "guid": "duplicate"}]
        return data

    monkeypatch.setattr(catalog, "response", repeated)
    assert finished(client, submit(client, selection)) == ["accepted", "unmatched"]
    assert len(catalog.writes) == 1


def test_stop_and_replay_while_searching(client, catalog, selection, monkeypatch):
    started, resume = Event(), Event()
    original = catalog.response

    def slow(service, path, params, body=None):
        if path == "release" and not body:
            started.set()
            assert resume.wait(10)
        return original(service, path, params, body)

    monkeypatch.setattr(catalog, "response", slow)
    job = submit(client, selection)
    try:
        assert started.wait(5)
        assert submit(client, selection) == job
        assert client.post(URL, json={**selection, "request_id": "b" * 32}).status_code == 409
        assert client.post(f"/api/v1/jobs/{job}/stop", json={"confirm": True}).status_code == 202
    finally:
        resume.set()
    assert finished(client, job, "stopped") == ["stopped", "stopped"]
    assert not catalog.writes


def test_ambiguous_post_protects_single_and_batch_retries(client, catalog, selection, monkeypatch):
    original = catalog.response
    ticket = client.post(API + "/search", json=SEARCH).json()["ticket"]

    def lost_reply(service, path, params, body=None):
        data = original(service, path, params, body)
        if path == "release" and body:
            raise httpx.ReadTimeout("private", request=httpx.Request("POST", "http://manager.test"))
        return data

    monkeypatch.setattr(catalog, "response", lost_reply)
    job = submit(client, selection)
    assert finished(client, job) == ["uncertain", "uncertain"]
    assert submit(client, selection) == job
    assert client.post(API + "/request", json={"ticket": ticket, "index": 0}).status_code == 409
    assert finished(client, submit(client, {**selection, "request_id": "c" * 32})) == ["skipped", "skipped"]
    assert len(catalog.writes) == 2
    with new_session() as db:
        row = db.scalar(select(JobItem).where(JobItem.job_id == job, JobItem.seq == 0))
        row.outcome = "submitting"
        row.state = "stopped"
        db.commit()
    assert finished(client, job) == ["uncertain", "uncertain"]
