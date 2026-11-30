#!/usr/bin/env bash
# Phase 10 check (docs/plans/phase10-plan.md §11; FILE_MANAGER_PROMPT.md §4 and §10).
# Usage: bash tools/check_phase10.sh [PART]   (PART 1, 2, 2a, 2b, 3, 3a to 3c, 4, 4a to 4g, 5, 6a or 6b; no argument runs every part)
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
  local p=1 tf
  for tf in tests/test_p10_*.py; do  # every Phase 10 test file runs in some part (P3, fix pass B)
    check "part $p: $(basename "$tf") is named in this script" grep -q "$(basename "$tf")" tools/check_phase10.sh
  done
  check "part $p: plan is committed (docs/plans/phase10-plan.md)" committed docs/plans/phase10-plan.md
  # the first title line names the version (the "Corrected after Phase 10 build" note above it does not change that)
  check "part $p: UI_SPEC.md v4 is committed" bash -c 'git cat-file -e HEAD:UI_SPEC.md && git show HEAD:UI_SPEC.md | grep -m1 "^# .*UI spec v[0-9]" | grep -q "UI spec v4$"'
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
  part1_fix_pass
  part1_second_pass
}

# Items of the fix pass over the review (docs/audits/2026-11-29-phase10-plan-review.md).
part1_fix_pass() {
  local p=1 id R=docs/plans/phase10-plan-review-response.md
  local P="docs/plans/phase10-plan.md docs/plans/phase10-opus-part2.md docs/plans/phase10-opus-part3.md docs/plans/phase10-opus-part4.md docs/plans/phase10-ui-part5.md docs/plans/phase10-part6.md UI_SPEC.md"
  for id in B1 B2 B3 I1 I2 I3 I4 I5 I6 I7 I8 I9 I10 I11 I12 I13 I14 I15 I16 M1 M2 M3 M4 M5 M6 M7 M8 M9 M10; do
    check "part $p: review response has a line for $id" grep -q "^- $id: " "$R"
  done
  check "part $p: review response is committed" committed "$R"
  check "part $p: plan has the assignment table of §11.1 (review I11)" grep -q '^### 11.1' docs/plans/phase10-plan.md
  local route
  for route in 'POST /selection/summary' 'POST /history/ops/{op}/restore' 'POST /quarantine/restore' \
               'POST /items/restore' 'GET /sizes' 'job_item.outcome' 'kind=image|video' 'filemgr/locks.py'; do
    check "part $p: plan assigns '$route' to a part" grep -qF "$route" docs/plans/phase10-plan.md
  done
  check "part $p: no Alt+letter activity shortcut is left (Minor M6)" \
    bash -c "! grep -En 'Alt\+[JPS]([^a-zA-Z]|$)' $P"
  check "part $p: no copy-sort kind is left (Minor M1)" bash -c "! grep -n 'copy-sort' $P"
  check "part $p: no old partial name '<name>.mm-part' is left (I6)" \
    bash -c "! grep -En '<name>\.mm-part([^i]|\`)' $P"
  check "part $p: no bundle script is written (Minor M10)" \
    bash -c "! grep -Ei '(write|create)[^.]*bundle_size' $P"
  check "part $p: Part 6 is split into 6a and 6b in its prompt and in this script (I13)" \
    bash -c 'grep -q "6a" docs/plans/phase10-part6.md && grep -q "part6a" tools/check_phase10.sh && grep -q "part6b" tools/check_phase10.sh'
}

# Items of the second fix pass over the second review (docs/audits/2026-11-29-phase10-plan-review-2.md).
part1_second_pass() {
  local p=1 id R=docs/plans/phase10-plan-review-response.md
  local PL=docs/plans/phase10-plan.md P2=docs/plans/phase10-opus-part2.md P3=docs/plans/phase10-opus-part3.md
  local P4=docs/plans/phase10-opus-part4.md P6=docs/plans/phase10-part6.md
  check "part $p: second review section is in the response" grep -q '^## Second review' "$R"
  for id in N-B1 N-B2 N-I1 N-I2 N-I3 N-I4 N-I5 N-I6 N-I7 N-M1 N-M2 N-M3 N-M4 N-M5 N-M6; do
    check "part $p: second review response has a line for $id" grep -q "^- $id: " "$R"
  done
  check "part $p: start-up order is stated in the plan and word for word in Part 2 (N-I2)" \
    bash -c "grep -q 'activity.end_orphan_encoders()' $PL && grep -q 'activity.end_orphan_encoders()' $P2 && grep -q 'history.recover_interrupted()' $P2"
  check "part $p: claimed_by takes the asking job, in plan and Part 2 (N-I3)" \
    bash -c "grep -q 'claimed_by(path, asking_job_id)' $PL && grep -q 'claimed_by(path, asking_job_id)' $P2"
  check "part $p: lock order is stated in the plan and Part 2 (N-I5)" \
    bash -c "grep -q 'Lock order' $PL && grep -q 'Lock order' $P2"
  check "part $p: writer locks are keyed lr: and wr:, and Part 2 takes lock_keys (N-I4)" \
    bash -c "grep -q 'lock_keys' $PL && grep -q 'lock_keys' $P2 && grep -q 'lr:<library_root id>' $P2"
  check "part $p: each step carries a step_token in the plan, Part 2 and Part 4 (N-B1)" \
    bash -c "grep -q 'step_token' $PL && grep -q 'step_token' $P2 && grep -q 'step_token' $P4"
  check "part $p: inputs_token refuses the whole apply, per-file stale elsewhere (N-B1)" \
    bash -c "grep -q 'inputs_token' $PL && grep -q 'inputs_token' $P4 && grep -q 'stale' $PL"
  check "part $p: stale is an outcome word in the plan (N-B1)" grep -q '`unchecked`, `stale`' "$PL"
  check "part $p: compress .part goes through swap.discard_part (N-B2)" \
    bash -c "grep -q 'swap.discard_part' $PL && grep -q 'swap.discard_part' $P2"
  check "part $p: app temporary files go through discard_app_file (N-B2)" \
    bash -c "grep -q 'discard_app_file' $PL && grep -q 'discard_app_file' $P2 && grep -q 'discard_app_file' $P4"
  check "part $p: no temporary file is still removed through discard_partial (N-B2)" \
    bash -c "! grep -n 'removed through .discard_partial' $PL $P2 $P4"
  check "part $p: no whole-token 409 row for imports is left in the plan §12 (N-B1)" \
    bash -c "! grep -n 'Whole-token 409 for an import' $PL"
  check "part $p: compatibility keeps at-once answers at once (N-I1)" \
    grep -q 'answers 202 or `started` today' "$PL"
  check "part $p: Part 2 names the at-once routes (N-I1)" grep -q 'answers 202 or `started` today' "$P2"
  check "part $p: no 'original back first' order is left (N-I7)" \
    bash -c "! grep -n 'original back first' $PL $P4"
  check "part $p: no swap_in is written for the compress restore (N-I7)" \
    bash -c "! grep -n 'then a .swap_in. with the file' $PL $P4"
  check "part $p: no 'Readers: unlimited' is left (N-M4)" \
    bash -c "! grep -n 'unlimited' $PL $P2"
  check "part $p: no library_root_ids parameter is left in Part 2 (N-I4)" \
    bash -c "! grep -n 'library_root_ids' $P2"
  check "part $p: the pause-in-checking test is worded as the review asks (N-M2)" \
    bash -c "grep -q 'a Pause requested in .checking. returns 409' $PL && grep -q 'a Pause requested in .checking. returns 409' $P2"
  check "part $p: the kinds without a fixture have a registry test (N-M6)" \
    bash -c "grep -q 'test_registry_has_every_kind' $P2 && grep -q 'test_registry_has_every_kind' $PL"
  check "part $p: new Part 2 tests named for N-I2, N-I4 (test_start_up_order, test_paused_job_releases_locks)" \
    bash -c "grep -q 'test_start_up_order' $P2 && grep -q 'test_paused_job_releases_locks' $P2"
  check "part $p: Part 4 names the stale test (N-B1)" grep -q 'test_stale_step_refused_alone' "$P4"
  check "part $p: the checking note is in UI_SPEC v4 (Pause not offered during the check)" \
    grep -q 'Checking a compressed file' UI_SPEC.md
  check "part $p: Part 6 states the Pause times and the check rule" \
    bash -c "grep -q 'not offered during the check of a compressed file' $P6"
  check "part $p: plan §3.6 and Part 2 both take outcome on job items (Part 4 and Part 5 rely on it)" \
    bash -c "grep -q 'items?state=&outcome=' $PL && grep -q 'items?state=&outcome=' $P2"
}

