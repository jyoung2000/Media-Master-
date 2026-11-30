#!/usr/bin/env python3
"""Smoke test that runs INSIDE a mediamaster test container (started by docker-test.ps1).

    docker exec <container> python /repo/tools/docker/smoke.py main
    docker exec <container> python /repo/tools/docker/smoke.py after-restart
    docker exec <container> python /repo/tools/docker/smoke.py live

main            Container facts (who the app runs as, one process, ffmpeg, memory), then the
                whole sort flow on generated fixtures under <data>/smoke: first-run setup,
                folders, scan, identify (local stand-in for TMDB and TVmaze), preview mode
                moves nothing, sort, thumbnails, playback stream, undo, History, and (Phase 9)
                Compress: the detected encoder, one AVI compressed and restored.
after-restart   The account, the settings and the sorted files are still there after a restart.
live            Informational only: presses "Test" for every source that needs no key and
                downloads the anime lists, against the real services. Never fails the run.

Prints one PASS / FAIL / INFO line per item and a last line "SMOKE <phase>: N passed, N failed".
Exit code 1 when anything failed.

Safety: it only runs in a container started with MEDIAMASTER_SMOKE_TEST=1, only on a fresh
config (no account yet, for main and live), and only writes under <data>/smoke. Fixtures come
from tools/make_fixtures.py. Never real media. Standard library only; ASCII output.
"""

from __future__ import annotations

import ctypes
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get("SMOKE_BASE", "http://127.0.0.1:%s" % os.environ.get("MEDIAMASTER_PORT", "8642"))
DATA = Path(os.environ.get("SMOKE_DATA", "/data"))
CONFIG = Path(os.environ.get("SMOKE_CONFIG", "/config"))
REPO = Path(os.environ.get("SMOKE_REPO", "/repo"))
APP_PID = int(os.environ.get("SMOKE_APP_PID", "1"))
STATE_DIR = Path(os.environ.get("SMOKE_STATE", "/tmp/mm-smoke"))
STUB_PORT = int(os.environ.get("SMOKE_STUB_PORT", "18765"))
SMOKE = DATA / "smoke"
USER, PASSWORD = "smoketest", "smoke test only 1"

PASSES = 0
FAILS = 0


def say(kind: str, text: str) -> None:
    global PASSES, FAILS
    if kind == "PASS":
        PASSES += 1
    elif kind == "FAIL":
        FAILS += 1
    line = "%-4s  %s" % (kind, text)
    print(line.encode("ascii", "replace").decode("ascii"), flush=True)


def check(ok: bool, text: str, detail: str = "") -> bool:
    say("PASS" if ok else "FAIL", text + ((" [" + detail + "]") if detail and not ok else ""))
    return ok


class Skip(Exception):
    pass


# --- HTTP ------------------------------------------------------------------------------

_jar = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                      urllib.request.HTTPCookieProcessor(_jar))


def http(method: str, path: str, body=None, headers: dict | None = None, timeout: float = 60,
         auth: bool = True):
    """Returns (status, headers, bytes). Never raises on an HTTP status."""
    data = None
    h = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    opener = _opener if auth else urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def api(method: str, path: str, body=None, timeout: float = 60):
    status, _h, raw = http(method, "/api/v1" + path, body, timeout=timeout)
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw


def say_so(path: str, body=None, timeout: float = 300):
    """Phase 8: an action previews while preview mode is on; apply it with the token, the way
    the preview dialog does. With preview mode off the first answer is already the result."""
    status, res = api("POST", path, body, timeout=timeout)
    if status == 200 and isinstance(res, dict) and res.get("preview"):
        sep = "&" if "?" in path else "?"
        status, res = api("POST", "%s%spreview=false&preview_token=%s" % (path, sep, res["preview_token"]),
                          body, timeout=timeout)
    return status, res


def wait_health(seconds: float = 60) -> dict | None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            status, _h, raw = http("GET", "/api/v1/health", timeout=5, auth=False)
            if status == 200:
                return json.loads(raw)
        except OSError:
            pass
        time.sleep(0.5)
    return None


# --- process and filesystem facts ---------------------------------------------------------


def proc_status(pid: int) -> dict:
    out = {}
    for line in Path("/proc/%d/status" % pid).read_text().splitlines():
        k, _, v = line.partition(":")
        out[k] = v.strip()
    return out


def other_pids() -> list[int]:
    me = {os.getpid(), os.getppid()}
    return sorted(int(p.name) for p in Path("/proc").iterdir()
                  if p.name.isdigit() and int(p.name) not in me)


