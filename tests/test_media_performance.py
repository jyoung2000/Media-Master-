"""Regression checks for the batched library, compression and share update paths."""

import asyncio
import os
import sys
import time

import pytest
from sqlalchemy import event, func, select

from mediamaster.compress import commands, probe, scan, swap
from mediamaster.config import get_settings
from mediamaster.db import new_session
from mediamaster.filemgr.listing import resolve
from mediamaster.models import CompressCandidate, CompressJob, LibraryRoot, Lock, MediaFile
from mediamaster.organize.views import folder_view, list_files, list_groups
from mediamaster.share import db as share_db


def test_page_queries_are_bounded_and_match_filtered_counts(client):
    with new_session() as db:
        for i in range(100):
            path = f"/films/{i % 2}/Episode_{i}.mkv"
            db.add(MediaFile(path=path, unit_path=path, unit_kind="file", role="video",
                             dev=1, inode=i + 1, size=i + 1, mtime=12, state="classified"))
            db.add(CompressCandidate(id=i + 1, kind="video", path=path, size=i + 1, mtime=12,
                                     verdict="ready", state="ready", gone=i == 0))
        db.add(Lock(path="/films/1", kind="folder"))
        db.commit()
        queries = []
        conn = db.connection()

        def count(*args):
            queries.append(args[2])

        event.listen(conn, "before_cursor_execute", count)
        page = list_files(db, "all", None, 100, 0, order="size", direction="desc")
        event.remove(conn, "before_cursor_execute", count)
        assert len(page["items"]) == 100
        assert len(queries) <= 6
        assert page["items"][0]["locked_by"] == "1"
        assert page["items"][-1]["compress"] is None
        filters = {"locked": "true", "compress": "can_shrink"}
        folder = folder_view(db, "/films", "all", "episode_", 100, 0, filters)
        assert [(f["name"], f["count"]) for f in folder["folders"]] == [("1", 50)]
        assert len(resolve(db, {"view": "all", "filters": filters})) == 50
        assert list_files(db, "compress", None, 10, 0)["total"] == 99
        assert list_files(db, "all", "Episode%", 10, 0)["total"] == 0
        groups = list_groups(db, "left", None, 3, 0, filters, "size", "desc")
        assert [r["file"]["size"] for r in groups["items"]] == [100, 98, 96]
        assert groups["items"][0]["file"]["locked"]
        end = list_groups(db, "left", None, 3, 51, filters, "saving")
        assert end["items"] == [] and end["total"] == end["files"] == 50


def test_sidebar_counts_use_the_list_filters(client, admin):
    with new_session() as db:
        db.add(Lock(path="/shows", kind="folder"))
        for i, kind in enumerate(("video", "video", "image", "image")):
            path = f"/shows/shot{i}"
            if kind == "video":
                db.add(MediaFile(path=path, unit_path=path, unit_kind="file", role="video",
                                 dev=1, inode=i + 1, size=250, mtime=12, state="classified"))
            db.add(CompressCandidate(kind=kind, path=path, size=250, mtime=12,
                                     verdict="ready", state="ready", gone=bool(i % 2)))
        db.commit()
    summary = client.get("/api/v1/summary").json()
    assert (summary["locked"], summary["compress"], summary["pictures"]) == (2, 1, 1)
    for badge, query in [("locked", "view=all&locked=true"), ("compress", "view=compress&kind=video"),
                         ("pictures", "view=compress&kind=image")]:
        assert summary[badge] == client.get(f"/api/v1/browse/files?{query}").json()["total"]


def test_quality_and_savings_follow_changed_container(client):
    with new_session() as db:
        path = "/films/movie.mkv"
        db.add(MediaFile(path=path, unit_path=path, unit_kind="file", role="video",
                         dev=1, inode=1, size=750, mtime=12, state="classified"))
        db.add(CompressCandidate(id=1, kind="video", path=path, size=750, mtime=12,
                                 verdict="done", state="done"))
        db.add(CompressJob(kind="video", candidate_id=1, path="/films/movie.avi", out_path=path,
                           status="done", src_bytes=1000, out_bytes=750, quality='{"passed":true}'))
        db.commit()
        row = list_files(db, "all", None, 10, 0, order="saving")["items"][0]
        assert row["compress"]["saving_bytes"] == 250
        assert row["compress"]["job"]["quality"] == {"passed": True}


