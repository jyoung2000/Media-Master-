#!/usr/bin/env bash
# Phase 10 check (docs/plans/phase10-plan.md §11; FILE_MANAGER_PROMPT.md §4 and §10).
# Usage: bash tools/check_phase10.sh [PART]   (PART 1..6; no argument runs every part)
#
# One line per item: PASS, FAIL (with the first lines of its log) or SKIP (with the reason).
# A part that is not built yet prints exactly `SKIP part N: not built yet`. The phase is done
# only when no such line is left. Final line: SUMMARY. Exit status 1 on any FAIL.
# Each part must finish in under 180 seconds on 2 CPUs.
#
# Part 1 (plan, UI_SPEC v4, implementation prompts, this skeleton) has real items here.
# Parts 2 to 6 replace their function with real items when they are built (see each prompt
# under docs/plans/phase10-*.md, section "Check lines").
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check10.XXXXXX")"
PASSES=0; FAILS=0; SKIPS=0; T0=$SECONDS
PART="${1:-all}"
trap 'rm -rf "$WORK"' EXIT INT TERM

pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIPS=$((SKIPS + 1)); }
# check LABEL COMMAND... : runs the command with its output in a log; PASS on 0, FAIL otherwise
check() {
  local label="$1"; shift
  local log="$WORK/$(echo "$label" | tr -c 'A-Za-z0-9' '_').log"
  if "$@" >"$log" 2>&1; then pass "$label"; else fail "$label"; head -n 5 "$log" | sed 's/^/        /'; fi
}
committed() { git cat-file -e "HEAD:$1" 2>/dev/null; }
not_built() { printf 'SKIP part %s: not built yet\n' "$1"; SKIPS=$((SKIPS + 1)); }

part1() {
  local p=1
  check "part $p: plan is committed (docs/plans/phase10-plan.md)" committed docs/plans/phase10-plan.md
  check "part $p: UI_SPEC.md v4 is committed" bash -c 'git cat-file -e HEAD:UI_SPEC.md && git show HEAD:UI_SPEC.md | head -1 | grep -q "UI spec v4"'
  local f
  for f in docs/plans/phase10-opus-part2.md docs/plans/phase10-opus-part3.md \
           docs/plans/phase10-opus-part4.md docs/plans/phase10-ui-part5.md \
           docs/plans/phase10-part6.md tools/check_phase10.sh; do
    check "part $p: $f is committed" committed "$f"
  done
  local c
  for c in 2 3 4 5 6 7 8 9; do
    check "part $p: plan records choice C$c" grep -q "^| C$c |" docs/plans/phase10-plan.md
  done
  local k
  for k in scan sort compress_video backup_import maintenance; do
    check "part $p: plan has the per-kind row for $k" grep -q "^| $k " docs/plans/phase10-plan.md
  done
  for f in docs/plans/phase10-opus-part2.md docs/plans/phase10-opus-part3.md \
           docs/plans/phase10-opus-part4.md docs/plans/phase10-ui-part5.md \
           docs/plans/phase10-part6.md; do
    check "part $p: $(basename "$f") names the check script" grep -q 'tools/check_phase10.sh' "$f"
    check "part $p: $(basename "$f") names the rules of FILE_MANAGER_PROMPT.md §11" \
      grep -q 'FILE_MANAGER_PROMPT.md` §11' "$f"
  done
  for f in docs/plans/phase10-opus-part2.md docs/plans/phase10-opus-part3.md \
           docs/plans/phase10-opus-part4.md docs/plans/phase10-ui-part5.md; do
    check "part $p: $(basename "$f") names its test files" grep -q 'tests/test_p10_' "$f"
  done
  check "part $p: commits of part 1 start with 'phase 10 part 1:'" \
    bash -c 'git log --format=%s | grep -q "^phase 10 part 1:"'
  check "part $p: part 1 changed no code (backend, frontend, tests untouched)" \
    bash -c '[ -z "$(git log --format= --name-only --grep="^phase 10 part 1:" -- backend frontend tests)" ]'
}

part2() { not_built 2; }
part3() { not_built 3; }
part4() { not_built 4; }
part5() { not_built 5; }
part6() { not_built 6; }

run() {
  case "$1" in
    1) part1 ;; 2) part2 ;; 3) part3 ;; 4) part4 ;; 5) part5 ;; 6) part6 ;;
    all) part1; part2; part3; part4; part5; part6 ;;
    *) echo "usage: $0 [1-6]" >&2; exit 2 ;;
  esac
}

run "$PART"
printf 'SUMMARY: %d passed, %d failed, %d skipped in %d s (part %s)\n' \
  "$PASSES" "$FAILS" "$SKIPS" "$((SECONDS - T0))" "$PART"
[ "$FAILS" -eq 0 ]
