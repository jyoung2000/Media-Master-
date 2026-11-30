#!/usr/bin/env bash
# Phase 0 check (SPEC §15), run natively: no Docker needed.
# Builds everything from a fresh clone, starts the server with a temporary
# config dir, exercises the endpoints with curl, measures footprint against
# SPEC §3.1, runs pytest (all but the Phase 6 and 7 tests, which check_phase6.sh / check_phase7.sh run), and prints one PASS/FAIL line per item.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check.XXXXXX")"
CONFIG="$WORK/config"
JAR="$WORK/cookies.txt"
PY="$ROOT/.venv/bin/python"
SERVER_PID=""
PASSES=0
FAILS=0

pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }

cleanup() {
  if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null
    wait "$SERVER_PID" 2>/dev/null
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

# ---- build -----------------------------------------------------------------
uv sync --frozen >"$WORK/uv.log" 2>&1
check "python env (uv sync)" $?
( cd frontend && npm ci --no-audit --no-fund && npm run build ) >"$WORK/npm.log" 2>&1
check "frontend build (npm ci + vite build)" $?

# ---- start server ----------------------------------------------------------
PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
BASE="http://127.0.0.1:$PORT"
MEDIAMASTER_CONFIG_DIR="$CONFIG" \
MEDIAMASTER_DATA_DIR="$WORK/data" \
MEDIAMASTER_HOST=127.0.0.1 \
MEDIAMASTER_PORT="$PORT" \
MEDIAMASTER_SSE_HEARTBEAT_SECONDS=1 \
MEDIAMASTER_LOG_LEVEL=warning \
  "$ROOT/.venv/bin/mediamaster" >"$WORK/server.log" 2>&1 &
SERVER_PID=$!

up=1
for _ in $(seq 1 60); do
  if curl -fsS -o /dev/null "$BASE/api/v1/health" 2>/dev/null; then up=0; break; fi
  kill -0 "$SERVER_PID" 2>/dev/null || break
  sleep 0.5
done
check "server starts (uvicorn, port $PORT)" $up
if [ $up -ne 0 ]; then tail -n 20 "$WORK/server.log"; fi

code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
json() { "$PY" -c "import json,sys; d=json.load(sys.stdin); print(d$1)"; }

# ---- endpoints -------------------------------------------------------------
[ "$(code "$BASE/api/v1/health")" = "200" ]
check "GET /api/v1/health returns 200" $?

needs="$(curl -s "$BASE/api/v1/setup" | json "['needs_setup']" 2>/dev/null)"
setup_body="$(curl -s -w '\n%{http_code}' -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"check-password-1"}' "$BASE/api/v1/setup")"
setup_code="$(tail -n1 <<<"$setup_body")"
API_KEY="$(head -n1 <<<"$setup_body" | json "['api_key']" 2>/dev/null)"
again="$(code -H 'Content-Type: application/json' -d '{"username":"x","password":"check-password-1"}' "$BASE/api/v1/setup")"
[ "$needs" = "True" ] && [ "$setup_code" = "201" ] && [ -n "$API_KEY" ] && [ "$again" = "409" ]
check "first-run setup creates the admin once (201, then 409)" $?

[ "$(code "$BASE/api/v1/summary")" = "401" ]
check "unauthenticated call is refused (401)" $?

[ "$(code -H 'Content-Type: application/json' -d '{"username":"admin","password":"wrong"}' "$BASE/api/v1/auth/login")" = "401" ]
check "login with a wrong password is refused (401)" $?

headers="$(curl -s -D - -o /dev/null -c "$JAR" -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"check-password-1"}' "$BASE/api/v1/auth/login")"
grep -qi '^set-cookie: mm_session=.*httponly' <<<"$headers" && grep -q '^HTTP/[0-9.]* 204' <<<"$headers"
check "login sets an HttpOnly session cookie" $?

via="$(curl -s -b "$JAR" "$BASE/api/v1/auth/me" | json "['via']" 2>/dev/null)"
[ "$via" = "cookie" ] && [ "$(code -b "$JAR" "$BASE/api/v1/summary")" = "200" ]
check "authenticated call with the cookie" $?

via="$(curl -s -H "X-Api-Key: $API_KEY" "$BASE/api/v1/auth/me" | json "['via']" 2>/dev/null)"
[ "$via" = "api_key" ] && [ "$(code -H 'X-Api-Key: wrong' "$BASE/api/v1/summary")" = "401" ]
check "authenticated call with X-Api-Key (wrong key refused)" $?

total="$(curl -s -b "$JAR" "$BASE/api/v1/summary" | json "['total']" 2>/dev/null)"
dry="$(curl -s -b "$JAR" "$BASE/api/v1/settings" | json "['dry_run']" 2>/dev/null)"
[ "$total" = "0" ] && [ "$dry" = "True" ]
check "summary stub answers; preview (dry run) defaults to ON" $?

curl -s -N --max-time 3 -b "$JAR" "$BASE/api/v1/events" >"$WORK/sse.txt" 2>/dev/null
beats="$(grep -c '^event: heartbeat' "$WORK/sse.txt")"
[ "${beats:-0}" -ge 2 ]
check "SSE /api/v1/events emits heartbeats ($beats in 3 s at 1 s interval)" $?

index="$(curl -s "$BASE/")"
deep="$(curl -s "$BASE/settings/folders")"
asset="$(grep -o '/assets/index-[^"]*\.js' <<<"$index" | head -n1)"
grep -q '<div id="root">' <<<"$index" && grep -q '<div id="root">' <<<"$deep" \
  && [ -n "$asset" ] && [ "$(code "$BASE$asset")" = "200" ]
