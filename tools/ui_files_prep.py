"""Phase 10 part 6a: builds the generated fixture library for the Files browser checklist
(tools/ui_files.cjs) and sets up a live server to match it. Never real media: every video is
a generated ffmpeg fixture copied from the session store (tests/compress_util.py), every other
file is written here.

Usage: ui_files_prep.py BASE_URL DATA_DIR
Makes DATA_DIR/lib (Movies, TV, Anime, staging), creates the admin account (admin / "correct horse"),
sets the libraries, turns preview mode off, scans, and approves the fixture duplicate pair. Prints
`READY <n rows>` when done. Exit 0 on success, 2 when ffmpeg cannot make the fixtures (the caller
prints SKIP with the reason)."""

from __future__ import annotations

import http.cookiejar
import json
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

base, data = sys.argv[1], Path(sys.argv[2])
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method: str, path: str, body=None):
    req = urllib.request.Request(base + "/api/v1" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with op.open(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


import compress_util as cu  # noqa: E402

lib = data / "lib"
store = cu.Media(data / "fixtures")
try:
    movies, tv, anime, staging = lib / "Movies", lib / "TV", lib / "Anime", data / "staging"
    for d in (movies, tv, anime, staging):
        d.mkdir(parents=True, exist_ok=True)
    # Movies: a compressible video, an old AVI, one that cannot shrink, a locked file, an identity
    # duplicate pair, and a broken file (its status is Problem).
    store.copy("mkv2", movies / "Twö Subs (2023)")
    store.copy("avi", movies / "Old Film (1999)")
    store.copy("hevc", movies / "Already Small (2019)")
    store.copy("mp4", movies / "Locked Film (2005)")
    dup = store.copy("mp4", movies / "Dup Film (2010)")
    shutil.copy2(dup, movies / "Dup Film (2010)" / "Dup Film copy (2010).mp4")
    (movies / "Broken (2020)").mkdir(exist_ok=True)
    (movies / "Broken (2020)" / "Broken (2020).mkv").write_bytes(b"not a video\n" * 40)
    cu.png_with_text(movies / "Twö Subs (2023)" / "poster.png", size=96)
    # TV: a series with two seasons, 44 episodes (the drag item needs 40 rows), and a long video.
    for s in (1, 2):
        for e in range(1, 23):
            store.copy("mp4", tv / "Big Show" / f"Season {s:02d}", as_name=f"Big Show S{s:02d}E{e:02d}.mp4")
    store.copy("long", tv / "Long One" / "Season 01")
    # Waiting outside the library: a file in staging that the first sort will take.
    store.copy("mkv2", staging, as_name="Staged Movie (2021).mkv")

    st, out = call("POST", "/setup", {"username": "admin", "password": "correct horse"})
    assert st in (200, 201), (st, out)
    st, f = call("PUT", "/libraries", {"movie": str(movies), "tv": str(tv), "anime": str(anime),
                                        "new": str(staging)})
    assert st == 200, (st, f)
    for rid in [f["new_rule_id"]] + [l["scan_rule_id"] for l in f["libraries"]]:
        call("PATCH", f"/watch-rules/{rid}", {"stability_seconds": 0})
    for rid in [f["new_rule_id"]] + [l["scan_rule_id"] for l in f["libraries"]]:
        for _ in range(120):
            st, _b = call("POST", f"/watch-rules/{rid}/scan?wait=true")
            if st == 202:
                break
            time.sleep(0.5)
    call("PATCH", "/settings", {"dry_run": False})
    for l in f["libraries"]:
        call("PATCH", f"/libraries/{l['id']}", {"deletions_allowed": True})
    call("POST", "/duplicates/scan")
    st, groups = call("GET", "/duplicates?members=true")
    for g in groups["items"]:
        if g["kind"] == "identity":
            call("POST", f"/duplicates/{g['id']}/approve")
    st, rows = call("GET", "/browse/files?view=all&limit=500")
    print(f"READY {len(rows.get('items', []))} rows", flush=True)
except AssertionError as e:
    print(f"prep failed: {e}", file=sys.stderr)
    sys.exit(2)
except Exception as e:  # the fixture store skips (pytest.skip) when ffmpeg lacks an encoder
    print(f"prep failed: {e}", file=sys.stderr)
    sys.exit(2)
