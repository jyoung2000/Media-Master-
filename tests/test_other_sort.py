"""End to end outbound sorting through the normal identify and automatic apply jobs."""
from pathlib import Path

import respx
from sqlalchemy import select

from mediamaster.db import new_session
from mediamaster.models import MediaFile, PlanRow
from mediamaster.settings_store import set_setting
from mediamaster.sources import imdb
from mediamaster.sources.config_store import get_order, set_order
from sources_util import BASES
from test_anime_scraper import show
from test_keyless_scrapers import install_movie, tv_show


def test_other_auto_routes_verified_matches_and_subtitles(client, admin, tmp_path, monkeypatch):
    folders = {key: str(tmp_path / key) for key in ("tv", "movie", "anime", "other")}
    for path in folders.values():
        Path(path).mkdir()
    src = Path(folders["other"])
    result = client.put("/api/v1/libraries", json=folders)
    assert result.is_success, result.text
    root = result.json()["other"][0]
    legacy = {k: v for k, v in folders.items() if k != "other"}
    assert client.put("/api/v1/libraries", json=legacy).json()["other"][0]["id"] == root["id"]
    if not root["organize_in_place"]:
        assert client.patch(f"/api/v1/libraries/{root['id']}", json={"organize_in_place": True}).is_success
        root = client.get("/api/v1/libraries").json()["other"][0]
    assert client.patch(f"/api/v1/watch-rules/{root['scan_rule_id']}", json={"stability_seconds": 0}).is_success
    index = install_movie(tmp_path)
    monkeypatch.setattr(imdb, "index_path", lambda: index)
    with new_session() as db:
        for cat, sid in (("movie", "imdb"), ("tv", "tvmaze"), ("anime", "anime_scraper")):
            set_order(db, cat, [(sid, True)] + [(i, False) for i, _ in get_order(db)[cat] if i != sid])
        from mediamaster.watcher import WatchService

        service = WatchService(new_session, timers=False, threshold=50)
        assert service._scheduled(db) == []
        set_setting(db, "other_auto_scan", True)
        set_setting(db, "dry_run", False)
        db.commit()
        assert service._scheduled(db) == [root["scan_rule_id"]]
        db.commit()
    inputs = {
        "movie": ("The.Shawshank.Redemption.1994.1080p.mkv", "The Shawshank Redemption"),
        "tv": ("Breaking.Bad.S01E01.720p.mkv", "Pilot"),
        "anime": ("[Group] Cowboy Bebop - 01 [AABB1122].mkv", "Asteroid Blues"),
    }
    for name, _ in inputs.values():
        (src / name).write_bytes(name.encode() * 500)
    sub = (src / inputs["movie"][0]).with_suffix(".en.srt")
    sub.write_bytes(b"subtitles")
    base = BASES["tvmaze"]
    with respx.mock(assert_all_mocked=True) as net:
        net.get(base + "/search/shows").respond(200, json=[{"score": 1, "show": tv_show()},
                                                           {"score": 1, "show": show()}])
        net.get(base + "/shows/169").respond(200, json=tv_show())
        net.get(base + "/shows/1121").respond(200, json=show())
        scan = client.post(f"/api/v1/libraries/{root['id']}/scan?wait=true")
        assert scan.is_success, scan.text
        client.portal.call(client.app.state.processor.wait_idle)
    with new_session() as db:
        for key, (name, title) in inputs.items():
            row = db.scalar(select(PlanRow).where(PlanRow.src == str(src / name)))
            assert row and row.action == "move" and row.status == "applied", (key, row and row.reason)
            dst = Path(row.dst)
            assert dst.is_relative_to(folders[key]) and title in dst.name
            assert not (src / name).exists() and dst.read_bytes() == name.encode() * 500
            assert db.get(MediaFile, row.media_file_id).path == str(dst)
    assert not sub.exists()
    assert next(Path(folders["movie"]).rglob("*.srt")).read_bytes() == b"subtitles"
