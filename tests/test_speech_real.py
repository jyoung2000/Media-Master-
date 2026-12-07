"""Phase 7 headline (SPEC §15): REAL spoken-language detection on generated speech samples.

No mock: the app's own worker runs the Whisper tiny ONNX model on fixture videos whose audio
is untagged or `und` (tools/speech_samples.py: flite English, espeak-ng German / French /
Italian, one two-track file with a real tag, one noise file). It runs only where everything
is present, and is skipped with the reason otherwise (the Phase 7 check prints DEFERRED then):

- the optional packages (`uv sync --extra speech --group speech-test`, own venv),
- ffmpeg with the flite filter,
- a ready model in MEDIAMASTER_SPEECH_MODEL_DIR (tools/fetch_speech_model.py fills it).

MEDIAMASTER_SPEECH_REPORT, when set, receives the measured results as JSON.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
MODELS = os.environ.get("MEDIAMASTER_SPEECH_MODEL_DIR")


def _why_not() -> str | None:
    missing = [m for m in ("numpy", "onnxruntime", "espeakng_loader")
               if importlib.util.find_spec(m) is None]
    if missing:
        return f"speech packages not installed here: {', '.join(missing)}"
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return "ffmpeg / ffprobe not installed"
    filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True,
                             text=True).stdout
    if " flite " not in filters:
        return "ffmpeg has no flite filter (English samples)"
    if not MODELS:
        return "MEDIAMASTER_SPEECH_MODEL_DIR not set"
    from mediamaster.speech.model import is_ready

    if not is_ready(Path(MODELS)):
        return f"no ready speech model in {MODELS}"
    return None


REASON = _why_not()
pytestmark = pytest.mark.skipif(REASON is not None, reason=REASON or "")


def _samples():
    spec = importlib.util.spec_from_file_location("speech_samples",
                                                  HERE.parent / "tools" / "speech_samples.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sha(p: str) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def test_real_detection_on_generated_speech(tmp_path, monkeypatch):
    sys.path.insert(0, str(HERE))
    from organize_util import set_folders, setup_admin

    monkeypatch.setenv("MEDIAMASTER_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("MEDIAMASTER_FRONTEND_DIR", str(tmp_path / "no-frontend"))
    monkeypatch.setenv("MEDIAMASTER_WATCH_ENABLED", "false")
    monkeypatch.setenv("MEDIAMASTER_DATASETS_AUTO", "false")
    monkeypatch.setenv("MEDIAMASTER_BROWSE_ROOTS", str(tmp_path))
    monkeypatch.setenv("MEDIAMASTER_SPEECH_MODEL_DIR", MODELS)
    monkeypatch.setenv("MEDIAMASTER_SPEECH_START_DELAY_SECONDS", "0")
    from fastapi.testclient import TestClient

    from mediamaster.config import get_settings

    get_settings.cache_clear()
    t0 = time.monotonic()
    manifest = _samples().build(tmp_path / "media")
    gen_s = time.monotonic() - t0
    before = {m["path"]: _sha(m["path"]) for m in manifest}

    from mediamaster.app import create_app

    with TestClient(create_app()) as c:
        setup_admin(c)
        assert c.put("/api/v1/speech", json={"enabled": False}).status_code == 200  # on by default; this run starts off
        lib = tmp_path / "lib"
        body = set_folders(c, lib / "Movies", lib / "TV", lib / "Anime", tmp_path / "media" / "New")
        r = c.post(f"/api/v1/watch-rules/{body['new_rule_id']}/scan?wait=true")
        assert r.status_code in (200, 202) and r.json()["status"] == "finished", r.text
        st = c.get("/api/v1/speech").json()
        assert st["enabled"] is False and st["model"]["ready"] is True
        t1 = time.monotonic()
        r = c.put("/api/v1/speech", json={"enabled": True})
        assert r.status_code == 200, r.text
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            st = c.get("/api/v1/speech").json()
            if st["state"] in ("idle", "failed") and st["processed_since_start"] >= len(manifest):
                break
            time.sleep(0.5)
        detect_s = time.monotonic() - t1
        assert st["state"] == "idle", st
        files = c.get("/api/v1/files", params={"limit": 50}).json()
        rows = files["items"] if isinstance(files, dict) else files
        by_path = {f["path"]: f["id"] for f in rows}
        report = {"generate_seconds": round(gen_s, 1), "detect_seconds": round(detect_s, 1),
                  "engine": st["engine"], "min_confidence": st["min_confidence"], "files": []}
        problems = []
        for m in manifest:
            fid = by_path[m["path"]]
            facts = c.get(f"/api/v1/files/{fid}").json()["facts"]
            got = {d["track"]: d for d in facts["audio_detected"]}
            for exp in m["expect"]:
                d = got.get(exp["track"])
                entry = {"file": m["name"], "track": exp["track"], "expected": exp,
                         "result": d, "tags": facts["audio"]}
                report["files"].append(entry)
                if exp["kind"] == "detect":
                    if not d or d["status"] != "detected" or d["language"] != exp["language"] \
                            or d["confidence"] < st["min_confidence"]:
                        problems.append(entry)
                elif exp["kind"] == "unsure":
                    if not d or d["status"] != "unsure" or d["language"] is not None:
                        problems.append(entry)
                elif exp["kind"] == "tagged":  # the real tag stays; the track is not detected
                    if d is not None or exp["language"] not in facts["audio"]:
                        problems.append(entry)
        # the media files are never modified
        changed = [p for p, h in before.items() if _sha(p) != h]
    # detail of each stored row (best guess, language probability, no-speech probability)
    from sqlalchemy import create_engine, text

    eng = create_engine(f"sqlite:///{tmp_path / 'config' / 'mediamaster.db'}")
    with eng.connect() as conn:
        report["rows"] = [dict(r._mapping) for r in conn.execute(text(
            "SELECT m.path, s.track, s.status, s.language, s.confidence, s.detail, s.engine "
            "FROM speech_detection s JOIN media_file m ON m.id = s.media_file_id ORDER BY m.path, s.track"))]
    eng.dispose()
    report["changed_files"] = changed
    out = os.environ.get("MEDIAMASTER_SPEECH_REPORT")
    if out:
        Path(out).write_text(json.dumps(report, indent=2, default=str))
    assert not problems, json.dumps(problems, indent=2)
    assert not changed, changed
