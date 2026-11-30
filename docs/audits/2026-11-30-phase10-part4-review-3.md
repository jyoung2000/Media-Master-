# Phase 10 part 4: third independent review (fix pass D and the merged back end)

Reviewer: Claude Code (Opus 5.5), cloud copy, 2026-11-30, 07:37Z to 08:21Z. The branch reviewed is the merged state at `56b23c5`: Parts 2 to 5, fix passes B, C and D, and the shutdown fix. No product code was changed in this run.

Reproduction tests are in `tests/test_p10_review_part4_3.py`. There are seven, each marked `@pytest.mark.xfail(strict=True, reason="<id>")`. Run with `--runxfail`, each one fails on the assertion its docstring names, not on an error (checked). Run normally: `7 xfailed in 6.2 s`.

**The orchestrator must add `tests/test_p10_review_part4_3.py` to `tools/check_phase10.sh`.** Part 1 checks that every `tests/test_p10_*.py` is named in the script, and I was asked to commit only this report and the test file.

## 1. Verification of fix pass D

| Finding | Verdict | Evidence | Variations tried |
| --- | --- | --- | --- |
| **R2-B1** (a restore moves a different, identical file) | **Fixed as the rule says. The rule still lets a later copy move while the record's file sits elsewhere unscanned (R3-B1).** | `merge.py` no longer writes `first_seen_at`. `follow.find` (`restore/follow.py:214-245`) follows the rule: T is `same_content_rows` (size, then the stored fingerprint, or one computed for a live row that has none; a gone row without one counts as a match; more than 50 rows means "cannot be told apart"). T empty: missing or unchecked. One row: `_is_the_file` checks live, inside the roots, `first_seen_at >= since`, no journal rows, `proves`. Two or more: ambiguous. Fix D's eight R2-B1 tests pass (part 4: 74 passed). No route lets a user pick an ambiguous candidate (`candidates` are only listed), so every refusal moves nothing. | See the table in §1.1. Thirteen scenarios were run with real scans (`scan_rule`), plus code reading. |
| **R2-I1** (a hostile backup exhausts memory) | **Fixed: memory is now bounded.** The bound is higher than the notes say (R3-M5). One budget is wrong (R3-M3). | Unknown keys are dropped as each record is read (`_known`). Lines are at most 64 KiB, and the total is at most 128 MiB uncompressed (`_lines`). The surplus-record check runs before a record is held. | See §1.2. |
| **R2-I2** (a move revert does not supersede newer rows) | **Fixed.** One minor follow-on (R3-M6). | `revert_ops` calls `_supersede_after_move_revert` (`organize/apply.py:640`). It supersedes the file's later move, quarantine and restore rows of other batches, and superseded rows are filtered out. | (a) Sort, rename, revert the sort, then revert the rename: refused with NOTHING_TO_REVERT, nothing moves (fix D's test, passes). (b) Sort and two renames, then revert the sort: both renames are `superseded`, each revert is refused, and the file stays at s0. (c) A revert whose rows are all superseded: `RevertRefused(NOTHING_TO_REVERT)`. The History preview answers 409 (fix D's test). (d) Folder rename F→G, then a per-file rename inside G, then revert the folder rename. `movedir` rows are not superseded (correct: the file moves with its folder). The per-file revert then targets `F/a`, through `original_place`, which is right (code reading plus the existing movedir tests). (e) Revert the revert of the sort: the file goes back to the rename's place, but the rename row stays `superseded` and cannot be reverted (R3-M6). |
| **R2-I3** (`/items/restore` skipped the window) | **Fixed.** | `restore_items` (`api/history_routes.py`) calls `_check` per file. A refused file is listed in `refused`; if every file is refused the answer is 409. Fix D's two tests pass. | A mixed selection (fix D's test). `/quarantine/restore` is still not windowed, as plan §8.4 says. |
| R2-M1 | Fixed | `test_r2_m1_…` passes (part 4). | |
| R2-M2 | Fixed (by the R2-B1 change) | `_merge` keeps `first_seen_at`, so the keeper tie-break in `duplicates/rank.py` sees the insert time again. | Code reading. |
| R2-M3 | Fixed | `stopped_status` is used by restore, and `revert_ops` finishes `partial` on a stop. Fix D's test passes. | |
| R2-M4 | Fixed | Revert and Undo jobs pass one item per planned file (fix D's test). | |
| R2-M5 | Fixed | `recover_interrupted` supersedes on settling a restore row (fix D's test). | |
| The `test_accuracy_sequence_per_kind` flake | **Cause found and reproduced deterministically: R3-I2.** | See §2. | |
| `test_phase7.py::test_speech_is_off_by_default_and_imports_nothing` | **A test-isolation question only. The app does not import the engine when speech is off. Not reproduced at HEAD.** | In a fresh process (scratch test, not committed), app start-up through the `client` fixture plus GET `/speech`, `/settings`, `/nfo`, `/activity` and `/history`, then 2 s idle: neither `onnxruntime` nor `mediamaster.speech.engine` is in `sys.modules`. The engine is imported only in `speech/worker.py` `_load`, `_unload` and `_process`, which run only when detection runs. At HEAD the test counts only modules imported during its own requests (fix B, `ed4acdc`), so an earlier import cannot fail it. It passed after `test_engine_helpers` and the worker test had imported the engine (3 passed), and after `test_history.py` plus `test_phase8_review.py` (36 passed). Fix D's note describes the pre-fix-B assertion. | |

### 1.1 R2-B1: what each attempt did

Every scenario sorts X (`incoming/x.mkv` to `X (2001)/x.mkv`, journaled as the app does), scans with `scan_rule`, and restores through `follow.plan` / `follow.run`. "Moved" lists the files whose bytes changed place.

| Scenario | Answer | Moved | Right? |
| --- | --- | --- | --- |
| Twin Y (older) moved by hand and merged; later X deleted | NOT_FOUND | nothing | yes (fix D's test) |
| X deleted and twin moved before one scan (two gone rows prove the new path) | AMBIGUOUS | nothing | yes (fix D's test) |
| Three identical files (X plus two older twins), X deleted | AMBIGUOUS, both listed | nothing | yes (fix D's test) |
| A copy C made after the sort, then renamed by the app (it has history); X deleted | NOT_FOUND | nothing | yes |
| A hard link L made after the sort and scanned while X was there; then X deleted | ok: L moved to s0 | L (same inode) | yes by the rule; L's own row is left live at the empty path (R3-M2) |
| A hard link made before the sort (an older row); X deleted | NOT_FOUND | nothing | yes |
| X moved by hand to a second watched library folder; source scanned first | merge carries X's uid; restored from its new place | X | yes |
| The same; destination scanned first | **no merge (new uid)**; restored by step 3 as the lone new row | X | the file is right, but its uid and lock are lost (R3-I1) |
| The same, with an older identical twin in the library; source first | uid carried; X restored | X only | yes |
| The same, with the twin; destination first | AMBIGUOUS (X's new path, Y) | nothing | yes (refused, twin untouched) |
| **X moved by hand, not scanned yet; a copy of X made after the sort and scanned** | **ok: the copy is moved to s0** | **the copy** | **no (R3-B1)**: X's own row is still live, so the merge never had its chance |
| A twin in quarantine | not run | | Code reading: a quarantined twin has a `quarantine` row with its uid, so `_has_history` rejects it as the lone row; with another row it is ambiguous. A quarantined *record* is QUARANTINE_BAD before any search (P4-B2). |
| Zero-byte X, deleted; an unrelated empty placeholder appears later | ok: the placeholder is moved to s0 | the placeholder | no (R3-M1) |
| Files under the 2 MiB sample | all scenarios above use 500 to 900 B files; the fingerprint covers the whole file | | yes |
| X changed in place (same size, one byte flipped) | CHANGED | nothing | yes |
| X changed in place, then moved by hand (merged by mtime), with a pristine copy made later | CHANGED (X's own row answers first) | nothing | yes |
| One gone row proves two new paths (X moved, plus a `cp -p` copy) | AMBIGUOUS, both new paths | nothing | yes |
| Two gone rows prove one new path (a later twin deleted, X moved, one scan) | AMBIGUOUS listing one path | nothing | safe; the words name one file (R3-M4) |
| More than 50 same-size rows | AMBIGUOUS without reading | nothing | yes (fix D's test) |

### 1.2 R2-I1: hostile backups

Each file was generated by a scratch script in `$SCRATCH/bk`, then read by `read_backup` in a fresh process. The figure is peak RSS growth (`ru_maxrss`).

| File | gzip size | Answer | Peak RSS growth | Time |
| --- | --- | --- | --- | --- |
| 300,000 minimal records (the header cap) | 2.7 MB | accepted | +273 MiB | 15 s |
| 54,000 records, each with a match of 1,000 episode numbers (0) | 0.77 MB | accepted | **+514 MiB** | 14 s |
| 23,000 records with 16 external ids of 256 B and a 1,000 B title | 2.2 MB | accepted | +171 MiB | 2 s |
| 1,900 records with an unknown key holding 21,000 `[]` | 0.41 MB | accepted (key dropped) | +0 MiB | 4 s |
| 48 rules of 4,001 values (under both budgets as documented) | 0.5 KB | refused, too large | +0 | 0 s (R3-M3) |
| Deep nesting (30,000 levels in one line) | small | refused, damaged (RecursionError caught) | +0 | 0 s |
| Duplicate keys (`"type"` twice; the last wins) | small | refused, damaged | +0 | 0 s |
| Truncated (first half of the gzip) | | refused, damaged | +0 | 0 s |
| Bomb: 3,000 lines of 65,000 spaces | small | refused at the first line | +0 | 0 s |
| One byte over the limit (`MAX_FILE` set to the file's size, then minus 1) | | accepted at equal, refused (too large) at one over | | |
| An extra gzip member after the trailer | | refused, damaged | | |

The format is gzip only. A zip is refused as an unreadable gzip. Multi-member gzip is streamed and counted against the same 128 MiB.

`plan.build` was not measured. The numbers above are `read_backup` alone.

## 2. New findings

| Id | Where | What goes wrong | Reproduction | Expected fix |
| --- | --- | --- | --- | --- |
| **R3-B1** | `backend/mediamaster/restore/follow.py:216-221` (`find` step 1 falls through to step 3) and `:240-243` | **A restore moves a later copy while the record's own file is elsewhere, not yet scanned.**<br><br>X is sorted. The user copies X into the library, and the scan gives the copy its own row (after X's last place, no history). The user then moves X by hand, with no scan yet. X's own row is still live at its old path. Step 1 reads "missing" for it, and step 3 finds the copy as the only row of T. The copy is moved to X's original place, and X stays where the user put it.<br><br>This is the R2-B1 harm: an identical file that is not the record moves into the record's place. The rule's "a later, history-free copy is the file" holds only when the merge has had its chance, and here it has not. No bytes are lost, but the user's copy leaves the folder they put it in. | `test_r3_b1_a_later_copy_is_not_restored_while_the_records_own_row_is_unscanned`. Output: `AssertionError: the copy was moved to …/incoming/x.mkv; X is still at Moved/x.mkv` | When step 1 found a live row of the record's uid whose file is missing, answer UNCHECKED ("Scan {folder}, then try again", the folder of that row) and do not search.<br><br>Wider form: restore a lone candidate only when every enabled watch folder has been scanned since the record's row went gone. That also covers a file moved into another watched folder whose scan has not run yet. |
| **R3-I1** | `backend/mediamaster/filemgr/merge.py:88-96` (`merge_moved`: N is only `first_seen_at == scan_start`) | **A file moved by hand between two watched folders loses its uid, lock and history when the destination folder is scanned first.**<br><br>The destination scan creates the new row while the old row is still live, so there is no pair. The source scan marks the old row gone, but the new row is not "this scan's". No merge ever happens.<br><br>The lock stays on the old, empty path, so the moved file is **unlocked**: a sort, compress or duplicate removal can then act on a file the user locked. Plan §5.1 promises the merge "between two watched folders". Each rule runs on its own timer, so the order is arbitrary. | `test_r3_i1_a_locked_file_moved_to_another_watched_folder_keeps_its_lock_whatever_the_scan_order`. Output: `AssertionError: the file got a new uid (no merge)`; the lock check fails as well. | In `merge_moved`, take as N every live row first seen since the gone rows' `last_seen_at` that has no journal history (or keep a table of unmerged new rows), not only this scan's rows. The same uniqueness rules apply. Alternatively, run the merge once over all rules after a scan pass. Test both orders. |
| **R3-I2** | `backend/mediamaster/activity/runner.py:356` (`start`: `self._publish(job_id)` after the `with self._mu:` block) and `:289-295` (`_publish` reads, then publishes); `backend/mediamaster/events.py:56-69` | **A stale job snapshot is delivered after the job's final state.** This is the cause of the `test_accuracy_sequence_per_kind` flake.<br><br>`_publish` reads the job row in a new session and then calls `bus.publish`. The seq is assigned in `bus.publish` call order (on the loop, P2-M4), but the read and the publish are not atomic. The request thread in `start()` reads "counting" (percent null) and can be descheduled before `bus.publish`. Meanwhile the job thread publishes "running" or "done". The old snapshot then arrives last, with a higher seq, and a UI that trusts seq shows a finished job as running.<br><br>The same pattern sits at every `_publish` called outside `_mu` from a thread other than the job's: `pause()` at `:672`, resume and stop, the `checkpoint` publishes at `:569` and `:583`, and `_run` at `:494`. | `test_r3_i2_the_last_job_event_is_the_final_state` holds the request thread between its read and its publish until "done" is out. Output: `AssertionError: [('counting', None), ('done', 100), ('counting', None)]`. It is deterministic, not timing-based. | Make each snapshot's read and its publish one step: a runner-wide publish lock held across `new_session()`, `_job_dict` and `bus.publish`. A later read then always sees newer state, and it is published later. Add a per-job revision as well, incremented in `_persist` and carried in the event, so that `_deliver` (or the client) drops an event older than the last one delivered for that job. Then remove the flake allowance from the accuracy test. |
| R3-M1 | `backend/mediamaster/restore/follow.py:251-271` (`same_content_rows`), `:274-285` | A zero-byte record has nothing to prove: every empty file matches its size and fingerprint. The first unrelated empty file that appears after the record's last place (a placeholder) is moved into its place. The same holds for any content that is common across files. | `test_r3_m1_an_unrelated_empty_file_is_not_restored_as_an_empty_record`. Output: `the placeholder was moved to …/incoming/x.mkv` | Treat `size == 0` (or below a small floor) as "cannot be told apart": NOT_FOUND, or AMBIGUOUS with the live paths. |
| R3-M2 | `backend/mediamaster/restore/follow.py:560-566` (`follow_rows`) | When step 3 restores a lone candidate C, the record's row is moved to the target, but C's row stays live at the empty path. The next scan marks it gone. A gone row with the record's size, mtime and fingerprint then sits beside the record. If the record is later moved by hand, two gone rows prove the new path, so the merge refuses: the record loses its uid, lock and history. Until that scan, the Files list shows a file that is not there. | `test_r3_m2_after_restoring_a_candidate_the_record_still_merges_on_a_later_hand_move`. Output: `the copy's row is still live at copy/x.mkv, which is empty now` (the later-merge assertion fails too, checked separately). | In `run`, when `fr.place` belonged to another uid's row, merge that row into the record's (move its children, delete it, as `_merge` does) in the same transaction as the move. |
| R3-M3 | `backend/mediamaster/backup/format.py:148-160` (`_Nodes`), `:356` | `_Nodes.rule` is never reset between rules, so MAX_RULE_NODES (4,096) is the budget of all the rules together. The 200,000 total never applies. A real backup with, say, 1,500 folder locks plus 3,000 values of routing rules is refused as "too large". The writer does not apply this budget, so the app can export a backup it will not import. | `test_r3_m3_two_rules_each_under_the_per_rule_budget_are_accepted`. Output: `RecordError: the rules hold more data than one import can keep` | Reset `nodes.rule = 0` at the start of `check_rule`, and apply the same budgets in the writer, so an export that cannot be imported is refused when it is written. |
| R3-M4 | `backend/mediamaster/restore/follow.py:288-298` (`_ambiguous_or_missing`) | When T has two rows but only one is live, the answer is "More than one file matches this one: N/x.mkv. Choose which to restore." It names one file, and nothing in the UI can choose. Nothing moves, so this is about the words only. | `test_r3_m4_ambiguous_names_more_than_one_path`. Output: the reason quoted, with one candidate. | With fewer than two live paths, use words that say the file cannot be told apart from a file that is gone, e.g. "mediaMaster can't tell this file apart from another one: N/x.mkv." Or answer NOT_FOUND. |
| R3-M5 | `backend/mediamaster/backup/format.py:342-347` (`episodes` kept as a Python list), plan §6.4 and the fix D notes | The import's memory bound is about twice the notes' figure. A 0.77 MB backup with 54,000 records of 1,000 episode numbers held +514 MiB in `read_backup` (fix D notes: worst 291 MiB). `plan.build` adds to this; not measured. | Measured by script (§1.2), no pytest: a memory test at this size takes about 15 s and 0.5 GB. | Keep `episodes` as a tuple (or `array('I')`) and cap the episode numbers per import, as for rule values (e.g. 1,000,000). Correct the figure in plan §6.4 and the notes. |
| R3-M6 | `backend/mediamaster/organize/apply.py:1343-1415` (`revert_ops`; `_REVIVED` only revives Undo rows and `revive` only a restore's) | Reverting a revert does not bring back the rows the first revert superseded. Sort, rename, revert the sort, revert that revert: the file is back at the rename's place, the sort row is `done`, but the rename row stays `superseded`. History therefore shows the rename as not in effect, and its revert answers NOTHING_TO_REVERT. No wrong move: Restore and reverting the latest change still work. | Scratch test (not committed): the rows after the revert of the revert were `done superseded`, and the rename's revert was refused with NOTHING_TO_REVERT. | When a revert row is reverted, call `follow.revive` for rows with `superseded_by` equal to that revert's batch (limited to the files whose revert ran, as P4-M1). |

Code read for item 5 and found sound: restore jobs re-plan with their own claims and re-check the token. `_run_plans` re-checks locks, claims, existence and occupancy before each move. `move_row` journals first and moves with `rename_noreplace`. No route accepts a user-chosen candidate path. Backup paths are rebuilt from the header's roots and checked part by part. The import target is checked with `is_allowed` at plan and before the move (P4-I1).

## 3. Check results

All runs were in this clone, one at a time in the background, on 2 CPUs. Other runs shared the machine (load average 2.6 to 8.7) while my own tests also ran.

| Check | Result | Time | Notes |
| --- | --- | --- | --- |
| `check_phase10.sh 4` | 74 passed, 0 failed, 0 skipped | 151 s | |
| `check_phase10.sh 2` | 49 passed, 0 failed, 0 skipped | 180 s (the script's own figure) | `test_accuracy_sequence_per_kind` passed this time; the race is R3-I2. |
| `check_phase10.sh 3` | 65 passed, 0 failed, 0 skipped | 121 s | |
| `check_phase10.sh 5` | 6 passed, 0 failed, 0 skipped | 87 s | |
| `check_phase0.sh` | First run: 16 passed, 1 failed, 1 deferred | 208 s | The pytest item hit the script's 170 s timeout (no result line, load 8.7 at start). My scratch test files were also in `tests/` during that run; they are deleted. Re-run alone below. |
| `check_phase5.sh` | 15 passed, 0 failed, 0 skipped | 105 s | |
| `check_phase8.sh` | 35 passed, 19 failed, 0 skipped | 531 s | All 19 failures are browser items (`ui 8.1` to `ui 8.19` and the History UI checklist, which timed out), from the new navigation; another run is updating those checklists. No non-browser failure. |
| `check_phase9.sh` | 66 passed, 30 failed, 1 skipped | 693 s (part 1 288 s, part 2 405 s) | All 30 failures are item 22 browser items (`ui 9.x` and the Compress UI checklist, which timed out). The skip is item 11, VMAF (no libvmaf in this ffmpeg). No non-browser failure. |
| `check_phase0.sh` (re-run, alone, scratch files gone) | 16 passed, 1 failed, 1 deferred | 200 s | **Timing only.** The pytest item was interrupted at the script's 170 s limit after `317 passed, 8 skipped`, with no failure (load average 3.5 to 4.8 from other runs). The same pytest command without the cap exited 0 in 204 s, so every test passed. The script's own comment says the suite takes about 110 s on the PC. |

Not done in this run:
- `plan.build` memory.
- A twin in quarantine was checked by code reading only.
- The R3-I2 fix's effect on the other `_publish` call sites was not run.
- The speech-test failure that fix D saw was not reproduced at HEAD.
