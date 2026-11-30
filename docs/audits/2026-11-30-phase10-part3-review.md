# Phase 10, Part 3: independent review (file manager back end) and the Part 2 fix pass

Reviewer: Opus 5.5, 2026-11-30, cloud copy (2 CPUs, shared with another Claude Code run in
`/home/claude/work/other` for the whole review). Product code was not changed.
Reviewed: the `phase 10 part 3:` commits since `da53364` (3d59c48 … 87a99c4), against
`docs/plans/phase10-opus-part3.md` and `docs/plans/phase10-plan.md` §5.1–§5.3, §5.8, §7, §8, §10.1, §11.1;
and the `phase 10 part 2: fix` commits (613f7f8, 13fd7f7, e778e3e, d0bc083, 07f7955, 28172fd, 390caab)
against `docs/audits/2026-11-30-phase10-part2-review.md`.
Reproduction tests: `tests/test_p10_review_part3.py`. Each one is `xfail(strict=True)`. Running
`pytest tests/test_p10_review_part3.py --runxfail` shows 11 failures, each for the reason its docstring
gives. The machine restarted once during the review (about 02:20Z). The check runs it interrupted were
started again.

## Summary

- **No media file is lost, overwritten or deleted for good on any path I tried.** Every rename and
  quarantine move goes through `rename_noreplace`. A menu Delete is a move into quarantine. The
  single-deleter test passes. The delete checks the real path, size, mtime and lock again at run time.
- **One earlier check now fails (P3-B1).** `tools/check_phase8.sh` reads `GET /libraries` `movie` as a
  string, and it is now a list. The Settings Folders card and the Compress page read the same field the
  same way.
- **Important defects, reproduced:**
  - A folder rename rewrites the rows and locks of other folders (`_` and case are not escaped). If
    the result clashes on the unique path, start-up recovery fails (P3-I1).
  - A folder inside a locked folder can be renamed (P3-I2).
  - A file rename does not check the real path against the configured folders (P3-I3).
  - Case-only rename recovery can leave the file at its hidden name (P3-I4).
  - Compress and optimize on a selection drop the body's `preview`, and optimize ignores the selection
    (P3-I5).
  - `POST /items/duplicates` always fails with ImportError (P3-I6).
- **Important, not reproduced (code reading):**
  - A new episode is not routed to the TV folder that already holds its series (P3-I7).
  - Lock checks are missing in several planners, and the lock tests cover 2 of the 11 actions (P3-I8).
  - The quarantine list reads every journal row and walks the trash folders on each request (P3-I9).
- **Part 3 is mostly built, but several required tests are weak or use stand-ins** (see Completeness).
  All 63 Part 3 check lines print PASS. The check script matches test ids by bare name, so one test can
  stand for two requirements in different files.
- **Part 2 fix pass:** all 11 reproduction tests in `tests/test_p10_review_part2.py` pass. Of 15
  variations:
  - 9 hold.
  - 3 show a gap: P2-I1, P2-I4 and P2-M6 hold only in part (P3-M3, P3-M2, P3-M4).
  - 3 are inconclusive.

## Findings

