#!/usr/bin/env bash
# Phase 5 check (SPEC §15): executor precondition tests pass; end-to-end on fixture
# duplicates in dry-run and live. Plus: exactly one function removes files (grep test), the
# duplicate scan / keeper ranking / review rules, the two Phase 3 safety fixes, the organize
# tests touched by this phase, and the frontend build (compare view, Duplicates bar).
#
# Self-contained, rerunnable on Linux from a fresh clone, offline: pytest runs with
# HTTP(S)_PROXY pointed at a closed local port. Every file the tests touch lives in pytest's
# temp dirs. The end-to-end test builds the duplicate fixture library with
# `tools/make_fixtures.py --duplicates` (little real videos made by ffmpeg), runs the executor
# with preview mode (dry run) ON and asserts nothing changed on disk, then OFF.
# Prints one PASS / FAIL / SKIP line per item and a final SUMMARY line. Every step has its own
# time limit; the whole check takes about 60 s on 2 CPUs (target < 150 s).
# Needs: uv, ffmpeg + ffprobe (end-to-end), Node 22 + npm (frontend build).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check5.XXXXXX")"
PY="$ROOT/.venv/bin/python"
PASSES=0
FAILS=0
SKIPS=0
T0=$SECONDS

pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIPS=$((SKIPS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT INT TERM

summary() {
  printf 'SUMMARY: %d passed, %d failed, %d skipped in %d s\n' "$PASSES" "$FAILS" "$SKIPS" "$((SECONDS - T0))"
  [ "$FAILS" -eq 0 ]
  exit $?
}

OFFLINE_ENV=(env -u MEDIAMASTER_LIVE -u TMDB_API_KEY -u MEDIAMASTER_TMDB_API_KEY
  HTTP_PROXY=http://127.0.0.1:9 HTTPS_PROXY=http://127.0.0.1:9
  http_proxy=http://127.0.0.1:9 https_proxy=http://127.0.0.1:9 NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost)
REPORT="$WORK/report.txt"
: >"$REPORT"

offline_pytest() {
  local limit="$1"; shift
  timeout -s INT -k 10 "$limit" "${OFFLINE_ENV[@]}" MEDIAMASTER_ACCURACY_REPORT="$REPORT" \
    "$PY" -m pytest -p no:cacheprovider "$@"
}

count() {
  local rc="$2"
  if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then echo "TIMED OUT"; return; fi
  grep -Eo '[0-9]+ (passed|failed|error|skipped)[^=]*' "$1" | tail -n1
}
show_fail() { grep -E '^(FAILED|ERROR|E  )' "$1" | head -n 12; }

# ---- environment -------------------------------------------------------------------
timeout -k 5 90 uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?
check "python env (uv sync --frozen)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi

# ---- 1. executor preconditions (SPEC §8.5): one line per precondition -----------------
offline_pytest 60 tests/test_executor.py -rA >"$WORK/exec.log" 2>&1
rc=$?
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "executor tests (TIMED OUT)"; fi
names=(
  "1 real path inside a library root with deletions allowed"
  "2 size, mtime and fingerprint equal the scan's values"
  "3 keeper exists, unchanged, ffprobe duration > 0"
  "4 at least one member remains"
  "5 symlink removed as a link; hard links report freed space only for the last link"
  "6 sidecars: missing subtitles move to the keeper, the rest go, empty folders pruned; other videos and their subtitles (Cars.2.mkv, Cars.2.en.srt, Show - 01-02.*) are never sidecars; only SIDECAR_EXTENSIONS types go (zip, flac, .part, .!qB left in place and named)"
)
for i in 1 2 3 4 5 6; do
  p=$(grep -cE "^PASSED .*::test_p${i}_" "$WORK/exec.log")
  f=$(grep -cE "^(FAILED|ERROR) .*::test_p${i}_" "$WORK/exec.log")
  neg=$(grep -cE "^PASSED .*::test_p${i}_.*deletes_nothing" "$WORK/exec.log")
  [ "$p" -gt 0 ] && [ "$f" -eq 0 ]
  check "precondition ${names[$((i - 1))]}: violated -> nothing deleted, group stale ($neg violation tests, $p passed)" $?
done
p=$(grep -cE "^PASSED .*::test_(dry_run|unapproved|live_delete|trash)_" "$WORK/exec.log")
f=$(grep -cE "^(FAILED|ERROR) .*::test_(dry_run|unapproved|live_delete|trash)_" "$WORK/exec.log")
[ "$p" -eq 4 ] && [ "$f" -eq 0 ]
check "executor switches: dry run deletes nothing, unapproved group deletes nothing, audit row per deletion, trash mode ($p of 4)" $?
p=$(grep -cE "^PASSED .*::test_keeper_(changed|gone)_" "$WORK/exec.log")
f=$(grep -cE "^(FAILED|ERROR) .*::test_keeper_(changed|gone)_" "$WORK/exec.log")
[ "$p" -eq 2 ] && [ "$f" -eq 0 ]
check "keeper re-checked right before each removal: changed or gone -> nothing further deleted, group stale ($p of 2)" $?
[ "$FAILS" -gt 0 ] && show_fail "$WORK/exec.log"

# ---- 2. exactly one function removes files ---------------------------------------------
offline_pytest 30 tests/test_single_deleter.py >"$WORK/grep.log" 2>&1
rc=$?
check "grep: no os.remove / os.unlink / Path.unlink / shutil.rmtree / send2trash outside duplicates/executor.py; one os.unlink inside it ($(count "$WORK/grep.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/grep.log"

# ---- 3. end to end on fixture duplicates: dry run ON, then OFF ---------------------------
if command -v ffmpeg >/dev/null && command -v ffprobe >/dev/null; then
  offline_pytest 90 tests/test_duplicates_e2e.py -s >"$WORK/e2e.log" 2>&1
  rc=$?
  on="$(grep '^E2E duplicates: dry run ON' "$REPORT" | tail -n1 | sed 's/^E2E duplicates: //')"
  off="$(grep '^E2E duplicates: dry run OFF' "$REPORT" | tail -n1 | sed 's/^E2E duplicates: //')"
  [ $rc -eq 0 ] && [ -n "$on" ]
  check "end to end, ${on:-dry run ON: no result}" $?
  [ $rc -eq 0 ] && [ -n "$off" ]
  check "end to end, ${off:-dry run OFF: no result}" $?
  [ $rc -ne 0 ] && show_fail "$WORK/e2e.log"
else
  fail "end to end on fixture duplicates (ffmpeg and ffprobe are needed to make the fixture videos)"
fi

# ---- 4. scan, ranking, review, Phase 3 safety fixes ---------------------------------------
offline_pytest 60 tests/test_duplicate_scan.py >"$WORK/scan.log" 2>&1
rc=$?
check "scan (size -> fingerprint -> full hash, hard links / symlinks / parts / editions not duplicates), ranking with reasons, review (keeper, keep both, dismiss, stale), undo + cross-drive safety ($(count "$WORK/scan.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/scan.log"

# ---- 5. organize tests that Phase 5 touched (apply / undo / views) ------------------------
offline_pytest 90 tests/test_organize_e2e.py tests/test_naming_media.py -rs >"$WORK/org.log" 2>&1
rc=$?
check "organize apply / undo / Browse statuses still pass ($(count "$WORK/org.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/org.log"

# ---- 6. frontend build ----------------------------------------------------------------------
if command -v npm >/dev/null; then
  (cd frontend && { [ -d node_modules ] || timeout -k 10 90 npm ci --no-audit --no-fund; } \
    && timeout -k 10 60 npm run build) >"$WORK/npm.log" 2>&1
  rc=$?
  check "frontend build with the compare view and Duplicates bar (tsc, vite)" $rc
  [ $rc -ne 0 ] && tail -n 15 "$WORK/npm.log"
else
  skip "frontend build (npm not found)"
fi

summary
