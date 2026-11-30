"""Phase 10 part 3: several folders per category (plan §7): saved and read back, validated with the
names of both folders, new titles to the folder marked new_titles, a new episode into the second TV
folder, tidy in one folder only, the 0013 backfill and downgrade, and removal refused while a job
runs in the folder."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from sqlalchemy import select

from organize_util import setup_admin, load_anime, make_client
from test_p10_migration import _alembic

from mediamaster.db import new_session
from mediamaster.models import LibraryRoot, WatchRule
from mediamaster.organize import libraries


import pytest


@pytest.fixture
def fc(config_dir, monkeypatch, tmp_path):
    c, _world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        load_anime(c)
        for d in ("Movies/A", "Movies/B", "TV/One", "TV/Two", "Anime/X", "New"):
            (tmp_path / d).mkdir(parents=True, exist_ok=True)
        yield c


def _f(tmp_path, rel: str) -> str:
    return str(tmp_path / rel)


def _put(c, body: dict):
    return c.put("/api/v1/libraries", json=body)


def test_two_movies_and_two_tv_folders_round_trip(fc, tmp_path):
    body = {
        "movie": [{"path": _f(tmp_path, "Movies/A")}, {"path": _f(tmp_path, "Movies/B"), "new_titles": True}],
        "tv": [{"path": _f(tmp_path, "TV/One")}, {"path": _f(tmp_path, "TV/Two")}],
        "anime": [_f(tmp_path, "Anime/X")],
        "new": [_f(tmp_path, "New")],
    }
    r = _put(fc, body)
    assert r.status_code == 200, r.text
    got = fc.get("/api/v1/libraries").json()
    assert [m["path"] for m in got["movie"]] == [_f(tmp_path, "Movies/A"), _f(tmp_path, "Movies/B")]
    assert [m["new_titles"] for m in got["movie"]] == [False, True]
    assert [t["path"] for t in got["tv"]] == [_f(tmp_path, "TV/One"), _f(tmp_path, "TV/Two")]
    assert all(m["key"].startswith("lr:") for m in got["movie"])
    assert got["new"][0]["key"].startswith("wr:") and got["new"][0]["path"] == _f(tmp_path, "New")
    # the earlier fields still answer
    assert got["folders"]["movie"] == _f(tmp_path, "Movies/A")
    assert got["libraries"] and got["new_rule_id"] is not None


def test_nested_duplicate_and_cross_category_refused_with_names(fc, tmp_path):
    (tmp_path / "TV/One/inner").mkdir(parents=True)
    r = _put(fc, {"movie": _f(tmp_path, "TV/One"), "tv": _f(tmp_path, "TV/One/inner"),
                  "anime": _f(tmp_path, "Anime/X")})
    assert r.status_code == 400
    msg = r.json()["detail"]
    assert "TV" in msg and "One" in msg and "inside" in msg and "Movies" in msg
    r = _put(fc, {"movie": [_f(tmp_path, "Movies/A"), _f(tmp_path, "Movies/A")],
                  "tv": _f(tmp_path, "TV/One"), "anime": _f(tmp_path, "Anime/X")})
    assert r.status_code == 400 and "chosen twice" in r.json()["detail"]
    r = _put(fc, {"movie": _f(tmp_path, "Movies/A"), "tv": _f(tmp_path, "Movies/A"),
                  "anime": _f(tmp_path, "Anime/X")})
    assert r.status_code == 400
    msg = r.json()["detail"]
    assert "Movies" in msg and "TV" in msg and "Movies/A" in msg


def test_new_title_goes_to_new_titles_folder(fc, tmp_path, config_dir):
    body = {"movie": [{"path": _f(tmp_path, "Movies/A")}, {"path": _f(tmp_path, "Movies/B"), "new_titles": True}],
            "tv": _f(tmp_path, "TV/One"), "anime": _f(tmp_path, "Anime/X")}
    assert _put(fc, body).status_code == 200
    with new_session() as s:
        root = libraries.root_for(s, "movie")
        assert root is not None and root.path == _f(tmp_path, "Movies/B") and root.new_titles


def test_new_episode_goes_to_second_tv_folder(fc, tmp_path, config_dir):
    body = {"movie": _f(tmp_path, "Movies/A"), "tv": [_f(tmp_path, "TV/One"), _f(tmp_path, "TV/Two")],
            "anime": _f(tmp_path, "Anime/X")}
    assert _put(fc, body).status_code == 200
    show = tmp_path / "TV/Two" / "Show Name (2019)" / "Season 01"
    show.mkdir(parents=True)
    with new_session() as s:
        root = libraries.root_for(s, "tv", near=str(show / "Show Name (2019) - S01E03.mkv"))
        assert root is not None and root.path == _f(tmp_path, "TV/Two")


def test_tidy_never_moves_between_tv_folders(fc, tmp_path, config_dir):
    """Each library folder is its own scan rule whose target is that folder: a tidy run moves files
    inside one folder only, so no rule targets the other TV folder."""
    body = {"movie": _f(tmp_path, "Movies/A"), "tv": [_f(tmp_path, "TV/One"), _f(tmp_path, "TV/Two")],
            "anime": _f(tmp_path, "Anime/X")}
    assert _put(fc, body).status_code == 200
    with new_session() as s:
        tv_roots = list(s.scalars(select(LibraryRoot).where(LibraryRoot.category == "tv")))
        assert len(tv_roots) == 2
        for root in tv_roots:
            rule = s.scalar(select(WatchRule).where(WatchRule.library_id == root.id))
            assert rule is not None and rule.path == root.path
            assert rule.target_library_id == root.id


def test_migration_backfill_and_downgrade_with_routing_folders(tmp_path):
    import json

    import sqlalchemy as sa

    from mediamaster.db import make_engine

    eng = make_engine(tmp_path / "fold.db")
    _alembic(eng, "0012")
    with eng.begin() as c:
        c.execute(sa.text("INSERT INTO library_root (category, path, organize_in_place, deletions_allowed, created_at) "
                          "VALUES ('movie', '/m/A', 1, 0, '2026-11-20'), ('movie', '/m/Routed', 0, 0, '2026-11-20'), "
                          "('tv', '/t/A', 1, 0, '2026-11-20')"))
        c.execute(sa.text("INSERT INTO setting (key, value, updated_at) VALUES ('routing_rules', :v, '2026-11-20')"),
                  {"v": json.dumps([{"path": "/m/Routed", "category": "movie"}])})
    _alembic(eng, "head")
    with eng.begin() as c:
        rows = {r[0]: (r[1], r[2]) for r in c.execute(sa.text("SELECT path, origin, new_titles FROM library_root"))}
    assert rows == {"/m/A": ("folders", 1), "/m/Routed": ("routing", 0), "/t/A": ("folders", 1)}
    _alembic(eng, "0012", down=True)
    with eng.begin() as c:
        assert c.execute(sa.text("SELECT count(*) FROM library_root")).scalar() == 3
    _alembic(eng, "head")


def test_remove_folder_refused_while_job_runs(fc, tmp_path):
    """A running job in a folder refuses its removal, from the save and from DELETE."""
    from mediamaster.activity.runner import runner

    body = {"movie": _f(tmp_path, "Movies/A"), "tv": _f(tmp_path, "TV/One"), "anime": _f(tmp_path, "Anime/X")}
    assert _put(fc, body).status_code == 200
    with new_session() as s:
        root = s.scalar(select(LibraryRoot).where(LibraryRoot.path == _f(tmp_path, "Movies/A")))
        root_id = root.id
    release = threading.Event()

    def body_fn(ctx):
        while not release.is_set():
            time.sleep(0.02)
            ctx.checkpoint()

    job = runner.start("sort", "Sorting the Movies folder", lock_keys=[f"lr:{root_id}"], run=body_fn)
    try:
        for _ in range(200):
            if runner._row(job["id"])["status"] == "running":
                break
            time.sleep(0.02)
        body2 = {"movie": _f(tmp_path, "Movies/B"), "tv": _f(tmp_path, "TV/One"), "anime": _f(tmp_path, "Anime/X")}
        r = _put(fc, body2)
        assert r.status_code == 409, r.text
        assert "In use by a running job: Sorting the Movies folder." in r.json()["detail"]
        r = fc.delete(f"/api/v1/libraries/{root_id}")
        assert r.status_code == 409 and "In use by a running job" in r.json()["detail"]
    finally:
        release.set()
        runner.wait(job["id"], timeout=10)
