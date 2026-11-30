#!/usr/bin/env bash
# Phase 6 check (SPEC §15): the fixture run routes by language and by 4K; the media-server
# refresh call is mocked and asserted; the footprint check is within SPEC §3.1; the UI
# acceptance checklist passes. Plus: language tokens and external subtitle languages, the
# routing predicates, the webhook, nightly maintenance, deployment files, frontend build.
#
# Self-contained, rerunnable on Linux from a fresh clone, offline: pytest and the app run
# with HTTP(S)_PROXY pointed at a closed local port. Media servers and the webhook are a
# local fake HTTP server (tests/fake_post_server.py): not live-verified. Metadata for the UI
# step comes from the local stand-in (tests/fake_metadata_server.py --scale).
# Prints one PASS / FAIL / SKIP / DEFERRED line per item and a final SUMMARY line. Every step
# has its own time limit; about 100 s on 2 CPUs (target < 150 s).
# The UI acceptance checklist needs Playwright + Chromium: it runs (and can FAIL) wherever a
# browser is available and prints SKIP with the reason (never PASS) where it is not.
# Needs: uv, Node 22 + npm, curl; ffmpeg + ffprobe for the language routing test.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check6.XXXXXX")"
PY="$ROOT/.venv/bin/python"
PASSES=0; FAILS=0; SKIPS=0; DEFERS=0; T0=$SECONDS
SERVER_PID=""; STUB_PID=""
pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIPS=$((SKIPS + 1)); }
defer() { printf 'DEFERRED  %s\n' "$1"; DEFERS=$((DEFERS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }
cleanup() {
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null && wait "$SERVER_PID" 2>/dev/null
  [ -n "$STUB_PID" ] && kill "$STUB_PID" 2>/dev/null && wait "$STUB_PID" 2>/dev/null
  rm -rf "$WORK"
}
trap cleanup EXIT INT TERM
summary() {
  printf 'SUMMARY: %d passed, %d failed, %d skipped, %d deferred in %d s\n' "$PASSES" "$FAILS" "$SKIPS" "$DEFERS" "$((SECONDS - T0))"
  [ "$FAILS" -eq 0 ]; exit $?
}
OFFLINE_ENV=(env -u MEDIAMASTER_LIVE -u TMDB_API_KEY -u MEDIAMASTER_TMDB_API_KEY
  HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
  http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost)
offline_pytest() { local limit="$1"; shift; timeout -s INT -k 10 "$limit" "${OFFLINE_ENV[@]}" "$PY" -m pytest -p no:cacheprovider "$@"; }
# t LOG NAME_REGEX: 0 when every matching test passed (and at least one ran).
t() {
  local p f
  p=$(grep -cE "^PASSED .*::($2)" "$1"); f=$(grep -cE "^(FAILED|ERROR) .*::($2)" "$1")
  [ "$p" -gt 0 ] && [ "$f" -eq 0 ]
}

# ---- environment ------------------------------------------------------------------------
timeout -k 5 90 uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?; check "python env (uv sync --frozen)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi

[ -n "${CHECK6_UI_ONLY:-}" ] && goto_ui=1 || goto_ui=0
if [ $goto_ui -eq 0 ]; then
# ---- 1. Phase 6 tests (SPEC §6.3, §7, §4.7, §3.1 retention) --------------------------------
offline_pytest 90 tests/test_phase6.py tests/test_phase6_review.py -rA >"$WORK/p6.log" 2>&1
rc=$?
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "Phase 6 tests (TIMED OUT)"; fi
t "$WORK/p6.log" "test_language_codes_normalize|test_external_subtitle_language|test_untagged_tracks|test_language_tokens_render"
check "language (SPEC §7): codes normalized to ISO 639-3, external subtitle language from the name (.en.srt, .eng.forced.srt), untagged tracks counted not guessed, {audio_langs} / {sub_langs} tokens" $?
t "$WORK/p6.log" "test_routing_predicates|test_tmdb_details_carry_rating|test_routing_rules_api_validates"
check "routing rules (SPEC §6.3): category, anime, kids-rated, ≥ 2160p, primary audio in / not in, collection; first match wins; unknown facts never match; rules validated" $?
if grep -qE "SKIPPED .*test_fixture_run_routes_by_language_and_4k" "$WORK/p6.log"; then
  skip "fixture run routes by language and by 4K (ffmpeg / ffprobe not installed)"
else
  t "$WORK/p6.log" "test_fixture_run_routes_by_language_and_4k"
  check "fixture run routes by language and by 4K: French audio (ffprobe tag) → Movies French, Japanese TV → TV Japanese, 2160p → Movies 4K, English and untagged → Movies; applied file lands there" $?
fi
t "$WORK/p6.log" "test_media_server_refresh_and_webhook_are_called|test_refresh_batches_and_bad_token|test_server_path_mapping|test_nothing_is_sent_when"
check "media-server refresh mocked and asserted (local fake HTTP server, not live-verified): Plex section refresh with the mapped path, Jellyfin and Emby Library/Media/Updated, one call per batch, refused token in plain words" $?
t "$WORK/p6.log" "test_media_server_refresh_and_webhook_are_called|test_settings_cards_endpoints_need_login"
check "webhook (SPEC §4.7): applied and needs_review events posted as JSON; address and tokens never echoed; settings need login" $?
t "$WORK/p6.log" "test_untagged_first_audio|test_rows_probed_before|test_old_cached_summary"
check "review 1: primary audio is the first audio track only; untagged / und first track or an old cached summary → no language condition matches (old rows are probed again)" $?
t "$WORK/p6.log" "test_resolution_label_uses_width|test_cropped_4k_routes"
check "review 2: cropped 4K (3840x1600, 4096x1716) is 2160p by width, probed or not; 1920x800 is 1080p" $?
t "$WORK/p6.log" "test_jellyfin_and_emby_get_every_folder|test_plex_collapses_many_folders"
check "review 3: refresh never drops a folder (120 folders: Jellyfin / Emby get all in chunks, Plex collapses to parents or the whole library; the message says so)" $?
t "$WORK/p6.log" "test_unusable_address_is_refused|test_test_button_answers_in_words|test_one_failing_server_never_stops|test_media_servers_body_is_validated"
check "review 4 + 5: unusable addresses refused on save, Test always answers in words, one failing server never stops the others or the webhook, typed body (400 / 422)" $?
t "$WORK/p6.log" "test_routing_folder_inside_a_watched_folder"
check "review 6: routing folders inside / containing a watched folder or another rule's folder are refused" $?
t "$WORK/p6.log" "test_maintenance_prunes_old_rows"
check "nightly maintenance (SPEC §3.1): journal and audit > 180 days, jobs > 14 days pruned; one sleeping timer" $?
if [ $rc -ne 0 ]; then grep -E '^(FAILED|ERROR|E  )' "$WORK/p6.log" | head -n 12; fi
echo "INFO  $(grep -Eo '[0-9]+ (passed|failed|error|skipped)[^=]*' "$WORK/p6.log" | tail -n1)"

# ---- 2. frontend build (Routing, Media servers, Webhook cards) -------------------------------
( cd frontend && timeout -k 5 120 npm ci --no-audit --no-fund >"$WORK/npm.log" 2>&1 && timeout -k 5 120 npm run build >>"$WORK/npm.log" 2>&1 )
rc=$?; check "frontend build (tsc + vite) with the Routing, Media servers and Webhook cards" $rc
[ $rc -ne 0 ] && tail -n 20 "$WORK/npm.log"

# ---- 3. footprint check (SPEC §14 / §3.1) ----------------------------------------------------
timeout -k 5 150 tools/measure.sh >"$WORK/measure.log" 2>&1
rc=$?
while IFS= read -r line; do
  case "$line" in
    PASS*) pass "footprint: ${line#PASS  }" ;;
    FAIL*) fail "footprint: ${line#FAIL  }" ;;
    DEFERRED*) defer "footprint: ${line#DEFERRED  }" ;;
    INFO*) echo "$line" ;;
  esac
