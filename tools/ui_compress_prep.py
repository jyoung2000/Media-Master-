"""Phase 9 step 3: prepares a live server for the Compress browser checklist
(tools/ui_compress.cjs, plan §7.9) and for looking at the screens by hand.

Usage: ui_compress_prep.py BASE_URL DATA_DIR [--long] [--many N]
Makes a small generated fixture library under DATA_DIR (ffmpeg lavfi videos, Pillow images;
never real media), creates the admin account (admin / "correct horse") and sets the folders.
It does not scan: the checklist starts from the never-scanned state. Two more videos wait in
DATA_DIR/spare (outside the library) for the checklist's later items. `--long` adds an
8-second video (a queue that runs long enough to look at); `--many N` adds N more copies
(a table that scrolls). Prints `READY` when done."""

from __future__ import annotations

import http.cookiejar
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

base, data = sys.argv[1], Path(sys.argv[2])
flags = sys.argv[3:]
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method: str, path: str, body=None):
    req = urllib.request.Request(base + "/api/v1" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with op.open(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


import compress_util as cu  # noqa: E402

lib = data / "lib"
store = cu.Media(data / "fixtures")
movies, tv, anime = lib / "Movies", lib / "TV", lib / "Anime"
for d in (movies, tv, anime):
    d.mkdir(parents=True, exist_ok=True)
store.copy("mkv2", movies / "Twö Subs (2023)")
store.copy("avi", movies / "Old Film (1999)")
store.copy("hevc", movies / "Already Small (2019)")
store.copy("mp4", tv / "Mövie Show" / "Season 01")
cu.png_with_text(movies / "Twö Subs (2023)" / "poster.png", size=96)
cu.jpeg_with_exif(movies / "Old Film (1999)" / "fanart.jpg")
# Waiting outside the library: the checklist moves these in after its first items (which count
# the rows of the first scan) and scans again. Same generated video, other names.
spare = data / "spare" / "Movies"
for title in ("Wait One (2001)", "Wait Two (2002)"):
    store.copy("mkv2", spare / title, as_name=f"{title}.mkv")
if "--long" in flags:
    store.copy("long", tv / "Long One" / "Season 01")
if "--many" in flags:
    n = int(flags[flags.index("--many") + 1])
    for i in range(n):
        store.copy("mkv2", tv / "Many" / f"Season {i // 20 + 1:02d}", as_name=f"Many S{i // 20 + 1:02d}E{i % 20 + 1:02d}.mkv")
        if i % 3 == 0:
            cu.png_with_text(tv / "Many" / f"Season {i // 20 + 1:02d}" / f"thumb-{i:03d}.png", size=64, seed=i)

st, out = call("POST", "/setup", {"username": "admin", "password": "correct horse"})
assert st in (200, 201), (st, out)
st, out = call("PUT", "/libraries", {"movie": str(movies), "tv": str(tv), "anime": str(anime), "new": ""})
assert st == 200, (st, out)
# The fixture files are made a moment ago: a file younger than the rule's stability window is held as
# "still copying" (pipeline/scan.py). The fixture rules settle at once, as in ui_files_prep.py.
for rid in [l["scan_rule_id"] for l in out["libraries"] if l.get("scan_rule_id")]:
    st, _b = call("PATCH", f"/watch-rules/{rid}", {"stability_seconds": 0})
    assert st == 200, (st, _b)
print("READY", flush=True)
