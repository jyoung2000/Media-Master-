"""Phase 9 check, part 2: the Compress flow over HTTP against a live server.

Usage: check_phase9_live.py BASE_URL DATA_DIR SERVER_PID
Makes a small generated fixture library under DATA_DIR (ffmpeg lavfi videos, Pillow images;
never real media), then: setup, folders, capabilities (CPU mode), image libraries not loaded
while idle, scan, Test, Compress and Optimize through the preview token, status totals,
Restore from History (byte-identical), Purge now preview and apply. Prints PASS / FAIL lines
and, last, `RSS <MB>` for the footprint item."""

from __future__ import annotations

import hashlib
import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

base, data, pid = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method: str, path: str, body=None, timeout: float = 170):
    req = urllib.request.Request(base + "/api/v1" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with op.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def say_so(path: str, body=None):
    st, out = call("POST", path, body)
    if st == 200 and isinstance(out, dict) and out.get("preview"):
        sep = "&" if "?" in path else "?"
        st, out = call("POST", f"{path}{sep}preview=false&preview_token={out['preview_token']}", body)
    return st, out


def line(ok: bool, text: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + text, flush=True)


def sha(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def maps_have(names: tuple[str, ...]) -> list[str]:
    try:
        text = Path(f"/proc/{pid}/maps").read_text()
    except OSError:
        return ["(no /proc maps)"]
    return [n for n in names if n in text]


# --- fixtures ------------------------------------------------------------------------------
import compress_util as cu  # noqa: E402

lib = data / "lib"
store = cu.Media(data / "fixtures")
movies, tv = lib / "Movies", lib / "TV"
for d in (movies, tv, lib / "Anime"):
    d.mkdir(parents=True, exist_ok=True)
mkv = store.copy("mkv2", movies / "Twö Subs (2023)")
avi = store.copy("avi", movies / "Old Film (1999)")
png = cu.png_with_text(movies / "Twö Subs (2023)" / "poster.png", size=96)
jpg = cu.jpeg_with_exif(movies / "Old Film (1999)" / "fanart.jpg")
digest = {p: sha(p) for p in (mkv, avi, png, jpg)}

call("POST", "/setup", {"username": "admin", "password": "correct horse"})
st, f = call("PUT", "/libraries", {"movie": str(movies), "tv": str(tv), "anime": str(lib / "Anime"), "new": ""})
assert st == 200, f

end = time.time() + 60
caps = {}
while time.time() < end:
    st, caps = call("GET", "/compress/capabilities")
    if st == 200 and caps.get("state") == "ready":
        break
    time.sleep(0.5)
line(caps.get("state") == "ready" and caps["hevc"]["encoder"] == "libx265" and "CPU mode" in caps["words"],
     f"live: startup probe in the background found {caps.get('hevc', {}).get('encoder')} "
     f"(rung {caps.get('hevc', {}).get('rung')}), words say CPU mode; AV1 "
     f"{'available' if caps.get('av1', {}).get('available') else 'not offered'}")
loaded = maps_have(("PIL/_imaging", "oxipng", "mozjpeg"))
line(loaded == [], f"live: image libraries not loaded while idle ({', '.join(loaded) or 'none mapped'})")

before = cu.tree(lib)
st, sc = call("POST", "/compress/scan?wait=true", {"kind": "all"})
line(st == 200 and sc["video"]["ready"] == 2 and sc["image"]["ready"] == 2 and cu.tree(lib) == before,
     f"live: scan lists {sc.get('video')} videos and {sc.get('image')} images; nothing on disk changed")
st, cands = call("GET", "/compress/candidates?kind=video&state=ready")
ids = {i["name"]: i["id"] for i in cands["items"]}
st, t = call("POST", "/compress/test?wait=true", {"candidate_ids": [ids[mkv.name]]})
tt = (t.get("results") or [{}])[0].get("test") or {}
tq = tt.get("quality") or {}
line(st == 200 and tt.get("status") == "done" and tt.get("fps", 0) > 0 and cu.tree(lib) == before
     and tq.get("ssim") is not None and tq.get("psnr") is not None,
     f"live: Test measured {tt.get('fps')} fps and about {tt.get('est_saving_pct')} % smaller, sample SSIM "
     f"{tq.get('ssim')} / PSNR {tq.get('psnr')} dB; wrote nothing")

st, pv = call("POST", "/compress/jobs", {"kind": "video", "candidate_ids": list(ids.values())})
ok_prev = st == 200 and pv.get("preview") is True and pv.get("count") == 2 and cu.tree(lib) == before
st, run = call("POST", f"/compress/jobs?wait=true&preview=false&preview_token={pv.get('preview_token')}",
               {"kind": "video", "candidate_ids": list(ids.values())})
jobs = {Path(j["path"]).name: j for j in (run.get("jobs") or [])}
line(ok_prev and st == 200 and all(j["status"] == "done" for j in jobs.values()) and len(jobs) == 2
     and avi.with_suffix(".mkv").exists() and not avi.exists(),
     f"live: Compress previews ({pv.get('title')}, {pv.get('container_changes')} container change), then runs "
     f"with the token: {[(n, j['status'], j.get('saved_pct')) for n, j in jobs.items()]}")
qs = {n: (j.get("quality") or {}) for n, j in jobs.items()}
line(len(qs) == 2 and all(q.get("passed") is True and q.get("frames") for q in qs.values()),
     "live: measured picture check of both jobs (needed SSIM {ssim} / worst {ssim_min}, PSNR {psnr} / worst "
     "{psnr_min} dB): ".format(**(next(iter(qs.values()), {}).get("needed") or {"ssim": "?", "ssim_min": "?",
                                                                              "psnr": "?", "psnr_min": "?"}))
     + "; ".join(f"{n}: SSIM {q.get('ssim')} (worst {q.get('ssim_min')}), PSNR {q.get('psnr')} dB (worst "
                 f"{q.get('psnr_min')} dB), {q.get('frames')} frames" for n, q in qs.items()))
st, ic = call("GET", "/compress/candidates?kind=image&state=ready")
st, ir = say_so("/compress/jobs?wait=true", {"kind": "image", "candidate_ids": [i["id"] for i in ic["items"]]})
line(st == 200 and all(j["status"] == "done" for j in ir.get("jobs") or []) and len(ir.get("jobs") or []) == 2,
     f"live: Optimize images (lossless): {[(Path(j['path']).name, j['status'], j.get('saved_pct')) for j in ir.get('jobs') or []]}")
st, s = call("GET", "/compress/status")
tv_, ti = s["totals"]["video"], s["totals"]["image"]
line(st == 200 and tv_["done"] == 2 and tv_["reclaimable_files"] == 2 and ti["done"] == 2 and tv_["saved_bytes"] > 0,
     f"live: status totals: video saved {tv_['saved_bytes']} bytes, {tv_['reclaimable_files']} originals "
     f"reclaimable ({tv_['reclaimable_bytes']} bytes); images saved {ti['saved_bytes']} bytes")
h = call("GET", "/history?kind=compress")[1]["items"]
line(len(h) == 2 and {c["kind"] for c in h} == {"compress"} and all(c["revertible"] for c in h),
     f"live: History has {[c['title'] for c in h]}, both restorable")

ja = jobs[avi.name]
st, rp = call("POST", f"/history/ops/{ja['op_id']}/revert")
st2, rr = say_so(f"/history/ops/{ja['op_id']}/revert")
line(st == 200 and [o["op"] for o in rp.get("ops", [])] == ["swap_out", "restore"] and st2 == 200
     and avi.exists() and sha(avi) == digest[avi] and not avi.with_suffix(".mkv").exists(),
     f"live: Restore previews {[o['op'] for o in rp.get('ops', [])]}, then brings back the original .avi "
     "byte for byte and removes the .mkv")

st, pp = call("POST", "/compress/purge", {})
n_del = sum(1 for o in pp.get("ops", []) if o["op"] == "delete" and o["will"] == "ok")
st2, pr = say_so("/compress/purge", {})
s2 = call("GET", "/compress/status")[1]["totals"]
line(st == 200 and pp.get("preview") is True and n_del == 3 and st2 == 200 and pr.get("deleted") == 3
     and s2["video"]["reclaimed_files"] == 1 and s2["image"]["reclaimed_files"] == 2,
     f"live: Purge now previews {pp.get('title')!r} ({pp.get('bytes')} bytes), then clears them; "
     "the restored file is not listed")
time.sleep(1)
rss = None
try:
    for ln in Path(f"/proc/{pid}/status").read_text().splitlines():
        if ln.startswith("VmRSS:"):
            rss = int(ln.split()[1]) // 1024
except OSError:
    pass
print(f"RSS {rss if rss is not None else '?'}", flush=True)