done <"$WORK/measure.log"
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "footprint check (TIMED OUT)"; fi

# ---- 4. deployment files (SPEC §12; Docker not available: content checks only) ----------------
"$PY" - <<'PY' >"$WORK/deploy.log" 2>&1
import re, sys, xml.etree.ElementTree as ET
from pathlib import Path
x = ET.parse("unraid/mediamaster.xml").getroot()
need = {"Name", "Repository", "WebUI", "Icon", "Overview", "Category", "Support"}
have = {c.tag for c in x}
assert need <= have, need - have
cfg = {c.get("Target") or c.get("Name"): c for c in x.iter("Config")}
for t in ("8642", "/config", "/data", "PUID", "PGID", "UMASK", "TZ"):
    assert t in cfg, f"Unraid template lacks {t}"
for t in ("TMDB_API_KEY", "MEDIAMASTER_COOKIE_SECURE"):
    assert t in cfg and cfg[t].get("Mask", "false") in ("true", "false"), t
assert cfg["TMDB_API_KEY"].get("Mask") == "true"
dc = Path("docker-compose.yml").read_text()
for t in ("8642:8642", "PUID", "PGID", "UMASK", "TZ", "/config", "/data", "unless-stopped", "healthcheck"):
    assert t in dc, f"compose lacks {t}"