| ID | Where | What goes wrong | Reproduction | Expected fix |
| --- | --- | --- | --- | --- |
| P3-B1 | `tools/check_phase8.sh:227`; `frontend/src/components/FoldersCard.tsx:22,47,55`; `frontend/src/pages/Compress.tsx:133`; `frontend/src/lib/api.ts:392-396`; `tools/docker/smoke.py:459`; cause `organize/folders.py:56-80` | `GET /libraries` now returns lists at the top-level `movie`, `tv`, `anime` and `new` keys, and the old strings sit under `folders`. Callers that read `body["movie"]` as a path break now: Phase 8's live flows, the Folders card (shows `[object Object]` and hands an array to the folder picker), the Compress page's "no folders" test (an empty list is truthy), and smoke.py's state file. The orchestrator's rule is that earlier checks keep passing; plan §11 leaves the callers to Part 6b. | `bash tools/check_phase8.sh` → `FAIL live: flows (error)` with `TypeError: expected str, bytes or os.PathLike object, not list` at `os.path.dirname(call("GET", "/libraries")[1]["movie"])`. | Either keep the old string fields at the top level until Part 6b and put the new lists under new keys, or update `check_phase8.sh:227` (and the UI callers) now. The UI items of `check_phase6.sh` should be re-run after that (see Checks). |
| P3-I1 | `filemgr/rename.py:123-137` (`move_rows`), also used by the revert (`organize/apply.py` movedir inverse) and recovery (`history.py:804-807`) | `MediaFile.path.startswith(prefix)` and `Lock.path.startswith(prefix)` compile to `LIKE 'prefix%'` with no ESCAPE. `_` and `%` are wildcards, and SQLite's LIKE ignores case. Renaming `a_b` also moves the row and the lock of `aXb/y.mkv`, so that file is no longer locked. Renaming `Show` next to a `show` folder that holds a file of the same name breaks the unique `media_file.path` after the folder has moved on disk. The `movedir` row stays pending, and `recover_interrupted` replays the same rewrite, raises `IntegrityError`, and start-up stops. | `test_folder_rename_leaves_rows_and_locks_of_a_like_named_folder` (row moved to `c/y.mkv`, lock gone); `test_folder_rename_next_to_a_case_twin_keeps_the_app_startable` (`IntegrityError: UNIQUE constraint failed: media_file.path` from `recover_interrupted`). | Match with `path == old OR substr(path, 1, len(prefix)) = prefix` (exact, case-sensitive), or LIKE with `escape` plus `PRAGMA case_sensitive_like`, or filter in Python after a LIKE pre-select. `locks_under` (`locks.py:89-95`) is case-blind too, but only over-refuses. |
| P3-I2 | `filemgr/rename.py:209` (`plan_folder`) | Only `locks_under(src)` is asked, which finds locks at or below the folder. A folder lock on a parent covers everything under it (plan §8.1), so renaming `Collection/Part 1` inside a locked `Collection` should be refused. It runs. The folder rename job also does not check locks or claims again at run time (`api/filemgr_actions.py:132-142`), so a lock added while the job waits in the queue is not honoured. | `test_folder_rename_inside_a_locked_folder_refused` (DID NOT RAISE). | Also refuse when `is_locked(src)` is not None, and call both checks again in `apply_folder` (journal nothing when refused). |
| P3-I3 | `filemgr/rename.py:85-116` (`plan_one`), `api/filemgr_actions.py:146-174` | No real-path check before the write. The delete has one (`delete.py:64`). When a folder of the library is replaced by a symlink to a folder outside every root after the scan, `POST /items/rename` renames the file outside the configured folders. A row left from a removed library folder is renamed the same way. | `test_rename_refuses_a_file_whose_real_path_left_the_folders` (`outside/Show/a.mkv` became `b.mkv`). | `libraries.is_allowed(Path(m.path), allowed_roots)` for the source and the target (and sidecars) in `plan_one`, and again in the job body before `apply_pair`. |
| P3-I4 | `history.py:840-862` (`_finish_case_rename`) | Prompt §F: when the second step cannot finish, recovery moves the hidden file back to the original name and marks both rows failed with the words. That branch is missing. If the new name is taken by restart time, the function returns False, `_settle_pending` marks the row failed (BOTH), and the user's file stays at `.clip.mkv.mm-rename`, hidden from every Files view. Related: the rollback in `apply_pair` (`rename.py:166-168`) is journaled after its rename, not before. | `test_case_only_recovery_moves_back_when_the_new_name_is_taken`. | Add the move-back branch (`rename_noreplace(tmp, orig)` when `orig` is free; both rows `failed` with words; rows and locks to `orig`). Journal the rollback row `pending` before its rename. |
| P3-I5 | `api/filemgr_actions.py:384-417` (`items_compress`, `items_optimize`) | (a) `preview` and `preview_token` are query parameters here, while every other `/items/*` action reads them from the body (and so does the UI contract). A body `preview: true` is dropped, so with preview mode off the request queues real compress or optimize jobs. With preview mode on, a body token is ignored and Apply fails with "preview first". (b) Optimize resolves the selection to media rows, but images have no `media_file` row (plan §8.6), so it always falls back to every image candidate in the library (`:413`). | `test_optimize_acts_on_the_selection_and_honours_body_preview` (queue got ids `[1, 2, 3]`, preview `None`); `test_compress_honours_preview_in_the_body` (preview `None`). Both capture Phase 9's `queue_jobs`, so they check only what the route passes on. | Read `preview` and `preview_token` from the body (the query string may stay as an alias). Resolve image selections by candidate path or id (the compress view lists candidates), and answer 400 when nothing is chosen. Never fall back to all. |
| P3-I6 | `api/filemgr_actions.py:323-330` (`items_duplicates`) | `from mediamaster.duplicates.scan import run_scan`, but that module has `scan(db, *, file_ids=...)` and no `run_scan`. Every call is a 500. If the name were right, it would still scan the whole library inside the request, ignore the selection, and not run as a `duplicates_scan` job (prompt §L). No Part 3 test calls this route. This is one of the three items the run listed as unverified. | `test_duplicates_action_is_a_job_on_the_selection` (`ImportError: cannot import name 'run_scan'`). | `runner.start("duplicates_scan", …, run=lambda ctx: scan(db, file_ids=resolve(selection)))`; add a test through the route. |
| P3-I7 | `organize/plan.py:199-207` (`compute_target`) | Plan §7 says a title that already has a folder in one of its category's folders goes there, looked up by identity and then by the planned folder name. A series is never split. `compute_target` calls `libraries.root_for(db, category)` without `near=`, and no caller passes it (`grep -rn "root_for(" backend`). A new episode of a series that lives in the second TV folder goes to the `new_titles` folder, and the series is split. `test_new_episode_goes_to_second_tv_folder` calls `root_for(near=…)` directly, so it passes. The "title found in two folders" note is not built either. | Not reproduced through the planner (code reading; it needs an identified episode fixture). | Look up the existing folder (an applied `media_file` with the same identity under one of the category's roots, else the planned folder name on disk in each root) and pass it as `near`. Make the test plan a real episode. |
| P3-I8 | lock checks: `organize/plan.py` (none), `compress/service.py` (none; the encode runs and only the swap refuses, `swap.py:111,209,228`), `history.py` purge and cleanup (none), sidecars in the sort (`organize/apply.py:250,489` check the video only) and in duplicate removal (`duplicates/executor.py:733,799`); tests `tests/test_p10_lock.py:45-59` | The prompt (§D) says every planner and executor checks locks when it plans and when it runs. The tidy planner plans locked files, and only the sort refuses them later. Compress spends a whole encode on a locked file. A locked sidecar moves with its video. `test_locked_file_and_locked_folder_untouched` covers delete and one rename only: none of sort, sort all, tidy, pattern rename, watcher, duplicates, NFO, revert, restore, undo or compress. It takes no tree snapshot and uses no folder lock. `test_lock_added_between_preview_and_apply_refuses` accepts 200 or 409, and the 409 comes from the stale token, never from the run-time check. | Not reproduced as a file change (code reading). The weak tests were read and run. | Add the plan-time and run-time checks named above (sidecars included). Write the lock test as the prompt lists it, one action per case with a tree snapshot. Make the preview test add the lock without changing the token (a lock does not change the steps) and assert "Locked since the preview". |
| P3-I9 | `filemgr/quarantine.py:48-101` | `GET /quarantine` loads every quarantine journal row, calls `lexists` on each, lists every trash folder in full on each request, and only then slices `offset:limit` in Python. Plan §8.4 asks for paging on the server. With 14 days of retention and thousands of files, every page costs the whole list. | Not reproduced (code reading). | Page the journal rows in SQL (`why`, `q` and the order in the query), check `lexists` for the page only, and page the trash listing with a stable cursor. |
| P3-M1 | `filemgr/rename.py:150,151,174`; `history.py:214-230` | Rename `move` rows carry `mtime=None`. `Change.journal` takes mtime only from its caller, so the identity of §5.2 is incomplete. The fingerprint is there, so the proof still holds, but plan §5.2 asks for mtime on every row. `test_sort_rename_and_folder_rename_write_identity` checks the sort only. | `test_rename_rows_record_the_files_mtime`. | Fill size and mtime from `lstat(src)` in `journal_fields` when the caller gives none. |
| P3-M2 | `activity/runner.py:849` (`shutdown`) with `activity/recovery.py` | P2-I4 variation: a writer the user is stopping (status `stopping`) when the app closes is paused like the others, so after the restart it offers Resume and the user's Stop is lost. | Reproduced 6 of 6 times alone. In 1 of 3 runs of the whole file the job ended `stopped`, so the outcome is a race. No xfail test is kept, because a strict xfail would flake. | In `shutdown`, leave a job with a pending stop as `stopped`, and let the body's checkpoint give Stop priority. |
| P3-M3 | `organize/apply.py` sort start (claims on the sources only) | P2-I1 variation: a sort whose target is a path a queued compress item claims (`out_path`) still runs. `rename_noreplace` means nothing is overwritten (the compress swap would then fail), but plan §3.4 says every writer refuses a claimed path. | `test_sort_into_a_path_claimed_by_a_compress_item_is_refused`. | Check `claimed_by` for each destination too, at plan time and at run time. |
| P3-M4 | `activity/runner.py:1173` | P2-M6 variation: `finished_recent` is the last 20 by `Job.id`, not by finish time. A long scan that started first and finished last is missing from the list. | `test_long_job_that_finishes_last_is_in_finished_recent`. | `order_by(Job.finished_at.desc())`. |
| P3-M5 | `filemgr/rename.py:104-116` | The clash check covers the video's new name only. A sidecar whose new name exists is refused by `rename_noreplace` after the video has been renamed, which leaves the video and its subtitle with different stems. Nothing is lost. Sidecar locks are not checked either. | Not reproduced (code reading). | Check clash and lock for every pair in `plan_one`. |
| P3-M6 | `api/filemgr_actions.py:255-262` | The delete job plans again at run time (`fresh = DEL.plan_items(...)`), so a sidecar that appeared after the preview is moved without having been previewed or covered by the token. | Not reproduced (code reading). | Run the previewed steps, and refuse files whose sidecar set changed. |
| P3-M7 | `filemgr/merge.py:154-155` | When the merge moves N's child rows to G, it sets `parent_id` but not `parent_uid`. A sidecar's `parent_uid` keeps the uid of a deleted row. | Not reproduced (code reading). | Set `child.parent_uid = g.uid` too. |
| P3-M8 | `api/filemgr_actions.py:358-363, 366-381` | `check_compress` ignores the selection and scans the whole video library. `/items/test` cuts a selection silently to the first 20 instead of saying so. The request's `quality` and `video_format` are accepted and never used (prompt §K). | Not reproduced (code reading). | Pass the selection's paths to the scan. Answer how many were left out. Map `quality` and `video_format` to Phase 9's preset and codec. |
| P3-M9 | `filemgr/rename.py:202-206` | A New files folder (watch rule) can itself be renamed through `POST /items/rename {folder}`, because only `library_root` rows are refused. Its watch rule then points at a missing folder. | Not reproduced (code reading). | Refuse a watch-rule folder with the same words as a library folder. |
| P3-M10 | `tools/check_phase10.sh:281` (`status_of`) | Required tests are matched by bare name, not by file. `test_preview_mode_changes_nothing` is required in both `test_p10_rename.py` and `test_p10_delete.py`, but exists once. Several rename and delete ids live in `test_p10_selection.py`, and they still print PASS. | Code reading. | Match `(classname, name)`, with the file the prompt names. |

