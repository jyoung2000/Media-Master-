"""Exercise scan, preview, lossy video encoding, verification and swap in a temporary library."""

import hashlib
import json
import os
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient


def benchmark(root: Path):
    data = root / "data"
    os.environ.update(
        MEDIAMASTER_CONFIG_DIR=str(root / "config"), MEDIAMASTER_DATA_DIR=str(data),
        MEDIAMASTER_BROWSE_ROOTS=str(data), MEDIAMASTER_SHARE_PORT="0",
        MEDIAMASTER_COMPRESS_PROBE_AT_START="false", MEDIAMASTER_WATCH_ENABLED="false",
        MEDIAMASTER_DATASETS_AUTO="false",
    )
    from mediamaster.app import create_app
    from mediamaster.config import get_settings

    dirs = {kind: str(data / kind) for kind in ("movie", "tv", "anime")}
    for path in dirs.values():
        Path(path).mkdir(parents=True)
    src = root / "source.mkv"
    subprocess.run([
        "ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=1280x720:rate=24:duration=8", "-f", "lavfi", "-i", "sine=duration=8",
        "-c:v", "libx264", "-preset", "ultrafast", "-qp", "12", "-c:a", "aac", str(src),
    ], check=True)
    for i in range(3):
        dst = Path(dirs["movie"]) / f"Trial {i}.mkv"
        shutil.copyfile(src, dst)
        os.utime(dst, (time.time() - 7200,) * 2)
    elapsed = []
    with TestClient(create_app()) as client:
        api = "/api/v1/"
        client.post(api + "setup", json={"username": "admin", "password": os.urandom(16).hex()}).raise_for_status()
        client.put(api + "libraries", json={**dirs, "new": ""}).raise_for_status()
        client.post(api + "compress/capabilities/redetect").raise_for_status()
        client.post(api + "compress/scan?wait=true", json={"kind": "video"}).raise_for_status()
        rows = client.get(api + "compress/candidates?kind=video&state=ready").raise_for_status().json()["items"]
        assert len(rows) == 3, rows
        for item in rows:
            body = {"kind": "video", "candidate_ids": [item["id"]], "preset": "transparent", "codec": "hevc"}
            url = api + "compress/jobs"
            preview = client.post(url, json=body, params={"preview": True}).raise_for_status().json()
            params = {"wait": True, "preview": False, "preview_token": preview["preview_token"]}
            start = time.perf_counter()
            job = client.post(url, json=body, params=params).raise_for_status().json()["jobs"][0]
            elapsed.append(time.perf_counter() - start)
            assert job["status"] == "done" and job["original"] == "quarantined", job
            assert job["quality"]["passed"] and job["saved_bytes"] > 0, job
            print(json.dumps(dict(seconds=round(elapsed[-1], 3), encoder=job["encoder"],
                                  before=job["src_bytes"], after=job["out_bytes"],
                                  ssim=job["quality"]["ssim"], psnr=job["quality"]["psnr"])))
        assert any(hashlib.sha256(p.read_bytes()).digest() == hashlib.sha256(src.read_bytes()).digest()
                   for p in data.rglob("*") if p.is_file() and p.stat().st_size == src.stat().st_size)
        print("Speed", getattr(get_settings(), "compress_speed", "baseline"),
              "median", round(statistics.median(elapsed), 3), "seconds including verification and swap")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        benchmark(Path(folder))
