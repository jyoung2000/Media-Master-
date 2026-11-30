# Phase 10 plan: response to the independent review

Response to `docs/audits/2026-11-29-phase10-plan-review.md` (commit `7133120`). One line per finding. Files are under `docs/plans/` unless the path says otherwise. "P2" to "P6" are the part prompts, `phase10-opus-part2.md` … `phase10-part6.md`. Minor items are numbered M1 to M10 in review order.

- B1: changed. Plan §5.2 (compress rows: original `orig-<uid>`, `swap_in` carries the file's uid, `aside`, `swap_out`, `rollback`, Phase 9 restore), §5.3 (chain rules), §5.5 (compress rows never superseded), §5.6 (`_current_path`/`_in_place` replaced; purge test); P3 §B (identity on every existing writer, `orig-` and `swap_in` rows); P4 §B, §D, tests (`test_compress_folder_renamed_then_purge_waits_for_proof`).
- B2: changed. Plan §3.4 (path claims; swap under the root lock from the signature check to the last rename), §3.8 compress_video row, §5.8 "in use"; P2 §B (`claimed_by`) and §C (compress), its test `test_compress_swap_is_one_locked_section`; P3 §D; P4 §D.
- B3: changed. Plan §5.1 (proof is size and mtime-or-fingerprint; dev and inode only rank; the scan merge), §5.3 steps 2 and 3 (rewritten as the review proposes), §6.5 step 1; P3 §B; P3 test `test_same_inode_reuse_is_not_a_merge`; P4 §B.
- I1: changed. Plan §3.4 (Pause not offered during `checking`; Stop sends SIGCONT then SIGTERM; encoder pid recorded and ended before `recover`), §3.8 row; P2 §C and tests `test_pause_during_check_not_offered`, `test_pause_during_check_verdict_unchanged`, `test_encoder_killed_before_recover`.
- I2: changed. Plan §5.3 step 2 and §5.8 (quarantine source uses `quarantine_copy_problem`, no Confirm); P4 §B.
- I3: changed. Plan §5.2 (`movedir` uid `dir:<dev>-<inode>`), §5.3 step 1 (two indexed queries, `(op, id)` index, copy rows never followed, `src` must match the expected place); P4 §B and its tests.
- I4: changed. Plan §5.5 (file-place rows only; compress, match, lock, setting and movedir never superseded; the restored change's row `undone`; `mark_reverted`, `counts_of`, `KINDS`, `REVERTIBLE_KINDS`, `restore` in the window); P4 §C.
- I5: changed. Plan §3.1 (`params`; the token is the plan hash, checked once at start), §6.8 (token with rules, folder map and choices as inputs; whole-token 409; per-item re-checks; upload kept in `.mediamaster-tmp`), §3.8 sort row; P4 §I, §J.
- I6: changed. Plan §3.4 (`.<name>.mm-partial` kept; chunked copy; `copy` row journaled; temporary files removed only through `discard_partial`, no second unlink), §3.8 rows; P2 §C.
- I7: changed. Plan §5.1 (the merge: after the walk, `N` deleted first, `G` keeps uid, match, lock and history; uniqueness; test); P3 §B.
- I8: changed. Plan §5.2 (sidecars: own uid and `parent_uid`, `0013`), §5.4 (sidecars by their own chains), §6.5 (never by stem); P3 §A, §B; P4 §I.
- I9: changed. Plan §4 (`lr:<id>` and `wr:<id>` keys; New files is a WatchRule), §6.2 and §6.8 (routing rules are the `routing_rules` setting; its writer refuses non-root destinations), §7 (`GET /libraries` `new` entries); P3 §C; P4 §G, §J.
- I10: changed. Plan §3.9 (compatibility until Part 5: synchronous answers, `?async=true`, `?wait=true` never hangs, each route's own `wait` shape), §11 Part 6b (the test helpers and tools listed); P2 §C; P5 intro.
- I11: changed. Plan §11.1 (new table: every item named by the review assigned to a part), §3.1 (`job_item.outcome` in `0012`), §3.6 and P2 (`GET /sizes` with its shape), §8.1 (`is_locked` stub in `filemgr/locks.py` returning `None`), §8.4 and §5.4 (restore routes in Part 4), §8.5 (`POST /selection/summary` in Part 3), §9.1 (`kind=image|video` for the view; `compress=` only the state filter); P3 §E; P4 routes; P5 §A.
- I12: changed. Plan §9.4 (menu items in the prompt's §8.5 order; folder Rename and Delete; Remove the approved duplicates; Restore original; library folder reason on Rename and Delete); UI_SPEC §2.6 (same); P5 §E.
- I13: changed. Plan §11 (one pytest call per part, items read from `--junitxml`; required test names; `6a` and `6b`); P2 to P6 check lines; `tools/check_phase10.sh` (part 1 checks added, part function names).
- I14: changed. Plan §3.2 and §3.4 (unfinished jobs are never pruned), §3.8 (maintenance split from the nightly `quarantine_clear`; `compress/purge` re-check at run time; compress restart paused in every mode), §4 (sizes updated when a row is marked done, and when recovery settles it); P2 §B and §C.
- I15: changed. Plan §8.2 (clash check excludes the item; case-only rename in two steps; folder rename needs `renameat2`, refused in words otherwise); P3 §F.
- I16: changed. Plan §5.8 (new row: "on another drive than its earlier place"), §12 (the test is written as copied outside the app, the deviation recorded); P4 test `test_moved_to_new_inode_found_by_fingerprint`.
- M1: changed. Plan §5.2, §5.10, §3.1 and §3.8 (`swap` becomes `swap_in`; `copy-sort` becomes `sort` with a copy strategy; `probe` added to §3.1; the registry holds every kind in Part 2 and Parts 3 and 4 add none); P2 §B.
- M2: changed. Plan §6.2 and §6.1 (`category` is `movie`, the code's name); P4 §H.
- M3: changed. Plan §1 (where each function lives; the status words `undoing`, `refused`, `rolled_back`, `purged`, `kept`; `full_hash_ok`).
- M4: changed. P2 has its response shapes inline (section "Shapes"); P3 §J has the link templates inline and §H the refusals inline; P6 lists prompt §13 under "Read first".
- M5: changed. Plan §11 says five implementation prompts, not four; `tests/test_p10_identity.py` is in the plan's §10.2 and in §11 (Part 3).
- M6: changed. Plan §9.3, UI_SPEC §2.2, P5 §B: one shortcut, **F8**, which focuses the bar (Alt+letter keys are not used).
- M7: changed. Plan §6.8 and P4 §J: an import's `setting` row is put back only while the current value equals its `dst`; otherwise that row is refused in words.
- M8: changed. Plan §6.7 (one copy and more than one place: the user picks; equal numbers: any pairing, fewest moves).
- M9: left. The prompt's file name `phase10-ui-part5.md` is harmless and is not renamed; it is named in plan §11 and in the check script.
- M10: changed. The Part 5 bundle script is not written: Part 5 and Part 6 reuse the Phase 9 measurement (`check_phase9.sh` item 20) (plan §11, P5 §K and check lines, P6 §C).

Not changed, because the review's notes say they are sound: the rename no-overwrite rule, migration numbers `0012` to `0014`, the column widths (with `job.kind` widened to 24 and `job.status` to 12), the event names, the settled decisions of §2 of the prompt, and the single deleter.

## Second review

Response to `docs/audits/2026-11-29-phase10-plan-review-2.md` (commit `5f24d52`). Files are under `docs/plans/` unless the path says otherwise. "P2" to "P6" are the part prompts; "UI" is `UI_SPEC.md`.

- N-B1: changed. Plan §6.8 (the token has two parts: `inputs_token` refuses the whole apply with 409 only when the backup, rules, folder map or choices differ; `step_token` in each `job_item` makes a changed file `stale` alone, and the others go ahead), §6.9 (last bullet), §3.1 (`step_token` column; `stale` added to the outcome words), §12 "Stale apply" (no import deviation recorded; sorts and restores keep the whole-token rule); P2 §A (`step_token`); P4 §J (Token and Staleness bullets), its deviations line, test `test_stale_step_refused_alone`; UI §8 (the stale words).
- N-B2: changed. Plan §3.4 "Temporary files" (a compress `.part` is removed only through `swap.discard_part`, under `QUARANTINE_LOCK`, only while `part_removable`, and stays when it returns False; `discard_partial` keeps its name check; other temporary files go through `executor.discard_app_file`), §3.8 (compress_video, compress_test, backup_export and speech_model rows); P2 §C (compress video Stop, compress test, speech model), §B (copy partial), the rules line; P4 §I (export temporary file).
- N-I1: changed. Plan §3.9 (compatibility: each route keeps its default; routes answering 202 or `started` today still answer at once; any wait returns on a terminal, paused or queued-behind-paused job), §3.5; P2 §C compatibility rule.
- N-I2: changed. Plan §3.4 "Start-up order" (one statement, four steps, the same words in P2 §B), the encoder bullet; P2 §B `recovery.py`; test `test_start_up_order`.
- N-I3: changed. Plan §3.4 "Path claims" (only writers and the compress and optimize queues claim; `claimed_by(path, asking_job_id)` covers a folder's contents; a job's own claims never refuse it; `recover_on_boot()` rebuilds the claims); P2 §B; P3 line 58; test `test_path_claims_refuse_writers` extended.
- N-I4: changed. Plan §3.1 (`lock_keys` in `params`, no column), §3.4 "Several jobs and writer locks" (keys `lr:` and `wr:`; a paused job releases its locks and keeps its claims; Resume re-checks each item; `runner.writer_lock(keys)`); P2 §A and §B (`start(..., lock_keys, ...)`, keys); P3 line 7 and the folder-removal lock key; test `test_paused_job_releases_locks`.
- N-I5: changed. Plan §3.4 and P2 §B: lock order (writer locks in sorted key order, then `QUARANTINE_LOCK`; no writer lock is asked for while holding `QUARANTINE_LOCK`).
- N-I6: changed. Plan §3.4 (Pause and the change to `checking` under one lock; SIGSTOP only to the recorded encoder pid; paused time subtracted from `elapsed` and `wall`; `service.stop` sends SIGCONT first), §3.8 compress_video row; P2 §C (Pause, Stop, the one-lock rule, the compress test's check rule).
- N-I7: changed. Plan §5.2 (compress rows: `aside`, `swap_out`, and the original's `restore` row with the file's uid, no `swap_in`), §5.3 (`aside` ends the chain; `swap_out` is not a place step; a restore from the `orig-<uid>` copy starts the chain again), §5.6 (Phase 9's order: aside, original back, set-aside removed last, rollback on failure); P4 "Restore original" bullet and chain rules. UI §8 already shows that order.
- N-M1: changed. P2 `test_pause_timing`: readers and copies 2 s, a sort between items 5 s, a suspended encode 1 s (plan §3.4 already said so).
- N-M2: changed. Plan §3.4 test and P2 `test_pause_during_check_verdict_unchanged`: a Pause requested in `checking` returns 409 with the words, and the verdict equals the unpaused run (limit not patched).
- N-M3: changed. Plan §3.5 and §3.10 now follow §3.9 (synchronous answers wait; at-once answers stay at once; a job's own thread ends with the job).
- N-M4: changed. Plan §3.4 and P2 §B: "Readers: any number, at most one per kind per root".
- N-M5: changed. Plan §3.8 compress_video row (one activity job per queue run; items added to a running queue go to a new queued job; the encoder pid is in the running job's `params`); P2 §C (the same).
- N-M6: changed. Plan §3.3 rule 6 and P2 `test_registry_has_every_kind` (covers `speech_model`, `dataset_refresh` and `probe` without a fixture job).
- Found while reading P2 as its builder (not in the report): P2 §B says what a queued job becomes at restart (a queued writer is `paused`, a queued reader is `stopped`), and plan §3.4 says the same; `reconcile(root, walk)` defines `walk`; `sizes` finds a New files folder through `watch_rule.path`; `start()`'s `lock_keys` are derived from the folders of the items; `GET /jobs/{id}/items` takes `outcome` in plan §3.6 and P2 §C (P4 and P5 already used it); P3 line 7 names `lock_keys` and `writer_lock`; P6 Pause wording (2 s reader and copy, 5 s sort, 1 s encode, not offered during the check); UI §2 "Checking a compressed file" note.
- Left: none. Every Blocker, Important and Minor finding of the second review is changed.

## Third review

Response to `docs/audits/2026-11-29-phase10-plan-review-3.md` (commit `52c7e17`). Each finding was checked against the code first; the line numbers the report gave were right except where noted. "P3" and "P4" are the Part 3 and Part 4 prompts. "UI5" is `phase10-ui-part5.md`. Part 2's prompt and `tools/check_phase10.sh` were not edited.

- A (review 2 slip 1): changed. P4 §I: "thirteen keys", with `stale` listed.
- A (review 2 slip 2): changed. P4 Read first item 3 ("records the staleness rule"); P4 "Record in session-notes.md" loses the whole-apply 409 clause (plan §12 says no import deviation).
- B-1: changed. Plan §5.2 `swap_in` row (`src` is the `.mm-compress.part` path; the original's path is the `src` of the `orig-<uid>` row) and §5.3 step 1; P4 §B `swap_in` bullet.
- B-2: changed. Plan §5.3 step 1 (only the eight step ops; every other op skipped; a `rollback` is a step only when its `undoes` row is a step of the chain; the change's own row is its first step row); P4 §B (the same list, with its reasons); P3 §B (the swap's `rollback` rows carry `orig-<uid>`); plan §5.2 `rollback` row.
- B-3: changed. Plan §5.2 "Change kinds" (which part adds each kind to `KINDS`, `WINDOW_KINDS`, `REVERTIBLE_KINDS`, `WORKING`; `movedir` in `counts_of`, `_inverse`, `_run_steps`, `REVERSIBLE_OPS`); P3 §F first bullet; P4 §C "History code" (`import` in three lists, `restore` in two).
- B-4: changed. Plan §8.2 and P3 §F: the hidden name is `.<name>.mm-rename`, no discard function accepts it, kill-and-recovery rules; P3 test `test_case_only_rename_kill_keeps_the_file`.
- I-1: changed. Plan §8.3 and P3 §G: the trash is `<parent of its library folder>/.mediamaster-trash` through `executor._trash_target`; New files folders use their watch rule folder; `trash_bases` extended.
- I-2: changed. Plan §5.1 and P3 §B: `G` leaves out done `quarantine` and `delete` rows; `first_seen_at` = scan start time; child rows move to `G.id`; P3 test `test_quarantined_or_deleted_identity_never_merged`.
- I-3: changed. Plan §5.6 and P4 §D: the purge needs size, mtime and fingerprint equal (`quarantine_copy_problem`); P4 test `test_compress_middle_edit_with_same_fingerprint_keeps_original`.
- I-4: changed. Plan §5.2 (a reversal row carries the reversed row's uid, except that the `orig-<uid>` reversal carries the file's uid); P3 §B.
- I-5: changed. Plan §5.2 `movedir` row, §8.2 (locks refuse, prefix rewrite, kill order), §8.3 (`_follow` sets `gone_at` for `remove`); P3 §F (refusals, rewrite, `_settle_pending`, `_follow`), P3 §G; P3 tests `test_folder_rename_*`; P4 §F points to it.
- I-6: changed. Plan §6.5 step 3 (grouped by size and fingerprint, paired by count, ambiguous otherwise, no walk); P4 §I step 3 with the same rule and a stored fingerprint.
- I-7: changed. Plan §6.8, §6.9, §11.1 (`POST /backup/import/{plan_job_id}/plan`; `apply` takes `plan_job_id`; the shapes of `rules`, `folder_map`, `choices`; 404 wording); P4 §I, §K and the summary; UI5 (import paragraph); UI_SPEC §8 (import bullets).
- I-8: changed. Plan §6.8 (`_inverse` and `_run_steps` cases for `setting`, `match`, `lock`; `REVERSIBLE_OPS`; `_settle_pending`); P4 §J (the same, and the `root:<id>:<flag>` keys write `library_root` columns).
- I-9: changed. Plan §5.2 (`fingerprint` and `hash` written together) and §5.3 step 2 (expected fingerprint is `fingerprint`, else `hash`); P3 §B; P4 §B `prove`.
- I-10: changed. P3 Check lines (three groups, node ids); P4 Check lines (six groups, including the Part 2 and Part 3 files it depends on); plan §11 (groups, not one call).
- Minor, `uid` length: changed. Plan §5.2 and P3 §A (`String(40)`).
- Minor, prefix test: changed. Plan §5.3 and §8.2; P4 §B (`expected == src or startswith(src + "/")`, `LIKE … ESCAPE`); P4 test `test_prefix_test_escapes_underscore`.
- Minor, same-inode test: changed. P3 Tests (different bytes; the inode reuse is asserted, else `pytest.skip`).
- Minor, token and mtime: changed. Plan §8.3 and P3 §G (the run re-checks size and mtime).
- Minor, Phase 8 words for unrecorded files: changed. P3 §H (a directory listing of each `trash_bases` folder, paged; never a library).
- Minor, default of `lock`: changed. P3 §F (the API default is false; the UI sends `true`, Part 5).
- Minor, P4 line numbers: changed. P4 Read first item 5 (no `swap.py:526-576` Restore original; `_run_steps`, `_swap_out`, `_roll_back`) and §D (`_in_place` at `:694-707`, `replacement_problem` at `:675-691`).
- Minor, P4 contradicts itself on restore: changed. P4 §B "Who does what": `plan_restore` finds the places; the executor is `_run_steps` and `_roll_back`; there is no second restore executor.

Found while reading P3 and P4 as their builders (not in the report):
- Plan §6.5 and P4 §I: with two records and one copy, `choices` needs a `null`; written.
- P4: the restore and import jobs name their `lock_keys` (P3 intro's rule); written.
- P4 "Tests": the rewritten Phase 8 and 9 overlap tests are named (four), with the grep that finds any more; written in plan §11 and P4 Check lines.
- P3 Tests: "restore" in the lock test means the existing quarantine restore, not the Part 4 route; written.
- P3 Tests: four folder-rename and case-only tests added, and one scan-merge test for quarantined identities, because the corrections need them.

Left: none. Every Blocker, Important and Minor finding of the third review is changed.

## Fourth review

- R4-B1 (the chain ends early after a revert; `undone` rows skipped, their reversals read): changed. Plan §5.3 step 1 and "Steps" (every row that ran is followed, `undone` and `superseded` included; a stopped chain goes on to step 3); P4 §B (the same, and the step list); tests `test_revert_newer_then_older_follows_reversal` and `test_restore_original_after_extension_change_chain_restarts` (plan §5.11 cases 3 and 5).
- R4-I1 (sidecar and purge rows carry another file's `media_file_id`): changed. Plan §5.2 "Which uid a row carries" (sidecar rows carry the sidecar's uid; purge `delete` rows carry the uid of the `quarantine` row they act on); P3 §B (the same, with the two `history.py`, `apply.py` and `executor.py` lines); tests `test_sidecar_and_purge_rows_carry_their_own_uid` and `test_sidecar_uid_not_video_uid_in_chain`.
- R4-I2 (`restore` made revertible and window-counted, with no inverse for `aside` and `swap_out`): changed. Plan §5.2 "Change kinds" (the table of kinds: `restore` in the window and revertible only with no `aside` or `swap_out`; `REVERSIBLE_OPS` gains `restore`); plan §5.5 (`window_ids` leaves such a batch out; `why_not` NOT_KIND); P4 §C (the `_inverse` and `_run_steps` restore case, and the two tests).
- R4-I3 (where Restore original puts the original after a folder rename): changed. Plan §5.6 "Where the original goes after a folder rename" (the `orig-<uid>` row's `src`, rewritten through later `movedir` rows; never recreated by guess); P4 §D bullet; test `test_compress_folder_renamed_then_restore_original_goes_to_new_folder`.
- Minor, the revert of a folder rename rewrites rows and locks: changed. P3 §F (the inverse rewrites `media_file.path`, `unit_path` and `lock.path` from `dst` back to `src`); plan §5.2 movedir row.
- Minor, the line number for `_in_place` in plan §5.6: changed. `_current_path` `:659-672`, `replacement_problem` `:675-691`, `_in_place` `:694-707` (`compress/swap.py`).
- Minor, a stopped chain is not "cannot be found" until step 3 finds nothing: changed. Plan §5.3 step 1; P4 §B; the test list (`test_chain_stops_when_src_is_not_expected_place` now goes to step 3).
- Found while walking the cases (not in the report): copy, hard-link and symlink rows need a new uid made at journal time, adopted by the scan that first lists the path (plan §5.2 table; P3 §B; test `test_copy_row_uid_adopted_by_scan`); `uncopy`, `unhardlink`, `unsymlink` end the chain of the copy they remove, and `delete` ends it as a permanent delete (plan §5.3; P4 §B); a case-only restore runs the two steps through the hidden name and its target check ignores the file itself (plan §5.4; P4 §B).
- Found while walking the cases (not in the report): the kinds in each set were not written out. Plan §5.2 "Change kinds" now has a table of `KINDS`, `WINDOW_KINDS` and revertibility for every kind, and test `test_kind_sets_after_part4` checks it.
- New: plan §5.11 is the walk-through table of the ten cases, traced on paper against the code's row kinds; each case is a Part 4 test under the name in its brackets (P4 §B).
- Not done in this pass: the revert routes of Phase 8's `mark_reverted` and `counts_of` against `superseded` (the review's "not checked" list; to be checked in Part 4's own tests); the scan's handling of a moved file's identity beyond plan §5.1 (unchanged); Parts 2, 5 and 6, `tools/check_phase10.sh`, `docs/plans/phase10-opus-part2.md` and UI_SPEC (out of this pass's scope).

## Fifth review

- R5-I1 (the inverse of a `restore` row is journaled backwards, and leaves two `done` quarantine rows so a purge could delete a file whose change is revertible): changed, by the reading that cannot lose a file. A change with a `restore` row is not revertible and gets no reversal row; its files come back by deleting them again (a new `remove` change) or by "Restore this name and place" on an earlier change. Plan §5.2 Part 4 bullet, §5.2 restore row, §5.5 (new bullet with the words), §5.8 row, §9.7; P4 §C History code and the test list; the report's replacement wording was not adopted.
- R5-I2 (an original folder renamed since is never in the chain, so the restore recreated the old folder): changed. Plan §5.4 new bullet "the original place" (the change's `src` rewritten through later `movedir` rows by prefix); plan §5.8 row; P4 §B `plan_restore` and test `test_quarantine_restore_after_folder_rename_goes_to_new_folder`; §5.11 case 12.
- R5-I3 (a sidecar of a copy, hard-link or symlink sort had two uid rules, and `duplicates/executor.py:769` was missing): changed. Plan §5.2 "Which uid a row carries" and the copy row; P3 §B (`:769` added; move and quarantine carry the sidecar's uid, copy-kind rows a new uid); test `test_sidecar_and_purge_rows_carry_their_own_uid` extended.
- R5-I4 (the redo of an `uncopy`, `unhardlink` or `unsymlink` had no rule, so the chain said "removed" while the link was back): changed. Plan §5.3 Steps and P4 §B Steps (redo rows restart the chain; "removed" answer words); plan §5.2 copy row and P3 §B (a gone `N` row is revived at its path); §5.11 case 13; test `test_walk_hardlink_undo_revert_then_restore`.
- R5-I5 (`compress` in the kinds table could be read as not revertible): changed. Plan kinds table: `compress` stays in `REVERTIBLE_KINDS`, revert is Phase 9's Restore original gated by `_compress_why_not`.
- R5-I6 (a case-only rename killed between its two steps was not finished or put back): changed. P3 §F and plan §8.2: both `move` rows are journaled `pending` before step 1; `recover_interrupted` settles the pair as one unit; test `test_case_only_rename_killed_between_steps_is_finished` (plan §5.11 case 7 names it).
- Minor, `undoing` rows: changed. Plan §5.3 step 1 and P4 §B: `undoing` followed like `undone`, `kept` on any row like `done`.
- Minor, case 10's words: changed. Plan §5.11 case 10 answers "The originals were cleared from quarantine, so this can't be restored." (`_compress_why_not`).
- Minor, the restart wording in plan §5.3: changed to P4's wording.
- Found while tracing (not in the report): a removal row (`unhardlink` and the others) keeps the copy row's `dst` and not its `src` (`organize/apply.py:939-941`), so the chain matches it on `dst`; plan §5.3 and P4 §B say so.
- Found while tracing (not in the report): the restore row's `restore` change has no safe reversal (R5-I1), so `restore` is not in `REVERSIBLE_OPS` at all; the import's `movedir`, `setting`, `match` and `lock` stay in it (plan §6.8, P4 §J). A `restore` change's revert is `NOT_REVERTIBLE_RESTORE` (new words, the same in plan §5.5, §9.7, P4 §C); the `aside`/`swap_out` batch keeps NOT_KIND, as today.
- Kinds table (question 3): plan §5.2 table rewritten with the column "reverted by" (today and after Part 4) for every kind; checked against `history.py:35-46` (`KINDS`, `WINDOW_KINDS`, `REVERTIBLE_KINDS`, `REVERSIBLE_OPS`) and `api/history_routes.py:105, 145`. P3 §F and P4 §C use the same sets. Phase 9's Restore original is unchanged: `restore` kind with `aside`, `restore`, `swap_out` rows, not revertible, NOT_KIND.
- Not done in this pass: `docs/plans/phase10-ui-part5.md` (line 70: "Revert and Restore as UI_SPEC v4 §8 says") needs the NOT_REVERTIBLE_RESTORE sentence at its own pass; UI_SPEC.md; `docs/plans/phase10-opus-part2.md`; `tools/check_phase10.sh` (out of this run's scope).