# Part 2 (activity model, sizes, events, migration 0012): one pytest call, then one line per
# required test id read from its junit file (plan §11; prompt "Check lines").
PART2_TESTS="test_waiter_returns_when_shutdown_stops_a_gated_reader test_request_that_arrives_during_shutdown_does_not_wait_for_ever test_closing_the_client_ends_a_request_that_waits_for_a_scan test_accuracy_sequence_per_kind test_registry_has_every_kind test_pause_stop_per_writer_kind
test_pause_timing test_reload_and_restart test_queue_order_and_writer_exclusion test_stop_asks_preview_tokens
test_path_claims_refuse_writers test_compress_swap_is_one_locked_section test_pause_during_check_not_offered
test_pause_during_check_verdict_unchanged test_restart_pauses_compress_in_every_mode test_encoder_killed_before_recover
test_earlier_endpoints_keep_their_answers test_unfinished_jobs_are_kept test_paused_job_releases_locks test_start_up_order
test_seq_epoch_and_resync test_reconnect_repairs_picture test_scripted_series_equals_fresh_walk
test_behind_the_back_wrong_until_scan test_reads_list_no_directory test_only_sizes_writes_size_total
test_idle_threads_and_memory_return test_no_timer_while_idle test_0012_upgrade_and_downgrade
test_copy_sort_is_chunked_with_checkpoints_and_keeps_the_original
test_stop_during_copy_discards_the_partial_and_keeps_the_original test_restart_discards_a_partial_named_by_a_copy_row
test_duplicates_scan_answers_as_before_and_runs_as_a_job test_duplicates_scan_checkpoints_while_it_hashes
test_duplicates_removal_is_a_writer_job_that_goes_through_the_deleter
test_quarantine_clear_is_a_writer_job_that_clears_the_rows_due test_purge_checks_each_row_again_when_it_runs
test_maintenance_runs_as_a_job_and_keeps_unfinished_jobs test_nfo_run_is_a_writer_job_with_one_item_per_file
test_optimize_images_run_as_an_optimize_images_job test_dataset_refresh_runs_as_a_job_and_answers_as_before
test_speech_model_download_is_a_job_that_ends_with_the_download
test_processor_pass_is_an_identify_job_then_a_sort_auto_job
test_a_probe_is_a_job_only_when_it_runs_longer_than_the_threshold
test_rename_is_refused_while_another_running_job_claims_the_file
test_a_detection_pass_is_a_speech_job_with_a_checkpoint_per_file"
p2_run() {  # p2_run LETTER FILES...: one pytest call of part 2 (group a or b); prints its time
  local letter="$1"; shift
  local x="$WORK/part2$letter.junit.xml" t0 t1 rc
  t0=$(date +%s%N)
  timeout 175 uv run pytest -p no:cacheprovider -o addopts="" -q -W ignore --junitxml="$x" "$@" \
    >"$WORK/part2$letter.pytest.log" 2>&1
  rc=$?
  t1=$(date +%s%N)
  printf 'TIME  part 2%s: %d.%01d s for its pytest call (exit %s; limit 170 s)\n' "$letter" \
    $(( (t1 - t0) / 1000000000 )) $(( (t1 - t0) / 100000000 % 10 )) "$rc"
}
part2_report() {  # part2_report FULL: the junit files that exist; FULL=1 checks every name (both groups ran)
  local p=2 full="$1" xs=() x out
  for x in "$WORK/part2a.junit.xml" "$WORK/part2b.junit.xml"; do [ -s "$x" ] && xs+=("$x"); done
  if [ "${#xs[@]}" -eq 0 ]; then fail "part $p: pytest wrote no junit file (logs in $WORK)"; return; fi
  out="$(PART2_TESTS="$PART2_TESTS" uv run python - "$full" "$p" "${xs[@]}" <<'PYEOF'
import os, sys, xml.etree.ElementTree as ET
full, part, xml_paths = sys.argv[1], sys.argv[2], sys.argv[3:]
required = os.environ["PART2_TESTS"].split()
cases = {}
for tc in (t for x in xml_paths for t in ET.parse(x).iter("testcase")):
    base = tc.get("name", "").split("[")[0]
    cls = tc.get("classname", "")
    kind, msg = "pass", ""
    for child in tc:
        if child.tag in ("failure", "error"):
            kind, msg = "fail", (child.get("message") or child.text or "")
        elif child.tag == "skipped" and kind != "fail":
            kind, msg = "skip", child.get("message") or ""
    cases.setdefault((cls, base), []).append((kind, msg))
def match(k, name):
    # a required name is `test_name`, or `test_module:test_name` when the name is defined in several files (P3-M10)
    mod, _, base = name.rpartition(":")
    return k[1] == base and (not mod or mod in k[0].split("."))
def status_of(keys):
    rows = [r for k, rs in cases.items() for r in rs if any(match(k, n) for n in keys)]
    if not rows:
        return "missing", ""
    if any(k == "fail" for k, _ in rows):
        return "fail", next(m for k, m in rows if k == "fail")
    if all(k == "skip" for k, _ in rows):
        return "skip", next(m for k, m in rows if k == "skip")
    return "pass", ""
for name in required:
    st, msg = status_of({name})
    if st == "pass":
        print(f"PASS  part {part}: {name}")
    elif st == "skip":
        print(f"SKIP  part {part}: {name}: {msg or 'skipped by the test'}")
    elif st == "missing":
        if full == "1":  # one group only: the names of the other group are checked by the full part
            print(f"FAIL  part {part}: {name}: not run (no such test in the junit file)")
    else:
        print(f"FAIL  part {part}: {name}: " + " ".join(msg.split())[:300])
single = [(k, rs) for k, rs in cases.items() if k[0].startswith("tests.test_single_deleter")]
if single and all(k == "pass" for _c, rs in single for k, _m in rs):
    print(f"PASS  part {part}: tests/test_single_deleter.py ({sum(len(rs) for _c, rs in single)} tests)")
elif full == "1":
    print(f"FAIL  part {part}: tests/test_single_deleter.py: " + ("not run" if not single else "a test failed"))
for label, prefix, what in (
        ("tests/test_p10_review_part2.py", "tests.test_p10_review_part2", "the review's findings"),
        ("tests/test_p10_review_part2_x.py", "tests.test_p10_review_part2_x", "the cross-check's findings")):
    review = [(k, rs) for k, rs in cases.items() if k[0] == prefix]
    if review and all(k == "pass" for _c, rs in review for k, _m in rs):
        print(f"PASS  part {part}: {label} ({sum(len(rs) for _c, rs in review)} tests: {what})")
    elif full == "1":
        print(f"FAIL  part {part}: {label}: " + ("not run" if not review else "a test failed"))
PYEOF
)"
  printf '%s\n' "$out"
  PASSES=$((PASSES + $(printf '%s\n' "$out" | grep -c '^PASS')))
  FAILS=$((FAILS + $(printf '%s\n' "$out" | grep -c '^FAIL')))
  SKIPS=$((SKIPS + $(printf '%s\n' "$out" | grep -c '^SKIP')))
}
# Part 2: two pytest calls, groups a and b. `2` runs both and checks every name; `2a` or `2b` runs one group as its
# own command (timed) and checks the names that group ran.
part2() {
  p2_run a tests/test_p10_activity.py tests/test_p10_events.py tests/test_p10_sizes.py \
    tests/test_p10_migration.py tests/test_p10_compress.py tests/test_p10_review_part2.py \
    tests/test_single_deleter.py
  p2_run b tests/test_p10_kinds.py tests/test_p10_footprint.py tests/test_p10_review_part2_x.py \
    tests/test_p10_shutdown_wait.py
  part2_report 1
}
PART3_TESTS="test_0013_upgrade_and_downgrade test_case_insensitive_clash_refused_but_self_allowed
test_case_only_rename_killed_between_steps_is_finished test_case_only_rename_two_steps
test_compress_duplicates_delete_act_on_exactly_selection test_compress_facts_join_by_path
test_compress_swap_writes_orig_identity_and_swap_in_identity test_copy_row_uid_adopted_by_scan
test_download_headers_attachment_and_filename_star test_empty_folders_removed test_file_and_folder_rename
test_files_folder_mixed_and_whole_view_go_to_quarantine test_folder_rename_kill_recovers_rows_and_locks
test_folder_rename_locked_inside_refused test_folder_rename_revert_puts_it_back
test_folder_rename_without_renameat2_refused test_forbidden_names_refused test_history_revert_puts_it_back
test_images_only_in_compress_views test_journal_row_before_rename test_journaled_before_move test_kept_words
test_list_pagination_and_filters test_lock_added_between_preview_and_apply_refuses
test_lock_follows_file_through_scan_merge test_lock_option_locks test_locked_file_and_locked_folder_untouched
test_locked_items_refused test_migration_backfill_and_downgrade_with_routing_folders
test_moved_outside_app_is_merged_after_scan test_nested_duplicate_and_cross_category_refused_with_names
test_new_episode_goes_to_second_tv_folder test_new_title_goes_to_new_titles_folder
test_non_http_value_never_returned test_nothing_overwritten test_ordering_and_each_filter_on_scale_fixture
test_path_outside_roots_refused test_pattern_rename_on_selection_and_folder_only_identified_unlocked
test_prefs_round_trip test_p10_rename:test_preview_mode_changes_nothing test_p10_delete:test_preview_mode_changes_nothing
test_preview_token_applies_exactly_previewed_operations
test_quarantined_or_deleted_identity_never_merged test_range_gives_206 test_remove_folder_refused_while_job_runs
test_same_inode_reuse_is_not_a_merge test_scan_moved_file_keeps_row_uid_and_lock
test_sidecar_and_purge_rows_carry_their_own_uid test_sidecar_has_own_uid_and_parent_uid
test_sidecar_uid_not_video_uid_in_chain test_sidecars_follow test_sort_rename_and_folder_rename_write_identity
test_source_url_builders test_tidy_never_moves_between_tv_folders test_two_identical_files_one_missing_not_carried
test_two_movies_and_two_tv_folders_round_trip test_unknown_id_404 test_unlock_then_handled_again
test_unrecorded_files_listed_read_only test_view_query_with_filters_and_exceptions_equals_listing
test_works_with_deletions_allowed_off"
p3_run() {  # p3_run LETTER FILES...: one pytest call of part 3 (group a, b or c); prints its time
  local letter="$1"; shift
  local x="$WORK/part3$letter.junit.xml" t0 t1 rc
  t0=$(date +%s%N)
  timeout 175 uv run pytest -p no:cacheprovider -o addopts="" -q -W ignore --junitxml="$x" "$@" \
    >"$WORK/part3$letter.pytest.log" 2>&1
  rc=$?
  t1=$(date +%s%N)
  printf 'TIME  part 3%s: %d.%01d s for its pytest call (exit %s; limit 170 s)\n' "$letter" \
    $(( (t1 - t0) / 1000000000 )) $(( (t1 - t0) / 100000000 % 10 )) "$rc"
}
part3_report() {  # part3_report FULL: the junit files that exist; FULL=1 checks every name (all groups ran)
  local p=3 full="$1" xs=() x out
  for x in "$WORK/part3a.junit.xml" "$WORK/part3b.junit.xml" "$WORK/part3c.junit.xml"; do [ -s "$x" ] && xs+=("$x"); done
  if [ "${#xs[@]}" -eq 0 ]; then fail "part $p: pytest wrote no junit file (logs in $WORK)"; return; fi
  out="$(PART3_TESTS="$PART3_TESTS" uv run python - "$full" "$p" "${xs[@]}" <<'PYEOF'
import os, sys, xml.etree.ElementTree as ET
full, part, xmls = sys.argv[1], sys.argv[2], sys.argv[3:]
required = os.environ["PART3_TESTS"].split()
cases = {}
for xml_path in xmls:
    for tc in ET.parse(xml_path).iter("testcase"):
        base = tc.get("name", "").split("[")[0]
        cls = tc.get("classname", "")
        kind, msg = "pass", ""
        for child in tc:
            if child.tag in ("failure", "error"):
                kind, msg = "fail", (child.get("message") or child.text or "")
            elif child.tag == "skipped" and kind != "fail":
                kind, msg = "skip", child.get("message") or ""
        cases.setdefault((cls, base), []).append((kind, msg))
def match(k, name):
    # a required name is `test_name`, or `test_module:test_name` when the name is defined in several files (P3-M10)
    mod, _, base = name.rpartition(":")
    return k[1] == base and (not mod or mod in k[0].split("."))
def status_of(name):
    rows = [r for k, rs in cases.items() for r in rs if match(k, name)]
    if not rows:
        return "missing", ""
    if any(k == "fail" for k, _ in rows):
        return "fail", next(m for k, m in rows if k == "fail")
    if all(k == "skip" for k, _ in rows):
        return "skip", next(m for k, m in rows if k == "skip")
    return "pass", ""
for name in required:
    st, msg = status_of(name)
    if st == "pass":
        print(f"PASS  part {part}: {name}")
    elif st == "skip":
        print(f"SKIP  part {part}: {name}: {msg or 'skipped by the test'}")
    elif st == "missing":
        if full == "1":  # one group only: the names of the other groups are checked by the full part
            print(f"FAIL  part {part}: {name}: not run (no such test in the junit file)")
    else:
        print(f"FAIL  part {part}: {name}: " + " ".join(msg.split())[:300])
for label, prefix in (("tests/test_p10_review_part3.py", "tests.test_p10_review_part3"),
                      ("tests/test_p10_activity.py", "tests.test_p10_activity"),
                      ("tests/test_p10_sizes.py", "tests.test_p10_sizes"),
                      ("tests/test_single_deleter.py", "tests.test_single_deleter")):
    rows = [(k, rs) for k, rs in cases.items() if k[0].startswith(prefix)]
    n = sum(len(rs) for _c, rs in rows)
    if rows and all(k == "pass" for _c, rs in rows for k, _m in rs):
        print(f"PASS  part {part}: {label} ({n} tests)")
    elif full == "1":
        print(f"FAIL  part {part}: {label}: " + ("not run" if not rows else "a test failed"))
PYEOF
)"
  printf '%s\n' "$out"
  PASSES=$((PASSES + $(printf '%s\n' "$out" | grep -c '^PASS')))
  FAILS=$((FAILS + $(printf '%s\n' "$out" | grep -c '^FAIL')))
  SKIPS=$((SKIPS + $(printf '%s\n' "$out" | grep -c '^SKIP')))
}
# Part 3: three pytest calls, groups a, b and c. `3` runs all three and checks every name; `3a`, `3b`, `3c` run one
# group as its own command (timed) and check the names that group ran.
P3_G1="tests/test_p10_folders.py tests/test_p10_lock.py tests/test_p10_identity.py tests/test_p10_rename.py tests/test_p10_delete.py tests/test_p10_quarantine.py tests/test_p10_selection.py tests/test_p10_listapi.py tests/test_p10_groups.py tests/test_p10_download_links.py tests/test_p10_migration.py tests/test_p10_review_part3.py tests/test_p10_fixb_part3.py"
part3() {
  p3_run a $P3_G1
  p3_run b tests/test_p10_activity.py tests/test_p10_sizes.py
  p3_run c tests/test_single_deleter.py
  part3_report 1
}
# Part 4 (docs/plans/phase10-opus-part4.md, "Check lines"): one pytest call per group, one junit file
# each; every required test id is matched by name in the junit files of the groups.
P4_NAMES="test_0014_upgrade_and_downgrade test_apply_after_upload_expired_404 test_chain_stops_when_src_is_not_expected_place test_chain_through_compress_swap_and_skipped_ops test_compress_folder_renamed_then_purge_waits_for_proof test_compress_folder_renamed_then_restore_original_goes_to_new_folder test_compress_middle_edit_with_same_fingerprint_keeps_original test_compress_renamed_then_restore_original_never_neither test_compressed_original_listed_and_restored_by_phase9_rules test_compressed_since_backup_recognised_through_journal test_copy_rows_never_in_source_chain test_deleted_outside_app_says_cannot_find test_export_changes_nothing_and_holds_no_secret test_fingerprint_computed_at_most_once_per_file test_folder_renamed_in_between_and_sidecars test_identical_files_one_missing_lists_both_and_moves_nothing test_import_is_one_change_and_revert_restores_all test_import_twice_reports_already_and_changes_nothing test_kill_at_each_step_recovers test_kill_between_journal_and_move_during_apply_recovers test_kind_sets_after_part4 test_locked_refused_and_stale_when_locked_or_moved test_moved_outside_app_needs_scan_then_restores test_moved_to_new_inode_found_by_fingerprint test_movedir_followed_by_prefix_and_not_superseded test_not_found_and_not_in_backup_untouched test_occupied_place_refused_then_renamed_works test_plan_changes_nothing_and_outcomes_are_exact test_plan_of_scale_fixture_lists_no_directory test_prefix_test_escapes_underscore test_quarantine_copy_changed_refused_no_confirm test_quarantine_occupied_refused_then_renamed_works test_quarantine_reported_and_stays test_quarantine_restore_after_folder_rename_goes_to_new_folder test_quarantine_restore_byte_identical_with_sidecars test_quarantine_restore_is_not_revertible test_quarantine_restore_outside_window test_quarantine_restore_to_other_folder test_replan_then_apply_uses_new_token test_restore_original_after_extension_change_chain_restarts test_restore_original_not_in_window_and_not_revertible test_restored_duplicate_reopens_group test_revert_newer_then_older_follows_reversal test_round_trip_rename_resort_folder_pattern_outside_move test_rules_only_import_is_not_marked_reverted_at_once test_rules_ticked_equal_backup_unticked_changes_nothing test_scan_keeps_match_and_lock_after_outside_move test_setting_revert_refused_after_user_change test_sort_rename_resort_pattern_each_intermediate_restore test_stale_step_refused_alone test_stop_halfway_then_second_import_finishes test_superseded_steps_and_revert_of_restore test_target_occupied_refused_others_placed test_token_stale_lock_refused_restore_of_restore test_truncated_wrong_version_oversized_absolute_dotdot_refused_whole test_tv_folder_not_configured_asks_then_places_or_leaves_out test_two_places_two_copies_placed_three_copies_two_places_user_picks test_walk_case_only_rename test_walk_compress_swap_then_folder_rename test_walk_compressed_after_original_purged test_walk_delete_then_quarantine_restore test_walk_hardlink_and_copy_sort test_walk_hardlink_undo_revert_then_restore test_walk_plain_sort_restores_in_one_move test_walk_sort_rename_resort_pattern test_walk_sorted_video_with_sidecar test_walk_undo_revert_then_restore test_window_and_legacy_rows"
# Part 4 runs seven groups, one pytest call each (each call must stay under 170 s on Jalon's PC). `4` runs them all
# and checks every required name. `4a` ... `4g` run one group as its own command and check the names that group ran;
# each prints its time. The labels of the groups:
P4_GROUP_LABELS="a|group 1 test_p10_follow.py b|group 2 test_p10_backup.py and test_p10_history_jobs.py c|group 3 lock, identity, migration, fix G, reviews 5 to 7, fix H and I d|group 4 activity, sizes e|group 5 overlap node ids f|group 6 test_single_deleter.py g|group 7 test_p10_locks_everywhere.py"
p4_group() {  # p4_group LETTER: one pytest call for one group; writes WORK/part4LETTER.junit.xml and prints its time
  local p=4 letter="$1" x t0 t1 rc files
  local PYTEST="uv run pytest -p no:cacheprovider -o addopts= -q -W ignore"
  local G5="tests/test_history.py::test_overlap_blocks_the_older_change_and_revert_both_works tests/test_compress_history.py::test_overlap_sort_then_compress tests/test_compress_history.py::test_compress_change_is_blocked_by_a_newer_sort_of_the_new_file tests/test_phase8_review.py::test_old_undo_endpoints_refuse_too_old_backfilled_and_overlapping"
  case "$letter" in
    a) files="tests/test_p10_follow.py tests/test_p10_review_part4.py tests/test_p10_review_part4_2.py tests/test_p10_review_part4_3.py tests/test_p10_review_part4_4.py" ;;
    b) files="tests/test_p10_backup.py tests/test_p10_history_jobs.py" ;;
    c) files="tests/test_p10_lock.py tests/test_p10_identity.py tests/test_p10_migration.py tests/test_p10_fix_g.py tests/test_p10_review_part4_5.py tests/test_p10_review_part4_6.py tests/test_p10_fix_h.py tests/test_p10_review_part4_7.py tests/test_p10_fix_i.py" ;;
    d) files="tests/test_p10_activity.py tests/test_p10_sizes.py" ;;
    e) files="$G5" ;;
    f) files="tests/test_single_deleter.py" ;;
    g) files="tests/test_p10_locks_everywhere.py" ;;
  esac
  x="$WORK/part4$letter.junit.xml"
  t0=$(date +%s%N)
  timeout 175 $PYTEST --junitxml="$x" $files >"$WORK/part4$letter.log" 2>&1
  rc=$?
  t1=$(date +%s%N)
  printf 'TIME  part %s%s: %d.%01d s for its pytest call (exit %s; limit 170 s)\n' "$p" "$letter" \
    $(( (t1 - t0) / 1000000000 )) $(( (t1 - t0) / 100000000 % 10 )) "$rc"
  [ -s "$x" ] || fail "part $p: pytest wrote no junit file for group $letter (log: $WORK/part4$letter.log)"
}
p4_report() {  # p4_report FULL LETTERS...: reads the junit files of the groups that ran; FULL=1 checks every name
  local p=4 full="$1"; shift
  local xs=() letters=("$@") l out
  for l in "${letters[@]}"; do [ -s "$WORK/part4$l.junit.xml" ] && xs+=("$WORK/part4$l.junit.xml"); done
  [ "${#xs[@]}" -gt 0 ] || return 0
  out="$(P4_NAMES="$P4_NAMES" P4_GROUP_LABELS="$P4_GROUP_LABELS" uv run python - "$full" "$p" "${letters[*]}" "${xs[@]}" <<'PYEOF'
import os, sys, xml.etree.ElementTree as ET
full, part, letters, xmls = sys.argv[1], sys.argv[2], sys.argv[3].split(), sys.argv[4:]
import re
label_of = dict(item.split("|", 1) for item in re.split(r" (?=[a-g]\|)", os.environ["P4_GROUP_LABELS"]))
required = os.environ["P4_NAMES"].split()
groups = {}
for letter, xml_path in zip(letters, xmls):
    for tc in ET.parse(xml_path).iter("testcase"):
        base = tc.get("name", "").split("[")[0]
        kind, msg = "pass", ""
        for child in tc:
            if child.tag in ("failure", "error"):
                kind, msg = "fail", (child.get("message") or child.text or "")
            elif child.tag == "skipped" and kind != "fail":
                kind, msg = "skip", child.get("message") or ""
        groups.setdefault(base, []).append((kind, msg, letter))
for name in required:
    rows = groups.get(name, [])
    if not rows:
        if full == "1":
            print(f"FAIL  part {part}: {name}: not run (no such test in the junit files)")
        continue  # one group only: the names of the other groups are checked by `4`
    if any(k == "fail" for k, _m, _l in rows):
        m = next(m for k, m, _l in rows if k == "fail")
        print(f"FAIL  part {part}: {name}: " + " ".join(m.split())[:300])
    elif all(k == "skip" for k, _m, _l in rows):
        m = next(m for k, m, _l in rows if k == "skip")
        print(f"SKIP  part {part}: {name}: {m or 'skipped by the test'}")
    else:
        print(f"PASS  part {part}: {name}")
for letter in letters:
    label = label_of[letter]
    cases = [(k, m) for rs in groups.values() for k, m, l in rs if l == letter]
    if not cases:
        print(f"FAIL  part {part}: {label}: not run")
    elif all(k == "pass" for k, _m in cases):
        print(f"PASS  part {part}: {label} ({len(cases)} tests)")
    else:
        bad = [m for k, m in cases if k != "pass"]
        print(f"FAIL  part {part}: {label}: " + " ".join(str(bad[0]).split())[:200])
PYEOF
)"
  printf '%s\n' "$out"
  PASSES=$((PASSES + $(printf '%s\n' "$out" | grep -c '^PASS')))
  FAILS=$((FAILS + $(printf '%s\n' "$out" | grep -c '^FAIL')))
  SKIPS=$((SKIPS + $(printf '%s\n' "$out" | grep -c '^SKIP')))
}
# Part 4, item h: review 8's reproductions run alone. Five are strict xfails for findings open on purpose (recorded
# under Open questions in session-notes; only Blockers hold the phase), so this file is the one stated exception to
# "an xfail is not a pass": it passes only with exactly 5 passed and 5 xfailed. Counts come from the junit file.
p4_review8() {
  local p=4 x="$WORK/part4h.junit.xml" t0 t1 rc out line
  t0=$(date +%s%N)
  timeout 175 uv run pytest -p no:cacheprovider -o addopts= -q -W ignore --junitxml="$x" tests/test_p10_review_part4_8.py \
    >"$WORK/part4h.log" 2>&1
  rc=$?
  t1=$(date +%s%N)
  printf 'TIME  part 4h: %d.%01d s for its pytest call (exit %s; limit 170 s)\n' \
    $(( (t1 - t0) / 1000000000 )) $(( (t1 - t0) / 100000000 % 10 )) "$rc"
  if [ ! -s "$x" ]; then fail "part $p: tests/test_p10_review_part4_8.py: pytest wrote no junit file (log: $WORK/part4h.log)"; return; fi
  out="$(uv run python - "$x" "$ROOT/tests/test_p10_review_part4_8.py" <<'PYEOF'
import re, sys, xml.etree.ElementTree as ET
xml_path, src_path = sys.argv[1], sys.argv[2]
name = "tests/test_p10_review_part4_8.py"
counts = {"passed": 0, "xfailed": 0, "failed": 0, "xpassed": 0, "skipped": 0}
for tc in ET.parse(xml_path).iter("testcase"):
    kind = "passed"
    for child in tc:
        if child.tag in ("failure", "error"):
            kind = "failed"
        elif child.tag == "skipped" and kind == "passed":
            kind = "xfailed" if child.get("type") == "pytest.xfail" else "skipped"
    counts[kind] += 1
# the finding ids, from the reason= strings of the strict xfail marks in the file
ids = sorted(set(re.findall(r'xfail\(.*?reason="(R\d+-[A-Z]\d+)\b', open(src_path, encoding="utf-8").read(), re.S)))
ok = counts["passed"] == 5 and counts["xfailed"] == 5 and counts["failed"] == 0 and counts["xpassed"] == 0 and counts["skipped"] == 0
if ok and ids:
    print(f"PASS  part 4: {name} ({counts['passed']} passed; {counts['xfailed']} open findings kept as expected failures: {', '.join(ids)}, see session-notes Open questions)")
else:
    print(f"FAIL  part 4: {name}: counts {counts}, expected 5 passed and 5 xfailed, nothing else (ids {ids or 'none'})")
PYEOF
)"
  case "$out" in
    PASS*) pass "${out#PASS  }" ;;
    *) fail "${out#FAIL  }"; tail -n 5 "$WORK/part4h.log" | sed 's/^/        /' ;;
  esac
}
part4() {  # all seven groups, then the report that checks every required name, then review 8 alone
  local g
  for g in a b c d e f g; do p4_group "$g"; done
  p4_report 1 a b c d e f g
  p4_review8
}
part5() {
  local p=5 log="$WORK/part5_typecheck.log" blog="$WORK/part5_build.log" tlog="$WORK/part5_static.log"
  (cd frontend && timeout 120 npm run typecheck >"$log" 2>&1)
  if [ $? -eq 0 ]; then pass "part $p: npm run typecheck is clean"; else fail "part $p: npm run typecheck"; tail -n 5 "$log" | sed 's/^/        /'; fi
  (cd frontend && timeout 150 npm run build >"$blog" 2>&1)
  if [ $? -eq 0 ]; then pass "part $p: npm run build is clean"; else fail "part $p: npm run build"; tail -n 5 "$blog" | sed 's/^/        /'; fi
  # the bundle measurement of check_phase9.sh item 20, copied (entry chunk gzipped, at most 300 KB)
  if [ -f frontend/dist/index.html ]; then
    local js_kb
    js_kb="$(uv run python - "$ROOT/frontend/dist" <<'PY'
import gzip, pathlib, re, sys
dist = pathlib.Path(sys.argv[1])
html = (dist / "index.html").read_text()
srcs = set(re.findall(r'<script[^>]+type="module"[^>]+src="([^"]+\.js)"', html))
srcs |= set(re.findall(r'<link[^>]+rel="modulepreload"[^>]+href="([^"]+\.js)"', html))
print(round(sum(len(gzip.compress((dist / s.lstrip("/")).read_bytes(), 9)) for s in srcs) / 1024, 1))
PY
)"
    if uv run python -c "import sys; sys.exit(0 if float('${js_kb:-9999}') <= 300 else 1)"; then
      pass "part $p: first-load JS ${js_kb} KB gzipped (≤ 300 KB)"
    else
      fail "part $p: first-load JS ${js_kb:-?} KB gzipped (≤ 300 KB)"
    fi
  else
    fail "part $p: first-load JS: frontend/dist is not built"
  fi
  timeout 170 uv run pytest -p no:cacheprovider -o addopts= -q -W ignore tests/test_p10_ui_static.py tests/test_p10_ui_static_history_settings.py >"$tlog" 2>&1
  if [ $? -eq 0 ]; then pass "part $p: tests/test_p10_ui_static.py and tests/test_p10_ui_static_history_settings.py ($(tail -n 1 "$tlog" | sed 's/ in .*//'))"; else fail "part $p: tests/test_p10_ui_static.py and tests/test_p10_ui_static_history_settings.py"; tail -n 8 "$tlog" | sed 's/^/        /'; fi
  timeout 170 uv run pytest -p no:cacheprovider -o addopts= -q -W ignore tests/test_p10_listapi.py tests/test_p10_fixb_part3.py >"$WORK/part5_earlier.log" 2>&1
  if [ $? -eq 0 ]; then pass "part $p: earlier listing tests still pass (tests/test_p10_listapi.py, tests/test_p10_fixb_part3.py)"; else fail "part $p: earlier listing tests"; tail -n 8 "$WORK/part5_earlier.log" | sed 's/^/        /'; fi
  timeout 170 uv run pytest -p no:cacheprovider -o addopts= -q -W ignore tests/test_p10_scan_async.py >"$WORK/part5_scan.log" 2>&1
  if [ $? -eq 0 ]; then pass "part $p: POST /items/scan answers at once with the job, 202 (tests/test_p10_scan_async.py)"; else fail "part $p: POST /items/scan answers at once"; tail -n 8 "$WORK/part5_scan.log" | sed 's/^/        /'; fi
}
# Part 6a: the browser checklist of the Files screen (tools/ui_files.cjs), in three groups so each
# stays under 170 s: 6a1 = items 1, 2, 4, 8, 10, 13; 6a2 = items 3, 11, 12; 6a3 = items 7, 9 and 2.4 to 2.6;
# 6a4 = items 5, 6, 14.
# Each group gets its own fixture library (tools/ui_files_prep.py, generated files only, under $WORK)
# and its own server with the metadata stub (tests/fake_metadata_server.py), as check_phase8.sh does.
# Without Playwright or Chromium the checklist prints one SKIP line with the reason.
part6a_group() {
  local g="$1" p="6a$1" dir="$WORK/ui6a_$1" PY="$ROOT/.venv/bin/python" stub_port BASE PORT data stub stub_pid server_pid rc
  mkdir -p "$dir"; data="$dir/data"; mkdir -p "$data"
  stub_port="$dir/stub.port"
  timeout -k 5 400 "$PY" tests/fake_metadata_server.py "$stub_port" >"$dir/stub.log" 2>&1 &
  stub_pid=$!
  for _ in $(seq 1 40); do [ -s "$stub_port" ] && break; sleep 0.25; done
  stub="http://127.0.0.1:$(cat "$stub_port" 2>/dev/null)"
  PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
  BASE="http://127.0.0.1:$PORT"
  env -u MEDIAMASTER_LIVE -u TMDB_API_KEY MEDIAMASTER_CONFIG_DIR="$dir/config" MEDIAMASTER_DATA_DIR="$dir/appdata" MEDIAMASTER_BROWSE_ROOTS="$data" \
    MEDIAMASTER_DATASETS_AUTO=false MEDIAMASTER_WATCH_ENABLED=false MEDIAMASTER_COMPRESS_PROBE_AT_START=true \
    MEDIAMASTER_TMDB_API_KEY=check-key MEDIAMASTER_TMDB_BASE_URL="$stub/tmdb/3" MEDIAMASTER_TVMAZE_BASE_URL="$stub/tvmaze" \
    MEDIAMASTER_PORT="$PORT" MEDIAMASTER_HOST=127.0.0.1 MEDIAMASTER_FRONTEND_DIR="$ROOT/frontend/dist" \
    timeout -k 5 420 "$ROOT/.venv/bin/mediamaster" >"$dir/server.log" 2>&1 &
  server_pid=$!
  local up=1
  for _ in $(seq 1 80); do
    if curl -fsS -o /dev/null "$BASE/api/v1/health" 2>/dev/null; then up=0; break; fi
    sleep 0.25
  done
  if [ $up -ne 0 ]; then
    fail "$p: the live server did not start (see $dir/server.log)"; tail -n 6 "$dir/server.log" | sed 's/^/        /'
  elif ! timeout -k 5 170 "$PY" tools/ui_files_prep.py "$BASE" "$data" >"$dir/prep.log" 2>&1; then
    local why; why="$(tail -n 1 "$dir/prep.log")"
    skip "$p: the fixture library could not be made (needs ffmpeg with the fixture encoders): $why"
  else
    (cd "$ROOT" && MM_FIXTURE_DIR="$data" MM_FAIL_SHOTS="${MM_FAIL_SHOTS_DIR:-$dir}" timeout -k 5 170 node tools/ui_files.cjs "$BASE" admin "correct horse" "$g" >"$dir/ui.log" 2>&1)
    rc=$?
    grep -E '^(PASS|FAIL|SKIP)' "$dir/ui.log" | sed 's/^/  /' || true
    if [ $rc -eq 3 ]; then
      skip "$p: the browser checklist cannot run here: $(grep -m1 '^SKIP' "$dir/ui.log" | sed 's/^SKIP  ui-files: //')"
    else
      PASSES=$((PASSES + $(grep -c '^PASS' "$dir/ui.log")))
      FAILS=$((FAILS + $(grep -c '^FAIL' "$dir/ui.log")))
      if [ $rc -ne 0 ] && [ "$(grep -c '^FAIL' "$dir/ui.log")" -eq 0 ]; then fail "$p: the checklist exited $rc: $(tail -n 2 "$dir/ui.log" | tr '\n' ' ')"; fi
      if [ $rc -eq 124 ]; then fail "$p: the group ran over its 170 s limit"; fi
    fi
  fi
  kill "$server_pid" "$stub_pid" 2>/dev/null; wait "$server_pid" "$stub_pid" 2>/dev/null
}
part6a1() { part6a_group a; }
part6a2() { part6a_group b; }
part6a3() { part6a_group c; }
part6a4() { part6a_group d; }
part6a() { part6a1; part6a2; part6a3; part6a4; }
# part 6b: the three browser checklists on the new navigation, each run alone under its own
# time limit (under 180 s). A checklist item may FAIL only when it is a recorded loss: the
# FAIL id must be listed in docs/audits/2026-11-30-phase10-ui-losses.md as `ID`, so the fix
# pass finds it. The item counts are the counts before and after the rewrite (20, 42, 30).
part6b() {
  local p="6b" AUDIT="docs/audits/2026-11-30-phase10-ui-losses.md"
  local RUN_ITEMS RUN_IDS
  # ui_run LABEL LOGNAME TIMEOUT COMMAND... : sets RUN_ITEMS (item lines) and RUN_IDS (FAIL ids)
  ui_run() {
    local label="$1" name="$2" tmo="$3" rc log="$WORK/p6b_$2.log"; shift 3
    timeout -k 5 "$tmo" "$@" >"$log" 2>&1; rc=$?
    RUN_ITEMS="$(grep -cE '^(PASS|FAIL) +([0-9]+\. )?ui [0-9]+\.[0-9]+' "$log")"
    RUN_IDS="$(sed -n -E 's/^FAIL +([0-9]+\. )?ui ([0-9]+\.[0-9]+[a-z]?).*/\2/p' "$log")"
    if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "part $p: $label timed out after $tmo s"; tail -n 3 "$log" | sed 's/^/        /'; return 1; fi
    if [ "$RUN_ITEMS" = "0" ] && grep -q '^SKIP' "$log"; then skip "part $p: $label: $(grep -m1 '^SKIP' "$log" | cut -c7-140)"; return 2; fi
    return 0
  }
  # finish LABEL WANT GOT IDS [allow]: the count must be WANT. With allow (Phase 9 only, until the compress
  # run removes it), every FAIL id must be a recorded loss; without it (Phase 6 and Phase 8) no item may fail.
  finish() {
    local label="$1" want="$2" got="$3" ids="$4" allow="${5:-no}" missing="" id
    for id in $ids; do grep -qF "\`$id\`" "$AUDIT" 2>/dev/null || missing="$missing $id"; done
    if [ "$got" != "$want" ]; then fail "part $p: $label ran $got items, expected $want"
    elif [ "$allow" != "yes" ] && [ -n "$ids" ]; then fail "part $p: $label: failing items:$ids"
    elif [ -n "$missing" ]; then fail "part $p: $label: failing items not recorded in $AUDIT:$missing"
    else pass "part $p: $label: $got items run, $(echo $ids | wc -w) failing, each one a recorded loss ($AUDIT)"; fi
  }
  # Phase 6: two parts, each its own run (CHECK6_UI_PART), 42 items in all
  local n6=0 ids6="" r
  ui_run "Phase 6 checklist, main part" p6main 600 env CHECK6_UI_ONLY=1 CHECK6_UI_PART=main bash tools/check_phase6.sh; r=$?
  if [ $r -eq 0 ]; then n6=$((n6 + RUN_ITEMS)); ids6="$ids6 $RUN_IDS"; fi
  ui_run "Phase 6 checklist, layout part" p6polish 600 env CHECK6_UI_ONLY=1 CHECK6_UI_PART=polish bash tools/check_phase6.sh; r=$?
  if [ $r -eq 0 ]; then n6=$((n6 + RUN_ITEMS)); ids6="$ids6 $RUN_IDS"; fi
  [ $n6 -gt 0 ] && finish "Phase 6 checklist (ui_acceptance.cjs)" 42 "$n6" "$ids6" no
  # Phase 8: History checklist, 20 items
  ui_run "Phase 8 checklist" p8 600 env CHECK8_UI_ONLY=1 bash tools/check_phase8.sh; r=$?
  [ $r -eq 0 ] && finish "Phase 8 checklist (ui_history.cjs)" 20 "$RUN_ITEMS" "$RUN_IDS" no
  # Phase 9: Compress checklist, 30 items, three halves (CHECK9_UI_PART a, b, c), each its own run
  local n9=0 ids9="" h
  for h in a b c; do
    ui_run "Phase 9 checklist, part $h" "p9$h" 178 env CHECK9_PART=3 CHECK9_UI_PART=$h bash tools/check_phase9.sh; r=$?
    if [ $r -eq 0 ]; then n9=$((n9 + RUN_ITEMS)); ids9="$ids9 $RUN_IDS"; fi
  done
  # Phase 9 keeps its recorded-loss allowance until the compress run (which owns these checks) removes it:
  # the orchestrator tightens this to "no" after the merge, as for Phase 6 and 8.
  [ $n9 -gt 0 ] && finish "Phase 9 checklist (ui_compress.cjs)" 30 "$n9" "$ids9" yes
}

