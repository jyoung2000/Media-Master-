"""Helpers for source tests: a virtual clock, a scheduler on a temp DB, fixture replay."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from mediamaster.db import make_engine, run_migrations
from mediamaster.sources.scheduler import Scheduler

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASES = {
    "tmdb": "https://api.themoviedb.org/3",
    "tvmaze": "https://api.tvmaze.com",
    "kitsu": "https://kitsu.app/api/edge",
    "anilist": "https://graphql.anilist.co",
    "anidb": "http://api.anidb.net:9001",
    "jikan": "https://api.jikan.moe/v4",
    "tvdb": "https://api4.thetvdb.com/v4",
}
T0 = 1_764_320_000.0  # 2025-11-28, a realistic epoch for HH:MM formatting


class FakeClock:
    """Virtual time: sleep advances the clock at once, so budget tests run instantly."""

    def __init__(self, t: float = T0) -> None:
        self.t = t

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        # Let tasks that are already runnable (a granted request on its way out) run
        # before time moves, so a request is stamped at the moment it was released.
        target = self.t + max(0.0, seconds)
        for _ in range(20):
            await asyncio.sleep(0)
        self.t = max(self.t, target)


def session_factory(db_path: Path):
    engine = make_engine(db_path)
    run_migrations(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def make_scheduler(db_path: Path, clock: FakeClock | None = None, **kw) -> Scheduler:
    return Scheduler(session_factory(db_path), clock=clock or FakeClock(), **kw)


def load(source: str, name: str) -> dict:
    return json.loads((FIXTURES / source / f"{name}.json").read_text())


def replay(mock, source: str, name: str):
    """Register one recorded response on a respx router; returns the route.

    `request.method` picks the verb (default GET). For POST, `request.json_variables`
    (GraphQL variables, optional) must match the request body's `variables` exactly.
    A `body_text` envelope (AniDB XML) is answered as text instead of JSON."""
    env = load(source, name)
    req = env["request"]
    method = req.get("method", "GET").upper()
    lookups: dict = {}
    if req.get("params"):
        lookups["params__contains"] = req["params"]
    if "json_variables" in req:
        lookups["json__variables"] = req["json_variables"]
    route = mock.route(method=method, url=BASES[source] + req["path"], **lookups)
    if "body_text" in env:
        route.respond(env["status"], text=env["body_text"], headers=env["headers"])
    else:
        route.respond(env["status"], json=env["body"], headers=env["headers"])
    return route


def fixture_counts() -> dict[str, int]:
    return {d.name: len(list(d.glob("*.json"))) for d in sorted(FIXTURES.iterdir()) if d.is_dir()}
