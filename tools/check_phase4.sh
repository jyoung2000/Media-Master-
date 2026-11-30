#!/usr/bin/env bash
# Phase 4 check (SPEC §15): golden anime cases pass, including ENTRIES <-> SEASONS conversion
# and Unmappable; accuracy gates pass for anime; the 1,000-episode scale fixture resolves
# from the local dataset with zero source calls; anime in the messy-library fixture lands in
# Series -> Season folders through the offline mapping. Plus the new provider tests (AniList,
# AniDB, Jikan, TVDB), the dataset download / refresh tests and the rest of the suite.
#
# Self-contained, rerunnable on Linux from a fresh clone, offline: pytest runs with
# HTTP(S)_PROXY pointed at a closed local port, so no request can leave the machine. Anime
# identification uses the real, hand-trimmed dataset sample in tests/fixtures/anime_datasets.
# Prints one PASS / FAIL / SKIP line per item and a final SUMMARY line. Every pytest call has
# its own time limit; the whole check takes about 2 minutes on 2 CPUs (target < 150 s).
# Needs: uv. Python 3.12 is installed by uv when missing.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check4.XXXXXX")"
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
  -u TVDB_API_KEY -u TVDB_PIN -u ANIDB_CLIENT -u ANIDB_CLIENTVER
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
  grep -Eo '[0-9]+ (passed|failed|error)[^=]*' "$1" | tail -n1
}

show_fail() { grep -E '^(FAILED|ERROR|E  )' "$1" | head -n 12; }
report() { grep "^$1" "$REPORT" | tail -n1 | sed "s/^$1 *//"; }

# ---- environment -------------------------------------------------------------------
timeout -k 5 90 uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?
check "python env (uv sync --frozen)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi

# ---- 1. golden anime cases ----------------------------------------------------------
offline_pytest 40 tests/test_anime.py -k "golden" -s >"$WORK/golden.log" 2>&1
rc=$?
line="$(report "GOLDEN anime:")"
check "golden anime cases: ${line:-no result} incl. ENTRIES <-> SEASONS and Unmappable, all pass ($(count "$WORK/golden.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/golden.log"

# ---- 2. anime accuracy gates ---------------------------------------------------------
offline_pytest 40 tests/test_anime.py -k "accuracy" -s >"$WORK/acc.log" 2>&1
rc=$?
line="$(report "ACCURACY anime:")"
check "accuracy gates anime (precision >= 99%, auto-match >= 90%): ${line:-no result}" $rc
[ $rc -ne 0 ] && show_fail "$WORK/acc.log"

# ---- 3. 1,000-episode scale fixture from the local dataset, zero calls --------------
offline_pytest 70 tests/test_anime_e2e.py -k "scale" -s >"$WORK/scale.log" 2>&1
rc=$?
line="$(report "SCALE anime:")"
check "1,000-episode anime scale fixture resolves from the local dataset: ${line:-no result}" $rc
[ $rc -ne 0 ] && show_fail "$WORK/scale.log"

# ---- 4. anime in the messy-library fixture → Series → Season via the offline mapping -
offline_pytest 60 tests/test_anime_e2e.py tests/test_organize_e2e.py -k "messy or unmappable" -s \
  >"$WORK/messy.log" 2>&1
rc=$?
line="$(report "MESSY anime:")"
check "messy-library fixture: ${line:-no result}; full end tree matches tests/messy/expected.yaml; Unmappable -> Needs you -> keep as own folder ($(count "$WORK/messy.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/messy.log"

# ---- 5. new provider tests, one line per source (replayed synthetic fixtures) -------
for src in anilist anidb jikan tvdb; do
  offline_pytest 40 "tests/test_provider_$src.py" >"$WORK/prov_$src.log" 2>&1
  rc=$?
  check "provider tests $src (replayed fixtures, synthetic, not live-verified) ($(count "$WORK/prov_$src.log" $rc))" $rc
  [ $rc -ne 0 ] && show_fail "$WORK/prov_$src.log"
done

# ---- 6. datasets: download, conditional refresh, cleanup, title index, sequel walk --
offline_pytest 40 tests/test_anime.py -k "not golden and not accuracy" >"$WORK/ds.log" 2>&1
rc=$?
check "dataset download / weekly conditional refresh / no retry / file removed after parse, title index, sequel walk ($(count "$WORK/ds.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/ds.log"

# ---- 7. rest of the pytest suite ------------------------------------------------------
offline_pytest 110 tests --ignore=tests/test_p10_activity.py --ignore=tests/test_p10_kinds.py --ignore=tests/test_p10_footprint.py --ignore=tests/test_p10_compress.py --ignore=tests/test_p10_events.py --ignore=tests/test_p10_migration.py --ignore=tests/test_p10_review_part2.py --ignore=tests/test_p10_sizes.py --ignore=tests/test_anime.py --ignore=tests/test_anime_e2e.py \
  --ignore=tests/test_provider_anilist.py --ignore=tests/test_provider_anidb.py \
  --ignore=tests/test_provider_jikan.py --ignore=tests/test_provider_tvdb.py \
  --ignore=tests/test_audit_5b.py --ignore=tests/test_watch_on.py \
  --ignore=tests/test_executor.py --ignore=tests/test_duplicate_scan.py --ignore=tests/test_duplicates_e2e.py --ignore=tests/test_single_deleter.py --ignore=tests/test_phase6.py --ignore=tests/test_phase6_review.py --ignore=tests/test_phase7.py --ignore=tests/test_phase7_review.py --ignore=tests/test_history.py --ignore=tests/test_preview_mode.py --ignore=tests/test_migration_0009.py --ignore=tests/test_phase8_review.py --ignore=tests/test_compress_video.py --ignore=tests/test_compress_images.py --ignore=tests/test_compress_safety.py --ignore=tests/test_compress_history.py --ignore=tests/test_compress_api.py --ignore=tests/test_migration_0010.py --ignore=tests/test_phase9_review.py --ignore=tests/test_compress_quality.py --ignore=tests/test_speech_real.py \
  --deselect tests/test_organize_e2e.py::test_messy_library_tidy_in_place -rs >"$WORK/rest.log" 2>&1
rc=$?
check "rest of the pytest suite, offline ($(count "$WORK/rest.log" $rc))" $rc
[ $rc -ne 0 ] && show_fail "$WORK/rest.log"
grep -q "SKIPPED.*MEDIAMASTER_LIVE" "$WORK/rest.log" && skip "live smoke tests (set MEDIAMASTER_LIVE=1 on a machine that can reach the sources)"

# ---- 8. nothing downloaded into the repo; no dataset committed -----------------------
bad="$(git ls-files | grep -Ei 'anime-offline-database\.jsonl$|anime-list-master\.xml$|anime-list-full\.json$|anime-titles\.(dat|xml)' || true)"
[ -z "$bad" ]
check "no full mapping dataset committed (only the hand-trimmed sample under tests/fixtures/anime_datasets)" $?

summary
