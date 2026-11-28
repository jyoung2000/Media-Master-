"""Discovery (SPEC §4.1): release units, sidecars, extras, disc folders, stability."""

import os
import time
from pathlib import Path

from mediamaster.pipeline.discover import FileEntry, RuleSpec, is_stable, walk_rule


def _touch(root: Path, rel: str, size: int = 10, age: float = 3600) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    t = time.time() - age
    os.utime(p, (t, t))
    return p


def _units(root: Path, now: float | None = None, **kw):
    spec = RuleSpec(path=root, stability_seconds=kw.pop("stability_seconds", 0), **kw)
    return list(walk_rule(spec, now if now is not None else time.time()))


def test_folder_release_collects_sidecars_and_attached_folders(tmp_path):
    _touch(tmp_path, "Movie.2010.1080p-GRP/Movie.2010.1080p-GRP.mkv")
    _touch(tmp_path, "Movie.2010.1080p-GRP/Movie.2010.1080p-GRP.nfo")
    _touch(tmp_path, "Movie.2010.1080p-GRP/Subs/English.srt")
    _touch(tmp_path, "Movie.2010.1080p-GRP/Sample/sample.mkv")
    units = _units(tmp_path)
    assert len(units) == 1
    u = units[0]
    assert u.kind == "folder" and u.path == tmp_path / "Movie.2010.1080p-GRP"
    assert u.main.path.name == "Movie.2010.1080p-GRP.mkv"
    roles = {m.path.name: m.role for m in u.members}
    assert roles == {
        "Movie.2010.1080p-GRP.mkv": "video",
        "Movie.2010.1080p-GRP.nfo": "sidecar",
        "English.srt": "sidecar",
        "sample.mkv": "extra",
    }
    assert u.folders == ["Movie.2010.1080p-GRP"]


def test_loose_files_group_by_stem(tmp_path):
    _touch(tmp_path, "Show.S01E01.mkv")
    _touch(tmp_path, "Show.S01E01.en.srt")
    _touch(tmp_path, "Show.S01E02.mkv")
    _touch(tmp_path, "notes.txt")
    units = {u.path.name: u for u in _units(tmp_path)}
    assert units["Show.S01E01.mkv"].kind == "file"
    assert sorted(m.path.name for m in units["Show.S01E01.mkv"].members) == [
        "Show.S01E01.en.srt",
        "Show.S01E01.mkv",
    ]
    assert len(units["Show.S01E02.mkv"].members) == 1
    assert units["notes.txt"].kind == "leftover" and units["notes.txt"].skipped_reason == "no video"


def test_season_pack_folder_yields_one_unit_per_episode(tmp_path):
    for e in (1, 2, 3):
        _touch(tmp_path, f"Show.S01.1080p/Show.S01E0{e}.1080p.mkv")
    units = _units(tmp_path)
    assert [u.kind for u in units] == ["file", "file", "file"]
    assert all(u.folders == ["Show.S01.1080p"] for u in units)


def test_disc_folder_and_image_are_skipped(tmp_path):
    _touch(tmp_path, "Some.Disc/VIDEO_TS/VTS_01_1.VOB")
    _touch(tmp_path, "Some.Disc/VIDEO_TS/VIDEO_TS.IFO")
    _touch(tmp_path, "Blu/BDMV/index.bdmv")
    _touch(tmp_path, "image.iso")
    units = _units(tmp_path)
    kinds = sorted((u.kind, u.skipped_reason, u.path.name) for u in units)
    assert kinds == [
        ("disc", "disc folder", "Blu"),
        ("disc", "disc folder", "Some.Disc"),
        ("disc", "disc image", "image.iso"),
    ]


def test_ignore_patterns_extras_and_title_words(tmp_path):
    _touch(tmp_path, "Movie.2010-sample.mkv")
    _touch(tmp_path, "Movie (2010) - Trailer.mp4")
    _touch(tmp_path, "Trailer.Park.Boys.S01E01.mkv")
    _touch(tmp_path, "Extras/making.of.mkv")
    units = _units(tmp_path)
    mains = sorted(u.main.path.name for u in units if u.main)
    leftovers = sorted(u.path.name for u in units if u.kind == "leftover")
    assert mains == ["Trailer.Park.Boys.S01E01.mkv"]
    assert leftovers == ["Movie (2010) - Trailer.mp4", "Movie.2010-sample.mkv", "making.of.mkv"]


def test_custom_ignore_glob_and_min_size(tmp_path):
    _touch(tmp_path, "keep.S01E01.mkv", size=2000)
    _touch(tmp_path, "tiny.S01E02.mkv", size=10)
    _touch(tmp_path, "skip-me.S01E03.mkv", size=2000)
    units = _units(tmp_path, ignore_patterns=("skip-*",), min_size_bytes=1000)
    mains = [u.main.path.name for u in units if u.main]
    assert mains == ["keep.S01E01.mkv"]


def test_hidden_and_non_recursive(tmp_path):
    _touch(tmp_path, ".partial.mkv")
    _touch(tmp_path, "top.S01E01.mkv")
    _touch(tmp_path, "sub/deep.S01E02.mkv")
    names = [u.path.name for u in _units(tmp_path, recursive=False)]
    assert names == ["top.S01E01.mkv"]


def test_stability_window(tmp_path):
    # ctime cannot be backdated, so move "now" instead of the files.
    _touch(tmp_path, "a.S01E01.mkv")
    now = time.time()
    assert [u.stable for u in _units(tmp_path, now=now, stability_seconds=60)] == [False]
    assert [u.stable for u in _units(tmp_path, now=now + 61, stability_seconds=60)] == [True]


def test_is_stable_uses_newest_of_mtime_and_ctime():
    e = FileEntry(Path("x"), 1, 1, 10, mtime=1000.0, ctime=1100.0)
    assert not is_stable(e, now=1150.0, window=60)  # ctime (rename, cp -p) is recent
    assert is_stable(e, now=1160.0, window=60)


def test_symlinked_dirs_not_followed(tmp_path):
    root = tmp_path / "root"
    _touch(root, "a.S01E01.mkv")
    (root / "loop").symlink_to(root, target_is_directory=True)
    units = _units(root)
    assert [u.path.name for u in units] == ["a.S01E01.mkv"]


def test_walk_is_lazy(tmp_path):
    for i in range(50):
        _touch(tmp_path, f"d{i:02d}/Show.S01E{i:02d}.mkv")
        _touch(tmp_path, f"d{i:02d}/other.S02E{i:02d}.mkv")
    gen = walk_rule(RuleSpec(path=tmp_path, stability_seconds=0), time.time())
    first = next(gen)
    assert first.main is not None  # yields before the whole tree is read


def test_fixture_tree_discovery(fixture_tree):
    out, manifest, _ = fixture_tree
    units = list(walk_rule(RuleSpec(path=out / "staging", stability_seconds=0), time.time()))
    mains = [u for u in units if u.main is not None]
    assert len(mains) >= 30
    disc = [u for u in units if u.kind == "disc"]
    assert {u.skipped_reason for u in disc} == {"disc folder", "disc image"}
    matrix = next(u for u in units if u.path.name.startswith("The.Matrix.1999"))
    assert matrix.kind == "folder" and len(matrix.members) == 4
    seen = {str(m.path.relative_to(out)) for u in units for m in u.members}
    expected = {f for f in manifest["files"] if "/." not in f} | set(manifest["videos"])
    assert expected <= seen  # nothing generated (except hidden files) is dropped