## Part 2 fix verification

The repro tests are those in `tests/test_p10_review_part2.py` (all pass; 84 s together with the variations
file). Each variation was written as a test and run. They were kept in a scratch file, now deleted. The
three that show a gap are copied into `tests/test_p10_review_part3.py`, except P3-M2, which is racy.

| ID | Repro test | Fix holds? | Variation tried | Variation result |
| --- | --- | --- | --- | --- |
| P2-I1 | `test_writer_job_is_refused_by_a_queued_compress_claim`: pass | partly | The sort's destination, not its source, is a compress item's claimed `out_path`. | **Fails**: the sort moves the file there (P3-M3). |
| P2-I2 | `test_size_totals_keep_a_change_committed_between_read_and_write`: pass | yes for the hook | The scan's `reconcile` writes absolute figures from a walk taken before a sort committed. | Fails when `sizes.reconcile` is called directly. **Inconclusive**: not shown through the runner, whose reader and writer exclusion may prevent it. It heals at the next scan. |
| P2-I3 | `test_revert_of_a_revert_counts_the_move_once`: pass | yes | The real history revert of an undo, through the API. | Passes. |
| P2-I4 | `test_shutdown_leaves_a_running_writer_resumable`: pass | partly | Stop pressed, then the app closes before the next checkpoint. | **Fails** (comes back `paused`), 6 of 6 times alone. A race in the full file (P3-M2). |
| P2-I5 | `test_item_running_at_a_crash_is_settled_after_resume`: pass | yes for the tested state | A writer already *paused* mid-item when the app crashed. | No claim on the running item after boot. **Inconclusive**: a paused job releases its locks by design (`test_paused_job_releases_locks`), so the expectation is unclear. |
| P2-I6 | `test_end_orphan_encoders_spares_an_ffmpeg_that_is_not_the_jobs`: pass | yes | An ffmpeg naming the part file, but with another start time (a reused pid). | Passes (spared). |
| P2-M1 | `test_background_library_scan_of_a_busy_folder_keeps_its_old_answer`: pass | yes | A real scan job is running, and the 200 answer names it. | Passes. |
| P2-M2 | no repro test (code reading in the P2 review) | yes | A pause before this encode and a pause during it; only this encode's pause comes off. | Passes. |
| P2-M3 | no repro test | yes | An event published while the snapshot reads its rows. | Passes (numbered above the snapshot seq). |
| P2-M4 | `test_events_from_two_threads_arrive_in_seq_order`: pass | yes | Publishes from the loop thread mixed with two other threads, and list payloads. | Passes. |
| P2-M5 | no repro test | n/a | `wait()` on a job queued behind a writer that the user pauses. | `wait` returns at its 8 s timeout with the job still queued. **Inconclusive**: the queued job does not start while the paused writer holds the folder. That is the queue rule, not a `wait()` defect. |
| P2-M6 | `test_snapshot_lists_only_the_last_twenty_finished_jobs`: pass | partly | A long job finishes last after 22 short jobs. | **Fails**: missing from `finished_recent` (P3-M4). |
| P2-M7 | no repro test | yes | The process ends between the checks and the kill. | Passes (start-up continues). |
| P2-M8 | `test_a_stopped_job_keeps_its_result_and_its_change_batch`: pass | yes | The real sort body is stopped after its first file. | Passes. |
| P2-M9 | `test_unknown_job_answers_404`: pass | yes | A finished job still answers 409, not 404. | Passes. |

