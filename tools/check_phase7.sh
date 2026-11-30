#!/usr/bin/env bash
# Phase 7 check (SPEC §15): "detection test on generated speech samples", plus NFO writing
# and OMDb.
#
# Headline: REAL spoken-language detection. Speech samples are generated in this run (English
# with ffmpeg's flite filter, German / French / Italian with espeak-ng from the
# espeakng-loader wheel), muxed as untagged / `und` audio tracks of fixture videos, scanned by
# the app, and detected by the app's own worker with the real Whisper tiny ONNX model. No mock.
# The optional packages go into their own venv and the model into a cache OUTSIDE the repo:
#   ${XDG_CACHE_HOME:-$HOME/.cache}/mediamaster-test/{venv,models}
# Downloads only from PyPI and GitHub releases, once; later runs reuse the cache. If the real
# detection cannot run, its line says DEFERRED with the reason, never PASS.
#
# Everything else runs offline (HTTP(S)_PROXY pointed at a closed port): worker / queue / API
# tests with a fake detector, model unpacking, NFO files, OMDb against hand-written fixtures
# (synthetic, not live-verified: www.omdbapi.com is not reachable), the single-deleter rule,
# idle footprint with detection off (both without and with the optional packages installed),
# memory while detecting, the Settings cards and the preview line rendered from a live server.
# One PASS / FAIL / SKIP / DEFERRED line per item and a final SUMMARY line. About 2 – 3 min on
# 2 CPUs the first time (downloads), about 2 min later. Needs: uv, Node 22 + npm, curl,
# ffmpeg + ffprobe (with the flite filter for the headline).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check7.XXXXXX")"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/mediamaster-test"
PY="$ROOT/.venv/bin/python"
SPY="$CACHE/venv/bin/python"
PASSES=0; FAILS=0; SKIPS=0; DEFERS=0; T0=$SECONDS
SERVER_PID=""
pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIPS=$((SKIPS + 1)); }
defer() { printf 'DEFERRED  %s\n' "$1"; DEFERS=$((DEFERS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }
stop_server() {
  if [ -n "$SERVER_PID" ]; then kill "$SERVER_PID" 2>/dev/null; wait "$SERVER_PID" 2>/dev/null; SERVER_PID=""; fi
}
cleanup() { stop_server; rm -rf "$WORK"; }
trap cleanup EXIT INT TERM
summary() {
  printf 'SUMMARY: %d passed, %d failed, %d skipped, %d deferred in %d s\n' "$PASSES" "$FAILS" "$SKIPS" "$DEFERS" "$((SECONDS - T0))"
  [ "$FAILS" -eq 0 ]; exit $?
}
OFFLINE_ENV=(env -u MEDIAMASTER_LIVE -u TMDB_API_KEY -u MEDIAMASTER_TMDB_API_KEY -u OMDB_API_KEY
  HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
  http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost)
offline_pytest() { local py="$1" limit="$2"; shift 2; timeout -s INT -k 10 "$limit" "${OFFLINE_ENV[@]}" "$py" -m pytest -p no:cacheprovider "$@"; }
t() {  # t LOG NAME_REGEX: 0 when every matching test passed (and at least one ran)
  local p f
  p=$(grep -cE "^PASSED .*::($2)" "$1"); f=$(grep -cE "^(FAILED|ERROR) .*::($2)" "$1")
  [ "$p" -gt 0 ] && [ "$f" -eq 0 ]
}
case "$CACHE" in "$ROOT"*) fail "cache folder must be outside the repo ($CACHE)"; summary ;; esac

# ---- environment ------------------------------------------------------------------------
timeout -k 5 90 uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?; check "python env (uv sync --frozen, default install)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi
"$PY" -c "import importlib.util as u, sys; m=[x for x in ('numpy','onnxruntime','espeakng_loader') if u.find_spec(x)]; print(m); sys.exit(1 if m else 0)" >"$WORK/default.log" 2>&1
check "default install has no speech packages (numpy, onnxruntime, espeakng-loader are an optional extra / test group)" $?

# ---- 1. Phase 7 tests (fake detector for worker, queue and API; NFO; model unpacking) ---------
offline_pytest "$PY" 120 tests/test_phase7.py tests/test_single_deleter.py -rA >"$WORK/p7.log" 2>&1
rc=$?
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "Phase 7 tests (TIMED OUT)"; fi
t "$WORK/p7.log" "test_speech_is_off_by_default|test_speech_endpoints_need_login|test_speech_without_packages"
check "speech detection is off by default: nothing downloaded, onnxruntime / engine not imported, settings need login, missing packages said in plain words (no download)" $?
t "$WORK/p7.log" "test_model_extract_checks_hashes|test_model_download_goes_through_the_scheduler|test_failed_model_download_is_not_retried"
check "model download only through the scheduler (source 'speechmodel', 1 per minute), pinned sha256, only the named files unpacked, archive removed, a failed download not retried in a loop" $?
t "$WORK/p7.log" "test_worker_detects_only_untagged_tracks"
check "worker (fake detector): only untagged / und tracks, stored as detected with confidence (unsure below 0.6, failed kept apart), real tags untouched, files unchanged, done work not repeated, a changed file looked at again, off = idle" $?
t "$WORK/p7.log" "test_nfo_off_by_default"
check "NFO writing is off by default (nothing written when a file is sorted)" $?
t "$WORK/p7.log" "test_nfo_movie_and_episode_written|test_unique_ids_have_exactly_one_default"
check "NFO files: <movie>, <episodedetails>, tvshow.nfo (Kodi layout, UTF-8 declaration, one default uniqueid), journaled in the sort's batch, Undo removes them (tvshow.nfo goes with the last episode; an edited NFO is kept)" $?
t "$WORK/p7.log" "test_nfo_never_overwrites_and_preview_writes_nothing|test_executor_nfo_removal_guards"
check "NFO safety: preview mode writes nothing (reports what it would write), an existing NFO is never replaced, removal only through the executor and only of our unchanged file" $?
grep -qE "^FAILED .*test_single_deleter" "$WORK/p7.log"; sd=$?
[ "$(grep -cE '^PASSED .*test_single_deleter' "$WORK/p7.log")" -gt 0 ] && [ $sd -ne 0 ]
check "tests/test_single_deleter.py still green (every removal goes through the executor)" $?
if [ $rc -ne 0 ]; then grep -E '^(FAILED|ERROR|E  )' "$WORK/p7.log" | head -n 12; fi
echo "INFO  $(grep -Eo '[0-9]+ (passed|failed|error|skipped)[^=]*' "$WORK/p7.log" | tail -n1)"

# ---- 2. OMDb (SPEC §5.3, §5.7), synthetic fixtures -------------------------------------------
offline_pytest "$PY" 90 tests/test_provider_omdb.py tests/test_sources_api.py tests/test_budget.py -rA >"$WORK/omdb.log" 2>&1
rc=$?
t "$WORK/omdb.log" "test_" && grep -qE "^PASSED .*test_provider_omdb" "$WORK/omdb.log"
check "OMDb client against hand-written fixtures (synthetic, not live-verified): search, details, N/A, year ranges, invalid key, request limit; key sent as apikey and redacted" $?
"$PY" - >"$WORK/cat.log" 2>&1 <<'PY'
from mediamaster.sources.catalogue import SOURCES, DEFAULT_ORDER
o = SOURCES["omdb"]
assert o.built and o.daily_cap == 500 and o.limits == ((1, 1.0),), o
assert o.needs_key and ("omdb", False) in DEFAULT_ORDER["movie"]
print("ok")
PY
r2=$?
[ $r2 -eq 0 ] && t "$WORK/omdb.log" "test_only_the_scheduler_touches_the_network"
check "OMDb goes through the scheduler (budget tests green), off by default, needs a key, daily cap 500 = half of the documented free 1,000 a day" $?
[ $rc -ne 0 ] && grep -E '^(FAILED|ERROR)' "$WORK/omdb.log" | head -n 8
# ---- 2b. review fixes of 24431d4 (tests/test_phase7_review.py; each failed on that commit) ----
offline_pytest "$PY" 90 tests/test_phase7_review.py -rA >"$WORK/rev.log" 2>&1
rc=$?
t "$WORK/rev.log" "test_nfo_builders_drop_characters_xml_forbids|test_nfo_files_written_by_the_app_parse_as_xml"
check "NFO files always parse as XML: characters XML 1.0 forbids are dropped, tab / CR / LF become one space, a lone surrogate cannot break the UTF-8 write (files written by the app parsed back)" $?
t "$WORK/rev.log" "test_speechmodel_is_unknown_to_the_sources_endpoints"
check "the internal source 'speechmodel' answers like an unknown source on the test, key and order endpoints (404 / 422, never listed, never switched on)" $?
t "$WORK/rev.log" "test_omdb_limit_reached_as_401|test_omdb_invalid_key_as_401|test_omdb_401_fixtures_are_marked_synthetic"
check "OMDb with HTTP 401 (from memory, not live-verified; synthetic fixtures): 'Request limit reached!' stops the source for the day through the daily cap, never a bad key or a retry; 'Invalid API key!' is a refused key" $?
[ $rc -ne 0 ] && grep -E '^(FAILED|ERROR|E  )' "$WORK/rev.log" | head -n 8
if [ -n "${MEDIAMASTER_LIVE:-}" ] && [ -n "${OMDB_API_KEY:-}" ]; then
  timeout -k 5 60 "$PY" -m pytest -p no:cacheprovider -q tests/test_live_sources.py -k omdb >"$WORK/live.log" 2>&1
  check "OMDb live smoke test (opt-in)" $?
else
  skip "OMDb live smoke test (opt-in: MEDIAMASTER_LIVE=1 and OMDB_API_KEY; www.omdbapi.com is not reachable from the build machines)"
fi

# ---- 3. the real detection (headline) ------------------------------------------------------
mkdir -p "$CACHE"
why=""
UV_PROJECT_ENVIRONMENT="$CACHE/venv" timeout -k 5 170 uv sync --frozen --extra speech --group speech-test >"$WORK/suv.log" 2>&1
if [ $? -eq 0 ]; then
  pass "speech environment in the cache, outside the repo (uv sync --extra speech --group speech-test → $CACHE/venv)"
else
  why="the optional packages could not be installed (see uv output)"; tail -n 5 "$WORK/suv.log"
  fail "speech environment (uv sync --extra speech --group speech-test)"
fi
if [ -z "$why" ]; then
  timeout -k 5 170 "$SPY" tools/fetch_speech_model.py "$CACHE/models" >"$WORK/fetch.log" 2>&1
  if [ $? -eq 0 ]; then
    pass "speech model fetched with the app's own download code (scheduler, pinned sha256): $(tail -n1 "$WORK/fetch.log")"
  else
    why="the speech model could not be downloaded: $(tail -n1 "$WORK/fetch.log")"
    defer "speech model download ($why)"
  fi
fi
FILTERS="$(ffmpeg -hide_banner -filters 2>/dev/null)"
if [ -z "$why" ] && ! printf '%s' "$FILTERS" | grep -q " flite "; then
  why="ffmpeg has no flite filter for the English sample"
fi
REPORT="$WORK/speech.json"
if [ -n "$why" ]; then
  defer "REAL spoken-language detection on generated speech samples: not run ($why)"
else
  MEDIAMASTER_SPEECH_MODEL_DIR="$CACHE/models" MEDIAMASTER_SPEECH_REPORT="$REPORT" \
    offline_pytest "$SPY" 300 tests/test_speech_real.py -rA >"$WORK/real.log" 2>&1
  rc=$?
  if grep -qE "^SKIPPED" "$WORK/real.log"; then
    defer "REAL spoken-language detection: skipped ($(grep -E '^SKIPPED' "$WORK/real.log" | head -n1 | sed 's/.*: //'))"
  else
    if [ -s "$REPORT" ]; then
      "$PY" - "$REPORT" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
for e in r["files"]:
    res = e["result"] or {}
    tags = ",".join(e["tags"]) or "none"
    print(f"INFO  {e['file']} track {e['track']}: expected {e['expected']['kind']} {e['expected']['language'] or ''}"
          f" → {res.get('status', 'not looked at')} {res.get('language') or ''} confidence {res.get('confidence', '-')} (real tags: {tags})")
for row in r["rows"]:
    d = json.loads(row["detail"])
    if d.get("top"):
        print(f"INFO    {row['path'].rsplit('/', 1)[-1]} track {row['track']}: P(language) {d['p_language']}, P(no speech) {d['no_speech']}, top 3 {d['top']}")
print(f"INFO  samples generated in {r['generate_seconds']} s, detected in {r['detect_seconds']} s; files changed: {len(r['changed_files'])}")
PY
      langs="$("$PY" -c "import json,sys; r=json.load(open(sys.argv[1])); print(', '.join(f\"{e['result']['language']} {e['result']['confidence']:.2f}\" for e in r['files'] if e['expected']['kind']=='detect' and e['result']))" "$REPORT" 2>/dev/null)"
    fi
    if [ $rc -eq 0 ] && grep -qE "^PASSED .*test_real_detection_on_generated_speech" "$WORK/real.log"; then
      pass "REAL spoken-language detection on generated speech samples (Whisper tiny ONNX, untagged / und tracks, app worker): ${langs}; noise stored as unsure; the tagged French track left alone; media files unchanged"
    else
      fail "REAL spoken-language detection on generated speech samples"
      grep -E '^(FAILED|ERROR|E  )' "$WORK/real.log" | head -n 15
    fi
  fi
fi

# ---- 4. frontend build (Spoken language and NFO cards, detected line) -------------------------
( cd frontend && timeout -k 5 120 npm ci --no-audit --no-fund >"$WORK/npm.log" 2>&1 && timeout -k 5 120 npm run build >>"$WORK/npm.log" 2>&1 )
rc=$?; check "frontend build (tsc + vite) with the Spoken language and NFO files cards" $rc
[ $rc -ne 0 ] && tail -n 20 "$WORK/npm.log"
RC_OK=1
if [ $rc -eq 0 ]; then
  (cd frontend && timeout -k 10 60 npx vite build --config render-check/vite.config.ts --outDir "$WORK/rc") >"$WORK/rc.log" 2>&1 && RC_OK=0
fi

# ---- 5. footprint with detection off, then a live server with detection on -------------------
PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
BASE="http://127.0.0.1:$PORT"
J="$WORK/jar"
c() { curl -s --max-time 60 -b "$J" -c "$J" -H 'Content-Type: application/json' "$@"; }
start_server() {  # start_server BIN CONFIG
  rm -f "$J"
  "${OFFLINE_ENV[@]}" MEDIAMASTER_CONFIG_DIR="$2" MEDIAMASTER_DATA_DIR="${2}-data" MEDIAMASTER_BROWSE_ROOTS="$WORK/data" MEDIAMASTER_DATASETS_AUTO=false \
    MEDIAMASTER_PORT="$PORT" MEDIAMASTER_HOST=127.0.0.1 MEDIAMASTER_FRONTEND_DIR="$ROOT/frontend/dist" \
    MEDIAMASTER_SPEECH_MODEL_DIR="$CACHE/models" MEDIAMASTER_SPEECH_START_DELAY_SECONDS=0 \
    "$1" >"$2.log" 2>&1 &
  SERVER_PID=$!
  for _ in $(seq 1 80); do curl -fsS -o /dev/null "$BASE/api/v1/health" 2>/dev/null && break; sleep 0.25; done
  c -o "$WORK/setup.json" -X POST -d '{"username":"admin","password":"correct horse"}' "$BASE/api/v1/setup"
}
kb() { awk -v k="$1:" '$1 == k {print $2}' "/proc/$SERVER_PID/status"; }
mkdir -p "$WORK/data/lib/Movies" "$WORK/data/lib/TV" "$WORK/data/lib/Anime"

start_server "$ROOT/.venv/bin/mediamaster" "$WORK/cfg-a"
sleep 4
idle_a=$(( $(kb VmRSS) / 1024 ))
stop_server
[ "$idle_a" -le 150 ]
check "RAM idle ${idle_a} MB ≤ 150 MB, default install, detection off (Phase 6 measured 95 – 101 MB)" $?

if [ -x "$CACHE/venv/bin/mediamaster" ]; then
  start_server "$CACHE/venv/bin/mediamaster" "$WORK/cfg-b"
  sleep 3
  t1=$(awk '{print $14 + $15}' "/proc/$SERVER_PID/stat"); s1=$(date +%s.%N)
  sleep 5
  t2=$(awk '{print $14 + $15}' "/proc/$SERVER_PID/stat"); s2=$(date +%s.%N)
  cpu="$("$PY" -c "print(f'{($t2-$t1)/$(getconf CLK_TCK)/($s2-$s1)*100:.2f}')")"
  idle_b=$(( $(kb VmRSS) / 1024 ))
  loaded="$(grep -cE 'onnxruntime|numpy' "/proc/$SERVER_PID/maps")"
  [ "$idle_b" -le 150 ] && [ "$idle_b" -le $((idle_a + 10)) ] && [ "$loaded" -eq 0 ]
  check "RAM idle ${idle_b} MB with the speech packages installed and detection off (default install ${idle_a} MB): numpy / onnxruntime not loaded (0 mappings), CPU idle ${cpu}%" $?
  # detection on: real worker on the generated samples, then the cards and the preview line
  if [ -z "$why" ]; then
    "$SPY" tools/speech_samples.py "$WORK/data/fx" >"$WORK/samples.json" 2>"$WORK/samples.log"
    key="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["api_key"])' "$WORK/setup.json" 2>/dev/null)"
    c -o "$WORK/libs.json" -X PUT -d "{\"movie\":\"$WORK/data/lib/Movies\",\"tv\":\"$WORK/data/lib/TV\",\"anime\":\"$WORK/data/lib/Anime\",\"new\":\"$WORK/data/fx/New\"}" "$BASE/api/v1/libraries"
    rid="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["new_rule_id"])' "$WORK/libs.json" 2>/dev/null)"
    c -o /dev/null -X PATCH -d '{"stability_seconds":0}' "$BASE/api/v1/watch-rules/$rid"
    c -o /dev/null -X POST "$BASE/api/v1/watch-rules/$rid/scan?wait=true"
    c -o /dev/null -X PUT -d '{"enabled":true}' "$BASE/api/v1/speech"
    for _ in $(seq 1 240); do
      c "$BASE/api/v1/speech" >"$WORK/sp.json"
      "$PY" -c 'import json,sys; s=json.load(open(sys.argv[1])); sys.exit(0 if s["state"] in ("idle","failed") and s["processed_since_start"]>=6 else 1)' "$WORK/sp.json" 2>/dev/null && break
      sleep 0.5
    done
    sleep 1
    peak=$(( $(kb VmHWM) / 1024 )); after=$(( $(kb VmRSS) / 1024 ))
    "$PY" -c 'import json,sys; s=json.load(open(sys.argv[1])); sys.exit(0 if s["state"]=="idle" and s["detected"]==5 and s["unsure"]==1 else 1)' "$WORK/sp.json"
    ok=$?
    # Budget from the measured cost (2026-11-28): the loaded model holds about 160 MB (decoder
    # ~130 MB with its 51,865-token embedding, encoder ~30 MB) plus ~75 MB while loading; each
    # 30 s window adds ~140 – 180 MB for a moment (encoder attention over 1,500 frames, the same
    # for the fp32 and int8 encoders). Live servers peaked at idle + 290 to idle + 370 MB. The
    # onnxruntime and numpy libraries (~50 MB) stay loaded after the model is unloaded.
    # SPEC §3.1 sets no figure for detection; see session-notes Open questions.
    [ $ok -eq 0 ] && [ "$peak" -le $((idle_b + 400)) ] && [ "$after" -le $((idle_b + 90)) ]
    check "live server, detection on: 5 tracks detected, 1 unsure; peak RAM while detecting ${peak} MB (idle ${idle_b} MB, budget idle + 400 MB); ${after} MB after the queue emptied (model unloaded, memory returned; budget idle + 90 MB)" $?
    [ $ok -ne 0 ] && cat "$WORK/sp.json"
    if [ $RC_OK -eq 0 ] && [ -n "$key" ]; then
      fid="$(c "$BASE/api/v1/files?limit=50" | "$PY" -c 'import json,sys; print(next(f["id"] for f in json.load(sys.stdin)["items"] if "Berlin" in f["path"]))' 2>/dev/null)"
      timeout -k 5 60 node "$WORK/rc/render.mjs" "$BASE#$key" settings "preview:$fid" >"$WORK/render.json" 2>"$WORK/render.log" && \
      "$PY" - "$WORK/render.json" "$fid" <<'PY'
import html, json, re, sys
r = json.load(open(sys.argv[1]))
txt = lambda k: html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r[k])))
s, p = txt("settings"), txt("preview:" + sys.argv[2])
for words in ("Spoken language", "Detect spoken language", "a real tag always wins", "your files are never changed",
              "5 tracks detected, 1 unsure", "NFO files", "Write NFO files", "is never replaced",
              "Nothing is written while Preview mode is on", "OMDb key"):
    assert words in s, (words, s[:400])