def test_image_filters_and_savings(client):
    with new_session() as db:
        db.add(LibraryRoot(id=12, category="movie", path="/a"))
        db.add(Lock(path="/a", kind="folder"))
        for i, (name, state) in enumerate([("/a/x%.png", "done"), ("/b/a.png", "ready"),
                                           ("/a/xy.png", "failed")], 1):
            db.add(CompressCandidate(id=i, kind="image", path=name, size=100, mtime=12,
                                     verdict="ready", state=state))
        db.flush()
        db.add(CompressJob(kind="image", candidate_id=1, path="/a/x%.png", out_path="/a/x%.png",
                           status="done", src_bytes=130, out_bytes=100))
        db.commit()

        def images(q=None, **filters):
            return list_files(db, "compress", q, 10, 0, order="saving", direction="desc",
                              filters={"kind": "image", **filters})["items"]

        assert images()[0]["compress"]["saving_bytes"] == 30
        assert len(images("%", library="12", locked=True, compress="compressed")) == 1
        assert images(locked=False, library="12") == []
        assert images(compress="skipped")[0]["compress"]["state"] == "skipped"
        assert [i["name"] for i in images(status="ready")] == ["a.png"]
        assert not resolve(db, {"view": "compress", "filters": {"kind": "image"}})


def test_video_scan_batches_across_folders_and_reuses_facts(client, data_folder):
    videos = data_folder / "movies"
    for i in range(66):
        path = videos / str(i) / "sample.mkv"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"sample")
        os.utime(path, (time.time() - 3600,) * 2)
    calls = []

    def facts(path, size):
        calls.append(path)
        return {"codec": "h264", "chroma": "4:2:0", "duration": 5, "has_video": True}

    with new_session() as db:
        db.add(LibraryRoot(category="movie", path=str(videos)))
        db.commit()
        checkpoints = 0

        def stop():
            nonlocal checkpoints
            checkpoints += 1
            if checkpoints == 66:
                raise scan.Stopped()

        with pytest.raises(scan.Stopped):
            scan.scan(db, {"video"}, probe=facts, checkpoint=stop)
        assert db.scalar(select(func.count()).select_from(CompressCandidate)) == 0
        calls.clear()
        assert scan.scan(db, {"video"}, probe=facts)["seen"] == len(calls) == 66
        assert scan.scan(db, {"video"}, probe=facts)["seen"] == len(calls) == 66
        assert len(set(calls)) == 66
        steps, candidates, refused = swap.plan_jobs(db, kind="video", all_=True)
        assert len(steps) == 66 and not refused
        with new_session() as other:
            stale_steps, stale, _ = swap.plan_jobs(other, kind="video", all_=True)
            jobs, lost = swap.create_jobs(db, "video", steps, candidates, preset="transparent", codec="hevc")
            assert len(jobs) == 66 and not lost
            duplicate, lost = swap.create_jobs(other, "video", stale_steps, stale,
                                               preset="transparent", codec="hevc")
            assert not duplicate and len(lost) == 66
        assert db.scalar(select(func.count()).select_from(CompressJob)) == 66


def test_encoder_modes_preserve_the_preset_ladder(config_dir, monkeypatch):
    monkeypatch.setenv("MEDIAMASTER_COMPRESS_SPEED", "fast")
    get_settings.cache_clear()
    for variant, preset in [("x265_10", "superfast"), ("nvenc", "p2"), ("qsv10", "veryfast"), ("svt_crf", "10")]:
        args = probe.encoder_args(variant, 19)
        assert args[args.index("-preset") + 1] == preset
    for preset in ("transparent", "balanced", "smaller"):
        q = commands.quality("libx265", preset)
        args = probe.encoder_args("x265_10", q)
        assert args[args.index("-crf") + 1] == str(q - 1)
    monkeypatch.setenv("MEDIAMASTER_COMPRESS_SPEED", "efficient")
    get_settings.cache_clear()
    assert probe.encoder_args("x265_10", 19) == commands.video_args("x265_10", 19)


def test_probe_cache_tracks_encoder_speed(config_dir, monkeypatch):
    from mediamaster import settings_store

    monkeypatch.setenv("MEDIAMASTER_COMPRESS_SPEED", "efficient")
    get_settings.cache_clear()
    caps = {"_key": ["ffmpeg", "version", "fast"]}
    monkeypatch.setattr(probe, "_current", caps)
    monkeypatch.setattr(settings_store, "get_setting", lambda db, key: caps)
    assert probe.current() is None and probe.state() == "unknown"
    assert probe.saved_or_none(object()) is None
    caps["_key"] = ["ffmpeg", "version"]
    assert probe.saved_or_none(object()) is None
    caps["_key"].append("efficient")
    assert probe.current() == caps and probe.state() == "ready"
    monkeypatch.setattr(probe, "_current", None)
    assert probe.saved_or_none(object()) == caps


