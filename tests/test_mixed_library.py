"""Exercise the actual scanner, source order, planners and disk operations together."""
from pathlib import Path

import respx
from sqlalchemy import select

from mediamaster.db import new_session
from mediamaster.models import MediaFile
from mediamaster.sources import imdb
from mediamaster.sources.config_store import get_order, set_order
from organize_util import all_plans, run, say_so
from sources_util import BASES
from test_anime_scraper import show
from test_keyless_scrapers import install_movie, tv_show


def test_mixed_library(client, admin, tmp_path, monkeypatch):
    folders = {key: str(tmp_path / key) for key in ("tv", "movie", "anime", "mixed")}
    for path in folders.values():
        Path(path).mkdir()
    mixed = Path(folders["mixed"])
    r = client.put("/api/v1/libraries", json=folders)
    assert r.status_code == 200, r.text
    root = r.json()["mixed"][0]
    legacy = {k: v for k, v in folders.items() if k != "mixed"}
    assert client.put("/api/v1/libraries", json=legacy).json()["mixed"] == [root]
    assert client.put("/api/v1/libraries", json={**folders, "mixed": folders["tv"]}).status_code == 400
    assert client.patch(f"/api/v1/watch-rules/{root['scan_rule_id']}", json={"stability_seconds": 0}).is_success
    index = install_movie(tmp_path)
    monkeypatch.setattr(imdb, "index_path", lambda: index)
    with new_session() as db:
        for cat, sid in (("movie", "imdb"), ("tv", "tvmaze"), ("anime", "anime_scraper")):
            set_order(db, cat, [(sid, True)] + [(i, False) for i, _ in get_order(db)[cat] if i != sid])
        db.commit()
    for name in ("The.Shawshank.Redemption.1994.1080p.mkv", "Breaking.Bad.S01E01.720p.mkv",
                 "[Group] Cowboy Bebop - 01 [AABB1122].mkv"):
        (mixed / name).write_bytes(name.encode() * 500)
    base = BASES["tvmaze"]
    with respx.mock(assert_all_mocked=True) as net:
        net.get(base + "/search/shows").respond(200, json=[{"score": 1, "show": tv_show()},
                                                           {"score": 1, "show": show()}])
        net.get(base + "/shows/169").respond(200, json=tv_show())
        net.get(base + "/shows/1121").respond(200, json=show())
        scan = client.post(f"/api/v1/libraries/{root['id']}/scan?wait=true")
        assert scan.is_success, scan.text
        result = run(client)
        plans = all_plans(client)
        assert len(plans) == 3, (result, plans)
    pattern = client.post("/api/v1/items/rename_pattern", json={
        "preview": True, "selection": {"folder": str(mixed)}}).json()
    assert pattern["files"] == 3
    for title in ("The Shawshank Redemption", "Pilot", "Asteroid Blues"):
        assert any(title in Path(op["dst"]).name for op in pattern["ops"]), pattern
    applied = say_so(client, "/api/v1/plans/apply", json={})
    assert applied.is_success, applied.text
    files = list(mixed.rglob("*.mkv"))
    assert len(files) == 3
    for title in ("The Shawshank Redemption", "Pilot", "Asteroid Blues"):
        assert any(title in path.name and path.parent != mixed for path in files), files
    nfo = client.post("/api/v1/nfo/run?apply=true").json()
    assert nfo["written"] >= 3 and not nfo["dry_run"]
    movie = next(path for path in files if "Shawshank" in path.name)
    with new_session() as db:
        fid = db.scalar(select(MediaFile.id).where(MediaFile.path == str(movie)))
    body = {"id": fid, "name": "My movie.mkv", "lock": False}
    url = "/api/v1/items/rename"
    check = client.post(url, json={**body, "preview": True}).json()
    renamed = client.post(url, json={**body, "preview": False, "preview_token": check["preview_token"]})
    assert renamed.is_success and movie.with_name("My movie.mkv").exists(), renamed.text
    assert client.put("/api/v1/libraries", json={**folders, "mixed": []}).json()["mixed"] == []
    assert movie.with_name("My movie.mkv").exists()


def test_bulk_checks_and_settings(client, admin, tmp_path):
    from mediamaster.models import LibraryRoot

    settings = "/api/v1/settings"
    assert client.get(settings).json()["bulk_confirm"] is True
    for choice in (False, True):
        assert client.patch(settings, json={"bulk_confirm": choice}).is_success
        saved = client.get(settings).json()
        assert saved["bulk_confirm"] is choice and saved["dry_run"] is True

    def add(db, path):
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"unchanged")
        st = path.stat()
        db.add(MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video",
                         dev=st.st_dev, inode=st.st_ino, size=st.st_size, mtime=st.st_mtime, state="applied"))

    a, b = tmp_path / "A_1", tmp_path / "Ax1"
    with new_session() as db:
        db.add(LibraryRoot(category="mixed", path=str(tmp_path), organize_in_place=True))
        for i in range(50):
            add(db, (a if i < 49 else b) / f"{i}.mp4")
        db.commit()
    url = "/api/v1/items/delete"
    parts = [{"folder": str(path)} for path in (a, b, a)]
    body = {"selection": {"parts": parts}, "preview": True}
    check = client.post(url, json=body).json()
    assert check["files"] == 50 and len(list(tmp_path.rglob("*.mp4"))) == 50
    assert client.post(url, json={"selection": {"parts": [{}]}, "preview": True}).status_code == 400
    url = "/api/v1/items/rename"
    body = {"folder": str(a), "name": "New name", "preview": True}
    before = client.post(url, json=body).json()
    assert before["files"] == 49
    with new_session() as db:
        add(db, a / "another.mp4")
        db.commit()
    assert client.post(url, json=body).json()["files"] == 50
    stale = client.post(url, json={**body, "preview": False, "preview_token": before["preview_token"]})
    assert stale.status_code == 409 and a.exists()
