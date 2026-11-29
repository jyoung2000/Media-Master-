"""Phase 4 end to end: the anime scale fixture and the messy library, offline (SPEC §15).

The app runs with the real scheduler on the synthetic TMDB/TVmaze world; every request any
source makes is recorded in `world.calls`. Anime is identified from the real dataset sample.
"""

from __future__ import annotations

import importlib.util
import os
import time
from pathlib import Path

import pytest

from organize_util import all_plans, load_anime, make_client, run, set_folders, setup_admin, tree, say_so

HERE = Path(__file__).resolve().parent


def _mf():
    spec = importlib.util.spec_from_file_location("mf", HERE.parent / "tools" / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def world_client(config_dir, monkeypatch):
    c, world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        load_anime(c, episode_titles=False)  # SPEC §5.7 rule 10: anime needs no network
        yield c, world


def _report(line: str) -> None:
    print(line)
    path = os.environ.get("MEDIAMASTER_ACCURACY_REPORT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def test_anime_scale_1000_episodes_zero_calls(world_client, tmp_path):
    c, world = world_client
    _mf().build(tmp_path / "fx", video=False, anime_scale=True)
    staging, lib = tmp_path / "fx" / "anime-scale", tmp_path / "lib"
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    t0 = time.monotonic()
    r = c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    assert r.status_code == 202, r.text
    run(c)
    plans = [p for p in all_plans(c) if p["status"] == "planned"]
    seconds = time.monotonic() - t0
    assert len(plans) == 1000
    rel = [Path(p["dst"]).relative_to(lib) for p in plans]
    assert all(r.parts[:2] == ("Anime", "One Piece (1999)") for r in rel)
    seasons = {r.parts[2] for r in rel}
    assert len(seasons) >= 20, seasons
    assert all(s.startswith("Season ") for s in seasons)
    by_file = {Path(p["src"]).name: str(Path(p["dst"]).relative_to(lib)) for p in plans}
    # Spot checks against the real TMDB range mapping (anime-list sample, AniDB 69).
    assert by_file["[Group] One Piece - 0062 [1080p].mkv"] == \
        "Anime/One Piece (1999)/Season 02/One Piece - S02E01.mkv"
    assert by_file["[Group] One Piece - 1000 [1080p].mkv"].startswith("Anime/One Piece (1999)/Season ")
    assert world.calls == []
    _report(f"SCALE anime: 1000 episodes -> {len(seasons)} seasons from the local dataset, "
            f"{len(world.calls)} source calls, {seconds:.1f} s")


def test_messy_library_anime_offline(world_client, tmp_path):
    c, world = world_client
    _mf().build(tmp_path / "tree", video=False, messy=True)
    m = tmp_path / "tree" / "messy"
    f = set_folders(c, m / "Movies", m / "TV", m / "Anime")
    for lib in f["libraries"]:
        assert c.post(f"/api/v1/libraries/{lib['id']}/scan?wait=true").status_code == 200
    run(c)
    plans = {str(Path(p["src"]).relative_to(m)): str(Path(p["dst"]).relative_to(m))
             for p in all_plans(c) if p["status"] == "planned"}
    assert plans["Anime/[SubsPlease] Sousou no Frieren - 05 (1080p) [F00DBA12].mkv"] == \
        "Anime/Sousou no Frieren (2023)/Season 01/Sousou no Frieren - S01E05.mkv"
    assert plans["TV/Frieren/[SubsPlease] Sousou no Frieren - 06 (1080p) [0BADF00D].mkv"] == \
        "Anime/Sousou no Frieren (2023)/Season 01/Sousou no Frieren - S01E06.mkv"
    anime_calls = [x for x in world.calls if not x.startswith(("api.themoviedb.org", "api.tvmaze.com"))]
    assert anime_calls == []
    r = say_so(c, "/api/v1/plans/apply", json={})
    assert r.status_code == 200 and r.json()["failed"] == 0
    assert [x for x in tree(m) if x.startswith("Anime/")] == [
        "Anime/Sousou no Frieren (2023)/Season 01/Sousou no Frieren - S01E05.mkv",
        "Anime/Sousou no Frieren (2023)/Season 01/Sousou no Frieren - S01E06.mkv"]
    _report("MESSY anime: 2 anime files (1 loose in Anime, 1 inside TV) -> "
            "Anime/Sousou no Frieren (2023)/Season 01 via the offline mapping, "
            f"{len(anime_calls)} anime source calls")


def test_unmappable_goes_to_review_and_can_keep_its_own_folder(world_client, tmp_path):
    c, world = world_client
    new = tmp_path / "new"
    (new / "HxH").mkdir(parents=True)
    (new / "HxH" / "[Group] Hunter x Hunter (2011) - 100 [720p].mkv").write_bytes(b"x" * 64)
    lib = tmp_path / "lib"
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", new)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    review = c.get("/api/v1/review").json()["items"]
    assert len(review) == 1 and "own series folder" in review[0]["reason"]
    r = c.post(f"/api/v1/review/{review[0]['id']}/choose",
               json={"source": "local", "ext_id": "anidb/8550", "layout": "entries"})
    assert r.status_code == 200 and r.json()["matched"] == 1, r.text
    plans = [p for p in all_plans(c) if p["status"] == "planned"]
    assert [str(Path(p["dst"]).relative_to(lib)) for p in plans] == [
        "Anime/Hunter x Hunter (2011) [anidb-8550]/Hunter x Hunter - 100.mkv"]  # audit M2: one year
    assert world.calls == []