def cmdline(pid: int) -> str:
    try:
        return Path("/proc/%d/cmdline" % pid).read_bytes().replace(b"\0", b" ").decode().strip()
    except OSError:
        return ""


def fstype(path: Path) -> str:
    best, kind = "", "?"
    real = os.path.realpath(path)
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, _, right = line.partition(" - ")
        mnt = left.split()[4]
        if (real == mnt or real.startswith(mnt.rstrip("/") + "/")) and len(mnt) >= len(best):
            best, kind = mnt, right.split()[0]
    return kind


def as_app(cmd: list[str]) -> list[str]:
    """Run a command as the app's user when this script was started as root (docker exec)."""
    if os.geteuid() != 0:
        return cmd
    st = os.stat("/proc/%d" % APP_PID)
    return ["setpriv", "--reuid=%d" % st.st_uid, "--regid=%d" % st.st_gid, "--clear-groups", "--"] + cmd


def tree(root: Path) -> set[str]:
    out = set()
    for d, _dirs, files in os.walk(root):
        for f in files:
            out.add(os.path.relpath(os.path.join(d, f), root))
    return out


def fs_probe(d: Path) -> str:
    """What this folder's filesystem can do; informational."""
    d.mkdir(parents=True, exist_ok=True)
    a, b, c = d / "probe-a", d / "probe-b", d / "PROBE-A"
    facts = []
    try:
        a.write_bytes(b"x")
        try:
            os.link(a, b)
            facts.append("hard links yes")
        except OSError as e:
            facts.append("hard links NO (%s)" % e.strerror)
        facts.append("case-insensitive names" if c.exists() else "case-sensitive names")
        b.unlink(missing_ok=True)
        b.write_bytes(b"y")
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            rc = libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 1)  # RENAME_NOREPLACE
            err = ctypes.get_errno()
            if rc == 0:
                facts.append("rename-without-overwrite replaced a file (BAD)")
            elif err == 17:
                facts.append("rename-without-overwrite yes")
            else:
                facts.append("rename-without-overwrite not supported (errno %d)" % err)
        except (AttributeError, OSError):
            facts.append("rename-without-overwrite not available")
    finally:
        for p in (a, b):
            try:
                p.unlink()
            except OSError:
                pass
        try:
            d.rmdir()
        except OSError:
            pass
    return ", ".join(facts)


# --- main: container facts (as root) --------------------------------------------------------


def container_facts() -> None:
    st = proc_status(APP_PID)
    cl = cmdline(APP_PID)
    check("mediamaster" in cl, "process 1 is the app (%s)" % cl[:80])
    uids, gids = st["Uid"].split(), st["Gid"].split()
    puid, pgid = os.environ.get("PUID", "99"), os.environ.get("PGID", "100")
    check(set(uids) == {puid} and set(gids) == {pgid} and puid != "0",
          "the app runs as PUID %s : PGID %s, not root (uid %s, gid %s)" % (puid, pgid, uids[0], gids[0]))
    umask = os.environ.get("UMASK", "002").lstrip("0") or "0"
    check(st.get("Umask", "").lstrip("0") == umask, "umask %s applied (%s)" % (os.environ.get("UMASK", "002"),
                                                                             st.get("Umask", "?")))
    others: list[int] = []
    for _ in range(6):  # the health probe is a short-lived second process; look past it
        others = [p for p in other_pids() if p != APP_PID]
        if not others:
            break
        time.sleep(0.7)
    check(not others, "one process in the container at idle",
          "; ".join("%d %s" % (p, cmdline(p)[:60]) for p in others))
    cst = CONFIG.stat()
    check((str(cst.st_uid), str(cst.st_gid)) == (puid, pgid) and (CONFIG / "mediamaster.db").is_file(),
          "/config belongs to the app user and holds the database",
          "owner %d:%d, db %s" % (cst.st_uid, cst.st_gid, (CONFIG / "mediamaster.db").is_file()))
    for tool in ("ffmpeg", "ffprobe"):
        try:
            out = subprocess.run([tool, "-version"], capture_output=True, text=True, timeout=30)
            first = out.stdout.splitlines()[0] if out.stdout else out.stderr.strip()[:80]
            check(out.returncode == 0, "%s runs: %s" % (tool, first[:70]))
        except (OSError, subprocess.SubprocessError) as e:
            check(False, "%s runs" % tool, str(e))
    extra = [t for t in ("node", "npm", "gcc", "git") if shutil.which(t)]
    check(not extra, "no Node or build tools in the runtime image", ", ".join(extra))
    rss = int(st["VmRSS"].split()[0]) // 1024
    check(rss <= 150, "memory at idle %d MB (target 150 MB or less)" % rss)
    say("INFO", "/data is on a '%s' filesystem, /config on '%s'" % (fstype(DATA), fstype(CONFIG)))


