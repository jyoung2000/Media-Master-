#!/usr/bin/env bash
# Footprint check (SPEC §14, targets in SPEC §3.1), run natively (no Docker).
#
#   tools/measure.sh            idle RAM, idle CPU, processes, peak RAM of the scale-fixture
#                               scan, /config size, frontend first-load JavaScript
#   tools/measure.sh --50k      also scans 50,000 empty files (opt-in; several minutes, not
#                               part of the timed phase check)
#
# The image size is printed as DEFERRED: there is no Docker on the build machines.
# Starts the app from .venv with a temp config dir and data dir under $TMPDIR, offline
# (HTTP(S)_PROXY pointed at a closed port, no TMDB key), watching ON as shipped. The server
# is always stopped. One PASS / FAIL / DEFERRED line per measure, then SUMMARY.
# About 40 s on 2 CPUs. Needs: uv sync done (.venv), curl; frontend/dist for the JS line.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
BIG=0
[ "${1:-}" = "--50k" ] && BIG=1
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-measure.XXXXXX")"
PY="$ROOT/.venv/bin/python"
PASSES=0; FAILS=0; DEFERS=0; T0=$SECONDS
SERVER_PID=""
pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
defer() { printf 'DEFERRED  %s\n' "$1"; DEFERS=$((DEFERS + 1)); }
cleanup() {
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null && wait "$SERVER_PID" 2>/dev/null
  rm -rf "$WORK"
}
trap cleanup EXIT INT TERM
summary() {
  printf 'SUMMARY: %d passed, %d failed, %d deferred in %d s\n' "$PASSES" "$FAILS" "$DEFERS" "$((SECONDS - T0))"
  [ "$FAILS" -eq 0 ]; exit $?
}

defer "image size ≤ 400 MB (SPEC §3.1): no Docker on this machine; build the image and run 'docker image ls mediamaster'"

if [ ! -x "$PY" ] || ! command -v curl >/dev/null; then
  fail "app environment (.venv and curl needed)"; summary
fi

PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
BASE="http://127.0.0.1:$PORT"
DATA="$WORK/data"
mkdir -p "$DATA/lib/Movies" "$DATA/lib/TV" "$DATA/lib/Anime"
env -u MEDIAMASTER_LIVE -u TMDB_API_KEY -u MEDIAMASTER_TMDB_API_KEY \
  HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9 http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 \
  NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost \
  MEDIAMASTER_CONFIG_DIR="$WORK/config" MEDIAMASTER_BROWSE_ROOTS="$DATA" MEDIAMASTER_DATASETS_AUTO=false \
  MEDIAMASTER_PORT="$PORT" MEDIAMASTER_HOST=127.0.0.1 MEDIAMASTER_FRONTEND_DIR="$ROOT/frontend/dist" \
  "$ROOT/.venv/bin/mediamaster" >"$WORK/server.log" 2>&1 &
SERVER_PID=$!
up=1
for _ in $(seq 1 80); do
  if curl -fsS -o /dev/null "$BASE/api/v1/health" 2>/dev/null; then up=0; break; fi
  sleep 0.25
done
if [ $up -ne 0 ]; then fail "server starts"; tail -n 20 "$WORK/server.log"; summary; fi

J="$WORK/jar"
c() { curl -s --max-time 120 -b "$J" -c "$J" -H 'Content-Type: application/json' "$@"; }
c -X POST -d '{"username":"admin","password":"correct horse"}' "$BASE/api/v1/setup" >/dev/null

rss_kb() { awk '/^VmRSS/ {print $2}' "/proc/$SERVER_PID/status"; }
hwm_kb() { awk '/^VmHWM/ {print $2}' "/proc/$SERVER_PID/status"; }
ticks() { awk '{print $14 + $15}' "/proc/$SERVER_PID/stat"; }

# ---- idle: let startup settle, then sample ------------------------------------------------
sleep 3
t1=$(ticks); s1=$(date +%s.%N)
sleep 6
t2=$(ticks); s2=$(date +%s.%N)
hz=$(getconf CLK_TCK)
cpu="$("$PY" -c "print(f'{($t2-$t1)/$hz/($s2-$s1)*100:.2f}')")"
idle_mb=$(( $(rss_kb) / 1024 ))
[ "$idle_mb" -le 150 ]
[ $? -eq 0 ] && pass "RAM idle ${idle_mb} MB ≤ 150 MB (VmRSS after startup, setup done)" || fail "RAM idle ${idle_mb} MB > 150 MB"
"$PY" -c "import sys; sys.exit(0 if $cpu < 1.0 else 1)"
[ $? -eq 0 ] && pass "CPU idle ${cpu}% of one core over 6 s (target: near zero, < 1%)" || fail "CPU idle ${cpu}% over 6 s (≥ 1%)"
# A helper started during startup (a probe or a job) may still be running for a moment: wait up to 10 s
# for the server to have no children, then count them.
for _ in $(seq 1 20); do
  kids=$(ps -o pid= --ppid "$SERVER_PID" | wc -l)
  [ "$kids" -eq 0 ] && break
  sleep 0.5