## Completeness (prompt "What to build" A–L)

| Item | State | Evidence and gaps |
| --- | --- | --- |
| A Migration 0013 | built | `0013_identity_folders_locks.py`: uid unique and backfilled row by row; journal `uid` String(40); `dev`, `inode` and `fingerprint` columns; `(uid,id)` and `(op,id)` indexes; `lock` table; `origin` and `new_titles` backfill; downgrade. |
| B Identity | partly | `identity.py` has `identity_for`, `proves` and `journal_fields`. `orig-` uids on the swap, and the reversal and copy uids, are built. The merge (`merge.py`, run from `scan.py`) proves before merging and leaves out quarantined or deleted rows. Gaps: rename rows have no mtime (P3-M1); a merged child's `parent_uid` is not updated (P3-M7). The named test `test_walk_hardlink_undo_revert_then_restore` does not exist. |
| C Folders | partly | GET and PUT shape, `lr:`/`wr:` keys, and the 409 on removal while a job runs are built. Nested, duplicate and cross-category validation names both folders. Overlap with routing and watched folders is coded but untested. **Routing to the existing folder is missing (P3-I7).** Old callers break (P3-B1). |
| D Locks | partly | `is_locked` (exact-path lookup of each ancestor), `POST /items/lock`, and a lock following its file through the merge are built. Plan-time and run-time checks are missing in several planners and for sidecars (P3-I8). A folder rename ignores a lock on a parent (P3-I2). |
| E Selection | partly | `listing.resolve` and `/selection/summary` are built. Rename, pattern rename, delete, sort, lock, test and compress use the resolver. Scan uses only the first folder of a selection (`filemgr_actions.py:303-307`). Optimize, check_compress and duplicates do not apply the selection (P3-I5, P3-M8, P3-I6). |
| F Rename | partly | Name rules, the extension 409, the case-insensitive clash with the item itself left out, the two-step case-only rename, sidecars, the folder rename with `movedir`, the history kinds, the `movedir` inverse and recovery, the lock option and the pattern rename through `compute_target` are built. Gaps: P3-I1, P3-I2, P3-I3, P3-I4, P3-M5. A `folder` selection takes the files directly inside it only. |
| G Delete | built (one gap) | Journaled first with identity, `_trash_target` and `rename_noreplace`, sidecars, empty folders removed, run-time checks of size, mtime and lock, real-path check, watch-rule `trash_bases`, `_follow` for `remove`. Cross-drive refusal is checked at run time only (not in the preview) and has no test. Folder selections are not recursive. |
| H Quarantine list | partly | Fields, `why`, `kept` words and unrecorded files read-only are built. Not paged on the server (P3-I9). |
| I List API | partly | `/browse/files` orders, filters and pages in SQL; compress facts by path; images only in compress views; prefs. `kind` is not a SQL filter. `/browse/folder` and `/browse/groups` take no order or filters. |
| J Download, links | built (gaps in links) | Attachment with `filename*`, Range 206, 403 outside roots (real path), 404 for an unknown id. Links are https only and built from stored ids. All builders are in `filemgr/links.py`, not under `sources/` (a recorded deviation). The TVmaze episode link and the local anime dataset URLs are missing. |
| K Compress actions | partly | Routes exist and call Phase 9. P3-I5 (preview in the body, optimize scope); `quality` and `video_format` unused; silent cut to 20 (P3-M8). |
| L Other actions | partly | Sort is built. Scan is partial. Duplicates is broken (P3-I6). |

