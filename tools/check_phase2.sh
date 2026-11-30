#!/usr/bin/env bash
# Phase 2 check (SPEC §15): provider tests pass on recorded fixtures; budget tests pass.
# Self-contained and rerunnable from a fresh clone on Linux. Everything runs offline:
# pytest runs with HTTP(S)_PROXY pointed at a closed local port, so any request that
# escaped the respx replay would fail. Prints one PASS/FAIL line per item and a final
# SUMMARY line. Each step has its own time limit; the whole check takes about 60 s on
# 2 CPUs (target: under 120 s). Needs: uv (installs Python 3.12 if missing), Node 22 + npm.
# The opt-in live smoke tests run only with MEDIAMASTER_LIVE=1 (network + TMDB_API_KEY).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check2.XXXXXX")"
PY="$ROOT/.venv/bin/python"
PASSES=0
FAILS=0
SKIPS=0

pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIPS=$((SKIPS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

summary() {
  printf 'SUMMARY: %d passed, %d failed, %d skipped\n' "$PASSES" "$FAILS" "$SKIPS"
  [ "$FAILS" -eq 0 ]
  exit $?
}

# Every pytest call has its own time limit (first argument, seconds): a hang becomes a
# FAIL line instead of stalling the check. timeout exits 124 when the limit is hit.
offline_pytest() {
  local limit="$1"; shift
  # Unroutable proxy + no live flag: a real network call cannot succeed.
  timeout -s INT -k 10 "$limit" env -u MEDIAMASTER_LIVE -u TMDB_API_KEY -u MEDIAMASTER_TMDB_API_KEY \
    HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9 \
    http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 NO_PROXY= no_proxy= \
    "$PY" -m pytest -p no:cacheprovider "$@"
}

count() {
  local rc="$2"
  if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then echo "TIMED OUT (hang?)"; return; fi
  grep -Eo '[0-9]+ (passed|failed|error)[^=]*' "$1" | tail -n1
}

# ---- environment -------------------------------------------------------------
uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?
check "python env (uv sync --frozen)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi

# ---- 1. provider tests on recorded fixtures, per source ----------------------
for src in tmdb tvmaze kitsu; do
  nfix="$(find "tests/fixtures/$src" -name '*.json' 2>/dev/null | wc -l | tr -d ' ')"
  offline_pytest 30 "tests/test_provider_$src.py" >"$WORK/prov_$src.log" 2>&1
  rc=$?
  prc=$rc
  [ "${nfix:-0}" -ge 3 ] || rc=1
  grep -q '"_provenance": "synthetic, not live-verified' "tests/fixtures/$src/"*.json || rc=1
  check "provider tests $src: $(count "$WORK/prov_$src.log" $prc) on $nfix recorded fixtures (synthetic, not live-verified)" $rc
  [ $rc -ne 0 ] && grep -E '^(FAILED|ERROR)' "$WORK/prov_$src.log" | head -n 10
done

# ---- 2. budget tests, one line per SPEC §5.7 rule ----------------------------
offline_pytest 60 tests/test_budget.py --junitxml="$WORK/budget.xml" >"$WORK/budget.log" 2>&1
brc=$?
if [ $brc -eq 124 ] || [ $brc -eq 137 ]; then fail "budget tests TIMED OUT after 60 s (hang?)"; fi
"$PY" - "$WORK/budget.xml" >"$WORK/budget.lines" <<'PY'
import re, sys, xml.etree.ElementTree as ET
LABELS = {
    "1": "rule 1 half-rate ceiling: rate never above it on the scale fixture, one search per series",
    "2": "rule 2 one queue per source, concurrency cap, interactive lane first",
    "3": "rule 3 quota headers: stop at a 10% reserve, resume at reset",
    "4": "rule 4 429 / Retry-After: pause, halve, +10% per clean minute, parked not looped",
    "5": "rule 5 limiter state persisted; a restart cannot burst",
    "6": "rule 6 AniDB hard caps: 200 lookups per day, titles dump once per 24 h",
    "7": "rule 7 cache first: TTLs, conditional requests, zero calls on a second scan",
    "8": "rule 8 identical in-flight requests coalesce",
    "9": "rule 9 fewest-calls endpoints: TMDB <= 4, TVmaze 2, Kitsu 51 for 1,000 episodes",
    "x": "wrapper: only the scheduler touches the network, circuit breaker, key redaction, User-Agent",
}
groups = {k: [0, 0] for k in LABELS}
try:
    root = ET.parse(sys.argv[1]).getroot()
    cases = list(root.iter("testcase"))
except Exception:
    cases = []
for c in cases:
    m = re.match(r"test_rule(\d+)_", c.get("name", ""))
    g = m.group(1) if m else "x"
    ok = not any(ch.tag in ("failure", "error") for ch in c)
    groups.setdefault(g, [0, 0])[0 if ok else 1] += 1
for k, label in LABELS.items():
    p, f = groups[k]
    status = "PASS" if p and not f else "FAIL"
    print(f"{status}|{label} ({p} passed, {f} failed)")
PY
while IFS='|' read -r st label; do
  if [ "$st" = "PASS" ]; then pass "budget $label"; else fail "budget $label"; fi
done <"$WORK/budget.lines"
[ -s "$WORK/budget.lines" ] || { fail "budget tests did not run"; tail -n 20 "$WORK/budget.log"; }
grep -qE '^(FAILED|ERROR)' "$WORK/budget.log" && grep -E '^(FAILED|ERROR)' "$WORK/budget.log" | head -n 10

# ---- 3. rest of the pytest suite ---------------------------------------------
# Phase 4's anime tests (scale fixture, corpus) have their own check (check_phase4.sh); the
# limit is a hang guard and was raised from 60 s when the suite grew in Phase 4. Phase 5's
# duplicate / executor tests have their own check (check_phase5.sh).
offline_pytest 120 --ignore=tests/test_p10_activity.py --ignore=tests/test_p10_kinds.py --ignore=tests/test_p10_footprint.py --ignore=tests/test_p10_compress.py --ignore=tests/test_p10_events.py --ignore=tests/test_p10_migration.py --ignore=tests/test_p10_review_part2.py --ignore=tests/test_p10_sizes.py --ignore=tests/test_budget.py --ignore=tests/test_provider_tmdb.py \
  --ignore=tests/test_provider_tvmaze.py --ignore=tests/test_provider_kitsu.py \
  --ignore=tests/test_anime.py --ignore=tests/test_anime_e2e.py \
  --ignore=tests/test_audit_5b.py --ignore=tests/test_watch_on.py \
  --ignore=tests/test_executor.py --ignore=tests/test_duplicate_scan.py --ignore=tests/test_duplicates_e2e.py --ignore=tests/test_single_deleter.py --ignore=tests/test_phase6.py --ignore=tests/test_phase6_review.py --ignore=tests/test_phase7.py --ignore=tests/test_phase7_review.py --ignore=tests/test_history.py --ignore=tests/test_preview_mode.py --ignore=tests/test_migration_0009.py --ignore=tests/test_phase8_review.py --ignore=tests/test_compress_video.py --ignore=tests/test_compress_images.py --ignore=tests/test_compress_safety.py --ignore=tests/test_compress_history.py --ignore=tests/test_compress_api.py --ignore=tests/test_migration_0010.py --ignore=tests/test_phase9_review.py --ignore=tests/test_compress_quality.py --ignore=tests/test_speech_real.py \
  >"$WORK/pytest.log" 2>&1
rc=$?
check "rest of pytest suite (offline): $(count "$WORK/pytest.log" $rc)" $rc
[ $rc -ne 0 ] && tail -n 30 "$WORK/pytest.log"

# ---- 4. live smoke tests (opt-in) --------------------------------------------
if [ "${MEDIAMASTER_LIVE:-}" = "1" ]; then
  timeout -s INT -k 10 120 "$PY" -m pytest -p no:cacheprovider tests/test_live_sources.py -rs \
    >"$WORK/live.log" 2>&1
  rc=$?
  check "live smoke tests: $(count "$WORK/live.log" $rc)" $rc
  [ $rc -ne 0 ] && tail -n 30 "$WORK/live.log"
else
  skip "live smoke tests (set MEDIAMASTER_LIVE=1, and TMDB_API_KEY for TMDB)"
fi

# ---- 5. frontend build and first-load JS (SPEC §3.1) -------------------------
(cd frontend && timeout -k 10 90 npm ci --no-audit --no-fund && timeout -k 10 60 npm run build) \
  >"$WORK/npm.log" 2>&1
rc=$?
check "frontend build (npm ci, tsc, vite)" $rc
if [ $rc -eq 0 ]; then
  js_kb="$("$PY" - "$ROOT/frontend/dist" <<'PY'
import gzip, pathlib, re, sys
dist = pathlib.Path(sys.argv[1])
html = (dist / "index.html").read_text()
srcs = set(re.findall(r'<script[^>]+type="module"[^>]+src="([^"]+\.js)"', html))
srcs |= set(re.findall(r'<link[^>]+rel="modulepreload"[^>]+href="([^"]+\.js)"', html))
print(round(sum(len(gzip.compress((dist / s.lstrip("/")).read_bytes(), 9)) for s in srcs) / 1024, 1))
PY
)"
  "$PY" -c "import sys; sys.exit(0 if float('${js_kb:-9999}') <= 300 else 1)"
  check "first-load JS ${js_kb} KB gzipped (target <= 300 KB)" $?
  chunk="$(ls frontend/dist/assets/SourcesCards-*.js 2>/dev/null | head -n1)"
  # The cards are proven by rendering them (React in Node, render-check/render.tsx) from the
  # real API responses of a fresh, offline app (no browser): rows, notes, key fields.
  mkdir -p "$WORK/api"
  timeout -k 5 60 env -u TMDB_API_KEY -u MEDIAMASTER_TMDB_API_KEY MEDIAMASTER_CONFIG_DIR="$WORK/rcconfig" \
    MEDIAMASTER_WATCH_ENABLED=false MEDIAMASTER_DATASETS_AUTO=false HTTP_PROXY=http://127.0.0.1:9 \
    HTTPS_PROXY=http://127.0.0.1:9 "$PY" - "$WORK/api" >"$WORK/api.log" 2>&1 <<'PY'
import json, sys
from pathlib import Path
from fastapi.testclient import TestClient
from mediamaster.app import create_app
out = Path(sys.argv[1])
with TestClient(create_app()) as c:
    assert c.post("/api/v1/setup", json={"username": "admin", "password": "correct horse"}).status_code == 201
    for path in ("sources", "sources/budget"):
        r = c.get(f"/api/v1/{path}")
        assert r.status_code == 200, r.text
        (out / (path.replace("/", "_") + ".json")).write_text(r.text)
PY
  rc=$?
  if [ $rc -eq 0 ]; then
    (cd frontend && timeout -k 10 60 npx vite build --config render-check/vite.config.ts --outDir "$WORK/rc") \
      >"$WORK/rc.log" 2>&1 && timeout -k 5 60 node "$WORK/rc/render.mjs" "dir:$WORK/api" sources \
      >"$WORK/render.json" 2>"$WORK/render.log" && "$PY" - "$WORK/render.json" <<'PY'
import html, json, re, sys
t = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", json.load(open(sys.argv[1]))["sources"])))
for words in ("Movies 1 . TMDB Used first · Needs a key, add it below",  # first-run order, SPEC §5.3
              "TV 1 . TMDB Used first", "2 . TVmaze Backup · No key needed",
              "Anime 1 . Local anime dataset (works offline) Used first · No key needed",
              "2 . Kitsu Backup · No key needed", "Switched off",
              "At most 20 per second", "calls in the last",  # §5.7 visibility line
              "API keys", "TMDB key Not set", "Show", "Test"):
    assert words in t, (words, t[:600])
assert "OMDb" in t and "AniDB" in t
PY
    rc=$?
  fi
  [ -n "$chunk" ] || rc=1
  check "Sources and API keys cards: a lazy chunk (${chunk##*/}) that renders the API's order, notes, pace line and key fields" $rc
else
  tail -n 30 "$WORK/npm.log"
fi

summary
