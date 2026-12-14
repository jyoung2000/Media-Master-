import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mediamaster.auth import login_throttle
from mediamaster.config import get_settings

# The folder the app uses when no data folder is configured. No test may reach it.
DEFAULT_DATA_DIR = Path("/data")
DEFAULT_TMP = DEFAULT_DATA_DIR / ".mediamaster-tmp"


def _listing(p: Path):
    try:
        return sorted((e.name, e.stat().st_size, e.stat().st_mtime_ns) for e in p.iterdir())
    except OSError:
        return None


@pytest.fixture(autouse=True)
def data_folder(tmp_path, monkeypatch):
    """Every test's data folder is its own tmp_path folder, never /data. The guard fails the test when the
    settings still point at /data, or when /data/.mediamaster-tmp appeared during the test."""
    # Set straight in os.environ, not through monkeypatch: a test may call monkeypatch.undo(), which must not
    # hand the next test back the default /data.
    existed = DEFAULT_TMP.exists()
    listed = _listing(DEFAULT_TMP)  # R3 review of fix E: a write into a folder that already existed is caught too
    before = os.environ.get("MEDIAMASTER_DATA_DIR")
    data = tmp_path / "media-data"
    os.environ["MEDIAMASTER_DATA_DIR"] = str(data)
    get_settings.cache_clear()
    try:
        yield data
        pointed_at = get_settings().data_dir
        if Path(pointed_at) == DEFAULT_DATA_DIR:
            pytest.fail("the test pointed the data folder at /data; it must use its own tmp_path folder")
        if DEFAULT_TMP.exists() and not existed:
            pytest.fail(f"the test left {DEFAULT_TMP} behind; temporary files belong under tmp_path")
        if _listing(DEFAULT_TMP) != listed:
            pytest.fail(f"the test changed the files in {DEFAULT_TMP}; temporary files belong under tmp_path")
    finally:
        # Not removed when there was none before: a job thread of this test may still run after it, and must
        # not fall back to /data (the default) when it reads the settings.
        if before is not None:
            os.environ["MEDIAMASTER_DATA_DIR"] = before
        get_settings.cache_clear()


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    d = tmp_path / "config"
    monkeypatch.setenv("MEDIAMASTER_CONFIG_DIR", str(d))
    monkeypatch.setenv("MEDIAMASTER_FRONTEND_DIR", str(tmp_path / "no-frontend"))
    monkeypatch.setenv("MEDIAMASTER_WATCH_ENABLED", "false")
    monkeypatch.setenv("MEDIAMASTER_DATASETS_AUTO", "false")
    monkeypatch.setenv("MEDIAMASTER_BROWSE_ROOTS", str(tmp_path))
    # Phase 9: no encoder probe at startup in tests; the first call that needs one probes
    # (cached per process, so the suite probes once).
    monkeypatch.setenv("MEDIAMASTER_COMPRESS_PROBE_AT_START", "false")
    get_settings.cache_clear()
    login_throttle._fails.clear()
    yield d
    get_settings.cache_clear()


@pytest.fixture
def client(config_dir):
    from mediamaster.app import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def admin(client):
    r = client.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture(scope="session")
def fixture_tree(tmp_path_factory):
    """The tools/make_fixtures.py staging tree, built once per test session."""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "make_fixtures", Path(__file__).resolve().parents[1] / "tools" / "make_fixtures.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = tmp_path_factory.mktemp("fixtures") / "tree"
    manifest = mod.build(out, video=True, scale=False)
    return out, manifest, mod


@pytest.fixture(scope="session")
def compress_media(tmp_path_factory):
    """Phase 9: generated video fixtures (ffmpeg lavfi), each built once per session and
    copied into a test's library on demand (tests/compress_util.py)."""
    from compress_util import Media

    return Media(tmp_path_factory.mktemp("compress-media"))


@pytest.fixture
def realtime_encode(monkeypatch):
    """Keep the actual encoder alive for POSIX signal tests even on very fast hosts.

    FFmpeg reads at the source rate only in these tests. Otherwise the whole
    eight-second clip can finish before the first progress update, and a kill
    intended for the encoder hits the verifier instead.
    """
    from mediamaster.compress import commands

    build = commands.encode_argv

    def paced(*args, **kwargs):
        argv = build(*args, **kwargs)
        argv.insert(argv.index("-i"), "-re")
        return argv

    monkeypatch.setattr(commands, "encode_argv", paced)


@pytest.fixture(autouse=True)
def _job_runner_open():
    """Phase 10 fix: an app's final shutdown keeps the job runner closed; every test starts with it open."""
    from mediamaster.activity.runner import runner

    runner.reopen()
    yield