df = Path("Dockerfile").read_text()
for t in ("ffprobe", "ffmpeg", "HEALTHCHECK", "/api/v1/health", "8642"):
    assert t in df, f"Dockerfile lacks {t}"
last_from = [l for l in df.splitlines() if l.strip().upper().startswith("FROM ")][-1]
assert "node" not in last_from.lower(), "no Node at runtime (SPEC §3.1)"
print("ok")
PY
rc=$?; check "deployment files: Unraid template (ports, paths, PUID/PGID/UMASK/TZ, masked TMDB key), compose with healthcheck, Dockerfile with ffmpeg + healthcheck (content only)" $rc
[ $rc -ne 0 ] && tail -n 5 "$WORK/deploy.log"
defer "Docker image build, docker compose up and the Unraid install: no Docker on this machine"

fi  # CHECK6_UI_ONLY (debug: run only the UI step)
# ---- 5. UI acceptance checklist (SPEC §14; UI_SPEC.md sections 2 – 5) --------------------------
have_pw=1
if ! command -v node >/dev/null; then have_pw=0; why="Node not installed"
elif ! (cd "$WORK" && timeout 20 node -e "require('playwright')" >/dev/null 2>&1); then have_pw=0; why="Playwright not installed"
elif ! (cd "$WORK" && timeout 30 node -e "require('playwright').chromium.launch().then(b=>b.close())" >/dev/null 2>&1); then have_pw=0; why="Chromium for Playwright cannot start"
fi
if [ $have_pw -eq 0 ]; then
  skip "UI acceptance checklist, UI_SPEC.md §2 – §5 ($why; it runs where a browser is available)"
  summary
fi

PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
BASE="http://127.0.0.1:$PORT"
DATA="$WORK/data"
# The scale fixture's 1,000-episode series joins the fixture tree (real little videos when
# ffmpeg exists). The 500-series library is left out here: identifying 500 titles at TMDB's
# 20 requests a second would take about a minute; tools/measure.sh scans it.
timeout 90 "$PY" tools/make_fixtures.py "$DATA/fx" --scale >"$WORK/fix.log" 2>&1
mv "$DATA/fx/scale/Huge Show (2001)" "$DATA/fx/staging/tv/"
rm -rf "$DATA/fx/scale"
mkdir -p "$DATA/fx/staging/extra" "$DATA/lib/Movies" "$DATA/lib/TV" "$DATA/lib/Anime"
# A second copy → Duplicate: the same bytes as the first copy (a different name), so the server groups them.
FIRST_GODZILLA="$(find "$DATA/fx/staging" -name 'Godzilla.1954.1080p.mkv' -not -path '*/extra/*' | head -n1)"
if [ -n "$FIRST_GODZILLA" ]; then cp "$FIRST_GODZILLA" "$DATA/fx/staging/extra/Godzilla.1954.720p.WEB.mkv"
else head -c 2048 /dev/urandom >"$DATA/fx/staging/extra/Godzilla.1954.720p.WEB.mkv"; fi
# A file the browser cannot play (MPEG-4 in an AVI container): the pane shows the stills (UI_SPEC v4 §2.5), Watch makes them (§3)
if command -v ffmpeg >/dev/null 2>&1; then
  ffmpeg -nostdin -hide_banner -loglevel error -y -f lavfi -i testsrc=size=160x90:rate=10:duration=1 \
    -c:v mpeg4 -q:v 10 "$DATA/fx/staging/extra/Unplayable.Clip.2019.avi" || true
fi
timeout -k 5 300 "$PY" tests/fake_metadata_server.py "$WORK/stub.port" --scale >"$WORK/stub.log" 2>&1 &
STUB_PID=$!
for _ in $(seq 1 40); do [ -s "$WORK/stub.port" ] && break; sleep 0.25; done
STUB="http://127.0.0.1:$(cat "$WORK/stub.port" 2>/dev/null)"
"${OFFLINE_ENV[@]}" MEDIAMASTER_CONFIG_DIR="$WORK/config" MEDIAMASTER_DATA_DIR="$WORK/appdata" MEDIAMASTER_BROWSE_ROOTS="$DATA" \
  MEDIAMASTER_DATASETS_AUTO=false MEDIAMASTER_TMDB_API_KEY=check-key MEDIAMASTER_TMDB_BASE_URL="$STUB/tmdb/3" \
  MEDIAMASTER_TVMAZE_BASE_URL="$STUB/tvmaze" MEDIAMASTER_PORT="$PORT" MEDIAMASTER_HOST=127.0.0.1 \
  MEDIAMASTER_FRONTEND_DIR="$ROOT/frontend/dist" \
  timeout -k 5 300 "$ROOT/.venv/bin/mediamaster" >"$WORK/server.log" 2>&1 &
SERVER_PID=$!
up=1
for _ in $(seq 1 80); do
  if curl -fsS -o /dev/null "$BASE/api/v1/health" 2>/dev/null; then up=0; break; fi
  sleep 0.25
done
if [ $up -ne 0 ]; then fail "UI acceptance: server starts"; tail -n 20 "$WORK/server.log"; summary; fi
J="$WORK/jar"
c() { curl -s --max-time 60 -b "$J" -c "$J" -H 'Content-Type: application/json' "$@"; }
c -X POST -d '{"username":"admin","password":"correct horse"}' "$BASE/api/v1/setup" >/dev/null
c -o "$WORK/libs.json" -X PUT -d "{\"movie\":\"$DATA/lib/Movies\",\"tv\":\"$DATA/lib/TV\",\"anime\":\"$DATA/lib/Anime\",\"new\":\"$DATA/fx/staging\"}" "$BASE/api/v1/libraries"
rid="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1]))["new_rule_id"])' "$WORK/libs.json" 2>/dev/null)"
c -o /dev/null -X PATCH -d '{"stability_seconds":0}' "$BASE/api/v1/watch-rules/$rid"
for _ in $(seq 1 120); do
  code="$(c -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/watch-rules/$rid/scan?wait=true")"
  [ "$code" = "202" ] && break
  sleep 0.5
