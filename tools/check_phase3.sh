#!/usr/bin/env bash
# Phase 3 check (SPEC §15): end-to-end on the fixture tree (dry-run plan equals the expected
# tree, then apply, then undo); accuracy gates pass for movies and TV; Browse shows sorted
# versus left to sort; the messy-library fixture ends in the expected tree for movies and TV.
#
# Self-contained and rerunnable on Linux. Offline: pytest and the live server run with
# HTTP(S)_PROXY pointed at a closed local port, so no request can leave the machine; identify
# tests use the synthetic metadata world (tests/fakeworld.py) behind the real scheduler.
# Prints one PASS / FAIL / SKIP line per item and a final SUMMARY line. Every step has its own
# time limit; the whole check takes about 90 s on 2 CPUs with warm caches (target < 150 s).
# The server it starts is always stopped. Needs: uv, Node 22 + npm, curl; ffmpeg optional
# (thumbnail items SKIP without it); Playwright + Chromium optional (screenshot item SKIPs).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check3.XXXXXX")"
PY="$ROOT/.venv/bin/python"
PASSES=0
FAILS=0
SKIPS=0
SERVER_PID=""

pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIPS=$((SKIPS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }
stop_server() {
  if [ -n "$SERVER_PID" ]; then
    kill "$SERVER_PID" 2>/dev/null
    for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$SERVER_PID" 2>/dev/null || break; sleep 0.3; done
    kill -9 "$SERVER_PID" 2>/dev/null
    wait "$SERVER_PID" 2>/dev/null
    SERVER_PID=""
  fi
}
cleanup() { stop_server; rm -rf "$WORK"; }
trap cleanup EXIT INT TERM

summary() {
  printf 'SUMMARY: %d passed, %d failed, %d skipped\n' "$PASSES" "$FAILS" "$SKIPS"
  [ "$FAILS" -eq 0 ]
  exit $?
}

OFFLINE_ENV=(env -u MEDIAMASTER_LIVE -u TMDB_API_KEY -u MEDIAMASTER_TMDB_API_KEY
  HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
  http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost)

offline_pytest() {
  local limit="$1"; shift
  timeout -s INT -k 10 "$limit" "${OFFLINE_ENV[@]}" "$PY" -m pytest -p no:cacheprovider "$@"
}

count() {
  local rc="$2"
  if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then echo "TIMED OUT"; return; fi
  grep -Eo '[0-9]+ (passed|failed|error)[^=]*' "$1" | tail -n1
}

show_fail() { grep -E '^(FAILED|ERROR|E  )' "$1" | head -n 12; }

# ---- environment -------------------------------------------------------------------
timeout -k 5 90 uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?
check "python env (uv sync --frozen)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi

# ---- 1. end-to-end on the fixture tree ----------------------------------------------
offline_pytest 60 tests/test_organize_e2e.py -k "fixture_tree" >"$WORK/e2e.log" 2>&1
rc=$?
check "end-to-end on the fixture tree: dry-run plan equals tests/e2e/fixture_tree.yaml, then apply, then undo ($(count "$WORK/e2e.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/e2e.log"

# ---- 2. accuracy gates (movies and TV) ----------------------------------------------
: >"$WORK/accuracy.txt"
MEDIAMASTER_ACCURACY_REPORT="$WORK/accuracy.txt" offline_pytest 90 tests/test_accuracy.py >"$WORK/acc.log" 2>&1
rc=$?
for label in movies tv; do
  line="$(grep "^ACCURACY $label:" "$WORK/accuracy.txt" | tail -n1)"
  if [ -n "$line" ] && ! grep -q "test_accuracy_gates\[$label" <(grep -E '^(FAILED|ERROR)' "$WORK/acc.log"); then
    pass "accuracy gates $label (precision >= 99%, auto-match >= 90%): ${line#ACCURACY $label: }"
  else
    fail "accuracy gates $label: ${line:-no result} ($(count "$WORK/acc.log" $rc))"
  fi
done
[ $rc -ne 0 ] && show_fail "$WORK/acc.log"

# ---- 3. messy-library fixture -------------------------------------------------------
offline_pytest 60 tests/test_organize_e2e.py -k "messy" >"$WORK/messy.log" 2>&1
rc=$?
check "messy-library fixture ends in tests/messy/expected.yaml (movies and TV), Needs-you and duplicate lists match, undo restores it ($(count "$WORK/messy.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/messy.log"

# ---- 4. rest of the organize, naming and media tests --------------------------------
offline_pytest 60 tests/test_organize_e2e.py tests/test_naming_media.py -k "not fixture_tree and not messy" -rs \
  >"$WORK/org.log" 2>&1
rc=$?
check "organize, review, memo, naming, folders, thumbnails and playback tests ($(count "$WORK/org.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/org.log"
grep -q "SKIPPED.*ffmpeg" "$WORK/org.log" && skip "thumbnail / stills / Range tests (ffmpeg or ffprobe not installed)"

# ---- 5. frontend build, first-load JS (SPEC §3.1), Browse + Settings in the bundle ---
(cd frontend && timeout -k 10 90 npm ci --no-audit --no-fund && timeout -k 10 60 npm run build) >"$WORK/npm.log" 2>&1
rc=$?
check "frontend build (npm ci, tsc, vite)" $rc
if [ $rc -eq 0 ]; then
  js_kb="$("$PY" - "$ROOT/frontend/dist" <<'PY'
import gzip, re, sys
from pathlib import Path
d = Path(sys.argv[1])
html = (d / "index.html").read_text()
entry = [d / p.lstrip("/") for p in re.findall(r'src="(/assets/[^"]+\.js)"', html)]
print(round(sum(len(gzip.compress(p.read_bytes())) for p in entry) / 1024, 1))
PY
)"
  "$PY" -c "import sys; sys.exit(0 if float('$js_kb') <= 300 else 1)"
  check "first-load JS ${js_kb} KB gzipped (<= 300 KB, routes code-split)" $?
  strings_ok=0
  for s in "sorted" "left to sort" "need you" "Sort all" "Preview mode: nothing moves until you say so" \
           "Where it will go" "Back to files" "Save changes" "New files folder (optional)"; do
    grep -rqF "$s" frontend/dist/assets/ || { echo "  missing in bundle: $s"; strings_ok=1; }
  done
  check "Browse and Settings screens built (UI_SPEC wording present in the bundle)" $strings_ok