# --- main: the sort flow (as the app's user) -------------------------------------------------


def start_stub() -> subprocess.Popen:
    code = (
        "import sys; sys.path.insert(0, %r); import fake_metadata_server as f\n"
        "from pathlib import Path\n"
        "f.Handler.calls_file = Path(%r); f.Handler.calls_file.write_text('')\n"
        "f.ThreadingHTTPServer(('127.0.0.1', %d), f.Handler).serve_forever()\n"
    ) % (str(REPO / "tests"), str(STATE_DIR / "calls"), STUB_PORT)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL,
                         stderr=open(STATE_DIR / "stub.log", "w"))
    for _ in range(60):
        try:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                "http://127.0.0.1:%d/tvmaze/none" % STUB_PORT, timeout=2)
            return p
        except urllib.error.HTTPError:
            return p
        except OSError:
            if p.poll() is not None:
                break
            time.sleep(0.25)
    raise Skip("the local metadata stand-in did not start: "
               + (STATE_DIR / "stub.log").read_text()[-300:])


def flow() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    h = wait_health(60)
    if not check(bool(h) and h.get("status") == "ok", "health answers ok (version %s)" % (h or {}).get("version")):
        raise Skip("the app does not answer")
    status, body = api("GET", "/setup")
    if not check(status == 200 and body.get("needs_setup") is True, "fresh install: the first-run wizard is waiting"):
        raise Skip("this container already has an account; the smoke test only runs on a fresh test container")
    status, _h, _b = http("GET", "/api/v1/summary", auth=False)
    check(status == 401, "the API refuses requests without a login (HTTP %d)" % status)

    stub = start_stub()
    try:
        _flow_with_stub()
    finally:
        stub.terminate()


