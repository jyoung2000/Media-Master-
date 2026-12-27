"""Exercise features that previously lived in separate deployment trees."""
from pathlib import Path

from sqlalchemy import select

from mediamaster.db import new_session
from mediamaster.duplicates.owner_policy import block
from mediamaster.models import LibraryRoot, MediaFile
from organize_util import make_client, run, set_folders, setup_admin


def test_library_policies_and_routes(client, admin):
    settings = client.get("/api/v1/settings").json()
    assert settings["existing_library_routing"] == "preserve"
    assert settings["intentional_skip_status"] == "left_alone"
    assert settings["external_subtitles"] == "review"
    assert settings["quarantine_enabled"] and settings["duplicate_trash_days"] == 7
    assert settings["bulk_confirm"] and not settings["duplicate_permanent"]
    assert client.get("/api/v1/browse/counts").status_code == 200
    assert client.get("/api/v1/duplicates?members=true").status_code == 200
    assert client.get("/api/v1/history").status_code == 200


def test_default_duplicate_evidence():
    tagged = {"duration": 60, "audio_codecs": ["aac"], "audio_langs": ["eng"]}
    assert block(tagged, tagged) is None
    assert block(tagged, {"duration": 60}) == "Missing audio or runtime evidence"
    assert block(tagged, dict(tagged, duration=62)) == "Keep the longer runtime"
    assert block(tagged, dict(tagged, sub_count=1)) == "Keep subtitle variants for review"


def test_combine_retains_folder_metadata_and_thumbnail(client, admin, tmp_path):
    library = tmp_path / "TV"
    src, dst = library / "Old", library / "Series"
    season = dst / "Season 01"
    season.mkdir(parents=True)
    src.mkdir()
    with new_session() as db:
        db.add(LibraryRoot(category="tv", path=str(library), organize_in_place=True))
        for i in (10, 2):
            path = src / f"Show.S01E{i:02}.mkv"
            path.write_bytes(bytes([i]) * 1024)
            st = path.stat()
            db.add(MediaFile(path=str(path), unit_path=str(path), unit_kind="file", role="video",
                             dev=st.st_dev, inode=st.st_ino, size=st.st_size, mtime=st.st_mtime,
                             state="applied", category="tv"))
        db.commit()
    args = {"source": str(src), "destination": str(dst)}
    url = "/api/v1/items/combine"
    preview = client.post(url, json=args)
    assert preview.is_success, preview.text
    assert client.post(url, json={**args, "preview": False, "preview_token": "old"}).status_code == 409
    result = client.post(url, json={**args, "preview": False, "preview_token": preview.json()["preview_token"]})
    assert result.is_success and result.json()["job"]["status"] == "done", result.text
    with new_session() as db:
        files = {Path(m.path).name: m.id for m in db.scalars(select(MediaFile))}
    for i in (2, 10):
        assert (season / f"Show.S01E{i:02}.mkv").read_bytes() == bytes([i]) * 1024
    folders = client.get("/api/v1/browse/folder", params={"path": str(dst)}).json()["folders"]
    assert len(folders) == 1 and folders[0]["thumb_id"] == files["Show.S01E02.mkv"]
    assert folders[0]["size"] == 2048 and folders[0]["locked"] is False


def test_auto_sort_rechecks_subtitles_before_move(config_dir, monkeypatch, tmp_path):
    c, _ = make_client(monkeypatch)
    with c:
        setup_admin(c)
        staging, lib = tmp_path / "in", tmp_path / "lib"
        staging.mkdir()
        video = staging / "Inception.2010.mkv"
        sub = video.with_suffix(".en.srt")
        video.write_bytes(b"video" * 100)
        sub.write_bytes(b"original")
        folders = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", staging)
        rule = folders["new_rule_id"]
        assert c.patch(f"/api/v1/watch-rules/{rule}", json={"action_mode": "move"}).is_success
        assert c.post(f"/api/v1/watch-rules/{rule}/scan?wait=true").is_success
        run(c)
        url = "/api/v1/plans/auto-sort"
        body = {"view": "left", "folder": None, "library": None, "keys": [], "mode": "view"}

        def checked():
            plan = c.post(url, json={**body, "preview": True}).json()
            assert len(plan["file_ids"]) == 1, plan
            return {**body, "preview": False, "file_ids": plan["file_ids"], "preview_token": plan["preview_token"]}

        stale = checked()
        sub.write_bytes(b"updated subtitle")
        assert c.post(url, json=stale).status_code == 409
        assert video.exists() and sub.exists()
        result = c.post(url, json=checked())
        assert result.is_success and result.json()["applied"] == 1, result.text
        assert not video.exists() and not sub.exists()
        assert (lib / "Movies/Inception (2010)/Inception (2010).en.srt").read_bytes() == b"updated subtitle"