fi

# ---- 6. live server: Browse API shows sorted versus left to sort ---------------------
if ! command -v curl >/dev/null; then
  skip "live server checks (curl not installed)"
else
  PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
  BASE="http://127.0.0.1:$PORT"
  DATA="$WORK/data"
  timeout 60 "$PY" tools/make_fixtures.py "$DATA/tree" >"$WORK/fix.log" 2>&1
  mkdir -p "$DATA/lib/Movies" "$DATA/lib/TV" "$DATA/lib/Anime"
  "${OFFLINE_ENV[@]}" MEDIAMASTER_CONFIG_DIR="$WORK/config" MEDIAMASTER_BROWSE_ROOTS="$DATA" \
    MEDIAMASTER_WATCH_ENABLED=false MEDIAMASTER_PORT="$PORT" MEDIAMASTER_HOST=127.0.0.1 \
    MEDIAMASTER_FRONTEND_DIR="$ROOT/frontend/dist" \
    timeout -k 5 120 "$ROOT/.venv/bin/mediamaster" >"$WORK/server.log" 2>&1 &
  SERVER_PID=$!
  up=1
  for _ in $(seq 1 60); do
    if curl -fsS -o /dev/null "$BASE/api/v1/health" 2>/dev/null; then up=0; break; fi
    sleep 0.25
  done
  check "server starts (uvicorn, temp config)" $up
  if [ $up -eq 0 ]; then
    J="$WORK/jar"
    c() { curl -s --max-time 30 -b "$J" -c "$J" -H 'Content-Type: application/json' "$@"; }
    c -X POST -d '{"username":"admin","password":"correct horse"}' "$BASE/api/v1/setup" >/dev/null
    libs="$(c -X PUT -d "{\"movie\":\"$DATA/lib/Movies\",\"tv\":\"$DATA/lib/TV\",\"anime\":\"$DATA/lib/Anime\",\"new\":\"$DATA/tree/staging\"}" "$BASE/api/v1/libraries")"
    rid="$("$PY" -c 'import json,sys; print(json.loads(sys.argv[1])["new_rule_id"])' "$libs" 2>/dev/null)"
    c -X PATCH -d '{"stability_seconds":0}' "$BASE/api/v1/watch-rules/$rid" >/dev/null
    c -X POST "$BASE/api/v1/watch-rules/$rid/scan?wait=true" >/dev/null
    c -X POST "$BASE/api/v1/organize/run?wait=true" >"$WORK/run.json"
    c "$BASE/api/v1/summary" >"$WORK/summary.json"
    c "$BASE/api/v1/browse/groups?view=left&limit=50" >"$WORK/left.json"
    c "$BASE/api/v1/browse/groups?view=sorted&limit=50" >"$WORK/sorted.json"
    line="$("$PY" - "$WORK" <<'PY'