def test_cancelled_and_timed_out_share_children_are_reaped(monkeypatch, tmp_path):
    from mediamaster.share import media

    async def run():
        create = asyncio.create_subprocess_exec
        started = asyncio.Event()
        children = []

        async def spawn(*args, **kwargs):
            proc = await create(*args, **kwargs)
            children.append(proc)
            started.set()
            return proc

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        args = [sys.executable, "-c", "import time; time.sleep(30)"]
        with pytest.raises(media.JobError, match="timed out"):
            await media._run(args, timeout=0.02)
        assert children[-1].returncode is not None
        for coro in (media._run(args), media.ffmpeg("sample", [
                "-re", "-f", "lavfi", "-i", "testsrc2=duration=30", "-f", "null", "-"],
                30, tmp_path / "ffmpeg.log")):
            started.clear()
            task = asyncio.create_task(coro)
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=5)
            assert children[-1].returncode is not None
        assert "sample" not in media.RUNNING

    asyncio.run(run())


def test_share_events_only_after_changes_and_without_private_data(client, monkeypatch):
    events = []
    monkeypatch.setattr(share_db.bus, "publish", lambda topic, data: events.append((topic, data)))
    share_db.create("private", "video", "/private", "Demo", None, {})
    share_db.update("private", status="processing")
    share_db.update("private", status="processing")
    share_db.add_view("private")
    share_db.delete("private")
    assert [e for e in events if e[0] == "shares"] == [("shares", {})] * 3


def test_retired_imdb_folder_cleanup_is_scoped(tmp_path):
    from mediamaster.duplicates.executor import discard_imdb_generation
    from mediamaster.imdb_dataset import MARKER, MARKER_TEXT

    folder = tmp_path / ".imdb-generation-old"
    folder.mkdir()
    marker = folder / MARKER
    marker.write_text(MARKER_TEXT)
    index = folder / "imdb.sqlite3"
    index.write_bytes(b"index")
    extra = folder / "personal.mkv"
    extra.write_bytes(b"keep")
    discard_imdb_generation(tmp_path, folder)
    assert extra.read_bytes() == b"keep" and index.exists()
    extra.rename(tmp_path / "saved.mkv")
    discard_imdb_generation(tmp_path.parent, folder)
    assert index.exists()
    discard_imdb_generation(tmp_path, folder)
    assert not folder.exists()


def test_imdb_cleanup_requires_marker_and_real_root(tmp_path):
    from mediamaster.duplicates.executor import discard_imdb_generation
    from mediamaster.imdb_dataset import MARKER, MARKER_TEXT

    root = tmp_path / "data"
    folder = root / ".imdb-generation-old"
    folder.mkdir(parents=True)
    temp = folder / ".imdb-abcdefgh.sqlite3"
    temp.write_bytes(b"keep")
    discard_imdb_generation(root, folder)
    assert temp.read_bytes() == b"keep"
    (folder / MARKER).write_text("invalid")
    discard_imdb_generation(root, folder)
    assert temp.read_bytes() == b"keep"
    (folder / MARKER).write_text(MARKER_TEXT)
    link = tmp_path / "alias"
    link.symlink_to(root, target_is_directory=True)
    discard_imdb_generation(link, link / folder.name)
    assert temp.read_bytes() == b"keep"
    discard_imdb_generation(root, folder)
    assert not folder.exists()


def test_imdb_batch_boundary_and_failed_import_leave_live_index(tmp_path):
    import gzip
    import sqlite3
    from contextlib import closing

    from mediamaster.sources.imdb import import_datasets

    titles = tmp_path / "title.basics.tsv.gz"
    episodes = tmp_path / "title.episode.tsv.gz"
    output = tmp_path / "imdb.sqlite3"
    with gzip.open(titles, "wt") as f:
        print("tconst", "titleType", "primaryTitle", "originalTitle", "isAdult", "startYear",
              "runtimeMinutes", sep="\t", file=f)
        for i in range(5001):
            print(f"tt{i}", "movie", f"Title {i}", "Original", 0, 2004, 60, sep="\t", file=f)
    with gzip.open(episodes, "wt") as f:
        print("tconst", "parentTconst", "seasonNumber", "episodeNumber", sep="\t", file=f)
        for i in range(5001):
            print(f"ep{i}", "tt0", 1, i + 1, sep="\t", file=f)
    assert import_datasets(titles, episodes, output) == (5001, 5001)
    with closing(sqlite3.connect(output)) as db:
        assert db.execute("SELECT count(*) FROM names").fetchone() == (10002,)
        assert db.execute("SELECT id FROM episodes WHERE parent='tt0' AND season=1 AND episode=5001").fetchone() == ("ep5000",)
    before = output.read_bytes()
    episodes.write_bytes(b"invalid")
    with pytest.raises(gzip.BadGzipFile):
        import_datasets(titles, episodes, output)
    assert output.read_bytes() == before and not list(tmp_path.glob(".imdb-*.sqlite3"))
