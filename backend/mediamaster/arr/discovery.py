"""Review and request titles without requiring a Media Master file first."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, PositiveInt
from sqlalchemy import or_
from sqlalchemy.orm import Session

from mediamaster.arr import catalog
from mediamaster.arr.client import Manager
from mediamaster.arr.library import Item, episode_items, local_files, provider_id
from mediamaster.models import Identity


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: str = Field(min_length=1, max_length=64)
    profile_id: PositiveInt
    audio: str | None = Field(None, min_length=1, max_length=80)
    subtitles: str | None = Field(None, min_length=1, max_length=80)


class AddTitle(Preferences):
    root: str = Field(min_length=1, max_length=4096)
    scope: Literal["movie", "firstSeason", "all", "manual"]


class FindRelease(Preferences):
    key: str = Field(min_length=1, max_length=120)


def preset(profile: dict) -> dict:
    """Describe enabled qualities, including grouped qualities, without guessing from profile names."""
    resolutions = set()
    for group in profile["items"]:
        if group.get("allowed") is True:
            for item in group.get("items") or [group]:
                resolution = item["quality"].get("resolution")
                if type(resolution) is int and resolution > 0:
                    resolutions.add(resolution)
    language = (profile.get("language") or {}).get("name")
    return {"id": profile["id"], "name": profile["name"], "resolutions": sorted(resolutions),
            "language": language if isinstance(language, str) else None,
            "upgrades": profile.get("upgradeAllowed") is True}


def _revision(parts: list) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def preset_revision(connection_time: datetime, service: str, profiles: dict, languages: list[str]) -> str:
    return _revision([connection_time.isoformat(), service, profiles, languages])


def _local(db: Session, title: dict):
    movie = title["service"] == "radarr"
    ids = {"tmdb": title["tmdb_id"], "imdb": title["imdb_id"]}
    if not movie:
        ids["tvdb"] = title["external_id"]
    conditions = []
    for provider, value in ids.items():
        if value:
            raw = str(value)
            qualified = ("movie/" if movie else "tv/") + raw
            conditions.extend([provider_id(provider) == raw,
                               (Identity.source == provider) & Identity.ext_id.in_([raw, qualified])])
    return local_files(db, (Identity.kind == ("movie" if movie else "series")) & or_(*conditions))


def _items(db: Session, manager: Manager, title: dict, row: dict) -> list[Item]:
    files = _local(db, title)
    if manager.service == "sonarr":
        return episode_items(manager, row, files)
    if type(row["hasFile"]) is not bool:
        raise ValueError("Invalid movie file status")
    local = [locked for _, _, locked in files]
    if any(local):
        state = "locked"
    elif any(q.get("movieId") == row["id"] for q in manager.read("queue/details", movieId=row["id"])):
        state = "queued"
    elif row["hasFile"] or row.get("movieFileId") or row.get("movieFile"):
        state = "owned"
    elif local:
        state = "local"
    elif row.get("isAvailable") is False:
        state = "upcoming"
    else:
        state = "missing"
    return [Item(f"m:{row['tmdbId']}", str(title["year"] or ""), title["title"], state,
                 row["qualityProfileId"], row["id"], row.get("movieFile"))]


@dataclass
class Review:
    title: dict
    profiles: dict
    languages: list[str]
    roots: list[str]
    items: list[Item]
    revision: str
    preset_revision: str
    local: bool

    def public(self) -> dict:
        return {"title": self.title, "profiles": [preset(p) for p in self.profiles.values()],
                "languages": self.languages, "roots": self.roots, "revision": self.revision,
                "preset_revision": self.preset_revision, "items": [i.public() for i in self.items],
                "local": self.local}

    def validate(self, choice: Preferences) -> None:
        if self.revision != choice.revision or choice.profile_id not in self.profiles:
            raise HTTPException(409, "This title, connection or preset changed. Refresh and check your choices.")
        if any(lang and lang not in self.languages for lang in (choice.audio, choice.subtitles)):
            raise HTTPException(409, "Choose a language available on this server.")

    def missing(self, choice: FindRelease) -> Item:
        self.validate(choice)
        item = next((i for i in self.items if i.key == choice.key and i.state == "missing"), None)
        if not item:
            raise HTTPException(409, "This item is no longer missing. Refresh and try again.")
        return item


def review(db: Session, manager: Manager, external_id: int, connection_time: datetime) -> Review:
    row = catalog.existing(manager, external_id)
    title = catalog.public_title(manager, row) if row else catalog.resolve(manager, external_id)
    if not title or title["in_library"] != bool(row):
        raise HTTPException(409, f"The {manager.name} library changed. Refresh and try again.")
    profiles = manager.profiles()
    languages = manager.languages()
    roots = [] if row else manager.roots()
    items = _items(db, manager, title, row) if row else []
    local = not row and next(_local(db, title), None) is not None
    # Exclude volatile queue/episode states and metadata such as artwork. The chosen
    # episode is checked individually before both finding and requesting a release.
    presets = preset_revision(connection_time, manager.service, profiles, languages)
    snapshot = [presets, external_id, title["title"], title["year"],
                title["series_type"], title["seasons"], roots,
                row and [row["id"], row["qualityProfileId"]]]
    return Review(title, profiles, languages, roots, items, _revision(snapshot), presets, local)


def add(manager: Manager, review: Review, choice: AddTitle) -> bool:
    title = review.title
    if title["in_library"]:
        raise HTTPException(409, f"Already in {manager.name}. Refresh to check for missing files.")
    if review.local:
        raise HTTPException(409, f"Import the existing local files into {manager.name} first.")
    review.validate(choice)
    if choice.root not in review.roots:
        raise HTTPException(409, f"Choose an accessible {manager.name} folder.")
    auto = choice.scope != "manual"
    if auto and (choice.audio or choice.subtitles):
        raise HTTPException(409, "Language filters require a manual release search.")
    body = {"title": title["title"], "qualityProfileId": choice.profile_id,
            "rootFolderPath": choice.root, "monitored": auto}
    if manager.service == "radarr":
        if auto and choice.scope != "movie":
            raise HTTPException(409, "Choose a movie request.")
        body.update(tmdbId=title["external_id"], year=title["year"] or 0, minimumAvailability="released",
                    addOptions={"monitor": "movieOnly" if auto else "none", "searchForMovie": auto})
        manager.create_title("movie", body, "tmdbId")
    else:
        if auto and (choice.scope == "movie" or not title["seasons"]):
            raise HTTPException(409, "Choose an available season.")
        body.update(tvdbId=title["external_id"], seasonFolder=True, seriesType=title["series_type"],
                    monitorNewItems="all" if choice.scope == "all" else "none",
                    addOptions={"monitor": choice.scope if auto else "none",
                                "searchForMissingEpisodes": auto, "searchForCutoffUnmetEpisodes": False})
        manager.create_title("series", body, "tvdbId")
    return auto