assert "1 track without a language tag" in p and "sounds like German (detected" in p, p[:800]
print("ok")
PY
      check "Settings renders the Spoken language card (model size, plain words, live counts), the NFO files card and the OMDb key; the preview pane shows 'sounds like German (detected, N % sure)' beside the untagged flag (render check, live server)" $?
    else
      fail "render check of the Phase 7 cards (render build or API key missing)"
    fi
    [ ! -d "$WORK/cfg-b/models" ] && [ ! -e "$ROOT/models" ]
    check "the model is read from the cache (MEDIAMASTER_SPEECH_MODEL_DIR); nothing was written into the repo or the config folder's models" $?
  else
    defer "live server with detection on ($why)"
  fi
  stop_server
  # the one-time size statement before download, on a fresh config without the model
  "${OFFLINE_ENV[@]}" MEDIAMASTER_CONFIG_DIR="$WORK/cfg-c" MEDIAMASTER_DATA_DIR="$WORK/data-c" MEDIAMASTER_WATCH_ENABLED=false MEDIAMASTER_DATASETS_AUTO=false \
    "$PY" - >"$WORK/size.log" 2>&1 <<'PY'
from fastapi.testclient import TestClient
from mediamaster.app import create_app
with TestClient(create_app()) as c:
    c.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"})
    s = c.get("/api/v1/speech").json()
    assert s["enabled"] is False and s["model"]["ready"] is False
    assert s["model"]["size_text"] == "116 MB download once, 103 MB kept in your config folder", s["model"]
print("ok")
PY
  check "model size stated before any download (116 MB download, 103 MB kept), detection off on a fresh install" $?
else
  defer "footprint with the speech packages installed (speech environment missing: $why)"
fi

# ---- 6. deployment: the extra stays out of the default image ---------------------------------
grep -q 'ARG MEDIAMASTER_EXTRAS=""' Dockerfile && grep -q -- '--extra $MEDIAMASTER_EXTRAS' Dockerfile && \
  ! grep -qE '^\s*"(numpy|onnxruntime)' <(sed -n '/^dependencies = \[/,/^\]/p' pyproject.toml)
check "Dockerfile: speech extra only with --build-arg MEDIAMASTER_EXTRAS=speech; numpy / onnxruntime not in the runtime dependencies (content only)" $?
defer "image size with and without the speech extra: no Docker on this machine"

summary
