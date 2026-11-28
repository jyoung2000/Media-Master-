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