done
threads=$(awk '/^Threads/ {print $2}' "/proc/$SERVER_PID/status")
[ "$kids" -eq 0 ]
[ $? -eq 0 ] && pass "processes: one Python process, one uvicorn worker, no child processes at idle ($threads threads)" \
  || fail "processes: $kids child processes at idle"

# ---- the scale fixture scan -----------------------------------------------------------------
scan_tree() {  # scan_tree DIR LABEL
  local dir="$1" label="$2" n code rid
  n=$(find "$dir" -type f -name '*.mkv' | wc -l)
  c -o "$WORK/libs.json" -X PUT -d "{\"movie\":\"$DATA/lib/Movies\",\"tv\":\"$DATA/lib/TV\",\"anime\":\"$DATA/lib/Anime\",\"new\":\"$dir\"}" "$BASE/api/v1/libraries"
  rid="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["new_rule_id"])' "$WORK/libs.json" 2>/dev/null)"
  c -o /dev/null -X PATCH -d '{"stability_seconds":0}' "$BASE/api/v1/watch-rules/$rid"
  local s0=$SECONDS
  for _ in $(seq 1 600); do  # the rule's own timer may be scanning already (409 meanwhile)
    code="$(c -o "$WORK/scan.json" -w '%{http_code}' -X POST "$BASE/api/v1/watch-rules/$rid/scan?wait=true")"
    [ "$code" = "202" ] && break
    sleep 0.5
  done
  c -o /dev/null -X POST "$BASE/api/v1/organize/run?wait=true"
  local secs=$((SECONDS - s0))
  local peak=$(( $(hwm_kb) / 1024 ))
  local files
  files="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["stats"]["files"])' "$WORK/scan.json" 2>/dev/null)"
  if [ "$code" = "202" ] && [ "$peak" -le 400 ]; then
    pass "RAM peak ${peak} MB ≤ 400 MB during the $label scan ($n videos, ${files:-?} files scanned, identify offline) in ${secs} s"
  else
    fail "RAM peak ${peak} MB during the $label scan (scan answer $code; target ≤ 400 MB)"
  fi
}

timeout 120 "$PY" tools/make_fixtures.py "$DATA/scale" --no-video --scale >"$WORK/fix.log" 2>&1
scan_tree "$DATA/scale/scale" "scale-fixture (1,000 episodes in 20 seasons + 500-series library; SPEC's 50,000-file figure needs --50k)"

if [ $BIG -eq 1 ]; then
  "$PY" - "$DATA/big" <<'PY'
import sys
from pathlib import Path
root = Path(sys.argv[1])
for s in range(500):
    d = root / f"Show {s:03d} (2000)" / "Season 01"
    d.mkdir(parents=True)
    for e in range(1, 101):
        (d / f"Show {s:03d} - S01E{e:03d}.mkv").touch()
PY
  scan_tree "$DATA/big" "50,000-file (opt-in --50k)"
else
  echo "INFO  50,000-file scan not run (opt-in: tools/measure.sh --50k); the RAM peak above is from the scale fixture"
fi

# ---- /config size ---------------------------------------------------------------------------
cfg_mb=$(( $(du -sk "$WORK/config" | cut -f1) / 1024 ))
[ "$cfg_mb" -le 800 ]
[ $? -eq 0 ] && pass "/config ${cfg_mb} MB ≤ 800 MB after the scan (database, logs, secret key; thumbnail cache capped at 300 MB)" \
  || fail "/config ${cfg_mb} MB > 800 MB"

# ---- frontend first load --------------------------------------------------------------------
if [ -f frontend/dist/index.html ]; then
  out="$("$PY" - frontend/dist <<'PY'
import gzip, re, sys
from pathlib import Path
dist = Path(sys.argv[1])
html = (dist / "index.html").read_text()
entry = [dist / p.lstrip("/") for p in re.findall(r'src="([^"]+\.js)"', html)]
entry += [dist / p.lstrip("/") for p in re.findall(r'href="([^"]+\.js)"', html)]
first = set(entry) | set(dist.glob("assets/Browse-*.js")) | set(dist.glob("assets/Brand-*.js"))
gz = lambda p: len(gzip.compress(p.read_bytes(), 9))
f = sum(gz(p) for p in first)
total = sum(gz(p) for p in dist.glob("assets/*.js"))
print(f"{f // 1024} {total // 1024}")
PY
)"
  first_kb=${out% *}; total_kb=${out#* }
  [ "$first_kb" -le 300 ]
  [ $? -eq 0 ] && pass "frontend first load ${first_kb} KB gzipped JavaScript ≤ 300 KB (entry + Browse route; all routes ${total_kb} KB, code-split)" \
    || fail "frontend first load ${first_kb} KB gzipped > 300 KB"
else
  fail "frontend first load (frontend/dist missing; run npm run build)"
fi
summary
