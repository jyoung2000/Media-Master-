"""Reconcile live Sonarr episodes and Radarr collections with Media Master's matches."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone

from fastapi import HTTPException
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session, load_only

from mediamaster.arr.client import Manager, Service
from mediamaster.filemgr.locks import LockSnapshot
from mediamaster.models import Identity, Match, MediaFile, PlanRow
from mediamaster.organize import views


def _matched_ids(folder: str | None):
    """Use Files' visibility rules, including copies at their library destination."""
    stmt = views._joined(select(Identity.id).where(*views._base("all", None), Identity.id.is_not(None)))
    if folder is not None:
        prefix = folder.replace("\\", "/").rstrip("/") + "/"
        stmt = stmt.where(views.in_folder_fast(prefix))
    return stmt.distinct()


def folder_titles(db: Session, folder: str) -> list[dict]:
    """Resolve a folder locally. Query the manager for just the selected title later."""
    stmt = (select(Identity)
            .options(load_only(Identity.id, Identity.title, Identity.year, Identity.kind,
                               Identity.source, Identity.ext_id, Identity.external_ids))
            .where(Identity.id.in_(_matched_ids(folder)))
            .order_by(func.lower(Identity.title), Identity.year, Identity.id))
    titles = []
    seen = set()
    for identity in db.scalars(stmt):
        # Several metadata sources can refer to the same manager title. Never
        # merge by name or year alone, even when both labels are identical.
        provider = "tvdb" if identity.kind == "series" else "tmdb"
        key = external_ids(identity).get(provider, "")
        if key.isdigit() and int(key) > 0:
            if (provider, key) in seen:
                continue
            seen.add((provider, key))
        titles.append({"identity_id": identity.id, "title": identity.title, "year": identity.year,
                       "kind": identity.kind})
    return titles


def anchor(db: Session, *, file_id: int | None = None, identity_id: int | None = None,
           folder: str | None = None) -> tuple[Identity, Match | None]:
    if sum(x is not None for x in (file_id, identity_id, folder)) != 1:
        raise HTTPException(422, "Choose a matched file, series or folder.")
    stmt = _matched_ids(folder)
    if file_id is not None:
        stmt = stmt.where(MediaFile.id == file_id)
    elif identity_id is not None:
        stmt = stmt.where(Identity.id == identity_id)
    ids = db.scalars(stmt.limit(2)).all()
    if not ids:
        raise HTTPException(409, "Match this video to a series or movie in Media Master first.")
    if len(ids) > 1:
        raise HTTPException(409, "Choose one series or a movie from the collection inside this folder.")
    return db.get(Identity, ids[0]), db.get(Match, file_id) if file_id else None


def service_for(identity: Identity) -> Service:
    return "radarr" if identity.kind == "movie" else "sonarr"


def external_ids(identity: Identity) -> dict[str, str]:
    ids = {k: str(v) for k, v in json.loads(identity.external_ids or "{}").items() if v}
    ids.setdefault(identity.source, identity.ext_id.rsplit("/", 1)[-1])
    return ids


def resolve(manager: Manager, identity: Identity) -> dict:
    """Prefer provider IDs. Only allow title + year when there is no comparable ID."""
    movie = manager.service == "radarr"
    endpoint = "movie" if movie else "series"
    provider = "tmdb" if movie else "tvdb"
    ids = external_ids(identity)
    primary = ids.get(provider, "")
    if primary.isdigit() and int(primary) > 0:
        field = provider + "Id"
        matches = [v for v in manager.read(endpoint, **{field: primary}) if str(v.get(field)) == primary]
    else:
        rows = manager.read(endpoint)
        if ids.get("imdb"):
            matches = [v for v in rows if v.get("imdbId") == ids["imdb"]]
        else:
            matches = [v for v in rows if identity.year and v.get("year") == identity.year
                       and v.get("title", "").casefold() == identity.title.casefold()]
    if len(matches) != 1 or not matches[0].get("id"):
        raise HTTPException(409, f"Could not uniquely match {identity.title} in {manager.name}. "
                                 "Check the match and make sure the title is in that library.")
    return matches[0]


def local_files(db: Session, condition):
    locks = LockSnapshot(db)
    identities = select(Identity.id).where(condition)
    stmt = views._joined(select(Identity, Match, MediaFile.path, PlanRow.dst, PlanRow.status)
                         .where(*views._base("all", None), Match.identity_id.in_(identities)))
    for ident, match, path, dst, status in db.execute(stmt):
        locked = locks.check(path) or (dst and status == "applied" and locks.check(dst))
        yield ident, match, bool(locked)


def provider_id(provider: str):
    # Providers store some IDs as numbers and others as strings.
    return cast(func.json_extract(Identity.external_ids, "$." + provider), String)


@dataclass
class Item:
    key: str
    code: str
    title: str
    state: str
    profile_id: int
    remote_id: int | None
    current: dict | None
    selected: bool = False

    def public(self) -> dict:
        quality = ((self.current or {}).get("quality") or {}).get("quality") or {}
        return {"key": self.key, "code": self.code, "title": self.title, "state": self.state,
                "profile_id": self.profile_id, "quality": quality.get("name"), "selected": self.selected}


def aired(episode: dict) -> bool:
    try:
        if episode.get("airDateUtc"):
            return datetime.fromisoformat(episode["airDateUtc"]) <= datetime.now(timezone.utc)
        return date.fromisoformat(episode.get("airDate") or "") <= datetime.now(timezone.utc).date()
    except (ValueError, TypeError):
        return False


