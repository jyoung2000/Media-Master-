"""Interactive and batch downloads. Keep URLs, API keys and release GUIDs private."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, PositiveInt, SecretStr

from mediamaster.arr import batches, catalog, discovery
from mediamaster.arr.client import NAMES, Manager, Service, connect, connection, save
from mediamaster.arr.library import Item, anchor, find_item, folder_titles, inventory, service_for
from mediamaster.arr.releases import candidates
from mediamaster.auth import AuthDep, DbDep
from mediamaster.history import record
from mediamaster.models import JournalOp, SourceCredential

router = APIRouter(prefix="/api/v1/arr", tags=["Sonarr and Radarr"])
# Serialize the last check and write with connection changes on this server.
_writes = {service: threading.Lock() for service in NAMES}


class Settings(BaseModel):
    url: str = Field(min_length=1, max_length=1024)
    api_key: SecretStr = SecretStr("")


class Folder(BaseModel):
    folder: str = Field(min_length=1, max_length=4096)


class Selection(BaseModel):
    identity_id: PositiveInt | None = None
    file_id: PositiveInt | None = None
    folder: str | None = Field(None, min_length=1, max_length=4096)


class Target(BaseModel):
    identity_id: PositiveInt
    key: str = Field(min_length=1, max_length=120)
    profile_id: PositiveInt


class AddMovie(Target):
    root: str = Field(min_length=1, max_length=4096)


class Search(Target):
    state: Literal["owned", "missing"]
    audio: str = Field(min_length=1, max_length=80)
    subtitles: str | None = Field(None, min_length=1, max_length=80)


class Download(BaseModel):
    ticket: str = Field(max_length=128)
    index: int = Field(ge=0, lt=30)


@dataclass
class Offer:
    expires: float
    user: int
    service: Service
    revision: datetime
    search: Search | discovery.FindRelease
    remote_id: int
    file_id: int | None
    active_profile: int
    preset: dict
    releases: list[dict | None]
    external_id: int | None


class Offers:
    """Per-process like the manager's own interactive release cache, consumed once per search."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending: dict[str, Offer] = {}
        self.episodes = batches.RecentEpisodes()

    def issue(self, offer: Offer) -> str:
        with self.lock:
            while self.pending:
                first = next(iter(self.pending))
                if len(self.pending) < 128 and self.pending[first].expires > time.monotonic():
                    break
                del self.pending[first]
            ticket = secrets.token_urlsafe(24)
            self.pending[ticket] = offer
            return ticket

    def take(self, body: Download, user: int) -> Offer:
        with self.lock:
            offer = self.pending.pop(body.ticket, None)
        if (not offer or offer.user != user or offer.expires <= time.monotonic()
                or body.index >= len(offer.releases) or not offer.releases[body.index]):
            raise HTTPException(409, "These results have expired. Search again.")
        return offer


@router.get("/settings")
def settings(_: AuthDep, db: DbDep):
    return {s: connection(db, s).get("url", "") for s in NAMES}


@router.put("/settings/{service}")
def configure(service: Service, body: Settings, _: AuthDep, db: DbDep):
    db.close()
    with _writes[service]:
        return save(db, service, body.url, body.api_key.get_secret_value())


@router.delete("/settings/{service}")
def disconnect(service: Service, _: AuthDep, db: DbDep):
    db.close()
    with _writes[service]:
        row = db.get(SourceCredential, service)
        if row:
            db.delete(row)
            name = NAMES[service]
            record(db, "connection", f"Disconnected {name}", [
                JournalOp(op="connection", src=name, dst="Disconnected")])
    return {"url": ""}


@router.post("/folder-titles")
def titles_in_folder(body: Folder, _: AuthDep, db: DbDep):
    return {"titles": folder_titles(db, body.folder)}


