"""Watch rules and files API (SPEC §10)."""

from pathlib import Path


def _touch(root: Path, rel: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")


def _create(client, path, **kw):
    return client.post("/api/v1/watch-rules", json={"path": str(path), "stability_seconds": 0, **kw})


def test_requires_auth(client):
    assert client.get("/api/v1/watch-rules").status_code == 401
    assert client.get("/api/v1/files").status_code == 401


def test_crud_and_validation(client, admin, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    r = _create(client, inbox, category_hint="tv", include_extensions=["MKV", "mp4", ".mkv"])
    assert r.status_code == 201, r.text
    rule = r.json()
    assert rule["include_extensions"] == [".mkv", ".mp4"]
    assert rule["ignore_patterns"] == ["sample", "trailer", "extras", "featurettes"]
    assert rule["action_mode"] == "hardlink" and rule["scanning"] is False
    rid = rule["id"]

    assert _create(client, inbox).status_code == 409  # duplicate
    (inbox / "sub").mkdir()
    assert _create(client, inbox / "sub").status_code == 409  # nested
    assert _create(client, "relative/path").status_code == 422
    assert _create(client, tmp_path / "missing").status_code == 422
    assert _create(client, "/").status_code == 422  # outside browse roots
    assert _create(client, inbox, category_hint="cartoon").status_code == 422

    r = client.patch(f"/api/v1/watch-rules/{rid}", json={"category_hint": "anime", "rescan_minutes": 5})
    assert r.status_code == 200 and r.json()["category_hint"] == "anime"
    assert client.get(f"/api/v1/watch-rules/{rid}").json()["rescan_minutes"] == 5
    assert len(client.get("/api/v1/watch-rules").json()) == 1
    assert client.delete(f"/api/v1/watch-rules/{rid}").status_code == 204
    assert client.get(f"/api/v1/watch-rules/{rid}").status_code == 404
    assert inbox.is_dir()  # removing a rule never touches the folder


def test_symlink_escape_refused(client, admin, tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / "link").symlink_to(outside, target_is_directory=True)
    assert _create(client, tmp_path / "link").status_code == 422


def test_scan_and_list_files(client, admin, tmp_path):
    inbox = tmp_path / "inbox"
    _touch(inbox, "The.Matrix.1999.1080p.mkv")
    _touch(inbox, "Show.S01E01.mkv")
    _touch(inbox, "Show.S01E01.en.srt")
    _touch(inbox, "[Grp] Anime - 03 [ABCD1234].mkv")
    rid = _create(client, inbox).json()["id"]
    r = client.post(f"/api/v1/watch-rules/{rid}/scan?wait=true")
    assert r.status_code == 202, r.text
    assert r.json()["stats"]["classified"] == 3

    page = client.get("/api/v1/files", params={"limit": 2}).json()
    assert page["total"] == 3 and len(page["items"]) == 2
    anime = client.get("/api/v1/files", params={"category": "anime"}).json()["items"]
    assert [Path(i["path"]).name for i in anime] == ["[Grp] Anime - 03 [ABCD1234].mkv"]
    allroles = client.get("/api/v1/files", params={"role": "any"}).json()
    assert allroles["total"] == 4
    fid = anime[0]["id"]
    detail = client.get(f"/api/v1/files/{fid}").json()
    assert detail["parsed"]["title"] == "Anime" and detail["parsed"]["crc32"] == "ABCD1234"
    assert client.get("/api/v1/files/999999").status_code == 404
    assert client.get("/api/v1/files", params={"limit": 501}).status_code == 422
    assert client.get("/api/v1/files", params={"state": "bogus"}).status_code == 422
    assert client.get("/api/v1/watch-rules/999/scan").status_code in (404, 405)
    assert client.post("/api/v1/watch-rules/999/scan").status_code == 404


def test_background_scan(client, admin, tmp_path):
    import time

    inbox = tmp_path / "inbox"
    _touch(inbox, "Show.S01E02.mkv")
    rid = _create(client, inbox).json()["id"]
    answer = client.post(f"/api/v1/watch-rules/{rid}/scan").json()  # Phase 10: the answer carries the job
    assert answer["status"] == "started" and answer["job"]["kind"] == "scan"
    for _ in range(100):
        if client.get(f"/api/v1/watch-rules/{rid}").json()["last_scan_at"]:
            break
        time.sleep(0.05)
    assert client.get("/api/v1/files").json()["total"] == 1
