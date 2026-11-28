"""Fixture generator (SPEC §14) and its safety rules."""

import json
import shutil
import subprocess

import pytest


def test_builds_tree_with_manifest(fixture_tree):
    out, manifest, mod = fixture_tree
    assert (out / mod.MARKER).exists()
    assert json.loads((out / "manifest.json").read_text())["files"] == manifest["files"]
    names = "\n".join(manifest["files"])
    for group in ("staging/movies/", "staging/tv/", "staging/anime/", "staging/junk/"):
        assert group in names
    assert all((out / f).exists() for f in manifest["files"])


@pytest.mark.skipif(
    shutil.which("ffprobe") is None or shutil.which("ffmpeg") is None, reason="ffmpeg/ffprobe not installed"
)
def test_generated_videos_probe_with_language(fixture_tree):
    out, manifest, _ = fixture_tree
    assert manifest["video_status"] == "made"
    for rel, lang in manifest["video_languages"].items():
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:stream_tags=language",
             "-of", "json", str(out / rel)],
            capture_output=True, text=True, check=True,
        )  # fmt: skip
        streams = json.loads(res.stdout)["streams"]
        assert {s["codec_type"] for s in streams} == {"video", "audio"}
        audio = next(s for s in streams if s["codec_type"] == "audio")
        assert audio["tags"]["language"] == lang


def test_rerun_is_idempotent_and_never_overwrites(fixture_tree):
    out, manifest, mod = fixture_tree
    victim = out / manifest["files"][0]
    victim.write_bytes(b"user change")
    m2 = mod.build(out, video=False)
    assert m2["files"] == []
    assert victim.read_bytes() == b"user change"


def test_refuses_foreign_non_empty_dir(tmp_path, fixture_tree):
    _, _, mod = fixture_tree
    d = tmp_path / "busy"
    d.mkdir()
    (d / "precious.mkv").write_bytes(b"x")
    with pytest.raises(mod.Refused):
        mod.build(d, video=False)
    assert sorted(p.name for p in d.iterdir()) == ["precious.mkv"]


def test_refuses_repo_paths(fixture_tree):
    _, _, mod = fixture_tree
    for target in (mod.REPO, mod.REPO / "backend", mod.REPO / "tests" / "golden", mod.REPO.parent):
        with pytest.raises(mod.Refused):
            mod.check_target(target)
    mod.check_target(mod.REPO / "testdata" / "fresh-subdir")  # gitignored: allowed


def test_scale_paths():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "mf", Path(__file__).resolve().parents[1] / "tools" / "make_fixtures.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    paths = mod.scale_paths()
    huge = [p for p in paths if p.startswith("scale/Huge Show")]
    assert len(huge) == 1000
    assert len({p.split("/")[2] for p in huge}) == 20
    assert len({p.split("/")[2] for p in paths if p.startswith("scale/library/")}) == 500


def test_cli_exit_codes(tmp_path):
    import sys
    from pathlib import Path

    tool = Path(__file__).resolve().parents[1] / "tools" / "make_fixtures.py"
    ok = subprocess.run([sys.executable, str(tool), str(tmp_path / "t"), "--no-video"], capture_output=True)
    assert ok.returncode == 0
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "f").write_text("x")
    bad = subprocess.run([sys.executable, str(tool), str(tmp_path / "x")], capture_output=True, text=True)
    assert bad.returncode == 2 and "not empty" in bad.stderr