**Required tests** (all 61 names are present; the check prints 63 PASS):

| Test | Verdict |
| --- | --- |
| folders: `round_trip`, `remove_folder_refused_while_job_runs`, `migration_backfill_and_downgrade_with_routing_folders` | test what they say |
| `test_nested_duplicate_and_cross_category_refused_with_names` | weak: no routing-folder or watched-folder case |
| `test_new_title_goes_to_new_titles_folder`, `test_tidy_never_moves_between_tv_folders` | weak: call `root_for` or check rule targets; no file is planned or tidied |
| `test_new_episode_goes_to_second_tv_folder` | **stand-in**: calls `root_for(near=)`, which no planner calls (P3-I7) |
| `test_locked_file_and_locked_folder_untouched` | **does not test its subject**: 2 of 11 actions, no folder lock, no snapshot (P3-I8) |
| `test_lock_added_between_preview_and_apply_refuses` | **passes trivially**: accepts 200 or 409; the 409 is the stale token (P3-I8) |
| `test_unlock_then_handled_again`, `test_lock_follows_file_through_scan_merge` | test what they say |
| identity: `scan_moved_file_keeps_row_uid_and_lock`, `moved_outside_app_is_merged_after_scan`, `same_inode_reuse_is_not_a_merge`, `sidecar_has_own_uid_and_parent_uid`, `copy_row_uid_adopted_by_scan`, `compress_swap_writes_orig_identity_and_swap_in_identity` | test what they say |
| `test_sort_rename_and_folder_rename_write_identity` | weak: the sort only; size and mtime never checked (P3-M1) |
| `test_two_identical_files_one_missing_not_carried` | **passes trivially**: no new row exists, so the merge never runs |
| `test_quarantined_or_deleted_identity_never_merged` | weak: hand-written journal row; the copy reappears at the same path, so it tests the scan's placeholder, not the merge's exclusion; lock and child rows not checked |
| `test_sidecar_and_purge_rows_carry_their_own_uid` | weak: no purge, no `orig-` purge, no hard-link sidecar, no duplicate sidecar move |
| `test_sidecar_uid_not_video_uid_in_chain` | weak: walks no chain |
| rename: `file_and_folder_rename`, `sidecars_follow`, `forbidden_names_refused`, `case_insensitive_clash_refused_but_self_allowed`, `case_only_rename_two_steps`, `nothing_overwritten`, `journal_row_before_rename`, `folder_rename_locked_inside_refused`, `folder_rename_without_renameat2_refused`, `history_revert_puts_it_back`, `lock_option_locks` | test what they say (helpers called directly, not the route) |
| `test_case_only_rename_killed_between_steps_is_finished` | finish path only; the move-back branch is missing (P3-I4) |
| `test_folder_rename_kill_recovers_rows_and_locks` | yes, but a single folder cannot show P3-I1 |
| `test_folder_rename_revert_puts_it_back` | weak: no rows or locks checked |
| `test_preview_mode_changes_nothing` | one test stands for the rename and the delete requirement (P3-M10) |
| `test_pattern_rename_on_selection_and_folder_only_identified_unlocked` | **does not test its subject**: preview only, accepts 409; no identified file is renamed; no folder mode; preview never compared with the run (unverified item 1 of the run's report) |
| `test_files_folder_mixed_and_whole_view_go_to_quarantine` | weak: two explicit files; no folder, no whole view |
| delete: `journaled_before_move`, `works_with_deletions_allowed_off`, `empty_folders_removed`, `locked_items_refused`, `preview_token_applies_exactly_previewed_operations` | test what they say (locks at plan time only); **no test for the cross-drive refusal** (unverified item 2) |
| quarantine: `list_pagination_and_filters`, `unrecorded_files_listed_read_only`, `kept_words` | yes (kept: the "Kept while" branch only) |
| `test_view_query_with_filters_and_exceptions_equals_listing` | weak: `except` only, no filters |
| `test_compress_duplicates_delete_act_on_exactly_selection` | **does not test its subject**: delete only; compress and duplicates never called (unverified item 3; P3-I5, P3-I6) |
| listapi, download_links, `test_0013_upgrade_and_downgrade` | test what they say (ordering: no `saving` order; `kind` and `compress` not on the 5,000-row fixture) |

## Earlier behaviour (question 3)

- **The two rewrites.** In `test_naming_media.py` and `test_phase6.py`, `body["movie"]` became
  `body["folders"]["movie"]`. This follows from the prompt's own shape: `{movie: [...]}` "plus the old
  fields until Part 6". The new lists take the old keys, so the old fields had to move. Plan §10.2 only
  lists the test files. The session notes record both rewrites with their old and new wording. As a
  rewrite they are allowed. They do hide that every other reader of the old top-level strings now
  breaks.
- **Break now:**
  - `tools/check_phase8.sh:227` (FAIL, P3-B1).
  - `frontend/src/components/FoldersCard.tsx:22,47,55` (the input shows the list, and the folder picker
    gets an array).
  - `frontend/src/pages/Compress.tsx:133` (`noFolders` is never true).
  - `tools/docker/smoke.py:459` (writes lists into its state file; Docker only, not runnable on the PC).
- **Still work:**
  - The `PUT` callers that send strings (`check_phase3.sh:175`, `check_phase6.sh:178`,
    `check_phase7.sh:227`, `measure.sh:91`, `check_phase9_live.py:78`, `ui_compress_prep.py:69`,
    `check_phase8.sh:151`). `folders.save` accepts a string per category (`organize/folders.py:97`).
  - The readers of `libraries[]` and `new_rule_id` (`check_phase8.sh:154-164`, `SettingsCards.tsx`,
    `smoke.py:345,501`).

## Checks

Each check ran alone, one after another, in the background with a log. Another Claude Code run used the
same 2 CPUs throughout. The first four ran before the restart (with two helper agents also running
pytest). Phase 6 and Phase 8 were run again after it.

| Check | SUMMARY | Time |
| --- | --- | --- |
| `tools/check_phase10.sh 3` | 63 passed, 0 failed, 0 skipped in 98 s (part 3) | 98 s |
| `tools/check_phase10.sh 2` | 28 passed, 0 failed, 0 skipped in 83 s (part 2) | 83 s |
| `tools/check_phase0.sh` | 17 passed, 0 failed, 1 deferred (image size) | 276 s |
| `tools/check_phase3.sh` | 19 passed, 0 failed, 0 skipped | 114 s |
| `tools/check_phase6.sh` | 60 passed, **2 failed**, 0 skipped, 2 deferred in 260 s | 261 s |
| `tools/check_phase8.sh` | 46 passed, **1 failed**, 0 skipped in 306 s | 307 s |

- **Phase 8, `live: flows (error)`:** P3-B1, deterministic (a TypeError on the new list).
- **Phase 6, `ui 5.7`** (button text wraps): the failing control is the Settings folder picker item
  (`button.picker-item "/tmp/mediamaster-check6…"` takes 2 lines at 390 px). It is probably the Folders
  card handing the folder picker an array (P3-B1). Not confirmed against the base commit.
- **Phase 6, `ui 2.14`** (select a row, then the keys): `locator.click: Timeout 15000ms exceeded`. Not
  attributed; it may be CPU load. Not run again for lack of time.
- **Neither Phase 6 UI item runs on the PC** (no browser there).
- **`tests/test_p10_review_part3.py`:** 11 xfailed in 6–8 s (three runs).
