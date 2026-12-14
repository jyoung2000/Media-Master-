"""Measure local library queries on a disposable SQLite database. No media or network used."""

import json
import statistics
import tempfile
import time
from pathlib import Path

from sqlalchemy import event, insert, update

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr.listing import resolve
from mediamaster.models import CompressCandidate, CompressJob, Identity, LibraryRoot, Match, MediaFile, ParsedNameRow
from mediamaster.organize.pipeline import assign_groups
from mediamaster.organize.plan import plan_pending
from mediamaster.organize.views import list_files, list_groups


def benchmark():
    n = 10000
    with tempfile.TemporaryDirectory() as tmp:
        engine = init_db(Path(tmp) / "bench.db")
        statements = 0

        @event.listens_for(engine, "before_cursor_execute")
        def count(*args):
            nonlocal statements
            statements += 1

        def measure(name, fn, *, repeat=5):
            nonlocal statements
            times = []
            for _ in range(repeat):
                statements = 0
                start = time.perf_counter()
                result = fn()
                times.append((time.perf_counter() - start) * 1000)
            print(f"{name:24} {statistics.median(times):8.1f} ms {statements:6} SQL statements")
            return result

        try:
            with new_session() as db:
                paths = {i: f"/library/Title {i // 10:04}/Episode {i:05}.mkv" for i in range(1, n+1)}
                db.execute(insert(MediaFile), [
                    dict(id=i, path=p, unit_path=p, unit_kind="file", role="video", dev=1, inode=i,
                         size=(i * 743) % n + 5000, mtime=1234, state="classified", category="tv")
                    for i, p in paths.items()])
                db.execute(insert(ParsedNameRow), [
                    dict(media_file_id=i, parser_version=1, title=f"Title {i // 10:04}",
                         data=json.dumps({"title": f"Title {i // 10:04}", "episodes": [i]}))
                    for i in paths])
                db.execute(insert(CompressCandidate), [
                    dict(id=i, path=p, kind="video", size=5000, mtime=1234, state="ready", verdict="ready")
                    for i, p in paths.items()])
                db.execute(insert(CompressJob), [
                    dict(candidate_id=i, path=p, out_path=p, kind="video", status="cancelled")
                    for i, p in paths.items()])
                db.commit()
                groups = measure("group metadata", lambda: assign_groups(db), repeat=1)
                assert len(groups) == n // 10 + 1
                assert measure("name sort", lambda: list_files(db, "all", None, 100, 500, order="name"))["total"] == n
                assert measure("filter and size sort", lambda: list_files(
                    db, "all", "Title 00", 100, 0, filters={"compress": "can_shrink"},
                    order="size", direction="desc"))["total"] == 999
                assert measure("group list", lambda: list_groups(db, "left", None, 100, 0))["files"] == n
                assert len(measure("select whole view", lambda: resolve(db, {"view": "all"}))) == n
                # One hundred series of ten episodes, with no source calls or actual moves.
                db.add(LibraryRoot(category="tv", path=str(Path(tmp) / "shows")))
                db.execute(insert(Identity), [
                    dict(id=i, title=f"Series {i}", category="tv", year=2024, kind="series",
                         source="tvmaze", ext_id=str(i)) for i in range(1, 101)])
                db.execute(insert(Match), [
                    dict(media_file_id=i, identity_id=(i-1)//10 + 1, season=1, episodes=json.dumps([(i-1)%10 + 1]),
                         score=96, method="test", decided_by="auto") for i in range(1, 1001)])
                db.execute(update(MediaFile).where(MediaFile.id <= 1000).values(state="matched"))
                db.commit()
                assert measure("plan 1,000 episodes", lambda: plan_pending(db), repeat=1) == 1000
        finally:
            dispose_db()


if __name__ == "__main__":
    benchmark()
