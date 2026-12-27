"""Sources API (SPEC §10 Sources group, §5.1, §5.6, §5.7 visibility)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from mediamaster.auth import AuthDep, DbDep
from mediamaster.events import bus
from mediamaster.sources import get_scheduler
from mediamaster.sources.catalogue import SOURCES
from mediamaster.sources.config_store import (
    CATEGORIES,
    credential_source,
    get_anidb,
    get_order,
    set_credentials,
    set_order,
)
from mediamaster.sources.registry import run_test

router = APIRouter(prefix="/api/v1/sources", tags=["sources"])

KEY_SOURCES = tuple(sid for sid in dict.fromkeys(("tmdb", "tvdb", "omdb", "anidb", *SOURCES))
                    if SOURCES[sid].categories and SOURCES[sid].needs_key)


class SourceRow(BaseModel):
    id: str
    name: str
    position: int
    enabled: bool
    role: Literal["primary", "backup", "off"]
    needs_key: bool
    key_entered: bool
    built: bool
    note: str
    setup_url: str


class KeyRow(BaseModel):
    id: str
    label: str
    help: str
    setup_url: str
    secret: bool
    entered: bool
    from_environment: bool
    extra: dict[str, str | int] = Field(default_factory=dict)


class Credit(BaseModel):
    id: str
    name: str
    text: str
    url: str


class SourcesView(BaseModel):
    categories: dict[str, list[SourceRow]]
    keys: list[KeyRow]
    credits: list[Credit]


class OrderItem(BaseModel):
    id: str
    enabled: bool


class OrderBody(BaseModel):
    sources: list[OrderItem] = Field(max_length=20)


class CredentialsBody(BaseModel):
    fields: dict[str, str | int | None] = Field(max_length=8)


def _view(db) -> SourcesView:
    order = get_order(db)
    entered = {sid: credential_source(db, sid) for sid in SOURCES if SOURCES[sid].needs_key}
    cats: dict[str, list[SourceRow]] = {}
    enabled_ids: set[str] = set()
    for cat, rows in order.items():
        first_on = next((i for i, (_, e) in enumerate(rows) if e), None)
        out = []
        for i, (sid, on) in enumerate(rows):
            sdef = SOURCES[sid]
            role = "off" if not on else ("primary" if i == first_on else "backup")
            has = bool(entered.get(sid))
            key_note = ("No key needed" if not sdef.needs_key
                        else "Key entered" if has else "Needs a key, add it below")
            role_note = {"primary": "Used first", "backup": "Backup", "off": "Switched off"}[role]
            out.append(SourceRow(id=sid, name=sdef.name, position=i + 1, enabled=on, role=role,
                                 needs_key=sdef.needs_key, key_entered=has, built=sdef.built,
                                 note=f"{role_note} · {key_note}", setup_url=sdef.setup_url))
            if on:
                enabled_ids.add(sid)
        cats[cat] = out
    keys = []
    for sid in KEY_SOURCES:
        sdef = SOURCES[sid]
        f = sdef.requires[0]
        extra: dict[str, str | int] = {}
        if sid == "anidb":
            a = get_anidb(db)
            extra = {"clientver": str(a["clientver"]), "host": a["host"], "port": int(a["port"]),
                     "client": a["client"]}  # not secret: a registered client name
        keys.append(KeyRow(id=sid, label=f.label, help=sdef.key_help, setup_url=sdef.setup_url, secret=f.secret,
                           entered=bool(entered.get(sid)),
                           from_environment=entered.get(sid) == "environment", extra=extra))
    credits = [Credit(id=sid, name=SOURCES[sid].name, text=SOURCES[sid].attribution.text,
                      url=SOURCES[sid].attribution.url)
               for sid in SOURCES if sid in enabled_ids and SOURCES[sid].attribution]
    return SourcesView(categories=cats, keys=keys, credits=credits)


def _known(source_id: str) -> None:
    """Only metadata sources (those with a category) exist for these endpoints; internal
    downloads that share the scheduler (`speechmodel`) answer like an unknown name."""
    if source_id not in SOURCES or not SOURCES[source_id].categories:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown source")


@router.get("")
def list_sources(_: AuthDep, db: DbDep) -> SourcesView:
    return _view(db)


def _ask_again(request: Request, db, category: str) -> None:
    """A source or key changed: the files of that category waiting in Needs you are identified
    again on the next organize pass (organize/recheck.py). Changes no file."""
    from mediamaster.organize import recheck

    if recheck.reopen(db, category=category)["reopened"]:
        proc = getattr(request.app.state, "processor", None)
        if proc is not None:
            proc.kick()


@router.get("/budget")
async def budget(_: AuthDep) -> list[dict]:
    return await get_scheduler().budget()


@router.put("/{category}")
def put_order(category: str, body: OrderBody, request: Request, _: AuthDep, db: DbDep) -> SourcesView:
    if category not in CATEGORIES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown category")
    try:
        set_order(db, category, [(i.id, i.enabled) for i in body.sources])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    db.commit()
    view = _view(db)
    bus.publish("sources", {"category": category})
    _ask_again(request, db, category)  # files a missing source sent to Needs you are asked again
    return view


@router.put("/{source_id}/credentials")
def put_credentials(source_id: str, body: CredentialsBody, request: Request, _: AuthDep,
                    db: DbDep) -> SourcesView:
    _known(source_id)
    if not SOURCES[source_id].requires:
        raise HTTPException(422,
                            f"{SOURCES[source_id].name} needs no key.")
    try:
        set_credentials(db, source_id, body.fields)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    db.commit()
    get_scheduler().queue_now(source_id).lift_key_pause()  # a refused key's pause ends with a new key
    for cat in SOURCES[source_id].categories:
        _ask_again(request, db, str(cat))  # "TMDB needs a key": a new key answers those files
    return _view(db)  # never echoes secret values


class TestBody(BaseModel):
    fields: dict[str, str | int | None] | None = None


@router.post("/{source_id}/test")
async def test_source(source_id: str, _: AuthDep, body: TestBody | None = None) -> dict:
    """Test the saved key, or with `fields` the key typed in Settings before it is saved (nothing is
    stored)."""
    _known(source_id)
    from mediamaster.activity.probe import run_probe  # a probe job only when it runs past two seconds

    trial = None
    if body is not None and body.fields:
        allowed = {f.name for f in SOURCES[source_id].requires} | ({"host", "port"} if source_id == "anidb" else set())
        unknown = set(body.fields) - allowed
        if unknown:
            raise HTTPException(422, f"{SOURCES[source_id].name} has no field called {sorted(unknown)[0]}.")
        trial = {k: str(v).strip() for k, v in body.fields.items() if v is not None}
    return await run_probe(f"Testing the {source_id} source", run_test(source_id, get_scheduler(), trial))


# --- offline anime datasets (SPEC §5.5) ------------------------------------------------


@router.get("/local/datasets")
def datasets_status(_: AuthDep, db: DbDep) -> dict:
    from mediamaster.anime.datasets import dataset_status

    return dataset_status(db)


@router.post("/local/datasets/refresh")
async def datasets_refresh(_: AuthDep, async_: bool = Query(False, alias="async")):
    """Download the datasets now (conditional; the previous copy stays on failure). It runs as a
    dataset_refresh job (Phase 10): this answers when it has ended, with the old fields and `job`;
    `?async=true` answers with the job at once. The download runs on the app's loop."""
    import asyncio

    from mediamaster.activity.runner import runner
    from mediamaster.anime.datasets import dataset_status, refresh
    from mediamaster.config import get_settings
    from mediamaster.db import new_session

    s = get_settings()
    urls = {"aod": s.anime_offline_db_url, "lists": s.anime_lists_url}
    loop = asyncio.get_running_loop()

    def body(ctx):
        return asyncio.run_coroutine_threadsafe(
            refresh(get_scheduler(), new_session, s.config_dir, urls, force=True), loop).result()

    job = runner.start("dataset_refresh", "Refreshing the anime datasets", "you", items=None, run=body,
                       reader_key="datasets", busy="refuse")
    if async_:
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content={"job": job})
    done = await asyncio.to_thread(runner.wait, job["id"])
    outcome = done.get("result") or {}  # refresh() answers {dataset: outcome}

    def _st() -> dict:
        with new_session() as db:
            return dataset_status(db)

    st = await asyncio.to_thread(_st)
    bus.publish("sources", {"datasets": outcome})
    return {"outcome": outcome, **st, "job": done}


# SPEC §10 "Mapping": the same two actions at the paths the SPEC names (audit M10).
mapping_router = APIRouter(prefix="/api/v1/mapping", tags=["mapping"])


@mapping_router.get("/status")
def mapping_status(_: AuthDep, db: DbDep) -> dict:
    return datasets_status(_, db)


@mapping_router.post("/refresh")
async def mapping_refresh(_: AuthDep) -> dict:
    return await datasets_refresh(_)
