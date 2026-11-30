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
import subprocess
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




def distinct(p: Path, tag: str) -> Path:
    """Gives a copy its own bytes (a trailer after the media data, which players ignore), so that
    the scan does not take it for a duplicate of its siblings."""
    with p.open("ab") as f:
        f.write(f"\n%mm-fixture {tag}\n".encode())
    return p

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
    locked_file = distinct(store.copy("mp4", movies / "Locked Film (2005)", as_name="Locked Film (2005).mp4"), "locked")
    dup = store.copy("mp4", movies / "Dup Film (2010)", as_name="Dup Film (2010).mp4")
    shutil.copy2(dup, movies / "Dup Film (2010)" / "Dup Film copy (2010).mp4")
    (movies / "Broken (2020)").mkdir(exist_ok=True)
    (movies / "Broken (2020)" / "Broken (2020).mkv").write_bytes(b"not a video\n" * 40)
    cu.png_with_text(movies / "Twö Subs (2023)" / "poster.png", size=96)
    # TV: a series with two seasons, 44 episodes (the drag item needs 40 rows), and a long video.
    # Every episode is in the catalogue's list (tests/corpus/catalogue.json), so the series
    # matches: Breaking Bad has 7 episodes in season 1, The Office 6 in season 1 and 22 in season 2.
    for show, seasons in (("Breaking Bad (2008)", {1: 7}), ("The Office (2005)", {1: 6, 2: 22})):
        tag = show.split(" (")[0]
        for s, n in seasons.items():
            for e in range(1, n + 1):
                distinct(store.copy("mp4", tv / show / f"Season {s:02d}", as_name=f"{tag} S{s:02d}E{e:02d}.mp4"), f"{tag} S{s}E{e}")
    store.copy("long", tv / "Long One" / "Season 01")
    # A 60-second video for the Pause item: an encode that outlives a click on Pause (generated
    # here with ffmpeg; the store's `long` fixture encodes in seconds).
    pause_dir = movies / "Pause Film (2024)"
    pause_dir.mkdir(parents=True, exist_ok=True)
    pause_file = pause_dir / "Pause Film (2024).mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=60:size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=60", "-c:v", "libx264", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(pause_file)], check=True, timeout=150)
    cu.age(pause_file)
    # A second 60-second video for the Stop item (7.5): its own encode, so the Pause film stays as it is.
    stop_dir = movies / "Stop Film (2024)"
    stop_dir.mkdir(parents=True, exist_ok=True)
    stop_file = stop_dir / "Stop Film (2024).mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=duration=60:size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=330:duration=60", "-c:v", "libx264", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(stop_file)], check=True, timeout=150)
    cu.age(stop_file)
    # Waiting outside the library: a file in staging that the first sort will take.
    distinct(store.copy("mkv2", staging, as_name="The Matrix (1999).mkv"), "staged")

    st, out = call("POST", "/setup", {"username": "admin", "password": "correct horse"})
    assert st in (200, 201), (st, out)
    st, f = call("PUT", "/libraries", {"movie": str(movies), "tv": str(tv), "anime": str(anime),
                                        "new": str(staging)})
    assert st == 200, (st, f)
    st, _b = call("POST", "/auth/login", {"username": "admin", "password": "correct horse"})
    assert st in (200, 204), (st, _b)
    for rid in [f["new_rule_id"]] + [l["scan_rule_id"] for l in f["libraries"]]:
        call("PATCH", f"/watch-rules/{rid}", {"stability_seconds": 0})
    for rid in [f["new_rule_id"]] + [l["scan_rule_id"] for l in f["libraries"]]:
        for _ in range(120):
            st, _b = call("POST", f"/watch-rules/{rid}/scan?wait=true")
            if st == 202:
                break
            time.sleep(0.5)
    # Identify what the scans found while preview mode is still on (the scans answer before their
    # background work ends); only then turn preview off, so nothing is sorted behind the list's back.
    call("POST", "/organize/run?wait=true")
    call("PATCH", "/settings", {"dry_run": False})
    for l in f["libraries"]:
        call("PATCH", f"/libraries/{l['id']}", {"deletions_allowed": True})
    call("POST", "/duplicates/scan")
    st, groups = call("GET", "/duplicates?members=true")
    for g in groups["items"]:
        if g["kind"] == "identity":
            call("POST", f"/duplicates/{g['id']}/approve")
    st, rows = call("GET", "/browse/files?view=all&limit=200")
    assert st == 200 and "items" in rows, (st, str(rows)[:200])
    locked = [r["id"] for r in rows["items"] if r.get("path") == str(locked_file)]
    assert locked, "the locked fixture file is not in the library listing"
    st, out = call("POST", "/items/lock", {"selection": {"ids": locked}, "locked": True})
    assert st == 200, (st, out)
    # one file goes to its library place, so the list has a Sorted row (item 12.4)
    staged = [r["id"] for r in rows["items"] if r["name"] == "The Matrix (1999).mkv"]
    if staged:
        st, out = call("POST", "/items/sort?wait=true", {"selection": {"ids": staged}})
        assert st in (200, 202), (st, out)
    names = {
        "compress": store.path("mkv2").name, "old": store.path("avi").name,
        "small": store.path("hevc").name, "locked": locked_file.name,
        "dup": dup.name, "broken": "Broken (2020).mkv", "long": store.path("long").name,
        "pause": "Pause Film (2024).mkv", "stop": "Stop Film (2024).mkv", "series": "Breaking Bad (2008)", "office": "The Office (2005)", "staged": "The Matrix (1999).mkv",
    }
    (data / "names.json").write_text(json.dumps(names, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"READY {len(rows['items'])} rows, locked {locked_file.name}", flush=True)
except AssertionError as e:
    print(f"prep failed: {e}", file=sys.stderr)
    sys.exit(2)
except Exception as e:  # the fixture store skips (pytest.skip) when ffmpeg lacks an encoder
    print(f"prep failed: {e}", file=sys.stderr)
    sys.exit(2)
