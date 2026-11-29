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