def _flow_with_stub() -> None:
    fx = subprocess.run([sys.executable, str(REPO / "tools" / "make_fixtures.py"), str(SMOKE / "tree"), "--messy"],
                        capture_output=True, text=True, timeout=180)
    manifest = {}
    try:
        manifest = json.loads((SMOKE / "tree" / "manifest.json").read_text())
    except (OSError, ValueError):
        pass
    if not check(fx.returncode == 0 and manifest.get("video_status") == "made",
                 "fixtures generated in the container, test videos made by the image's ffmpeg (%d files)"
                 % len(manifest.get("files", [])), (fx.stdout + fx.stderr).strip()[-300:]):
        raise Skip("no fixtures")
    say("INFO", "/data (%s): %s" % (fstype(DATA), fs_probe(SMOKE / ".probe")))
    # The library is the messy-library fixture (misplaced and badly named files, tidied in place
    # by moves); the New files folder is the staging fixture (sorted into the library by links).
    libs = {k: SMOKE / "tree" / "messy" / n for k, n in (("movie", "Movies"), ("tv", "TV"), ("anime", "Anime"))}
    staging = SMOKE / "tree" / "staging"
    # Letter-case cases (information only): a name that differs from the target only in case,
    # and a folder that exists with other letter case. Windows drives ignore case.
    for rel in CASE_FILES:
        f = libs["movie"] / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, "xb") as fh:
            fh.truncate(2048)

    status, body = api("POST", "/setup", {"username": USER, "password": PASSWORD})
    if not check(status == 201 and bool(body.get("api_key")), "first-run setup creates the account (HTTP %d)" % status):
        raise Skip("setup failed: %r" % (body,))
    status, s = api("GET", "/settings")
    check(status == 200 and s.get("dry_run") is True, "preview mode is on by default")

    status, body = api("PUT", "/libraries", {**{k: str(v) for k, v in libs.items()}, "new": str(staging)})
    if not check(status == 200 and body.get("new_rule_id"), "folders saved: Movies, TV, Anime and New files (HTTP %d)" % status,
                 json.dumps(body)[:300]):
        raise Skip("folders not saved")
    for w in body.get("warnings") or []:
        say("INFO", "folder warning shown to the user: %s" % (w if isinstance(w, str) else json.dumps(w)))
    folders_view = body
    rid = body["new_rule_id"]
    api("PATCH", "/watch-rules/%d" % rid, {"stability_seconds": 0})
    for lib in body.get("libraries") or []:
        if lib.get("scan_rule_id"):
            api("PATCH", "/watch-rules/%d" % lib["scan_rule_id"], {"stability_seconds": 0})
    stats = None
    for _ in range(120):
        status, body = api("POST", "/watch-rules/%d/scan?wait=true" % rid, timeout=180)
        if status == 202:
            stats = body.get("stats")
            break
        time.sleep(0.5)
    check(stats is not None, "scan of the New files folder finished (%s)" % json.dumps(stats)[:160])
    lib_scans = []
    for lib in folders_view.get("libraries") or []:
        status = 0
        for _ in range(120):  # 409 = the folder's own timer is scanning it right now
            status, body = api("POST", "/watch-rules/%d/scan?wait=true" % lib["scan_rule_id"], timeout=180)
            if status != 409:
                break
            time.sleep(0.5)
        lib_scans.append(status)
    check(len(lib_scans) == 3 and set(lib_scans) == {202},
          "scan of the Movies, TV and Anime folders finished (HTTP %s)" % ", ".join(map(str, lib_scans)))

    before = tree(SMOKE)
    status, run = api("POST", "/organize/run?wait=true", timeout=300)
    check(status == 200, "identify and plan pass ran (%s)" % json.dumps(run)[:200])
    calls = (STATE_DIR / "calls").read_text().split()
    check(len(calls) > 0, "metadata asked through the app's own HTTP client (%d calls to the local stand-in)" % len(calls))
    status, plans = api("GET", "/plans?status=planned&limit=500")
    items = (plans or {}).get("items", [])
    after = tree(SMOKE)
    check(len(items) > 0 and before == after,
          "preview mode: %d files planned, nothing moved on disk" % len(items),
          "%d new, %d gone" % (len(after - before), len(before - after)))

    # Sort everything that goes to Movies or TV now; the rest stays "left to sort".
    case_ids = {p["file_id"]: p for p in items if os.path.basename(os.path.dirname(p["dst"])).startswith(("Rocky (", "Rocky II ("))}
    ids = [p["file_id"] for p in items if ("/Movies/" in p["dst"] or "/TV/" in p["dst"]) and p["file_id"] not in case_ids]
    status, applied = say_so("/plans/apply", {"file_ids": ids}, timeout=300)
    ok = status == 200 and applied.get("applied", 0) > 0 and applied.get("failed") == 0
    check(ok, "sort: %s files applied, %s failed, on a '%s' filesystem"
          % ((applied or {}).get("applied"), (applied or {}).get("failed"), fstype(DATA)),
          json.dumps((applied or {}).get("errors"))[:700])
    status, done = api("GET", "/plans?status=applied&limit=500")
    done_items = [p for p in (done or {}).get("items", []) if p["file_id"] in set(ids)]
    by_action: dict[str, int] = {}
    for p in done_items:
        by_action[p["action"]] = by_action.get(p["action"], 0) + 1
    missing = [p["dst"] for p in done_items if not os.path.exists(p["dst"])]
    left_behind = [p["src"] for p in done_items
                   if p["action"] == "move" and p["src"] != p["dst"] and os.path.exists(p["src"])
                   and not os.path.samefile(p["src"], p["dst"])]
    check(bool(done_items) and not missing and not left_behind,
          "sorted files are where the plan said (%d checked on disk: %s)"
          % (len(done_items), ", ".join("%d by %s" % (n, a) for a, n in sorted(by_action.items()))),
          "missing %s; still at the old place %s" % (missing[:3], left_behind[:3]))
    check("move" in by_action, "a library folder was tidied in place by moving files (%d moves)" % by_action.get("move", 0))
    linked = by_action.get("hardlink", 0) + by_action.get("copy", 0)
    check(linked > 0, "new files were sorted into the library (%d by hard link, %d by copy)"
          % (by_action.get("hardlink", 0), by_action.get("copy", 0)))

    status, s = api("GET", "/summary")
    try:
        assert s["sorted"] > 0, "sorted"
        assert s["left"] == s["ready"] + s["waiting"], "left"
        assert s["total"] == s["sorted"] + s["left"] + s["needs_you"] + s["duplicates"] + s["problems"], "total"
        say("PASS", "counts add up: %d of %d sorted, %d left to sort, %d need you, %d duplicates, %d problems"
            % (s["sorted"], s["total"], s["left"], s["needs_you"], s["duplicates"], s["problems"]))
    except (AssertionError, KeyError, TypeError) as e:
        say("FAIL", "counts add up [%s: %s]" % (e, json.dumps(s)[:300]))

    # A real frame from a real (generated) video, the stills, and the playback stream.
    status, found = api("GET", "/browse/files?view=all&limit=200&q=Real.Movie")
    vids = (found or {}).get("items", [])
    if vids:
        vid = vids[0]["id"]
        st1, h1, raw = http("GET", "/api/v1/files/%d/thumb" % vid, timeout=120)
        check(st1 == 200 and raw[:3] == b"\xff\xd8\xff", "thumbnail is a real JPEG frame made by ffmpeg (HTTP %d, %d bytes)"
              % (st1, len(raw)))
        st2, _h2, raw2 = http("GET", "/api/v1/files/%d/frames/2" % vid, timeout=120)
        check(st2 == 200 and raw2[:3] == b"\xff\xd8\xff", "preview still at 50%% (HTTP %d)" % st2)
        st3, h3, raw3 = http("GET", "/api/v1/files/%d/stream" % vid, headers={"Range": "bytes=0-99"})
        check(st3 == 206 and len(raw3) == 100, "playback stream answers a Range request (HTTP %d, %s)"
              % (st3, h3.get("Content-Range") or h3.get("content-range")))
    else:
        say("FAIL", "the generated test video was not found in the file list")

    # Undo: a moved file goes back where it was; a linked file's library copy is taken away again.
    undone = set()
    for action in ("move", "hardlink"):
        target = next((p for p in done_items if p["action"] == action and p["src"] != p["dst"]), None)
        if not target:
            say("INFO", "undo of a %s not tried (none in this run)" % action)
            continue
        status, body = say_so("/files/%d/undo" % target["file_id"])
        back = os.path.exists(target["src"]) and not os.path.exists(target["dst"])
        check(status == 200 and back, "undo of a %s puts things back (HTTP %d)" % (action, status), json.dumps(body)[:300])
        undone.add(target["file_id"])

    history_step(items, set(ids) | set(case_ids))
    compress_step()

    for page in ("/", "/settings", "/history"):
        status, _h, raw = http("GET", page)
        check(status == 200 and b'<div id="root">' in raw, "page %s served" % page)
    status, _h, raw = http("GET", "/")
    m = re.search(rb'src="(/assets/[^"]+\.js)"', raw)
    if m:
        status, hh, js = http("GET", m.group(1).decode())
        check(status == 200 and len(js) > 1000, "app script served (%d KB)" % (len(js) // 1024))
    letter_case(case_ids, folders_view)
    status, s = api("GET", "/summary")
    status, folders = api("GET", "/libraries")
    (STATE_DIR / "state.json").write_text(json.dumps({
        "summary": s, "folders": {k: (folders.get("folders") or {}).get(k) for k in ("movie", "tv", "anime", "new")},
        "sorted_paths": [p["dst"] for p in done_items if p["file_id"] not in undone]}))
    rss = int(proc_status(APP_PID)["VmRSS"].split()[0]) // 1024
    size = sum(f.stat().st_size for f in CONFIG.rglob("*") if f.is_file()) // 1024
    say("INFO", "memory after the run %d MB; /config holds %d KB; logs: %s"
        % (rss, size, ", ".join(sorted(p.name for p in (CONFIG / "logs").glob("*"))) or "none"))


def _sha(path: str) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def history_step(items: list, used: set) -> None:
    """Phase 8: sort a file, revert it from History and check it is back with the same
    bytes; remove a duplicate (quarantine), restore it from History, check it is back."""
    left = next((p for p in items if p["file_id"] not in used and os.path.exists(p["src"])), None)
    if left is None:
        say("INFO", "history: no file left to sort for the revert test")
    else:
        digest = _sha(left["src"])
        status, res = say_so("/plans/apply", {"file_ids": [left["file_id"]]})
        status_h, page = api("GET", "/history?limit=1")
        change = ((page or {}).get("items") or [None])[0]
        ok = status == 200 and (res or {}).get("applied") == 1 and change and change["kind"] == "sort"
        check(bool(ok), "history: the sort is recorded as one change (%s)" % ((change or {}).get("title")))
        if ok:
            status, res = say_so("/history/%d/revert" % change["id"])
            back = os.path.exists(left["src"]) and not os.path.lexists(left["dst"]) and _sha(left["src"]) == digest
            check(status == 200 and back, "history: Revert put the file back with the same bytes (HTTP %d, %s)"
                  % (status, json.dumps(res)[:200]))
    api("POST", "/duplicates/scan", timeout=300)
    status, groups = api("GET", "/duplicates?status=open&members=true&limit=20")
    group = next((g for g in (groups or {}).get("items", []) if g.get("delete_count")), None)
    if group is None:
        say("INFO", "history: no duplicate group to remove and restore in this fixture")
        return
    status, libs = api("GET", "/libraries")
    for lib in (libs or {}).get("libraries", []):
        api("PATCH", "/libraries/%d" % lib["id"], {"deletions_allowed": True})
    victims = [m["path"] for m in group.get("members", []) if m.get("action") == "delete"]
    digests = {v: _sha(v) for v in victims if os.path.exists(v)}
    api("POST", "/duplicates/%d/approve" % group["id"])
    status, res = say_so("/duplicates/execute", {"group_ids": [group["id"]]})
    if not (status == 200 and (res or {}).get("executed") == 1):
        say("INFO", "history: the duplicate group was not removed (%s)" % json.dumps(res)[:300])
        return
    gone = all(not os.path.lexists(v) for v in victims)
    status, page = api("GET", "/history?kind=duplicates&limit=1")
    change = ((page or {}).get("items") or [None])[0]
    check(gone and change is not None and change["counts"].get("quarantined", 0) >= len(victims),
          "history: removed copies went to quarantine (%d files)" % len(victims))
    if change:
        status, res = say_so("/history/%d/revert" % change["id"])
        back = all(os.path.exists(v) and _sha(v) == d for v, d in digests.items())
        check(status == 200 and back, "history: Restore brought the removed copies back with the same bytes (HTTP %d, %s)"
              % (status, json.dumps(res)[:200]))


def compress_step() -> None:
    """Phase 9: what this image's ffmpeg can encode with (Quick Sync when /dev/dri is passed
    in, else CPU mode), then compress a generated 2-second AVI (mpeg4 + mp2, built-in
    encoders) through the preview token, check it became a verified .mkv with the original in
    quarantine, and restore it from History byte for byte."""
    status, caps = api("GET", "/compress/capabilities", timeout=120)
    hevc = (caps or {}).get("hevc") or {}
    say("INFO", "compress: encoder %s (rung %s, %s); AV1 %s; /dev/dri %s" % (
        hevc.get("encoder"), hevc.get("rung"), (caps or {}).get("words"),
        "available" if ((caps or {}).get("av1") or {}).get("available") else "not offered",
        "present" if os.path.exists("/dev/dri") else "not passed in"))
    if not check(status == 200 and hevc.get("available") is True, "compress: a working HEVC encoder was found"):
        return
    status, libs = api("GET", "/libraries")
    movies = (libs or {}).get("movie")
    if not movies:
        say("INFO", "compress: no Movies folder to put the fixture in")
        return
    folder = Path(movies) / "Compress Smoke (2024)"
    folder.mkdir(parents=True, exist_ok=True)
    src = folder / "Compress Smoke (2024).avi"
    cp = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-t", "2", "-i",
                         "mandelbrot=s=320x240:r=24", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                         "-c:v", "mpeg4", "-q:v", "2", "-c:a", "mp2", "-shortest", str(src)],
                        capture_output=True, text=True, timeout=120)
    if not check(cp.returncode == 0, "compress: fixture AVI generated", cp.stderr[-300:]):
        return
    old = time.time() - 30 * 60  # past the 15-minute rule
    os.utime(src, (old, old))
    digest = _sha(str(src))
    status, scan = api("POST", "/compress/scan?wait=true", {"kind": "video"}, timeout=300)
    status, cands = api("GET", "/compress/candidates?kind=video&state=ready&limit=500")
    cand = next((c for c in (cands or {}).get("items", []) if c["path"] == str(src)), None)
    if not check(cand is not None, "compress: the scan lists the fixture as ready (%s)" % json.dumps((scan or {}).get("video"))):
        return
    status, res = say_so("/compress/jobs?wait=true", {"kind": "video", "candidate_ids": [cand["id"]]}, timeout=600)
    job = ((res or {}).get("jobs") or [None])[0] or {}
    out = src.with_suffix(".mkv")
    check(status == 200 and job.get("status") == "done" and out.exists() and not src.exists(),
          "compress: the AVI became a verified HEVC .mkv (%s, %s %% smaller, %s fps, encoder %s)"
          % (job.get("status"), job.get("saved_pct"), job.get("fps"), job.get("encoder")), json.dumps(res)[:300])
    if job.get("status") != "done":
        return
    status, res = say_so("/history/ops/%d/revert" % job["op_id"])
    back = src.exists() and not out.exists() and _sha(str(src)) == digest
    check(status == 200 and back, "compress: Restore brought the original .avi back byte for byte (HTTP %d)" % status,
          json.dumps(res)[:300])


