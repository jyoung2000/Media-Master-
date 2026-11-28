"""Scan persistence (SPEC §3.1 do-work-once, §4 state machine, §4.3 classify)."""

import json
import os
import time
from pathlib import Path

import pytest
from sqlalchemy import func, select

from mediamaster.db import dispose_db, init_db, new_session
from mediamaster.models import MediaFile, ParsedNameRow, WatchRule
from mediamaster.pipeline import scan as scan_mod
from mediamaster.pipeline.media_types import DEFAULT_IGNORE_PATTERNS, VIDEO_EXTENSIONS
from mediamaster.pipeline.scan import ScanBusy, scan_rule


@pytest.fixture
def db(tmp_path):
    init_db(tmp_path / "config" / "t.db")
    yield new_session
    dispose_db()


def _rule(sf, path: Path, **kw) -> int:
    with sf() as s:
        r = WatchRule(
            path=str(path),
            include_extensions=json.dumps(sorted(VIDEO_EXTENSIONS)),
            ignore_patterns=json.dumps(list(DEFAULT_IGNORE_PATTERNS)),
            stability_seconds=kw.pop("stability_seconds", 0),
            **kw,
        )
        s.add(r)
        s.commit()
        return r.id


def _touch(root: Path, rel: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * 16)
    return p


def _files(sf, **where):
    with sf() as s:
        q = select(MediaFile)
        for k, v in where.items():
            q = q.where(getattr(MediaFile, k) == v)
        return {Path(m.path).name: m for m in s.scalars(q)}


def test_scan_classifies_and_persists(db, tmp_path):
    root = tmp_path / "staging"
    _touch(root, "The.Matrix.1999.1080p.BluRay.x264-GRP/The.Matrix.1999.1080p.BluRay.x264-GRP.mkv")
    _touch(root, "The.Matrix.1999.1080p.BluRay.x264-GRP/The.Matrix.1999.1080p.BluRay.x264-GRP.nfo")
    _touch(root, "Breaking.Bad.S01E01.720p.mkv")
    _touch(root, "[SubsPlease] Sousou no Frieren - 05 (1080p) [F00DBA12].mkv")
    _touch(root, "Movie.2010-sample.mkv")
    _touch(root, "Disc/VIDEO_TS/VTS_01_1.VOB")
    rid = _rule(db, root)
    stats = scan_rule(db, rid)
    assert stats.classified == 3 and stats.new == 6
    videos = _files(db, role="video")
    cats = {n: (m.state, m.category) for n, m in videos.items()}
    assert cats == {
        "The.Matrix.1999.1080p.BluRay.x264-GRP.mkv": ("classified", "movie"),
        "Breaking.Bad.S01E01.720p.mkv": ("classified", "tv"),
        "[SubsPlease] Sousou no Frieren - 05 (1080p) [F00DBA12].mkv": ("classified", "anime"),
    }
    nfo = _files(db, role="sidecar")["The.Matrix.1999.1080p.BluRay.x264-GRP.nfo"]
    assert nfo.parent_id == videos["The.Matrix.1999.1080p.BluRay.x264-GRP.mkv"].id
    assert _files(db, role="extra")["Movie.2010-sample.mkv"].state == "skipped"
    assert _files(db, role="disc")["VTS_01_1.VOB"].state_reason == "disc folder"
    with db() as s:
        pn = s.get(ParsedNameRow, videos["Breaking.Bad.S01E01.720p.mkv"].id)
        assert (pn.title, pn.season) == ("Breaking Bad", 1)
        assert json.loads(pn.data)["episodes"] == [1]


def test_second_scan_does_no_work(db, tmp_path, monkeypatch):
    root = tmp_path / "staging"
    for e in range(1, 21):
        _touch(root, f"Show.S01E{e:02d}.mkv")
    rid = _rule(db, root)
    scan_rule(db, rid)
    calls = []
    real = scan_mod.parse_path
    monkeypatch.setattr(scan_mod, "parse_path", lambda *a, **k: calls.append(a) or real(*a, **k))
    stats = scan_rule(db, rid)
    assert (stats.unchanged, stats.new, stats.changed, stats.classified) == (20, 0, 0, 0)
    assert calls == []  # parsed once, keyed on (dev, inode, size, mtime)