done
echo "INFO  UI data scanned at $((SECONDS - T0)) s"
c -o /dev/null -X POST "$BASE/api/v1/organize/run?wait=true"
echo "INFO  UI data identified at $((SECONDS - T0)) s"
c "$BASE/api/v1/plans?status=planned&limit=500" >"$WORK/plans.json"
ids="$("$PY" -c 'import json,sys; print(json.dumps([p["file_id"] for p in json.load(open(sys.argv[1]))["items"] if "/Movies/" in p["dst"]]))' "$WORK/plans.json" 2>/dev/null)"
# Preview mode is on: preview, then apply with the preview's token (Phase 8).
tok="$(c -X POST -d "{\"file_ids\": ${ids:-[]}}" "$BASE/api/v1/plans/apply" | "$PY" -c 'import json,sys; print(json.load(sys.stdin).get("preview_token",""))' 2>/dev/null)"
c -o /dev/null -X POST -d "{\"file_ids\": ${ids:-[]}}" "$BASE/api/v1/plans/apply?preview=false&preview_token=$tok"
# The duplicate pair for 2.21: two identical real files inside a library root. The default scan reads
# library roots only (SPEC §8.2), and the staging copy above is outside that scope; a hard link (the
# sort's default for the new files folder) shares its copy's inode, so it is not a second copy either.
if [ -n "$FIRST_GODZILLA" ]; then
  mkdir -p "$DATA/lib/Movies/Duplicate Pair (2000)" "$DATA/lib/Movies/Duplicate Pair (2000) copy"
  cp "$FIRST_GODZILLA" "$DATA/lib/Movies/Duplicate Pair (2000)/Duplicate Pair (2000).mkv"
  cp "$FIRST_GODZILLA" "$DATA/lib/Movies/Duplicate Pair (2000) copy/Duplicate Pair (2000).mkv"
  # A library root waits 60 s after a file's last change before it is taken (the stability window):
  # the pair is backdated so the UI does not see it as still copying.
  touch -d '10 minutes ago' "$DATA/lib/Movies/Duplicate Pair (2000)/Duplicate Pair (2000).mkv" "$DATA/lib/Movies/Duplicate Pair (2000) copy/Duplicate Pair (2000).mkv"
  c -o /dev/null -X POST "$BASE/api/v1/libraries/1/scan?wait=true"
fi
# Two parts, one after the other, on the same server: §2 to §5.6 (main), then the layout sweep
# §5.7 to §5.10 (polish). Each part has its own time limit (Part 6b: one part alone is over 180 s).
: >"$WORK/ui.log"
rc=0
for part in ${CHECK6_UI_PART:-main polish}; do  # CHECK6_UI_PART=main or polish runs one part (part 6b)
  (cd "$WORK" && UI_ACCEPT_PART=$part timeout -k 5 240 node "$ROOT/tools/ui_acceptance.cjs" "$BASE" admin "correct horse") >>"$WORK/ui.log" 2>&1
  prc=$?
  if [ "$prc" = "124" ] || [ "$prc" = "137" ]; then rc=$prc; fi
  if [ "$prc" = "3" ]; then rc=3; break; fi
  if [ "$rc" = "0" ]; then rc=$prc; fi
done
while IFS= read -r line; do
  case "$line" in
    PASS*) pass "${line#PASS  }" ;;
    FAIL*) fail "${line#FAIL  }" ;;
    NOPW*) skip "UI acceptance checklist (${line#NOPW })" ;;
    INFO*) echo "$line" ;;
  esac
done <"$WORK/ui.log"
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "UI acceptance checklist (TIMED OUT)"; fi
if [ "$rc" != "0" ] && [ "$rc" != "3" ] && ! grep -qE '^(PASS|FAIL)' "$WORK/ui.log"; then
  fail "UI acceptance checklist (no result lines)"; tail -n 10 "$WORK/ui.log"
fi
summary
