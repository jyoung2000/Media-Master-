"""One confirmed selection, processed in Activity. Never persist release links or retry a grab."""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from mediamaster.activity.runner import UNFINISHED, JobContext, runner
from mediamaster.arr import discovery
from mediamaster.arr.client import Manager, connect, connection
from mediamaster.arr.library import Item, anchor, inventory
from mediamaster.arr.releases import candidates
from mediamaster.db import new_session
from mediamaster.history import record
from mediamaster.models import Job, JobItem, JournalOp, SourceCredential

KIND = "sonarr_episodes"
EpisodeKey = Annotated[str, Field(max_length=120, pattern=r"^s:[1-9][0-9]*:[1-9][0-9]*:S[0-9]+E[0-9]+$")]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    identity_id: PositiveInt | None = Field(None, le=2**63 - 1)
    external_id: PositiveInt | None = Field(None, le=2**31 - 1)
    keys: list[EpisodeKey] = Field(min_length=1, max_length=4096)
    preset_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    profile_id: PositiveInt
    audio: str | None = Field(None, min_length=1, max_length=80)
    subtitles: str | None = Field(None, min_length=1, max_length=80)

    @model_validator(mode="after")
    def one_series(self):
        if (self.identity_id is None) == (self.external_id is None):
            raise ValueError("Choose one series.")
        series = {key.split(":")[1] for key in self.keys}
        episodes = {key.split(":")[2] for key in self.keys}
        if len(series) != 1 or len(episodes) != len(self.keys):
            raise ValueError("Choose distinct episodes from one series.")
        return self


class RecentEpisodes:
    """Bridge Sonarr's queue update delay across single and batch requests.

    Called under the shared Sonarr write lock. An uncertain POST also counts:
    a timeout does not mean the download failed.
    """
    def __init__(self):
        self.until: dict[tuple[datetime, str], float] = {}

    def reserve(self, revision: datetime, key: str) -> None:
        now = time.monotonic()
        self.until = {k: v for k, v in self.until.items() if v > now}
        if (revision, key) in self.until:
            raise HTTPException(409, "Recently requested. Check the Sonarr queue before trying again.")
        self.until[revision, key] = now + 300


@dataclass
class Snapshot:
    title: str
    episodes: dict[str, Item]
    profile: dict
    revision: datetime


def _snapshot(db: Session, manager: Manager, choice: Selection, revision: datetime) -> Snapshot:
    if choice.external_id is not None:
        review = discovery.review(db, manager, choice.external_id, revision)
        title, items = review.title["title"], review.items
        profiles, languages, current = review.profiles, review.languages, review.preset_revision
    else:
        identity, _ = anchor(db, identity_id=choice.identity_id)
        if identity.kind != "series":
            raise HTTPException(409, "Choose a series matched in Sonarr.")
        title, items = inventory(db, manager, identity)
        profiles, languages = manager.profiles(), manager.languages()
        current = discovery.preset_revision(revision, "sonarr", profiles, languages)
    if current != choice.preset_revision or choice.profile_id not in profiles:
        raise HTTPException(409, "The server or quality profiles changed. Refresh your choices.")
    if any(lang and lang not in languages for lang in (choice.audio, choice.subtitles)):
        raise HTTPException(409, "Choose a language available in Sonarr.")
    episodes = {item.key: item for item in items}
    if len(episodes) != len(items):
        raise HTTPException(409, "Sonarr returned duplicate episodes. Refresh the series.")
    return Snapshot(title, episodes, profiles[choice.profile_id], revision)


def _previous(db: Session, params: dict) -> int | None:
    job = db.scalar(select(Job).where(
        Job.kind == KIND, func.json_extract(Job.params, "$.user") == params["user"],
        func.json_extract(Job.params, "$.request_id") == params["request_id"]))
    if job and json.loads(job.params) != params:
        raise HTTPException(409, "This request already exists with different choices.")
    return job.id if job else None