@router.post("/library")
def library(body: Selection, _: AuthDep, db: DbDep):
    identity, selected = anchor(db, **body.model_dump())
    service = service_for(identity)
    with connect(service, connection(db, service)) as manager:
        title, items = inventory(db, manager, identity, selected)
        return {"service": service, "title": title, "identity_id": identity.id,
                "items": [item.public() for item in items]}


@router.get("/options/{service}")
def options(service: Service, _: AuthDep, db: DbDep, roots: bool = False):
    with connect(service, connection(db, service)) as manager:
        revision = db.get(SourceCredential, service).updated_at
        db.close()
        profiles, languages = manager.profiles(), manager.languages()
        return {"profiles": [discovery.preset(p) for p in profiles.values()],
                "preset_revision": discovery.preset_revision(revision, service, profiles, languages),
                "languages": languages, "roots": manager.roots() if roots else []}


@router.post("/episodes", status_code=202)
def request_episodes(body: batches.Selection, request: Request, user: AuthDep, db: DbDep):
    db.close()
    return batches.start(body, user.user_id, _writes["sonarr"], request.app.state.arr_offers.episodes)


@router.get("/episodes/{job_id}")
def episode_progress(job_id: PositiveInt, user: AuthDep, db: DbDep):
    return batches.progress(db, job_id, user.user_id)


@router.post("/add-movie")
def add_movie(body: AddMovie, _: AuthDep, db: DbDep):
    identity, _ = anchor(db, identity_id=body.identity_id)
    if service_for(identity) != "radarr":
        raise HTTPException(409, "Select a movie collection.")
    with _writes["radarr"], connect("radarr", connection(db, "radarr")) as manager:
        item = find_item(db, manager, identity, body.key, "untracked")
        tmdb = int(item.key.split(":")[1])
        if body.profile_id not in manager.profiles() or body.root not in manager.roots():
            raise HTTPException(409, "Choose an available Radarr folder and preset.")
        if manager.read("movie", tmdbId=tmdb):
            raise HTTPException(409, "Already added to Radarr. Refresh the collection.")
        movie = manager.read("movie/lookup/tmdb", dict, tmdbId=tmdb)
        if movie["tmdbId"] != tmdb:
            raise HTTPException(409, "The Radarr movie lookup did not match this movie.")
        manager.send("movie", {"tmdbId": tmdb, "title": movie["title"], "year": movie["year"],
                               "qualityProfileId": body.profile_id, "rootFolderPath": body.root,
                               "monitored": False, "minimumAvailability": "released",
                               "addOptions": {"monitor": "none", "searchForMovie": False}})
    record(db, "external", f"Added {item.title} to Radarr",
           [JournalOp(op="external", src=item.title, dst="Radarr")])
    return {"added": True}


@router.get("/discover/{service}")
def discover(service: Service, _: AuthDep, db: DbDep, term: str = Query(min_length=1, max_length=150)):
    if not term.strip() or not term.isprintable():
        raise HTTPException(422, "Enter a movie or series title.")
    with connect(service, connection(db, service)) as manager:
        db.close()
        return catalog.lookup(manager, term)


@router.get("/discover/{service}/{external_id}")
def review_title(service: Service, external_id: PositiveInt, _: AuthDep, db: DbDep):
    with connect(service, connection(db, service)) as manager:
        revision = db.get(SourceCredential, service).updated_at
        db.close()
        return discovery.review(db, manager, external_id, revision).public()


@router.post("/discover/{service}/{external_id}")
def add_title(service: Service, external_id: PositiveInt, body: discovery.AddTitle, _: AuthDep, db: DbDep):
    db.close()
    with _writes[service], connect(service, connection(db, service)) as manager:
        revision = db.get(SourceCredential, service).updated_at
        db.close()
        review = discovery.review(db, manager, external_id, revision)
        automatic = discovery.add(manager, review, body)
        label = review.title["title"]
        action = {"manual": "Added", "movie": "Requested", "firstSeason": "Requested first season of",
                  "all": "Requested all seasons of"}[body.scope]
        record(db, "external", f"{action} {label} in {manager.name}",
               [JournalOp(op="external", src=label, dst=manager.name)])
        return {"added": True, "automatic": automatic}