def test_changed_file_is_reparsed(db, tmp_path):
    root = tmp_path / "staging"
    p = _touch(root, "Show.S01E01.mkv")
    rid = _rule(db, root)
    scan_rule(db, rid)
    p.write_bytes(b"y" * 32)
    stats = scan_rule(db, rid)
    assert stats.changed == 1 and stats.classified == 1


def test_hint_overrides_classification(db, tmp_path):
    root = tmp_path / "anime-inbox"
    _touch(root, "Bocchi.the.Rock.E05.1080p.mkv")
    rid = _rule(db, root, category_hint="anime")
    scan_rule(db, rid)
    m = _files(db, role="video")["Bocchi.the.Rock.E05.1080p.mkv"]
    assert (m.category, m.classify_rule) == ("anime", "hint")


def test_unstable_files_wait_then_parse(db, tmp_path):
    root = tmp_path / "staging"
    _touch(root, "Copying.S01E01.mkv")
    rid = _rule(db, root, stability_seconds=60)
    stats = scan_rule(db, rid)
    assert stats.waiting == 1
    m = _files(db)["Copying.S01E01.mkv"]
    assert m.state == "discovered" and "finish copying" in m.state_reason
    stats = scan_rule(db, rid, now=time.time() + 120)
    assert stats.classified == 1
    assert _files(db)["Copying.S01E01.mkv"].state == "classified"


def test_gone_files_are_marked_not_deleted(db, tmp_path):
    root = tmp_path / "staging"
    p = _touch(root, "Show.S01E01.mkv")
    _touch(root, "Show.S01E02.mkv")
    rid = _rule(db, root)
    scan_rule(db, rid)
    p.rename(tmp_path / "moved-away.mkv")
    stats = scan_rule(db, rid)
    assert stats.gone == 1
    rows = _files(db)
    assert rows["Show.S01E01.mkv"].gone_at is not None
    assert rows["Show.S01E02.mkv"].gone_at is None


def test_batches_and_bounded_writes(db, tmp_path, monkeypatch):
    monkeypatch.setattr(scan_mod, "BATCH_FILES", 25)
    root = tmp_path / "staging"
    for s_ in range(1, 4):
        for e in range(1, 41):
            _touch(root, f"Big Show/Season {s_}/Big Show - S{s_:02d}E{e:02d}.mkv")
    rid = _rule(db, root)
    stats = scan_rule(db, rid)
    assert stats.classified == 120
    with db() as s:
        assert s.scalar(select(func.count()).select_from(ParsedNameRow)) == 120


def test_concurrent_scan_refused(db, tmp_path):
    root = tmp_path / "staging"
    root.mkdir()
    rid = _rule(db, root)
    lock = scan_mod._rule_lock(rid)
    lock.acquire()
    try:
        with pytest.raises(ScanBusy):
            scan_rule(db, rid)
    finally:
        lock.release()


def test_scan_never_modifies_the_tree(db, fixture_tree):
    out, _, _ = fixture_tree
    staging = out / "staging"

    def snapshot():
        return sorted(
            (str(p), p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ino)
            for p in staging.rglob("*")
        )

    before = snapshot()
    rid = _rule(db, staging)
    stats = scan_rule(db, rid)
    assert stats.classified >= 30
    assert snapshot() == before
    cats = {Path(m.path).name: m.category for m in _files(db, role="video").values()}
    assert cats["Inception (2010).mkv"] == "movie"
    assert cats["Breaking.Bad.S01E01.1080p.BluRay.x264-GRP.mkv"] == "tv"
    assert cats["[Judas] One Piece - 1071v2 [1080p][HEVC x265 10bit][Multi-Subs].mkv"] == "anime"
    assert os.path.exists(staging)
