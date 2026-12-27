"""One explicit request per interactive download. Keep URLs, API keys and release GUIDs private."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, PositiveInt, SecretStr

from mediamaster.arr.client import NAMES, Service, connect, connection, save
from mediamaster.arr.library import anchor, find_item, inventory, service_for
from mediamaster.arr.releases import candidates
from mediamaster.auth import AuthDep, DbDep
from mediamaster.history import record
from mediamaster.models import JournalOp, SourceCredential

router = APIRouter(prefix="/api/v1/arr", tags=["Sonarr and Radarr"])


class Settings(BaseModel):
    url: str = Field(min_length=1, max_length=1024)
    api_key: SecretStr = SecretStr("")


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
    search: Search
    remote_id: int
    file_id: int | None
    active_profile: int
    preset: dict
    releases: list[dict | None]


class Offers:
    """Per-process like the manager's own interactive release cache, consumed once per search."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending: dict[str, Offer] = {}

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
    return save(db, service, body.url, body.api_key.get_secret_value())


@router.delete("/settings/{service}")
def disconnect(service: Service, _: AuthDep, db: DbDep):
    row = db.get(SourceCredential, service)
    if row:
        db.delete(row)
        name = NAMES[service]
        record(db, "connection", f"Disconnected {name}", [
            JournalOp(op="connection", src=name, dst="Disconnected")])
    return {"url": ""}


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
        return {"profiles": [{"id": p["id"], "name": p["name"], "upgrades": p.get("upgradeAllowed", False)}
                             for p in manager.profiles().values()],
                "languages": sorted({v["name"] for v in manager.read("language")
                                     if v["name"] and v["name"] not in ("Unknown", "Any", "Original")}),
                "roots": [r["path"] for r in manager.read("rootfolder") if r.get("accessible", True)]
                if roots and service == "radarr" else []}


@router.post("/add-movie")
def add_movie(body: AddMovie, _: AuthDep, db: DbDep):
    identity, _ = anchor(db, identity_id=body.identity_id)
    if service_for(identity) != "radarr":
        raise HTTPException(409, "Select a movie collection.")
    with connect("radarr", connection(db, "radarr")) as manager:
        item = find_item(db, manager, identity, body.key, "untracked")
        tmdb = int(item.key.split(":")[1])
        if body.profile_id not in manager.profiles() or not any(
                r["path"] == body.root and r.get("accessible", True) for r in manager.read("rootfolder")):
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
        db.close()  # Indexer searches can take a while. Release the SQLite connection first.
        params = {"episodeId" if service == "sonarr" else "movieId": item.remote_id}
        results = candidates(item, preset, manager.read("release", **params), body.audio, body.subtitles)
        if not any(grab for _, grab in results):
            return {"ticket": None, "releases": [info for info, _ in results]}
        offer = Offer(time.monotonic() + 300, user.user_id, service, revision, body, item.remote_id,
                      (item.current or {}).get("id"), item.profile_id, preset, [grab for _, grab in results])
        return {"ticket": request.app.state.arr_offers.issue(offer), "releases": [info for info, _ in results]}


@router.post("/request")
def download(body: Download, request: Request, user: AuthDep, db: DbDep):
    offer = request.app.state.arr_offers.take(body, user.user_id)
    target = offer.search
    identity, _ = anchor(db, identity_id=target.identity_id)
    row = db.get(SourceCredential, offer.service)
    if not row or row.updated_at != offer.revision or service_for(identity) != offer.service:
        raise HTTPException(409, "The connection changed. Search again.")
    with connect(offer.service, connection(db, offer.service)) as manager:
        item = find_item(db, manager, identity, target.key, target.state)
        if (item.remote_id != offer.remote_id or (item.current or {}).get("id") != offer.file_id
                or item.profile_id != offer.active_profile or manager.profiles().get(target.profile_id) != offer.preset):
            raise HTTPException(409, "The file or quality profile changed. Search again.")
        manager.send("release", offer.releases[body.index])
    # Persist the public selection only. A release can include signed download links.
    name = f"{item.code} {item.title}".strip()
    manager_name = NAMES[offer.service]
    record(db, "external", f"Requested {name} from {manager_name}",
           [JournalOp(op="external", src=name, dst=manager_name)])
    return {"accepted": True}