@router.post("/discover/{service}/{external_id}/search")
def find_release(service: Service, external_id: PositiveInt, body: discovery.FindRelease,
                 request: Request, user: AuthDep, db: DbDep):
    with connect(service, connection(db, service)) as manager:
        revision = db.get(SourceCredential, service).updated_at
        db.close()
        review = discovery.review(db, manager, external_id, revision)
        item = review.missing(body)
        return _offers(request, user, db, manager, revision, body, item,
                       review.profiles[body.profile_id], external_id)


@router.post("/search")
def search(body: Search, request: Request, user: AuthDep, db: DbDep):
    identity, _ = anchor(db, identity_id=body.identity_id)
    service = service_for(identity)
    with connect(service, connection(db, service)) as manager:
        revision = db.get(SourceCredential, service).updated_at
        item = find_item(db, manager, identity, body.key, body.state)
        preset = manager.profiles().get(body.profile_id)
        if not preset or not item.remote_id:
            raise HTTPException(409, "Refresh the library and choose an available preset.")
        return _offers(request, user, db, manager, revision, body, item, preset, None)


def _offers(request: Request, user: AuthDep, db: DbDep, manager: Manager, revision: datetime,
            body: Search | discovery.FindRelease, item: Item, preset: dict, external_id: int | None):
    db.close()  # Indexer searches can take a while. Release the SQLite connection first.
    params = {"episodeId" if manager.service == "sonarr" else "movieId": item.remote_id}
    results = candidates(item, preset, manager.read("release", **params), body.audio, body.subtitles)
    ticket = None
    if any(grab for _, grab in results):
        offer = Offer(time.monotonic() + 300, user.user_id, manager.service, revision, body, item.remote_id,
                      (item.current or {}).get("id"), item.profile_id, preset,
                      [grab for _, grab in results], external_id)
        ticket = request.app.state.arr_offers.issue(offer)
    return {"ticket": ticket, "releases": [info for info, _ in results]}


@router.post("/request")
def download(body: Download, request: Request, user: AuthDep, db: DbDep):
    offer = request.app.state.arr_offers.take(body, user.user_id)
    db.close()
    with _writes[offer.service]:
        return _confirm(db, offer, body.index, request.app.state.arr_offers.episodes)


def _confirm(db: DbDep, offer: Offer, index: int, recent: batches.RecentEpisodes):
    target = offer.search
    row = db.get(SourceCredential, offer.service)
    if not row or row.updated_at != offer.revision:
        raise HTTPException(409, "The connection changed. Search again.")
    with connect(offer.service, connection(db, offer.service)) as manager:
        if isinstance(target, discovery.FindRelease):
            review = discovery.review(db, manager, offer.external_id, offer.revision)
            item = review.missing(target)
            preset = review.profiles[target.profile_id]
        else:
            identity, _ = anchor(db, identity_id=target.identity_id)
            if service_for(identity) != offer.service:
                raise HTTPException(409, "The match changed. Search again.")
            item = find_item(db, manager, identity, target.key, target.state)
            preset = manager.profiles().get(target.profile_id)
        if (item.remote_id != offer.remote_id or (item.current or {}).get("id") != offer.file_id
                or item.profile_id != offer.active_profile or preset != offer.preset):
            raise HTTPException(409, "The file or quality profile changed. Search again.")
        if offer.expires <= time.monotonic():
            raise HTTPException(409, "These results have expired. Search again.")
        if offer.service == "sonarr" and item.state == "missing":
            recent.reserve(offer.revision, item.key)
        manager.send("release", offer.releases[index])
    # Persist the public selection only. A release can include signed download links.
    name = f"{item.code} {item.title}".strip()
    manager_name = NAMES[offer.service]
    record(db, "external", f"Requested {name} from {manager_name}",
           [JournalOp(op="external", src=name, dst=manager_name)])
    return {"accepted": True}
