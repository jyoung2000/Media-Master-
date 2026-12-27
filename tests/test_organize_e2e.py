"""End-to-end organize tests (SPEC §15 Phase 3 check).

- The fixture tree: the dry-run plan equals the expected tree, then apply, then undo.
- The messy-library fixture ends in the expected tree (movies and TV), with the expected
  Needs-you and duplicate lists; undo restores it.
- Browse shows sorted versus left to sort.
All metadata comes from the synthetic world (tests/fakeworld.py) through the real scheduler.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest
import yaml

from organize_util import (
    say_so,
    all_plans,
    empty_dirs,
    load_anime,
    make_client,
    run,
    set_folders,
    setup_admin,
    tree,
)

HERE = Path(__file__).resolve().parent
EXPECTED_TREE = yaml.safe_load((HERE / "e2e" / "fixture_tree.yaml").read_text())
EXPECTED_MESSY = yaml.safe_load((HERE / "messy" / "expected.yaml").read_text())


def _make_fixtures():
    spec = importlib.util.spec_from_file_location("mf", HERE.parent / "tools" / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def world_client(config_dir, monkeypatch):
    c, world = make_client(monkeypatch)
    with c:
        setup_admin(c)
        load_anime(c)
        yield c, world


def _rel(p: str, root: Path) -> str:
    return str(Path(p).relative_to(root))


def test_fixture_tree_dry_run_apply_undo(world_client, tmp_path):
    c, world = world_client
    mf = _make_fixtures()
    mf.build(tmp_path / "tree", video=False)
    staging, lib = tmp_path / "tree" / "staging", tmp_path / "lib"
    before = tree(staging)
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    assert c.get("/api/v1/settings").json()["dry_run"] is True  # preview on by default
    r = c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    assert r.status_code == 202, r.text
    run(c)

    # 1. Dry run: the plan equals the expected tree and nothing was written.
    plans = {_rel(p["src"], staging): _rel(p["dst"], lib) for p in all_plans(c) if p["status"] == "planned"}
    assert plans == EXPECTED_TREE["plan"]
    assert tree(lib) == [] and tree(staging) == before
    files = c.get("/api/v1/browse/files?view=all&limit=200").json()["items"]
    others = {_rel(i["path"], staging): i["status"] for i in files if i["status"] != "ready"}
    expected = EXPECTED_TREE["not_planned"].copy()
    expected["anime/[Group] Some Anime - NCOP [1080p].mkv"] = c.get(
        "/api/v1/settings").json()["intentional_skip_status"]
    assert others == expected

    # Browse shows sorted versus left to sort.
    s = c.get("/api/v1/summary").json()
    assert s["sorted"] == 0 and s["ready"] == len(plans) and s["left"] == s["ready"] + s["waiting"]
    groups = c.get("/api/v1/browse/groups?view=left").json()
    assert any(g["title"] == "Breaking Bad (2008)" and g["count"] == 2 and g["sorted"] == 0
               for g in groups["items"])

    # 2. Apply (the explicit "Sort all" action works in preview mode too).
    calls_before = len(world.calls)
    r = say_so(c, "/api/v1/plans/apply", json={})
    assert r.status_code == 200 and r.json()["failed"] == 0, r.text
    assert r.json()["applied"] == len(plans)
    assert tree(lib) == EXPECTED_TREE["library_after_apply"]
    assert tree(staging) == before  # hard links: staging untouched
    src = staging / "tv/Breaking.Bad.S01.1080p.BluRay.x264-GRP/Breaking.Bad.S01E01.1080p.BluRay.x264-GRP.mkv"
    dst = lib / "TV/Breaking Bad (2008)/Season 01/Breaking Bad - S01E01 - Pilot.mkv"
    assert os.stat(src).st_ino == os.stat(dst).st_ino
    s = c.get("/api/v1/summary").json()
    assert s["sorted"] == len(plans) and s["ready"] == 0
    assert len(world.calls) == calls_before  # applying needs no source calls
    sorted_view = c.get("/api/v1/browse/files?view=sorted&limit=200").json()
    assert sorted_view["total"] == len(plans)
    assert all(i["sub"].startswith(("Movies/", "TV/", "Anime/")) for i in sorted_view["items"])

    # A second scan of an unchanged tree costs no calls and changes nothing.
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    assert len(world.calls) == calls_before
    assert c.get("/api/v1/summary").json()["sorted"] == len(plans)

    # 3. Undo the whole batch: the library is empty again, staging unchanged.
    j = c.get("/api/v1/journal?limit=1").json()["items"][0]
    r = say_so(c, f"/api/v1/journal/{j['id']}/undo?whole_batch=true")
    assert r.status_code == 200 and r.json()["errors"] == [], r.text
    assert tree(lib) == [] and empty_dirs(lib) == ["Anime", "Movies", "TV"]
    assert tree(staging) == before
    s = c.get("/api/v1/summary").json()
    assert s["sorted"] == 0 and s["ready"] == len(plans)


def test_messy_library_tidy_in_place(world_client, tmp_path):
    c, _world = world_client
    mf = _make_fixtures()
    mf.build(tmp_path / "tree", video=False, messy=True)
    m = tmp_path / "tree" / "messy"
    before = tree(m)
    preserve = c.get("/api/v1/settings").json()["existing_library_routing"] == "preserve"
    held = EXPECTED_MESSY["preserve"]["review"] if preserve else []
    destinations = EXPECTED_MESSY["preserve"]["destinations"] if preserve else {}
    untouched = {path: (m / path).stat().st_ino for path in held}
    f = set_folders(c, m / "Movies", m / "TV", m / "Anime")
    for lib in f["libraries"]:
        assert lib["organize_in_place"] is True
        r = c.post(f"/api/v1/libraries/{lib['id']}/scan?wait=true")
        assert r.status_code == 200, r.text
    run(c)
    assert tree(m) == before  # preview: nothing moved yet
    files = c.get("/api/v1/browse/files?view=all&limit=200").json()["items"]
    by_status: dict[str, list[str]] = {}
    for i in files:
        by_status.setdefault(i["status"], []).append(_rel(i["path"], m))
    # Phase 5: the second copy is grouped with the sorted pilot at once (SPEC §8.2 incremental
    # scan), and every file of an open duplicate group shows Duplicate (UI_SPEC §2).
    pilot = "TV/Show Name (2019)/Season 01/Show Name - S01E01 - Pilot.mkv"
    assert sorted(by_status["sorted"] + [pilot]) == EXPECTED_MESSY["sorted_in_place"]
    needs_review = sorted(EXPECTED_MESSY["needs_you"] + held)
    assert sorted(by_status["needs_you"]) == needs_review
    assert sorted(by_status["duplicate"]) == sorted(EXPECTED_MESSY["duplicates"] + [pilot])
    groups = c.get("/api/v1/duplicates?members=true").json()["items"]
    assert len(groups) == 1 and groups[0]["kind"] == "identity" and groups[0]["files"] == 2
    assert sorted(by_status.get("waiting", [])) == EXPECTED_MESSY["waiting"]
    assert sorted(by_status.get("ready", [])) == [p for p in EXPECTED_MESSY["ready"] if p not in held]
    dup = next(i for i in files if i["status"] == "duplicate" and "720p" in i["name"])
    assert dup["sub"] == "Second copy of S01E01"
    review = c.get("/api/v1/review").json()
    assert review["total"] == len(needs_review)
    assert all(item["files"] == 1 for item in review["items"])
    if preserve:
        assert {x["title"] for x in review["items"] if "own library" in x["reason"]} == {
            "Breaking Bad", "Godzilla"}

    r = say_so(c, "/api/v1/plans/apply", json={})
    assert r.status_code == 200 and r.json()["failed"] == 0, r.text
    assert r.json()["applied"] == len(EXPECTED_MESSY["ready"]) - len(held)
    assert tree(m) == sorted(destinations.get(p, p) for p in EXPECTED_MESSY["end_tree"])
    assert {path: (m / path).stat().st_ino for path in held} == untouched
    assert empty_dirs(m) == []  # folders left empty by moves are removed
    folders = {x["key"]: x for x in c.get("/api/v1/summary").json()["folders"]}
    counts = tuple(folders[k]["sorted"] for k in ("tv", "movie", "anime"))
    assert counts == ((6, 3, 1) if preserve else (6, 4, 2))

    # Folder view: breadcrumbs work on the TV folder (series first, with sorted / total).
    fv = c.get("/api/v1/browse/folder", params={"path": str(m / "TV")}).json()
    names = {x["name"]: (x["sorted"], x["count"]) for x in fv["folders"]}
    assert names["Show Name (2019)"] == (3, 4)
    assert names["Breaking Bad (2008)"] == ((1, 1) if preserve else (2, 2))

    j = c.get("/api/v1/journal?limit=1").json()["items"][0]
    r = say_so(c, f"/api/v1/journal/{j['id']}/undo?whole_batch=true")
    assert r.json()["errors"] == []
    assert tree(m) == before


def test_held_plan_reopens_one_review_after_upgrade(world_client, tmp_path, monkeypatch):
    from sqlalchemy import select

    from mediamaster.db import new_session
    from mediamaster.models import MediaFile, ReviewItem
    from mediamaster.organize.pipeline import recover_plan_reviews
    from mediamaster.organize import plan

    c, _ = world_client
    staging, lib = tmp_path / "in", tmp_path / "lib"
    staging.mkdir()
    videos = [staging / f"Breaking.Bad.S01E0{i}.mkv" for i in (1, 2)]
    for video in videos:
        video.write_bytes(b"untouched")
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    with new_session() as db:
        m = db.scalar(select(MediaFile).where(MediaFile.path == str(videos[0])))
        assert m.state == "planned"
        target = plan.Target()
        target.error_state, target.error = "needs_review", "Check this library."
        monkeypatch.setattr(plan, "compute_target", lambda *args, **kwargs: target)
        assert plan.plan_pending(db) == 2
        item = db.scalar(select(ReviewItem).where(ReviewItem.series_group_id == m.group_id))
        assert item.status == "open" and item.reason == target.error
        # Previous releases resolved the match, then held the file without
        # reopening its review. Replay that upgrade state.
        item.status = "resolved"
        db.commit()
        assert recover_plan_reviews(db) == 1
        db.commit()
        assert recover_plan_reviews(db) == 0
        assert item.status == "open" and item.reason == target.error
        item.status = "skipped"
        db.flush()
        assert recover_plan_reviews(db) == 0
        db.rollback()
    review = c.get("/api/v1/review").json()
    assert review["total"] == 1 and review["items"][0]["files"] == 2
    assert all(video.read_bytes() == b"untouched" for video in videos) and tree(lib) == []


def test_preview_off_sorts_automatically(world_client, tmp_path):
    c, _ = world_client
    staging = tmp_path / "in"
    (staging / "Inception (2010)").mkdir(parents=True)
    (staging / "Inception (2010)" / "Inception (2010).mkv").write_bytes(b"x" * 100)
    lib = tmp_path / "lib"
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    c.patch(f"/api/v1/watch-rules/{f['new_rule_id']}", json={"action_mode": "move"})
    assert c.patch("/api/v1/settings", json={"dry_run": False}).json()["dry_run"] is False
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    # Default metadata writing is enabled, including on automatic sorts.
    movie = "Movies/Inception (2010)/Inception (2010)"
    assert tree(lib) == [movie + ".mkv", movie + ".nfo"]
    import xml.etree.ElementTree as ET

    metadata = ET.parse(lib / (movie + ".nfo")).getroot()
    assert metadata.findtext("title") == "Inception" and metadata.findtext("year") == "2010"
    assert tree(staging) == [] and empty_dirs(staging) == []  # the emptied release folder went


def test_never_overwrites_an_existing_destination(world_client, tmp_path):
    c, _ = world_client
    staging, lib = tmp_path / "in", tmp_path / "lib"
    staging.mkdir()
    (staging / "The.Matrix.1999.1080p.mkv").write_bytes(b"new" * 10)
    existing = lib / "Movies" / "The Matrix (1999)" / "The Matrix (1999).mkv"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    files = c.get("/api/v1/browse/files?view=duplicates").json()["items"]
    assert [i["name"] for i in files] == ["The.Matrix.1999.1080p.mkv"]
    r = say_so(c, "/api/v1/plans/apply", json={})
    assert r.json()["applied"] == 0
    assert existing.read_bytes() == b"old"


def test_review_choose_is_remembered(world_client, tmp_path):
    c, world = world_client
    staging, lib = tmp_path / "in", tmp_path / "lib"
    staging.mkdir()
    (staging / "Godzilla.1080p.mkv").write_bytes(b"g")  # no year: two titles → Needs you
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    items = c.get("/api/v1/review").json()["items"]
    assert len(items) == 1 and "no year" in items[0]["reason"]
    cand = next(x for x in items[0]["candidates"] if x["year"] == 2014)
    found = c.post(f"/api/v1/review/{items[0]['id']}/search", json={"title": "Godzilla"}).json()
    assert any(x["ext_id"] == cand["ext_id"] for x in found["items"])
    r = c.post(f"/api/v1/review/{items[0]['id']}/choose",
               json={"source": cand["source"], "ext_id": cand["ext_id"]})
    assert r.status_code == 200 and r.json()["matched"] == 1, r.text
    assert c.get("/api/v1/review").json()["total"] == 0
    rules = c.get("/api/v1/match-rules").json()["items"]
    assert rules[0]["identity"]["year"] == 2014
    # Another file with the same name in another folder: the rule answers, no calls.
    (staging / "more").mkdir()
    (staging / "more" / "Godzilla.720p.mkv").write_bytes(b"h")
    calls = len(world.calls)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    assert len(world.calls) == calls
    ready = c.get("/api/v1/browse/files?view=left").json()["items"]
    assert [i["sub"] for i in ready] == ["Goes to Movies/Godzilla (2014)/Godzilla (2014).mkv"]
    dups = c.get("/api/v1/browse/files?view=duplicates").json()["items"]
    assert [i["sub"] for i in dups] == ["Second copy of Godzilla"]  # same movie twice


def test_leave_it_here(world_client, tmp_path):
    c, _ = world_client
    staging, lib = tmp_path / "in", tmp_path / "lib"
    staging.mkdir()
    (staging / "holiday clip.mkv").write_bytes(b"h")
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    item = c.get("/api/v1/review").json()["items"][0]
    assert c.post(f"/api/v1/review/{item['id']}/skip").json()["left"] == 1
    probs = c.get("/api/v1/browse/files?view=problems").json()["items"]
    status = c.get("/api/v1/settings").json()["intentional_skip_status"]
    if status == "left_alone":
        assert probs == []
    rows = c.get("/api/v1/browse/files", params={"view": "all", "status": status}).json()["items"]
    assert len(rows) == 1 and rows[0]["status"] == status
    assert rows[0]["sub"] == "You chose to leave it where it is."
    if status == "problem":
        assert probs == rows
    assert c.get("/api/v1/review").json()["total"] == 0
    assert (staging / "holiday clip.mkv").exists()


def test_new_episode_of_known_show_costs_no_calls(world_client, tmp_path):
    c, world = world_client
    staging, lib = tmp_path / "in", tmp_path / "lib"
    (staging / "Breaking Bad").mkdir(parents=True)
    (staging / "Breaking Bad" / "Breaking.Bad.S01E01.mkv").write_bytes(b"1")
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    calls = len(world.calls)
    (staging / "Breaking Bad" / "Breaking.Bad.S02E05.mkv").write_bytes(b"2")
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    assert len(world.calls) == calls
    title = c.get("/api/v1/titles?category=tv").json()["items"][0]
    detail = c.get(f"/api/v1/titles/{title['id']}").json()
    s1 = next(s for s in detail["seasons"] if s["season"] == 1)
    assert s1["expected"] == 7 and s1["present"] == 1 and 2 in s1["missing"]


def test_undo_refused_when_file_changed(world_client, tmp_path):
    c, _ = world_client
    staging, lib = tmp_path / "in", tmp_path / "lib"
    staging.mkdir()
    (staging / "Inception.2010.mkv").write_bytes(b"i" * 10)
    f = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
    c.patch(f"/api/v1/watch-rules/{f['new_rule_id']}", json={"action_mode": "move"})
    c.post(f"/api/v1/watch-rules/{f['new_rule_id']}/scan?wait=true")
    run(c)
    fid = c.get("/api/v1/browse/files?view=left").json()["items"][0]["id"]
    assert say_so(c, "/api/v1/plans/apply", json={"file_ids": [fid]}).json()["applied"] == 1
    dst = lib / "Movies" / "Inception (2010)" / "Inception (2010).mkv"
    dst.write_bytes(b"changed!!!!!")
    r = say_so(c, f"/api/v1/files/{fid}/undo")
    assert r.status_code == 409 and "changed" in r.json()["detail"]
    assert dst.exists() and not (staging / "Inception.2010.mkv").exists()
