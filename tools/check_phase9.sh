#!/usr/bin/env bash
# Phase 9 check (docs/plans/phase9-plan.md §8, COMPRESS_PROMPT.md §8): Compress video
# (audio and subtitles untouched) and Optimize images (lossless). Every job is verified
# (layout, chapters, frames and their timing, picture format, stream hashes, saving, and a
# measured SSIM / PSNR check: Jalon's request of 2026-11-29T17:35Z) before the swap; the
# original waits in quarantine and History restores it byte for byte; preview mode changes
# nothing; a killed ffmpeg, a restart and a crash mid-swap lose nothing; the single deleter
# holds; compress changes never push a sort out of the revert window; retention and Purge
# now; migration 0010; the 4.4-safe command forms; the live flow over HTTP; the footprint.
#
# Self-contained, rerunnable on Linux, offline (HTTP(S)_PROXY points at a closed local port).
# Generated fixtures only (ffmpeg lavfi, Pillow) in a mktemp folder. One PASS / FAIL / SKIP
# line per item and a final SUMMARY line with the seconds per part. Items that cannot run here
# (AV1 without an AV1 encoder, VMAF without libvmaf, WebM without libvpx, the browser
# checklist without a browser) print SKIP with the reason, never PASS.
# CHECK9_PART=1 runs the pytest part, CHECK9_PART=2 the live part; unset runs both.
# Needs: uv, Node 22 + npm, ffmpeg + ffprobe (libx265, streamhash).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/mediamaster-check9.XXXXXX")"
PY="$ROOT/.venv/bin/python"
PART="${CHECK9_PART:-all}"
PASSES=0; FAILS=0; SKIPS=0; T0=$SECONDS; T1=0; T2=0; T3=0
SERVER_PID=""
pass() { printf 'PASS  %s\n' "$1"; PASSES=$((PASSES + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAILS=$((FAILS + 1)); }
skip() { printf 'SKIP  %s\n' "$1"; SKIPS=$((SKIPS + 1)); }
check() { if [ "$2" = "0" ]; then pass "$1"; else fail "$1"; fi; }
cleanup() {
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null && wait "$SERVER_PID" 2>/dev/null
  rm -rf "$WORK"
}
trap cleanup EXIT INT TERM
summary() {
  printf 'SUMMARY: %d passed, %d failed, %d skipped in %d s (part 1: %d s, part 2: %d s, part 3: %d s)\n' \
    "$PASSES" "$FAILS" "$SKIPS" "$((SECONDS - T0))" "$T1" "$T2" "$T3"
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
# ts LOG NAME_REGEX TEXT REASON_REGEX: PASS / FAIL when the test ran; SKIP with pytest's own
# reason when it skipped (pytest's skip lines name file:line, not the test, so match the reason).
ts() {
  if grep -qE "^(PASSED|FAILED|ERROR) .*::($2)" "$1"; then t "$1" "$2"; check "$3" $?; return; fi
  local why
  why="$(grep -E '^SKIPPED' "$1" | grep -iE "$4" | head -n 1 | sed -E 's/^SKIPPED \[[0-9]+\] [^ ]+ //')"
  if [ -n "$why" ]; then skip "$3 ($why)"; else fail "$3 (did not run)"; fi
}

# ---- environment ------------------------------------------------------------------------
timeout -k 5 90 uv sync --frozen >"$WORK/uv.log" 2>&1
rc=$?; check "python env (uv sync --frozen)" $rc
if [ $rc -ne 0 ]; then tail -n 20 "$WORK/uv.log"; summary; fi
if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
  fail "ffmpeg and ffprobe on PATH (Compress needs them)"; summary
fi

# ================================ part 1: the tests ===========================================
if [ "$PART" = "all" ] || [ "$PART" = "1" ]; then
P1=$SECONDS
offline_pytest 300 tests/test_compress_video.py tests/test_compress_images.py tests/test_compress_safety.py \
  tests/test_compress_history.py tests/test_compress_api.py tests/test_migration_0010.py \
  tests/test_single_deleter.py tests/test_compress_quality.py -rA -p no:warnings >"$WORK/p9.log" 2>&1
rc=$?
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "Phase 9 tests (TIMED OUT)"; fi
L="$WORK/p9.log"
t "$L" "test_mp4_and_mkv_job_every_check_holds|test_two_subtitles_without_default"
check "1. MP4 and MKV: after a job the layout, chapter count, duration, packet count and stream hashes match, the HEVC file is at its path and at least 10 % smaller, the original is in quarantine (same sha256), one History change; two subtitle tracks with no default stay without one (4.4 infer / 6.1 auto-default defeated)" $?
t "$L" "test_restore_per_file_and_whole_run"
check "2. Restore through History (one file and the whole run) returns the byte-identical original (sha256) and removes the new file; restored files are not offered again" $?
t "$L" "test_skips_with_reasons"
check "3. skipped with reasons: already HEVC, smpte2084 (HDR), interlaced, hard link, symlink, changed in the last 15 minutes, .mkv name already taken, unsupported extension" $?
t "$L" "test_not_worth_it_discards_and_is_not_retried|test_min_saving_99_is_refused"
check "4. min saving (90 %, the highest allowed; 99 is refused by Settings): .part discarded, original untouched (sha256, mtime), not_worth_it, not retried on rescan, ready again once the file changes" $?
t "$L" "test_kill_ffmpeg_mid_job|test_restart_requeues_and_removes_only_the_recorded_part|test_crash_between_the_two_renames|test_crash_after_both_renames"
check "5. ffmpeg killed mid-job: .part removed, original untouched, queue alive; restart: job queued, its recorded .part removed, a foreign .part and an unrecorded .mm-compress.part left alone; a crash between the two renames puts the original back, after both finishes the job" $?
t "$L" "test_capabilities_real_probe_cpu_mode|test_ladder_first_rung_wins|test_ladder_nothing_works|test_ladder_8bit_only|test_encoder_not_compiled_in|test_svt_without_crf|test_no_ffmpeg|test_no_encoder_409"
check "6. probe: no GPU here, so libx265 wins, cpu_mode true, the words say CPU mode; ladder order, 8-bit rung, no-encoder words and not-compiled-in encoders with a fake runner" $?
t "$L" "test_preview_mode_changes_nothing"
check "7. preview mode on: disk tree (names, sizes, mtimes, sha256) and journal / change / job rows unchanged by Scan and Test; Compress and Purge answer previews; 409 without or with a stale token; the token queues exactly the previewed file" $?
t "$L" "test_legacy_containers_become_mkv_mov_stays_and_restore"
check "8. AVI, WMV and FLV become .mkv, MOV stays .mov, all verified; Restore brings back each original with its extension" $?
ts "$L" "test_webm_vp8_becomes_mkv_vp9_is_skipped" "8b. VP8 WebM becomes .mkv (WebVTT copied), VP9 WebM is skipped" "webm|libvpx"
t "$L" "test_png_and_jpeg_smaller|test_animated_16bit_colour_and_heic|test_16bit_grey_png|test_image_min_saving|test_images_switched_off|test_images_run_on_their_pool"
check "9. images: PNG (text chunk) and JPEG (EXIF orientation 6) smaller with identical pixels and metadata, restore byte-identical; animated PNG, 16-bit colour PNG and .heic skipped with reasons; 16-bit grey checked in its own mode; image pool runs while the video queue is paused" $?
ts "$L" "test_av1_opt_in" "10. AV1 opt-in encode (libsvtav1 / av1_qsv), verified" "AV1"
if "$PY" -c "import sys; sys.path.insert(0, 'tests'); import compress_util as c; sys.exit(0 if c.has_libvmaf() else 1)" 2>/dev/null; then
  skip "11. VMAF column (libvmaf is present but there is no VMAF test yet)"
else
  t "$L" "test_capabilities_real_probe_cpu_mode|test_test_endpoint_reports_and_writes_nothing"
  if [ $? -eq 0 ]; then skip "11. VMAF column (no libvmaf in this ffmpeg: capabilities say vmaf false and Test reports vmaf null, both asserted)"
  else fail "11. VMAF: capabilities vmaf false and Test vmaf null"; fi
fi
t "$L" "test_no_file_removal_outside_the_executor|test_executor_has_exactly_one_removal_call|test_discard_compress_part_refusals|test_remove_compressed_output_refusals"
check "12. single deleter: no removal outside the executor, one os.unlink; discard_compress_part and remove_compressed_output refuse a wrong name, a link, an unrecorded path, a changed file, a missing or changed quarantine copy, a path outside the roots" $?
t "$L" "test_compress_runs_never_push_a_sort_out|test_revertible_until_the_originals|test_overlap_sort_then_compress|test_compress_change_is_blocked"
check "13. revert window: 12 compress runs leave an older sort revertible (history_keep 2); a compress change is restorable until its originals are purged, then 409 'The originals were cleared…'; overlap both ways, 'Revert both' restores the original then reverts the sort" $?
t "$L" "test_retention_keep_7|test_retention_keep_0|test_retention_keep_minus_1|test_phase8_cleanup_never_takes|test_purge_now_preview_apply|test_restore_refused_when_the_new_file"
check "14. retention: keep 7 nightly (6-day kept, 8-day purged as a cleanup change), keep 0 right after the swap, keep -1 never, no automatic purge in preview mode; Phase 8 cleanup never takes compress originals; Purge now previews, applies, keeps a changed copy; Restore refused when the new file changed" $?
t "$L" "test_free_space_guard|test_part_name_taken|test_final_name_taken_before|test_final_name_appears_between|test_source_changed_during|test_paths_outside_the_roots"
check "15. free-space guard pauses the queue (disk_full words), Resume runs it; never overwrite: .part name taken, final name taken, a file racing in between the renames is rolled back; a changing source is skipped; nothing outside the roots" $?
t "$L" "test_upgrade_creates_tables_and_column"
check "16. migration 0010: compress_jobs, compress_candidates and journal_op.unit up; down drops them; other rows survive" $?
t "$L" "test_video_args_per_encoder|test_svtav1_crf_or_cqp|test_encode_argv_matroska|test_encode_argv_mp4_mov_and_legacy|test_encode_argv_never_maps|test_container_rules|test_progress_parser"
check "17. command builders: exact argv per container; Matroska always -default_mode passthrough; explicit dispositions; hvc1 only for HEVC in MP4 / MOV; +genpts for legacy; svtav1 -crf or -rc cqp -qp from the encoder help; never -map 0, never a bitrate target" $?
t "$L" "test_verification_failure_discards_the_part|test_test_endpoint_reports_and_writes_nothing|test_one_change_per_run"
check "verification failures (an audio track dropped, fewer frames) fail the job in plain words and discard the .part; Test reports fps and saving and writes nothing; one History change per run, a new one after a pause" $?
t "$L" "test_status_and_candidates_shapes|test_jobs_shape_filters_and_totals|test_auth_required_and_no_folders|test_scan_already_running|test_settings_defaults_validation|test_pause_resume_and_cancel_by_id|test_cancel_stops_the_file_in_progress|test_sse_compress_job_event|test_run_window_waits_then_runs|test_no_heavy_imports_at_idle"
check "API (plan §5): shapes, pagination, filters, 422 / 409 words, auth; settings; pause / resume / cancel; SSE compress events; run window; image libraries not imported at idle" $?
# ---- Jalon's request of 2026-11-29T17:35Z: no lost frames, frame rate or picture quality ------------
# (tests/test_compress_quality.py; it replaces the prompt's 1 % frame tolerance and its "Smaller" wording)
t "$L" "test_rule1_"
check "Q1. frames and timing: passthrough timing in the input's time base; an encode that drops one frame of 120, duplicates one, or changes 24 fps to 25 fps (same frame count) fails with its words and the original untouched; a variable-rate MP4 (24 then 30 fps) keeps every timestamp; frames are counted decoded (an AVI with an N-VOP placeholder: 49 packets, 48 frames, compressed)" $?
t "$L" "test_rule2_"
check "Q2. picture format: a scaled picture, dropped colour tags and 10-bit made 8-bit fail with their words, original untouched; full range (PC levels), rotation and colour tags are kept; 4:2:2 and a 10-bit file with only an 8-bit encoder are skipped at scan with the reason" $?
t "$L" "test_rule3_|test_quality_gate_thresholds_and_words"
check "Q3. measured check on every file (SSIM >= 0.91 avg / 0.89 worst frame, PSNR >= 35 / 33 dB, one ffmpeg run decoding both files once): a blur, a half-size-and-back and CRF 45 fail with 'The picture would change visibly (...); the original was left as it was.', .part discarded, not retried until changed; Transparent passes on every fixture; scores in GET /compress/jobs" $?
t "$L" "test_rule4_"
check "Q4. every preset meets the same check (the smaller preset is refused on a noisy clip, scores stored); Test reports the sample's SSIM and PSNR and writes nothing in the library" $?
t "$L" "test_encode_keeps_frames_timing_rotation_and_colour|test_probe_picks_fps_mode_or_vsync|test_picture_format_helpers|test_migration_0011_adds_the_quality_column|test_rule1_to_3_words_reach_the_jobs_list"
check "Q5. command forms and data: -noautorotate, -vsync passthrough (or -fps_mode where the probe finds it) with -enc_time_base:v -1, colour tags and a level-keeping conversion for full range; migration 0011 adds compress_jobs.quality and drops it on downgrade" $?
n_p="$(grep -cE '^PASSED ' "$L")"; n_f="$(grep -cE '^(FAILED|ERROR) ' "$L")"; n_s="$(grep -cE '^SKIPPED ' "$L")"
[ "$n_f" -eq 0 ] && [ "$n_p" -ge 60 ]
check "Phase 9 test files: $n_p passed, $n_f failed, $n_s skipped" $?
[ "$n_f" -gt 0 ] && grep -E '^(FAILED|ERROR) ' "$L" | head -n 10

# ---- fix pass after the independent review (tests/test_phase9_review.py) ----------------------
offline_pytest 240 tests/test_phase9_review.py -rA -p no:warnings >"$WORK/p9r.log" 2>&1
rc=$?
if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "Phase 9 review fixes (TIMED OUT)"; fi
R="$WORK/p9r.log"
t "$R" "test_io_error_on_the_new_file_leaves_the_original|test_unexpected_error_after_the_original_moved"
check "R1. an error after the original went to quarantine never deletes the verified new file: an I/O error reading it moves nothing, any other error puts the original back (settled from the disk)" $?
t "$R" "test_database_error_between_the_renames|test_failed_swap_whose_rollback_fails|test_failed_restore_keeps_the_original|test_kill_during_restore_keeps|test_purge_now_keeps_an_original|test_purge_follows_the_compressed_file"
check "R2. purge rule: an original leaves quarantine only when its compressed file is provably in place and the job is done; a database error between the renames, a failed swap and rollback, a failed or killed Restore, a compressed file gone or changed: the original stays, restorable; a sort that moved the file is followed" $?
t "$R" "test_cover_art_and_a_second_video_track|test_verification_counts_every_video_stream"
check "R3. cover art (MP4 attached picture, Matroska image attachment) and a second video track: skipped at scan with the reason; verification counts every video stream" $?
t "$R" "test_video_without_audio_or_subtitles_is_compressed"
check "R4. a video with no audio and no subtitles is compressed (nothing to hash) instead of failing" $?
t "$R" "test_upper_case_extensions_keep_their_name"
check "R5. upper-case extensions keep their name (IMG_0001.JPG, Movie.MKV) through preview, swap and restore; Movie.AVI still becomes .mkv" $?
t "$R" "test_two_requests_for_one_file_make_one_job"
check "R6. two requests for one file make one job; the other answers 409 'Already in the queue.'" $?
t "$R" "test_preview_token_covers_preset_and_codec"
check "R7. the preview token covers preset and codec: an apply with another one answers 409" $?
t "$R" "test_source_rewritten_in_place_during_the_job"
check "S2. a source rewritten during the job with its size kept and its mtime put back is not swapped" $?
t "$R" "test_preview_mode_switched_on_holds_the_queue|test_preview_mode_switched_on_during_a_job"
check "S3. preview mode switched on with files queued: nothing starts or is swapped without the user's say-so (Apply or Resume); the queue says why it waits" $?
t "$R" "test_unclear_swap_at_startup_keeps"
check "S4. the startup recovery's unclear branch keeps the original restorable and never purged" $?
t "$R" "test_fixtures_are_whole"
check "B. every video fixture has the packets and length it was meant to have (explicit -t, no -shortest, checked after each build)" $?
# ---- second review (same file) ----------------------------------------------------------------
t "$R" "test_a_purge_that_checked_first_cannot_delete_during_a_restore|test_a_restore_that_started_first_keeps_the_purge_out|test_restore_keeps_the_compressed_file_until_the_original_is_back"
check "2.A1. one quarantine lock: a purge that checked first (Purge now, nightly) waits for a Restore of the same file and re-checks under the lock; a Restore that started first keeps Purge now out; Restore sets the compressed file aside and removes it last; after either order the original is at its path or restorable" $?
t "$R" "test_resume_with_preview_mode_off_is_no_say_so_for_later"
check "2.A2. preview mode holds files resumed earlier: Resume with preview mode off approves nothing, switching preview mode on ends every earlier say-so" $?
t "$R" "test_a_finished_rollback_is_put_back_after_a_retried_error|test_a_finished_rollback_is_put_back_after_two_restarts"
check "2.A3. a rollback that ran but was not recorded (a retried database error, a second restart) is 'put back', not unclear" $?
t "$R" "test_an_unclear_swap_frees_its_candidate"
check "2.A4. after an unclear swap in process the candidate is no longer 'running'" $?
t "$R" "test_a_restore_killed_after_the_originals_rename_is_finished_at_startup"
check "2.A5. a Restore killed right after the original's rename is finished at startup: job restored, saving out of the totals, compressed file set aside removed" $?
t "$R" "test_two_restores_of_one_file_at_once_leave_true_rows"
check "2.S1. two Restores of one file at once: the second waits, finds the rows changed and does nothing; the rows stay true" $?
t "$R" "test_the_scan_reads_job_states_as_it_reaches_each_folder"
check "2.S2. the scan reads job states per folder: a job that ends or starts during a scan leaves no stale candidate state" $?
t "$R" "test_api_timestamps_are_utc_with_an_offset"
check "2.B1. every timestamp the API sends is UTC with Z (History, journal, jobs, scan; no naive isoformat left in the backend)" $?
t "$R" "test_a_running_change_counts_what_is_done"
check "2.B2. a compress run in progress counts in History what is done so far" $?
t "$R" "test_jobs_list_in_queue_order"
check "2.B3. GET /compress/jobs?order=oldest lists the queue in run order; newest stays the default; another order is 422" $?
t "$R" "test_totals_count_held_originals_apart|test_refused_files_are_named"
check "2.U. totals: reclaimable only what a purge clears now, held originals counted apart (they add up to the quarantine summary); a refused file is named in the 409" $?
t "$R" "test_motion_photo_jpeg|test_png_with_data_after_iend|test_a_stale_scan|test_verification_refuses|test_job_with_the_scan|test_jpeg_segments_all|test_png_ancillary|test_a_job_that_lost|test_stray_byte|test_a_picture_the_parser|test_palette_png|test_exif_before_jfif|test_jfif_thumbnail|test_a_comment_after|test_scan_of_a_200_mb|test_photoshop_cmyk|test_jpeg_bytes_without_ff|test_verification_refuses_bytes_between|test_png_with_data_in_iend|test_png_bytes_after_the_zlib|test_scan_never_maps|test_recent_picture_is_not|test_header_walk_gives_up|test_adobe_app14_with|test_rgb_png_with_bkgd"
check "O1. open item A (audit 2026-11-29): a picture with bytes after its end (a motion photo's video) is skipped at scan and at job start and stays as it is; a picture whose end cannot be found or that is not a PNG or JPEG is skipped with words that say so; a JFIF thumbnail is skipped; a stale scan or a bypassed skip is refused by verification; every APPn and COM segment of a JPEG (also after its first scan) and every ancillary PNG chunk survives, or the result fails with its words and the original stays (tRNS and the Adobe APP14 are covered by the pixel comparison); a palette PNG with tRNS, a JPEG with EXIF before JFIF and a Photoshop CMYK are optimized; the scan of a 200 MB PNG holds its headers only; bytes the decoder does not read before a JPEG's end or between its scans, bytes after a PNG's IEND or its zlib stream, and a PNG bKGD / sBIT are refused or skipped with their words; a picture is read with seeks, never mapped; a picture changed in the last 15 minutes is not read; more than 4096 parts is skipped as too many; Adobe APP14 with extra bytes is skipped" $?
r_f="$(grep -cE '^(FAILED|ERROR) tests/' "$R")"
[ "$r_f" -gt 0 ] && grep -E '^(FAILED|ERROR) tests/' "$R" | head -n 10
T1=$((SECONDS - P1))
fi

# ================================ part 2: live server ===========================================
if [ "$PART" = "all" ] || [ "$PART" = "2" ]; then
P2=$SECONDS
PORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
BASE="http://127.0.0.1:$PORT"
DATA="$WORK/data"; mkdir -p "$DATA"
"${OFFLINE_ENV[@]}" MEDIAMASTER_CONFIG_DIR="$WORK/config" MEDIAMASTER_DATA_DIR="$WORK/appdata" MEDIAMASTER_BROWSE_ROOTS="$DATA" \
  MEDIAMASTER_DATASETS_AUTO=false MEDIAMASTER_WATCH_ENABLED=false MEDIAMASTER_PORT="$PORT" MEDIAMASTER_HOST=127.0.0.1 \
  MEDIAMASTER_COMPRESS_PROBE_AT_START=true MEDIAMASTER_FRONTEND_DIR="$ROOT/frontend/dist" \
  timeout -k 5 170 "$ROOT/.venv/bin/mediamaster" >"$WORK/server.log" 2>&1 &
SERVER_PID=$!
up=1
for _ in $(seq 1 80); do
  if curl -fsS -o /dev/null "$BASE/api/v1/health" 2>/dev/null; then up=0; break; fi
  sleep 0.25
done
check "18. live server starts (temp config, generated fixture library, encoder probe in the background)" $up
if [ $up -eq 0 ]; then
  app_pid="$(pgrep -P "$SERVER_PID" 2>/dev/null | head -n 1)"
  timeout -k 5 150 "${OFFLINE_ENV[@]}" "$PY" tools/check_phase9_live.py "$BASE" "$DATA" "${app_pid:-$SERVER_PID}" \
    >"$WORK/live.log" 2>&1
  live_rc=$?
  while IFS= read -r l; do
    case "$l" in PASS*) pass "18. ${l#PASS  }" ;; FAIL*) fail "18. ${l#FAIL  }" ;; esac
  done <"$WORK/live.log"
  if [ $live_rc -ne 0 ] && ! grep -q '^FAIL' "$WORK/live.log"; then fail "18. live flow (error)"; tail -n 15 "$WORK/live.log"; fi
  rss="$(sed -n 's/^RSS //p' "$WORK/live.log" | tail -n 1)"
  [ -n "$rss" ] && [ "$rss" != "?" ] && [ "$rss" -le 150 ]
  check "19. footprint: server RAM after the live flow ${rss:-?} MB (SPEC §3.1 idle ≤ 150 MB; image libraries were not mapped while idle, line above)" $?
else
  tail -n 20 "$WORK/server.log"
fi
kill "$SERVER_PID" 2>/dev/null; wait "$SERVER_PID" 2>/dev/null; SERVER_PID=""

(cd frontend && timeout -k 5 120 npm ci --no-audit --no-fund >"$WORK/npm.log" 2>&1 \
  && timeout -k 5 120 npm run build >>"$WORK/npm.log" 2>&1)
rc=$?; check "20. frontend: npm ci and build" $rc
[ $rc -ne 0 ] && tail -n 20 "$WORK/npm.log"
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
  check "20. first-load JS ${js_kb} KB gzipped (≤ 300 KB)" $?
fi

grep -q 'Spec version 0.8' SPEC.md && grep -qE '^\| 9 \|' SPEC.md && grep -q '^## 18. Compress' SPEC.md \
  && grep -q 'pyoxipng' docs/dependencies.md && grep -q 'mozjpeg-lossless-optimization' docs/dependencies.md \
  && grep -qi 'pillow' docs/dependencies.md && grep -q '/dev/dri' Dockerfile && grep -q '/dev/dri' unraid/mediamaster.xml \
  && grep -q 'GET /compress/capabilities' SPEC.md
check "21. docs: SPEC 0.8 (which keeps 0.7 rows) with §15 row 9 and §18 Compress; docs/dependencies.md names pyoxipng, mozjpeg-lossless-optimization and Pillow; Dockerfile and the Unraid template mention /dev/dri" $?

T2=$((SECONDS - P2))
fi
# ---- 22. browser: Compress UI checklist (plan §7.9; Phase 10 part 6b) -----------------------------
# Part 3 (CHECK9_PART=3, or unset): tools/ui_compress.cjs in Chromium against a server prepared by
# tools/ui_compress_prep.py, in three parts on a fresh server each (MM_UI_PART=a: items 9.1 to 9.11, 9.21, 9.29, 9.30;
# b: items 9.12 to 9.20; c: items 9.22 to 9.28), so each part runs under 180 s. It serves frontend/dist, which part 2
# builds. Without Node, Playwright or a Chromium that starts (as on the PC) it prints SKIP, never PASS.
if [ "$PART" = "all" ] || [ "$PART" = "3" ]; then
P3=$SECONDS
if [ ! -f tools/ui_compress.cjs ]; then
  skip "22. Compress UI checklist (tools/ui_compress.cjs not written yet)"
elif [ ! -f frontend/dist/index.html ]; then
  skip "22. Compress UI checklist (frontend/dist is not built: run CHECK9_PART=2 first)"
else
  have_pw=1
  if ! command -v node >/dev/null; then have_pw=0; why="Node not installed"
  elif ! (cd "$WORK" && timeout 20 node -e "require('playwright')" >/dev/null 2>&1); then have_pw=0; why="Playwright not installed"
  elif ! (cd "$WORK" && timeout 30 node -e "require('playwright').chromium.launch().then(b=>b.close())" >/dev/null 2>&1); then have_pw=0; why="Chromium for Playwright cannot start"
  fi
  if [ $have_pw -eq 0 ]; then
    skip "22. Compress UI checklist ($why; it runs where a browser is available)"
  else
    for SUB in ${CHECK9_UI_PART:-a b c}; do  # CHECK9_UI_PART=a, b or c runs one half (part 6b)
      # A fresh server, config and generated fixture library for each half (item 18 changed its own),
      # serving the frontend part 2 built. Preview mode is on, nothing is scanned yet.
      UPORT="$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
      UBASE="http://127.0.0.1:$UPORT"
      UDATA="$WORK/ui-data-$SUB"; mkdir -p "$UDATA"
      "${OFFLINE_ENV[@]}" MEDIAMASTER_CONFIG_DIR="$WORK/ui-config-$SUB" MEDIAMASTER_DATA_DIR="$WORK/ui-data-$SUB" MEDIAMASTER_BROWSE_ROOTS="$UDATA" \
        MEDIAMASTER_DATASETS_AUTO=false MEDIAMASTER_WATCH_ENABLED=false MEDIAMASTER_PORT="$UPORT" MEDIAMASTER_HOST=127.0.0.1 \
        MEDIAMASTER_COMPRESS_PROBE_AT_START=true MEDIAMASTER_FRONTEND_DIR="$ROOT/frontend/dist" \
        timeout -k 5 300 "$ROOT/.venv/bin/mediamaster" >"$WORK/ui-server-$SUB.log" 2>&1 &
      SERVER_PID=$!
      up=1
      for _ in $(seq 1 80); do
        if curl -fsS -o /dev/null "$UBASE/api/v1/health" 2>/dev/null; then up=0; break; fi
        sleep 0.25
      done
      if [ $up -eq 0 ]; then
        timeout -k 5 60 "${OFFLINE_ENV[@]}" "$PY" tools/ui_compress_prep.py "$UBASE" "$UDATA" >"$WORK/ui-prep-$SUB.log" 2>&1
        grep -q '^READY' "$WORK/ui-prep-$SUB.log"; up=$?
      fi
      if [ $up -ne 0 ]; then
        fail "22. Compress UI checklist, part $SUB: server and fixture library ready"
        tail -n 10 "$WORK/ui-server-$SUB.log" "$WORK/ui-prep-$SUB.log" 2>/dev/null
      else
        (cd "$WORK" && NO_PROXY=127.0.0.1,localhost no_proxy=127.0.0.1,localhost MM_UI_PART="$SUB" \
          timeout -k 5 170 node "$ROOT/tools/ui_compress.cjs" "$UBASE" admin "correct horse" "$UDATA") >"$WORK/ui-$SUB.log" 2>&1
        rc=$?
        while IFS= read -r l; do
          case "$l" in
            PASS*) pass "22. ${l#PASS  }" ;;
            FAIL*) fail "22. ${l#FAIL  }" ;;
            NOPW*) skip "22. Compress UI checklist, part $SUB (${l#NOPW })" ;;
          esac
        done <"$WORK/ui-$SUB.log"
        if [ "$rc" = "124" ] || [ "$rc" = "137" ]; then fail "22. Compress UI checklist, part $SUB (TIMED OUT)"; fi
        if [ "$rc" != "0" ] && [ "$rc" != "3" ] && ! grep -qE '^(PASS|FAIL)' "$WORK/ui-$SUB.log"; then
          fail "22. Compress UI checklist, part $SUB (no result lines)"; tail -n 10 "$WORK/ui-$SUB.log"
        fi
      fi
      kill "$SERVER_PID" 2>/dev/null; wait "$SERVER_PID" 2>/dev/null; SERVER_PID=""
    done
  fi
fi
T3=$((SECONDS - P3))
fi
summary