CASE_FILES = ["Rocky (1976)/rocky (1976).mkv",       # only the file name's letter case is off
              "rocky ii (1979)/Rocky.II.1979.mkv"]   # the folder exists with other letter case


def disk_name(path: str) -> str:
    """The path as the folder listing spells it (what Windows shows), or '?' if not found."""
    parts = []
    cur = "/"
    for comp in [c for c in path.split("/") if c]:
        try:
            names = os.listdir(cur)
        except OSError:
            return "?"
        hit = comp if comp in names else next((n for n in names if n.casefold() == comp.casefold()), None)
        if hit is None:
            return "?"
        parts.append(hit)
        cur = os.path.join(cur, hit)
    return "/" + "/".join(parts)


def letter_case(case_ids: dict, folders_view: dict) -> None:
    """Information only: what sorting does with names that differ only in letter case."""
    if len(case_ids) != len(CASE_FILES):
        say("INFO", "letter case: %d of %d test files were planned (%s)" % (
            len(case_ids), len(CASE_FILES), [p["dst"] for p in case_ids.values()]))
    if not case_ids:
        return
    status, res = say_so("/plans/apply", {"file_ids": list(case_ids)}, timeout=120)
    say("INFO", "letter case: sort answered HTTP %s, %s applied, %s failed %s" % (
        status, (res or {}).get("applied"), (res or {}).get("failed"), json.dumps((res or {}).get("errors"))[:300]))
    for fid, p in case_ids.items():
        st, f = api("GET", "/files/%d" % fid)
        say("INFO", "letter case: planned %s -> %s | now %s, state %s %s | on disk: %s" % (
            p["src"].rsplit("/Movies/", 1)[-1], p["dst"].rsplit("/Movies/", 1)[-1],
            (f or {}).get("path", "?").rsplit("/Movies/", 1)[-1], (f or {}).get("state"),
            ("(%s)" % (f or {}).get("state_reason")) if (f or {}).get("state_reason") else "",
            disk_name(p["dst"]).rsplit("/Movies/", 1)[-1]))
    # A second pass: rescan Movies and plan again. Does anything want to move again?
    movie_rule = next((lib.get("scan_rule_id") for lib in folders_view.get("libraries") or []
                       if lib.get("category") == "movie"), None)
    if movie_rule:
        for _ in range(60):
            st, _b = api("POST", "/watch-rules/%d/scan?wait=true" % movie_rule, timeout=120)
            if st != 409:
                break
            time.sleep(0.5)
    api("POST", "/organize/run?wait=true", timeout=120)
    st, plans = api("GET", "/plans?status=planned&limit=500")
    again = [p for p in (plans or {}).get("items", []) if "Rocky" in p["dst"] or "rocky" in p["src"]]
    say("INFO", "letter case: after a rescan %d of these files want to move again %s" % (
        len(again), [(p["src"].rsplit("/Movies/", 1)[-1], p["dst"].rsplit("/Movies/", 1)[-1]) for p in again]))


