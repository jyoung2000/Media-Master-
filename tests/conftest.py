import pytest
from fastapi.testclient import TestClient

from mediamaster.auth import login_throttle
from mediamaster.config import get_settings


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


@pytest.fixture(autouse=True)
def _job_runner_open():
    """Phase 10 fix: an app's final shutdown keeps the job runner closed; every test starts with it open."""
    from mediamaster.activity.runner import runner

    runner.reopen()
    yield