def series(db: Session, manager: Manager, identity: Identity, selected: Match | None, show: dict):
    tvdb = str(show.get("tvdbId") or "")
    imdb = show.get("imdbId")
    same_show = [Identity.id == identity.id]
    if tvdb and tvdb != "0":
        same_show.extend([provider_id("tvdb") == tvdb,
                          (Identity.source == "tvdb") & (Identity.ext_id == tvdb)])
    if imdb:
        same_show.append(provider_id("imdb") == imdb)
    files = local_files(db, (Identity.kind == "series") & or_(*same_show))
    return show["title"], episode_items(manager, show, files, selected)


def episode_items(manager: Manager, show: dict, files, selected: Match | None = None):
    episodes = manager.read("episode", seriesId=show["id"], includeEpisodeFile=True)
    queued = {q.get("episodeId") for q in manager.read("queue/details", seriesId=show["id"])}
    local = {}
    for _, match, locked in files:
        for number in json.loads(match.episodes):
            key = (match.season, number)
            local[key] = locked or local.get(key, False)
    picked = json.loads(selected.episodes) if selected else []
    items = []
    for ep in sorted(episodes, key=lambda x: (x["seasonNumber"], x["episodeNumber"])):
        season, number = ep["seasonNumber"], ep["episodeNumber"]
        if (ep.get("seriesId", show["id"]) != show["id"] or type(ep["id"]) is not int or ep["id"] <= 0
                or type(ep["hasFile"]) is not bool or type(season) is not int or type(number) is not int):
            raise ValueError("Invalid episode record")
        code = f"S{season:02}E{number:02}"
        pair = (season, number)
        if local.get(pair):
            state = "locked"
        elif ep["id"] in queued:
            state = "queued"
        elif ep["hasFile"] or ep.get("episodeFileId") or ep.get("episodeFile"):
            state = "owned"
        elif pair in local:
            state = "local"
        else:
            state = "missing" if aired(ep) else "upcoming"
        items.append(Item(f"s:{show['id']}:{ep['id']}:{code}", code, ep.get("title") or code, state,
                          show["qualityProfileId"], ep["id"], ep.get("episodeFile"),
                          bool(selected and selected.season == season and number in picked)))
    return items


def movies(db: Session, manager: Manager, identity: Identity, movie: dict):
    collection_id = (movie.get("collection") or {}).get("tmdbId")
    collections = manager.read("collection", tmdbId=collection_id) if collection_id else []
    collection = next((c for c in collections if c["tmdbId"] == collection_id), {})
    members = {m["tmdbId"]: m for m in collection.get("movies") or []}
    members.setdefault(movie["tmdbId"], movie)
    queue_filter = {"movieId": movie["id"]} if len(members) == 1 else {}
    queued = {q.get("movieId") for q in manager.read("queue/details", **queue_filter)}
    tracked = {movie["tmdbId"]: movie}
    others = [k for k, m in members.items() if m.get("isExisting") and k not in tracked]
    # Avoid downloading a large Radarr library for a two-film collection.
    if len(others) > 5:
        tracked.update({m["tmdbId"]: m for m in manager.read("movie") if m["tmdbId"] in members})
    else:
        for key in others:
            tracked.update({key: m for m in manager.read("movie", tmdbId=key) if m["tmdbId"] == key})

    tmdb = {str(k) for k in members}
    imdb = {m["imdbId"] for m in members.values() if m.get("imdbId")}
    local = {}
    condition = (Identity.kind == "movie") & or_(
        Identity.id == identity.id,
        provider_id("tmdb").in_(tmdb),
        provider_id("imdb").in_(imdb),
        (Identity.source == "tmdb") & Identity.ext_id.in_(tmdb | {"movie/" + k for k in tmdb}),
        (Identity.source == "imdb") & Identity.ext_id.in_(imdb))
    for ident, _, locked in local_files(db, condition):
        ids = external_ids(ident)
        for key in (ids.get("imdb"), ids.get("tmdb"), str(movie["tmdbId"]) if ident.id == identity.id else None):
            if key:
                local[key] = locked or local.get(key, False)
    items = []
    for tid, member in sorted(members.items(), key=lambda pair: pair[1].get("year") or 9999):
        row = tracked.get(tid, {})
        here = [local[k] for k in (str(tid), member.get("imdbId")) if k in local]
        if any(here):
            state = "locked"
        elif row.get("id") and row["id"] in queued:
            state = "queued"
        elif row.get("hasFile"):
            state = "owned"
        elif here:
            state = "local"
        elif member.get("isExcluded"):
            state = "excluded"
        elif row.get("isAvailable") is False or (not row and member.get("status") in ("announced", "inCinemas")):
            state = "upcoming"
        elif row:
            state = "missing"
        elif member.get("isExisting"):
            state = "unavailable"
        else:
            state = "untracked"
        profile = row.get("qualityProfileId") or collection.get("qualityProfileId") or movie["qualityProfileId"]
        items.append(Item(f"m:{tid}", str(member.get("year") or ""), member["title"], state,
                          profile, row.get("id"), row.get("movieFile"), tid == movie["tmdbId"]))
    return collection.get("title") or movie["title"], items


def inventory(db: Session, manager: Manager, identity: Identity, selected: Match | None = None):
    root = resolve(manager, identity)
    if manager.service == "sonarr":
        return series(db, manager, identity, selected, root)
    return movies(db, manager, identity, root)


def find_item(db: Session, manager: Manager, identity: Identity, key: str, state: str) -> Item:
    _, items = inventory(db, manager, identity)
    item = next((i for i in items if i.key == key), None)
    if not item or item.state != state:
        raise HTTPException(409, "The library changed or this item is unavailable. Refresh and try again.")
    return item