def phase_main() -> None:
    if os.geteuid() == 0:
        container_facts()
        SMOKE.mkdir(parents=True, exist_ok=True)
        st = os.stat("/proc/%d" % APP_PID)
        for p in (SMOKE, STATE_DIR):
            p.mkdir(parents=True, exist_ok=True)
            try:
                os.chown(p, st.st_uid, st.st_gid)
            except OSError:
                pass  # a Windows folder has no owners to change
        relay(as_app([sys.executable, os.path.abspath(__file__), "_flow"]))
    else:
        say("INFO", "not started as root: the container facts are skipped")
        run_guarded(flow)


def relay(cmd: list[str]) -> None:
    """Run the flow as the app's user and pass its lines on as they come."""
    global PASSES, FAILS
    errlog = STATE_DIR / "driver.err"
    with open(errlog, "w") as err:
        child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True)
        assert child.stdout is not None
        for line in child.stdout:
            line = line.rstrip("\n")
            if line.startswith("SMOKE "):
                continue
            print(line, flush=True)
            PASSES += line.startswith("PASS")
            FAILS += line.startswith("FAIL")
        rc = child.wait()
    stderr = errlog.read_text().strip()
    if rc not in (0, 1):
        say("FAIL", "the test driver ended with code %d: %s" % (rc, stderr[-600:]))
    elif stderr:
        say("INFO", "test driver notes: %s" % stderr[-300:])