def start(choice: Selection, user: int, writes: threading.Lock, recent: RecentEpisodes) -> dict:
    params = {"user": user, **choice.model_dump()}
    with new_session() as db:
        previous = _previous(db, params)
        if previous:
            return {"job": {"id": previous}}
        with connect("sonarr", connection(db, "sonarr")) as manager:
            revision = db.get(SourceCredential, "sonarr").updated_at
            db.close()
            view = _snapshot(db, manager, choice, revision)
            if not set(choice.keys).issubset(view.episodes):
                raise HTTPException(409, "The episode list changed. Refresh and choose again.")
            selected = [view.episodes[key] for key in choice.keys]

    # A second tab may have submitted while we looked up the series. Serialize
    # admission with writes and use the job registry for durable idempotency.
    with writes, new_session() as db:
        previous = _previous(db, params)
        if previous:
            return {"job": {"id": previous}}
        pending = db.scalars(select(Job.params).where(Job.kind == KIND, Job.status.in_(UNFINISHED)))
        keys = set(choice.keys)
        if any(keys.intersection(json.loads(raw)["keys"]) for raw in pending):
            raise HTTPException(409, "A selected episode is already being requested. Check Activity.")
        if not any(item.state == "missing" for item in selected):
            raise HTTPException(409, "None of these episodes are still missing. Refresh the series.")
        db.close()
        # One search at a time across batches to avoid exhausting indexer limits.
        noun = "episode" if len(selected) == 1 else "episodes"
        job = runner.start(KIND, f"Requesting {len(selected)} {noun} of {view.title}",
                           items=[(None, f"{i.code} · {i.title}", 0) for i in selected],
                           params=params, reader_key="sonarr",
                           run=lambda ctx: _run(ctx, choice, view, writes, recent))
        return {"job": {"id": job["id"]}}


def _run(ctx: JobContext, choice: Selection, view: Snapshot, writes: threading.Lock, recent: RecentEpisodes):
    counts = Counter()
    sent = set()
    for row in ctx.items():
        key = choice.keys[row["seq"]]
        item = view.episodes[key]
        state, message = _request(ctx, row, choice, view, item, writes, recent, sent)
        counts[state] += 1
        result = ("done" if state == "accepted" else "skipped" if state in ("unmatched", "skipped")
                  else "failed")
        ctx.done(row, result, message, outcome=state)
        ctx.set_result(dict(counts))
    return dict(counts)


def _request(ctx: JobContext, row: dict, choice: Selection, view: Snapshot, item: Item,
             writes: threading.Lock, recent: RecentEpisodes, sent: set[str]) -> tuple[str, str | None]:
    if item.state != "missing":
        return "skipped", "No longer missing or available to request."
    sending = False
    try:
        with new_session() as db:
            source = db.get(SourceCredential, "sonarr")
            if not source or source.updated_at != view.revision:
                return "skipped", "Sonarr connection changed."
            config = connection(db, "sonarr")
        with connect("sonarr", config) as manager:
            matches = candidates(item, view.profile, manager.read("release", episodeId=item.remote_id),
                                 choice.audio, choice.subtitles)
            # Only consider a listing once, even if an indexer returns its GUID
            # again for a different episode. The set never leaves this job.
            grab = next((p for _, p in matches if p and p["guid"] not in sent), None)
            if not grab:
                return "unmatched", "No approved single-episode release matches your preset."
            ctx.checkpoint()
            # Indexer lookups can take minutes. Check local files, queue, profile
            # and exact episode mapping again just before sending this release.
            with writes, new_session() as db:
                source = db.get(SourceCredential, "sonarr")
                if not source or source.updated_at != view.revision:
                    return "skipped", "Sonarr connection changed."
                db.close()
                fresh = _snapshot(db, manager, choice, view.revision)
                current = fresh.episodes.get(item.key)
                if not current or current.state != "missing" or current.profile_id != item.profile_id:
                    return "skipped", "Episode availability or series profile changed."
                db.close()
                ctx.checkpoint()
                recent.reserve(view.revision, item.key)
                # If the process stops after the POST but before the receipt,
                # recovery must not present this as an unattempted download.
                db.execute(update(JobItem).where(JobItem.id == row["id"]).values(outcome="submitting"))
                db.commit()
                sending = True
                sent.add(grab["guid"])
                manager.send("release", grab)
                label = f"{fresh.title} {item.code}"
                record(db, "external", f"Requested {label} from Sonarr",
                       [JournalOp(op="external", src=label, dst="Sonarr")])
                return "accepted", None
    except HTTPException as exc:
        if sending:
            return "uncertain", "Could not confirm the request. Check Sonarr before retrying."
        if exc.status_code == 409:
            return "skipped", str(exc.detail)
        return "failed", "Sonarr could not complete the search."


def progress(db: Session, job_id: int, user: int) -> dict:
    job = db.get(Job, job_id)
    params = json.loads(job.params) if job and job.kind == KIND else {}
    if params.get("user") != user:
        raise HTTPException(404, "Episode request not found.")
    items = []
    for row in db.scalars(select(JobItem).where(JobItem.job_id == job.id).order_by(JobItem.seq)):
        key = params["keys"][row.seq]
        state, message = row.outcome or row.state, row.reason
        if state == "submitting":
            if job.status in UNFINISHED:
                state = "running"
            else:
                state, message = "uncertain", "Check the Sonarr queue before retrying."
        items.append({"key": key, "code": key.rsplit(":", 1)[1], "state": state, "message": message})
    return {"id": job_id, "status": job.status, "reason": job.reason, "items": items}
