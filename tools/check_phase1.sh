#!/usr/bin/env bash
# Phase 1 check (SPEC §15): golden parse tests pass.
# Self-contained and rerunnable from a fresh clone on Linux: syncs the
# Python env with uv, runs the golden parse tests (reports the case count),
# the rest of the pytest suite, and the fixture generator into a temporary
# directory. Prints one PASS/FAIL line per item and a final SUMMARY line.
# Needs: uv (installs Python 3.12 if missing). ffmpeg/ffprobe are optional
# (the generated one-second videos and their probe test are skipped without them).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check1.XXXXXX")"
PY="$ROOT/.venv/bin/python"
PASSES=0
FAILS=0

pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

summary() {
  printf 'SUMMARY: %d passed, %d failed\n' "$PASSES" "$FAILS"
  [ "$FAILS" -eq 0 ]
  exit $?
}

# ---- environment -----------------------------------------------------------
uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?
check "python env (uv sync --frozen)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi

# ---- 1. golden parse tests -------------------------------------------------
cases="$("$PY" - <<'PY' 2>/dev/null
import glob, yaml
print(sum(len(yaml.safe_load(open(f, encoding="utf-8"))["cases"]) for f in glob.glob("tests/golden/parse_*.yaml")))
PY
)"
timeout -s INT -k 10 120 "$PY" -m pytest -p no:cacheprovider tests/test_golden_parse.py >"$WORK/golden.log" 2>&1
rc=$?
result="$(grep -Eo '[0-9]+ (passed|failed|error)[^=]*' "$WORK/golden.log" | tail -n1)"
[ -n "$cases" ] && [ "$cases" -ge 100 ] || rc=1
check "golden parse tests: ${cases:-?} cases ($result)" $rc
[ $rc -ne 0 ] && grep -E '^(FAILED|ERROR)' "$WORK/golden.log" | head -n 20

# ---- 2. rest of the pytest suite -------------------------------------------
# Phase 5's duplicate / executor tests have their own check (check_phase5.sh).
timeout -s INT -k 10 300 "$PY" -m pytest -p no:cacheprovider --ignore=tests/test_p10_activity.py --ignore=tests/test_p10_kinds.py --ignore=tests/test_p10_footprint.py --ignore=tests/test_p10_compress.py --ignore=tests/test_p10_events.py --ignore=tests/test_p10_migration.py --ignore=tests/test_p10_review_part2.py --ignore=tests/test_p10_sizes.py --ignore=tests/test_golden_parse.py --ignore=tests/test_audit_5b.py --ignore=tests/test_watch_on.py --ignore=tests/test_executor.py --ignore=tests/test_duplicate_scan.py --ignore=tests/test_duplicates_e2e.py --ignore=tests/test_single_deleter.py --ignore=tests/test_phase6.py --ignore=tests/test_phase6_review.py --ignore=tests/test_phase7.py --ignore=tests/test_phase7_review.py --ignore=tests/test_history.py --ignore=tests/test_preview_mode.py --ignore=tests/test_migration_0009.py --ignore=tests/test_phase8_review.py --ignore=tests/test_compress_video.py --ignore=tests/test_compress_images.py --ignore=tests/test_compress_safety.py --ignore=tests/test_compress_history.py --ignore=tests/test_compress_api.py --ignore=tests/test_migration_0010.py --ignore=tests/test_phase9_review.py --ignore=tests/test_compress_quality.py --ignore=tests/test_speech_real.py >"$WORK/pytest.log" 2>&1
rc=$?
result="$(grep -Eo '[0-9]+ (passed|failed|error)[^=]*' "$WORK/pytest.log" | tail -n1)"
check "rest of pytest suite: $result" $rc
[ $rc -ne 0 ] && tail -n 30 "$WORK/pytest.log"

# ---- 3. fixture generator --------------------------------------------------
OUT="$WORK/fixtures"
"$PY" tools/make_fixtures.py "$OUT" --scale >"$WORK/fixtures.log" 2>&1
rc=$?
nfiles="$(find "$OUT" -type f 2>/dev/null | wc -l | tr -d ' ')"
videos="$("$PY" -c "import json,sys; print(json.load(open(sys.argv[1]))['video_status'])" "$OUT/manifest.json" 2>/dev/null)"
[ "${nfiles:-0}" -ge 1500 ] || rc=1
[ -d "$OUT/staging/movies" ] && [ -d "$OUT/staging/tv" ] && [ -d "$OUT/staging/anime" ] && [ -d "$OUT/staging/junk" ] || rc=1
# Safety: must refuse a non-empty directory it did not create.
mkdir -p "$WORK/foreign" && : >"$WORK/foreign/keep.mkv"
"$PY" tools/make_fixtures.py "$WORK/foreign" >/dev/null 2>&1 && rc=1
[ "$(ls "$WORK/foreign")" = "keep.mkv" ] || rc=1
check "fixture generator: $nfiles files in a temp dir, videos ${videos:-?}, refuses foreign dir" $rc
[ $rc -ne 0 ] && cat "$WORK/fixtures.log"

summary
