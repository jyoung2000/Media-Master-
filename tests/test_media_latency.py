"""Regression checks for the file list, folder moves and share setup."""
import asyncio
import errno
import os

import pytest
from sqlalchemy import event, select

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.filemgr.rename import move_rows
from mediamaster.models import MediaFile
from mediamaster.organize.views import list_files
from mediamaster.share import media


def test_share_probe_reuses_only_unchanged_successes(tmp_path, monkeypatch):
    source = tmp_path / "movie.mp4"
    source.write_bytes(b"movie")
    calls = []

    async def run(args, timeout):
        calls.append(args)
        await asyncio.sleep(.01)
        if len(calls) == 2:
            return 1, b"", b"unavailable"
        return 0, b'{"streams":[{"codec_name":"h264"}]}', b""

    monkeypatch.setattr(media, "_run", run)

    async def concurrent():
        a, b = await asyncio.gather(media.probe(source), media.probe(source))
        a["streams"].clear()
        assert b["streams"][0]["codec_name"] == "h264"

    asyncio.run(concurrent())
    assert asyncio.run(media.probe(source))["streams"]
    assert len(calls) == 1
    source.write_bytes(b"another movie")
    with pytest.raises(media.JobError):
        asyncio.run(media.probe(source))
    asyncio.run(concurrent())
    assert len(calls) == 3


def test_list_and_move_statement_counts_are_bounded(tmp_path):
    engine = init_db(tmp_path / "library.db")
    statements = []
    try:
        with new_session() as db:
            folder = str(tmp_path / "TV_100%")
            sibling = str(tmp_path / "TVX100%")
            new = str(tmp_path / "Moved")
            for i in range(81):
                path = f"{folder if i < 80 else sibling}/S01E{i:02}.mp4"
                db.add(MediaFile(path=path, unit_path=path, unit_kind="file", role="video",
                                 dev=1, inode=i + 1, size=i, mtime=12, state="applied"))
            db.commit()

            @event.listens_for(engine, "before_cursor_execute")
            def count(_conn, _cursor, sql, *_args):
                statements.append(sql)

            page = list_files(db, "all", "S01E", 50, 0, order="size")
            assert page["total"] == 81 and len(page["items"]) == 50
            assert len(statements) <= 6
            empty = list_files(db, "all", "S01E", 50, 100, order="size")
            assert empty["total"] == 81 and not empty["items"]
            loaded = db.scalar(select(MediaFile).where(MediaFile.inode == 1))
            statements.clear()
            move_rows(db, folder, new)
            assert len(statements) <= 4
            assert loaded.path == loaded.unit_path == f"{new}/S01E00.mp4"
            db.commit()
            db.expire_all()
            assert len(list(db.scalars(select(MediaFile).where(MediaFile.path.startswith(new + "/"))))) == 80
            assert db.scalar(select(MediaFile.path).where(MediaFile.inode == 81)).startswith(sibling + "/")
    finally:
        dispose_db()


@pytest.mark.parametrize("fallback", [errno.EXDEV, errno.EOPNOTSUPP, None])
def test_copy_fallback_resumes_at_current_offset(monkeypatch, tmp_path, fallback):
    from mediamaster.organize import apply

    source, target = tmp_path / "movie", tmp_path / "copy"
    source.write_bytes(bytes(range(250)))

    def partial_copy(src, dst, count):
        if os.lseek(src, 0, os.SEEK_CUR):
            if fallback is None:
                return 0
            raise OSError(fallback, "unsupported")
        return os.write(dst, os.read(src, 13))

    monkeypatch.setattr(apply.os, "copy_file_range", partial_copy, raising=False)
    monkeypatch.setattr(apply, "CHUNK", 32)
    apply._copy_chunks(source, target, None)
    assert target.read_bytes() == source.read_bytes()