import json, sys
from pathlib import Path
w = Path(sys.argv[1])
s = json.loads((w / "summary.json").read_text())
left = json.loads((w / "left.json").read_text())
srt = json.loads((w / "sorted.json").read_text())
assert s["total"] > 0, s
assert s["left"] == s["ready"] + s["waiting"], s
assert s["total"] == s["sorted"] + s["left"] + s["needs_you"] + s["duplicates"] + s["problems"], s
assert {f["key"] for f in s["folders"]} == {"new", "movie", "tv", "anime"}, s["folders"]
assert sum(g["count"] for g in left["items"]) == s["left"] and srt["total"] == 0
print(f"{s['sorted']} of {s['total']} sorted · {s['left']} left to sort · {s['needs_you']} need you")
PY
)"
    rc=$?
    check "Browse API shows sorted versus left to sort (summary, folder counts, status views): ${line:-?}" $rc
    index="$(curl -s "$BASE/")"; deep="$(curl -s "$BASE/settings")"
    grep -q '<div id="root">' <<<"$index" && grep -q '<div id="root">' <<<"$deep"
    check "Browse (/) and Settings (/settings) served" $?
    rss_kb="$(awk '/VmRSS/ {print $2}' "/proc/$SERVER_PID/status" 2>/dev/null)"
    pid_child="$(pgrep -P "$SERVER_PID" | head -n1)"
    [ -n "$pid_child" ] && rss_kb="$(awk '/VmRSS/ {print $2}' "/proc/$pid_child/status" 2>/dev/null)"
    if [ -n "$rss_kb" ]; then
      [ "$rss_kb" -le 153600 ]
      check "server RSS after a scan and an organize pass $((rss_kb / 1024)) MB (<= 150 MB idle budget, SPEC §3.1)" $?
    fi
    if command -v ffmpeg >/dev/null && command -v ffprobe >/dev/null; then
      vid="$("$PY" - "$BASE" "$J" <<'PY'
import json, subprocess, sys
base, jar = sys.argv[1], sys.argv[2]
out = subprocess.run(["curl", "-s", "-b", jar, f"{base}/api/v1/browse/files?view=all&limit=200&q=Real.Movie"],
                     capture_output=True, text=True).stdout
items = json.loads(out)["items"]
print(items[0]["id"] if items else "")
PY
)"
      if [ -n "$vid" ]; then
        code="$(curl -s -o "$WORK/thumb.jpg" -w '%{http_code} %{content_type}' -b "$J" "$BASE/api/v1/files/$vid/thumb")"
        rng="$(curl -s -o /dev/null -w '%{http_code}' -b "$J" -H 'Range: bytes=0-99' "$BASE/api/v1/files/$vid/stream")"
        [ "$code" = "200 image/jpeg" ] && [ "$rng" = "206" ]
        check "real frame thumbnail (ffmpeg) and HTTP Range playback stream (206)" $?
      else
        fail "real frame thumbnail: fixture video not found"
      fi
    else
      skip "real frame thumbnail and Range stream (ffmpeg / ffprobe not installed)"
    fi
    # Optional: a browser screenshot of Browse. Never required (the PC may have no Chromium).
    if command -v node >/dev/null && (cd frontend && timeout 20 node -e "require('playwright')" >/dev/null 2>&1); then
      cat >"$WORK/shot.cjs" <<'JS'
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1360, height: 900 } });
  await p.goto(process.argv[2] + '/login');
  await p.fill('input >> nth=0', 'admin');
  await p.fill('input[type="password"]', 'correct horse');
  await p.click('button[type="submit"]');
  await p.waitForSelector('.progress-text strong', { timeout: 15000 });
  const t = await p.textContent('.progress-text');
  await p.screenshot({ path: process.argv[3] });
  await b.close();
  if (!/sorted/.test(t) || !/left to sort/.test(t)) process.exit(1);
})().catch(() => process.exit(2));
JS
      (cd frontend && timeout -k 5 45 node "$WORK/shot.cjs" "$BASE" "$WORK/browse.png") >/dev/null 2>&1
      rc=$?
      if [ $rc -eq 0 ]; then pass "optional: browser shows the Browse progress sentence (Playwright screenshot)";
      elif [ $rc -eq 2 ] && ! (cd frontend && timeout 20 node -e "require('playwright').chromium.launch().then(b=>b.close())" >/dev/null 2>&1); then
        skip "optional browser screenshot (Chromium for Playwright not available)"
      else fail "optional: browser screenshot of Browse (exit $rc)"; fi
    else
      skip "optional browser screenshot (Playwright not installed)"
    fi
  else
    tail -n 20 "$WORK/server.log"
  fi
  stop_server
fi

# ---- 7. image ships ffmpeg and ffprobe (SPEC §3 v0.5); the build itself is not run ----
grep -q 'COPY --from=ffmpeg /ffmpeg ' Dockerfile && grep -q 'COPY --from=ffmpeg /ffprobe ' Dockerfile
check "Dockerfile ships ffmpeg and ffprobe (static build); image not built here" $?

summary