check "frontend index served (/, deep link, entry JS)" $?

curl -s -o /dev/null -b "$JAR" -X POST "$BASE/api/v1/auth/logout"
[ "$(code -b "$JAR" "$BASE/api/v1/auth/me")" = "401" ]
check "logout revokes the session" $?

# ---- footprint (SPEC §3.1) ---------------------------------------------------
sleep 3
rss_kb="$(awk '/^VmRSS:/ {print $2}' "/proc/$SERVER_PID/status" 2>/dev/null)"
rss_mb=$(( ${rss_kb:-999999} / 1024 ))
[ "$rss_mb" -le 150 ]
check "idle RSS ${rss_mb} MB (target <= 150 MB)" $?

js_kb="$("$PY" - "$ROOT/frontend/dist" <<'EOF'
import gzip, pathlib, re, sys
dist = pathlib.Path(sys.argv[1])
html = (dist / "index.html").read_text()
# First load = entry module script + every modulepreload it pulls in eagerly.
srcs = set(re.findall(r'<script[^>]+type="module"[^>]+src="([^"]+\.js)"', html))
srcs |= set(re.findall(r'<link[^>]+rel="modulepreload"[^>]+href="([^"]+\.js)"', html))
total = sum(len(gzip.compress((dist / s.lstrip("/")).read_bytes(), 9)) for s in srcs)
print(round(total / 1024, 1))
EOF
)"
"$PY" -c "import sys; sys.exit(0 if float('${js_kb:-9999}') <= 300 else 1)"
check "first-load JS ${js_kb} KB gzipped (target <= 300 KB)" $?

printf 'SKIP  image size: deferred (no Docker)\n'

# ---- stop server, run tests -------------------------------------------------
kill "$SERVER_PID" 2>/dev/null; wait "$SERVER_PID" 2>/dev/null; SERVER_PID=""

# Its own time limit (170 s, with a kill after 10 s): a hang becomes a FAIL line with the tail of the log. The suite takes about 110 s on the 2-CPU PC and about 400 s in the cloud run of fix pass B; splitting the call is left for later.
# Six calls, each under the 170 s limit (the suite is about 490 tests, 8 to 10 minutes under load; a call with 15 or 56 files was cut off): test files a-c, d-f, g-k, l-p, q-s, t-z.
RC=0; : >"$WORK/pytest.log"; for PART in 'tests/test_[a-c]*.py' 'tests/test_[d-f]*.py' 'tests/test_[g-k]*.py' 'tests/test_[l-p]*.py' 'tests/test_[q-s]*.py' 'tests/test_[t-z]*.py'; do (cd "$ROOT" && timeout -s INT -k 10 170 "$ROOT/.venv/bin/pytest" -p no:cacheprovider --ignore-glob='tests/test_p10_*' --ignore=tests/test_phase6.py --ignore=tests/test_phase6_review.py --ignore=tests/test_phase7.py --ignore=tests/test_phase7_review.py --ignore=tests/test_history.py --ignore=tests/test_preview_mode.py --ignore=tests/test_migration_0009.py --ignore=tests/test_phase8_review.py --ignore=tests/test_compress_video.py --ignore=tests/test_compress_images.py --ignore=tests/test_compress_safety.py --ignore=tests/test_compress_history.py --ignore=tests/test_compress_api.py --ignore=tests/test_migration_0010.py --ignore=tests/test_phase9_review.py --ignore=tests/test_compress_quality.py --ignore=tests/test_speech_real.py $PART) >>"$WORK/pytest.log" 2>&1 || RC=$?; done
rc=$RC
result="$(grep -Eo '[0-9]+ (passed|failed|error)[^=]*' "$WORK/pytest.log" | tr '\n' ';' | sed 's/;$//')"
check "pytest: $result" $rc
[ $rc -ne 0 ] && tail -n 30 "$WORK/pytest.log"

echo "SUMMARY: $PASSES passed, $FAILS failed, 1 deferred (image size)"
[ "$FAILS" -eq 0 ]