run() {
  case "$1" in
    1) part1 ;; 2) part2 ;; 3) part3 ;; 4) part4 ;;
    2a|2b) p2_one="${1#2}"; p2_files=(); [ "$p2_one" = a ] && p2_files=(tests/test_p10_activity.py tests/test_p10_events.py tests/test_p10_sizes.py tests/test_p10_migration.py tests/test_p10_compress.py tests/test_p10_review_part2.py tests/test_single_deleter.py) || p2_files=(tests/test_p10_kinds.py tests/test_p10_footprint.py tests/test_p10_review_part2_x.py tests/test_p10_shutdown_wait.py); p2_run "$p2_one" "${p2_files[@]}"; part2_report 0 ;;
    3a|3b|3c) p3_one="${1#3}"; case "$p3_one" in a) p3_files=($P3_G1) ;; b) p3_files=(tests/test_p10_activity.py tests/test_p10_sizes.py) ;; c) p3_files=(tests/test_single_deleter.py) ;; esac; p3_run "$p3_one" "${p3_files[@]}"; part3_report 0 ;;
    4a|4b|4c|4d|4e|4f|4g) p4_group "${1#4}"; p4_report 0 "${1#4}" ;; 4h) p4_review8 ;; 5) part5 ;; 6a) part6a ;; 6a1) part6a1 ;; 6a2) part6a2 ;; 6a3) part6a3 ;; 6a4) part6a4 ;; 6b) part6b ;;
    all) part1; part2; part3; part4; part5; part6a; part6b ;;
    *) echo "usage: $0 [1 2 2a 2b 3 3a 3b 3c 4 4a 4b 4c 4d 4e 4f 4g 4h 5 6a 6a1 6a2 6a3 6a4 6b]" >&2; exit 2 ;;
  esac
}

run "$PART"
printf 'SUMMARY: %d passed, %d failed, %d skipped in %d s (part %s)\n' \
  "$PASSES" "$FAILS" "$SKIPS" "$((SECONDS - T0))" "$PART"
[ "$FAILS" -eq 0 ]