def run_guarded(fn) -> None:
    try:
        fn()
    except Skip as e:
        say("FAIL", "stopped early: %s" % e)
    except Exception as e:  # noqa: BLE001 - a broken step must end as a FAIL line, not a traceback only
        import traceback

        say("FAIL", "the test driver broke: %s: %s | %s" % (type(e).__name__, e,
                                                            traceback.format_exc().splitlines()[-3].strip()))


# --- after-restart ----------------------------------------------------------------------------


def phase_after_restart() -> None:
    saved = json.loads((STATE_DIR / "state.json").read_text())
    h = wait_health(60)
    check(bool(h) and h.get("status") == "ok", "health answers ok after the restart")
    status, body = api("GET", "/setup")
    check(status == 200 and body.get("needs_setup") is False, "the account is still there (no wizard)")
    status, _h, _b = http("POST", "/api/v1/auth/login", {"username": USER, "password": PASSWORD})
    check(status == 204, "login works with the same password (HTTP %d)" % status)
    status, s = api("GET", "/settings")
    check(status == 200 and s.get("dry_run") is True, "preview mode is still on")
    status, f = api("GET", "/libraries")
    check(status == 200 and {k: (f.get("folders") or {}).get(k) for k in ("movie", "tv", "anime", "new")} == saved["folders"],
          "the folders are still set")
    want = saved["summary"]
    s = {}
    for _ in range(40):  # the start-up rescan may still be running
        status, s = api("GET", "/summary")
        if status == 200 and (s["total"], s["sorted"]) == (want["total"], want["sorted"]):
            break
        time.sleep(0.5)
    check((s.get("total"), s.get("sorted")) == (want["total"], want["sorted"]),
          "counts survived: %s of %s sorted" % (s.get("sorted"), s.get("total")),
          "before the restart %s of %s" % (want["sorted"], want["total"]))
    gone = [p for p in saved["sorted_paths"] if not os.path.exists(p)]
    check(not gone, "the sorted files are still in the library (%d checked)" % len(saved["sorted_paths"]), str(gone[:3]))


