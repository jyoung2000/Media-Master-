"""Helpers for end-to-end organize tests: the app with the synthetic metadata world."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from fakeworld import load_world
from sources_util import FakeClock


def tree(root: Path) -> list[str]:
    """Every file and symlink under root, relative, sorted (directories implied)."""
    out = []
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if f in ("manifest.json", ".mediamaster-fixtures"):
                continue
            out.append(str((Path(dirpath) / f).relative_to(root)))
    return sorted(out)


def empty_dirs(root: Path) -> list[str]:
    return sorted(str(Path(d).relative_to(root)) for d, dirs, files in os.walk(root)
                  if not dirs and not files and Path(d) != root)


def make_client(monkeypatch, world=None):
    """create_app() whose scheduler talks to the synthetic world on a virtual clock."""
    import mediamaster.app as app_mod
    from mediamaster.sources.scheduler import Scheduler

    world = world or load_world()
    monkeypatch.setenv("MEDIAMASTER_TMDB_API_KEY", "test-key")
    from mediamaster.config import get_settings

    get_settings.cache_clear()

    def fake_scheduler(session_factory):
        return Scheduler(session_factory, clock=FakeClock(), transport=world.transport())

    monkeypatch.setattr(app_mod, "Scheduler", fake_scheduler)
    return TestClient(app_mod.create_app()), world


ANIME_SAMPLE = Path(__file__).resolve().parent / "fixtures" / "anime_datasets"


def load_anime(c: TestClient, episode_titles: bool = False) -> dict:
    """Load the real anime dataset sample into the app's database (offline anime, SPEC §5.5)."""
    from mediamaster.anime.datasets import load_files
    from mediamaster.db import new_session

    counts = load_files(new_session, ANIME_SAMPLE / "anime-offline-database-sample.jsonl",
                        ANIME_SAMPLE / "anime-list-sample.xml")
    r = c.patch("/api/v1/settings", json={"anime_episode_titles": episode_titles})
    assert r.status_code == 200, r.text
    return counts


def setup_admin(c: TestClient) -> None:
    r = c.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 201, r.text


def set_folders(c: TestClient, movie: Path, tv: Path, anime: Path, new: Path | None = None) -> dict:
    for p in (movie, tv, anime):
        p.mkdir(parents=True, exist_ok=True)
    r = c.put("/api/v1/libraries", json={"movie": str(movie), "tv": str(tv), "anime": str(anime),
                                         "new": str(new) if new else ""})
    assert r.status_code == 200, r.text
    body = r.json()
    # Fixture files are brand new: no stability wait in tests.
    rule_ids = [body.get("new_rule_id")] + [lib["scan_rule_id"] for lib in body["libraries"]]
    for rid in rule_ids:
        if rid:
            rr = c.patch(f"/api/v1/watch-rules/{rid}", json={"stability_seconds": 0})
            assert rr.status_code == 200, rr.text
    return body


def run(c: TestClient) -> dict:
    r = c.post("/api/v1/organize/run?wait=true")
    assert r.status_code == 200, r.text
    return r.json()


def all_plans(c: TestClient) -> list[dict]:
    out, off = [], 0
    while True:
        r = c.get(f"/api/v1/plans?limit=500&offset={off}").json()
        out += r["items"]
        off += 500
        if off >= r["total"]:
            return out


def say_so(c: TestClient, path: str, json=None):
    """Run an action the way the preview dialog does (Phase 8): preview, then apply with the
    preview's token. With preview mode off the first call already runs it."""
    r = c.post(path, json=json)
    if r.status_code == 200 and r.json().get("preview"):
        tok = r.json()["preview_token"]
        sep = "&" if "?" in path else "?"
        r = c.post(f"{path}{sep}preview=false&preview_token={tok}", json=json)
    return r
