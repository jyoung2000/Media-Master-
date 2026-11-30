"""Phase 6 settings: routing rules (SPEC §6.3), media servers and webhook (SPEC §4.7)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr

from mediamaster import post
from mediamaster.auth import AuthDep, DbDep
from mediamaster.db import new_session
from mediamaster.events import bus
from mediamaster.organize import libraries, routing

router = APIRouter(prefix="/api/v1")


def _bad(msg: str, code: int = status.HTTP_400_BAD_REQUEST) -> HTTPException:
    return HTTPException(code, msg)


# --- routing rules -----------------------------------------------------------------------


class RoutingBody(BaseModel):
    rules: list[dict]


def _routing_view(db) -> dict:
    return {"rules": routing.load(db),
            "categories": [{"id": c, "label": libraries.LABELS[c]} for c in routing.CATEGORIES],
            "kids_ratings": sorted(routing.KIDS_RATINGS)}


@router.get("/routing-rules")
def get_routing(_: AuthDep, db: DbDep) -> dict:
    return _routing_view(db)


@router.put("/routing-rules")
def put_routing(body: RoutingBody, request: Request, _: AuthDep, db: DbDep) -> dict:
    try:
        rules = routing.validate(db, body.rules)
    except routing.RuleError as exc:
        raise _bad(str(exc)) from None
    routing.save(db, rules)
    db.commit()
    proc = getattr(request.app.state, "processor", None)
    if proc is not None:
        proc.kick()  # planned files are planned again with the new rules
    bus.publish("files", {"status": "routing"})
    return _routing_view(db)


# --- media servers -------------------------------------------------------------------------


def _servers_view(db, request: Request) -> dict:
    n = post.get_notifier()
    cfg = post.servers_config(db)
    return {"servers": [
        {"kind": k, "name": post.SERVER_NAMES[k], "enabled": c["enabled"], "url": c["url"],
         "path_from": c["path_from"], "path_to": c["path_to"],
         "token": "entered" if c["token"] else None,
         "last": (n.status.get(k) if n else None)}
        for k, c in cfg.items()]}


@router.get("/media-servers")
def get_servers(request: Request, _: AuthDep, db: DbDep) -> dict:
    return _servers_view(db, request)


class ServerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool | None = None
    url: StrictStr | None = None
    path_from: StrictStr | None = None
    path_to: StrictStr | None = None
    token: StrictStr | None = None


class ServersBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plex: ServerBody | None = None
    jellyfin: ServerBody | None = None
    emby: ServerBody | None = None


@router.put("/media-servers")
def put_servers(body: ServersBody, request: Request, _: AuthDep, db: DbDep) -> dict:
    data = {k: v.model_dump(exclude_unset=True) for k, v in body if v is not None}
    try:
        post.save_servers(db, data)
    except post.PostError as exc:
        db.rollback()
        raise _bad(str(exc)) from None
    db.commit()
    n = post.get_notifier()
    if n is not None:
        n.reload()
    return _servers_view(db, request)


def _transport():
    n = post.get_notifier()
    return n._transport if n is not None else None  # tests inject a transport


@router.post("/media-servers/{kind}/test")
async def test_server(kind: str, _: AuthDep) -> dict:
    if kind not in post.SERVERS:
        raise _bad("Unknown media server", status.HTTP_404_NOT_FOUND)
    def _load():
        with new_session() as db:
            return post.servers_config(db)[kind]

    cfg = await asyncio.to_thread(_load)
    try:
        async with post.client(_transport()) as http:
            msg = await post.test_server(http, kind, cfg)
        return {"ok": True, "message": msg}
    except Exception as exc:  # noqa: BLE001 - Test always answers in words
        return {"ok": False, "message": post.failure_words(exc, post.SERVER_NAMES[kind])}


# --- webhook ---------------------------------------------------------------------------------


def _webhook_view(db) -> dict:
    w = post.webhook_config(db)
    n = post.get_notifier()
    return {"enabled": w["enabled"], "events": w["events"], "url": "entered" if w["url"] else None,
            "all_events": list(post.EVENTS), "last": (n.status.get("webhook") if n else None)}


class WebhookBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool | None = None
    url: StrictStr | None = None
    events: list[StrictStr] | None = None


@router.get("/webhook")
def get_webhook(_: AuthDep, db: DbDep) -> dict:
    return _webhook_view(db)


@router.put("/webhook")
def put_webhook(body: WebhookBody, _: AuthDep, db: DbDep) -> dict:
    try:
        post.save_webhook(db, body.model_dump(exclude_unset=True))
    except post.PostError as exc:
        db.rollback()
        raise _bad(str(exc)) from None
    db.commit()
    n = post.get_notifier()
    if n is not None:
        n.reload()
    return _webhook_view(db)


@router.post("/webhook/test")
async def test_webhook(_: AuthDep) -> dict:
    def _load():
        with new_session() as db:
            return post.webhook_config(db)

    w = await asyncio.to_thread(_load)
    if not w["url"]:
        return {"ok": False, "message": "Enter the webhook address and save first."}
    try:
        from mediamaster.activity.probe import run_probe

        async def _send() -> None:
            async with post.client(_transport()) as http:
                await post.send_webhook(http, w["url"], "test", [])

        await run_probe("Testing the webhook", _send())  # a probe job only if it runs past two seconds
        return {"ok": True, "message": "The webhook answered."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": post.failure_words(exc, "The webhook")}