# --- live (informational) ----------------------------------------------------------------------


def phase_live() -> None:
    h = wait_health(60)
    if not h:
        say("INFO", "live: the app does not answer")
        return
    status, body = api("GET", "/setup")
    if not (status == 200 and body.get("needs_setup") is True):
        say("INFO", "live: this container already has an account; skipped")
        return
    api("POST", "/setup", {"username": USER, "password": PASSWORD})
    status, view = api("GET", "/sources")
    seen: list[tuple[str, str, bool]] = []
    for rows in (view or {}).get("categories", {}).values():
        for r in rows:
            if r["id"] not in [s[0] for s in seen]:
                seen.append((r["id"], r["name"], r["needs_key"]))
    for sid, name, needs_key in seen:
        if needs_key:
            say("INFO", "live %s: needs a key, not tested" % name)
            continue
        t0 = time.time()
        try:
            status, res = api("POST", "/sources/%s/test" % sid, timeout=90)
            say("INFO", "live %s: %s - %s (%.1f s)" % (name, (res or {}).get("result"),
                                                       str((res or {}).get("message"))[:140], time.time() - t0))
        except OSError as e:
            say("INFO", "live %s: no answer (%s)" % (name, e))
    t0 = time.time()
    try:
        status, res = api("POST", "/sources/local/datasets/refresh", timeout=420)
        rss = int(proc_status(APP_PID)["VmRSS"].split()[0]) // 1024 if os.access("/proc/%d/status" % APP_PID, os.R_OK) else -1
        say("INFO", "live anime lists: HTTP %s, %s anime, %s season mappings, %.0f s, memory now %d MB - %s"
            % (status, (res or {}).get("entries"), (res or {}).get("mappings"), time.time() - t0, rss,
               json.dumps((res or {}).get("outcome"))[:300]))
    except OSError as e:
        say("INFO", "live anime lists: did not finish in %.0f s (%s)" % (time.time() - t0, e))


def main() -> int:
    phase = sys.argv[1] if len(sys.argv) > 1 else ""
    if os.environ.get("MEDIAMASTER_SMOKE_TEST") != "1":
        print("smoke.py only runs in a test container (MEDIAMASTER_SMOKE_TEST=1). Nothing was done.")
        return 2
    if phase == "main":
        run_guarded(phase_main)
    elif phase == "_flow":
        run_guarded(flow)
    elif phase == "after-restart":
        run_guarded(phase_after_restart)
    elif phase == "live":
        run_guarded(phase_live)
    else:
        print(__doc__)
        return 2
    print("SMOKE %s: %d passed, %d failed" % (phase, PASSES, FAILS), flush=True)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
