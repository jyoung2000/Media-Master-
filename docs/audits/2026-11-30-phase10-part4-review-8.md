# Phase 10 part 4: eighth independent review (fix pass I)

Reviewer: Opus 5.5, independent; did not write this code and changed no product code. Code reviewed: `61e7d3d`
(fix pass I, commits `e86a28b` to `61e7d3d`) in a cloud copy (2 CPUs, Linux, ffmpeg 6.1). Reproductions:
`tests/test_p10_review_part4_8.py` (5 strict xfail, 5 recorded passing tests; 5.5 s). Generated fixtures only
(pytest `tmp_path`). Where a test simulates another filesystem it rewrites the stored dev and inode
(`_other_filesystem`, as reviews 5 to 7 did) and says so.

## 1. Verification of the fixes

| Finding | Fix (where) | Its test | My variation | Verdict |
| --- | --- | --- | --- | --- |
| R7-I1 locked file moved by hand to another disk is free between the scans | `merge.missing_locked_files` / `lock_new_copies` (`filemgr/merge.py:403-467`), called from `_Batch.flush` (`pipeline/scan.py:196-201`) | `test_r7_i1_the_moved_locked_file_is_refused_straight_after_the_destination_scan` (both orders × delete, rename, sort, compress plan, duplicate removal): 10 pass in group 4c | (1) Same transaction: `test_r8_r7i1_the_lock_is_written_in_the_scans_own_transaction` reads the lock table from a second session right after each batch commit: the new row is never seen without its lock. Passes. (2) The destination path already has a row (a gone row from an earlier file there, or a live row the move overwrote): **not locked** (R8-I1). | **Fixed for a new path only.** Open as R8-I1. |
| R7-I2 the app's own Undo leaves live rows for the copies it removed | `mark_removed_path` in `_run_steps` (`organize/apply.py:1275-1276`), `_roll_back` (`:1170-1177`), `follow._run_plans` (`restore/follow.py:788`); `revive_path` in the rollback | `test_r7_i2_no_live_row_points_at_a_missing_path_after_the_apps_own_action` (every lock-table action free, plus copy and link sort Undo); `test_scripted_series_equals_fresh_walk` passes again (group 4d) | (1) The rollback's revive, untested by fix pass I: `test_r8_r7i2_the_rollback_of_an_undo_revives_the_copy_row` (copy sort of a video and its subtitle, scanned, Undo with the second removal forced to fail): both copies are made again, both rows are live, no live row names a missing path. **Passes.** (2) The Revert of that Undo (the copy made again): its row stays gone until the next scan (R8-M2, introduced by this fix). | **Fixed.** New minor R8-M2. |
| R7-M1 import proves the app's place by size and mtime | `backup/plan.py:_proves_app_place` | `test_r7_m1_…` passes (group 4c) | By reading: the fingerprint is required whenever the journal row has one; size and mtime only for a row with no fingerprint (from before fix pass G). Variation not run. | Fixed. |
| R7-M2 Unlock through a stale inode unlocks the file still at the lock's path | `locks.set_file_lock(…, False)` (`filemgr/locks.py:123-128`) | `test_r7_m2_…` (both cases) pass | By reading: a lock whose own path holds a file is re-pointed to that file, a lock whose path is empty is removed. Not run beyond the two tests. | Fixed. |
| R7-M3 lock table inode cells, run-time inode cells, controls, words | `tests/test_p10_locks_everywhere.py` (`hold_link`, `_words_ok`, `test_unlocked_control`) | group 4g: 341 cases pass | Mutation (rule L1 (b) off, `_lock_by_inode` returns None) on RevertRow, QuarantineRestoreRow, QuarantineRevertRow, DuplicateRow, BackupImportRow: **all 11 inode cells fail** (plan and run, including CompressRevertRow's run-time cell), and their positive controls pass. | Sound (§2). |
| R7-M4 missing writers | new rows: symlink sort, restore renamed and to_folder, `POST /quarantine/restore`, compress revert, encode start, subtitle move | in group 4g | Read each row; each runs free in `test_unlocked_control`. | Fixed, with one gap now listed as `OPEN_GAPS` (§3, R8-M1). |
| R7-M5 query count for a first scan | `tests/test_p10_fix_i.py` (5,000 files, 10 batches: one missing-files query, no fingerprint) | passes (group 4c) | Not re-measured. | Fixed. |
| R7-M6 words for a record without a fingerprint; group 3 label; review 7 file named | `backup/plan.py:NO_FINGERPRINT`; `tools/check_phase10.sh` | `test_r7_m6_…` passes; group 3 label names reviews 5 to 7, fix H and I | — | Fixed. |

## 2. The lock table

- **The seven inode cells review 7 found weak** (`SortedBase` and `QuarantineBase`) now lock the file through a hard
  link outside the library (`Row.hold_link`): the lock's path is one no action looks at, so only rule L1 (b) refuses.
  With L1 (b) switched off every inode cell I tried fails (above), so they now test what they name.
- **Run-time inode cells** add the held link after the plan without moving the file, so the plan is not stale and
  the executor's own check is what refuses. Sound.
- **Positive controls.** `test_unlocked_control` runs every row free and requires plan and run to be accepted; most
  rows' `run` reports success by effect (`res.deleted`, `res["done"]`, `stats.applied`, the import step's `done`),
  so a fixture that does nothing would not pass. Sound.
- **Words.** `_words_ok` takes only the whole lock forms the product writes. Sound.
- **Writers.** I found none missing for the actions the brief lists. The compress revert's plan-time inode cell is
  kept out of the table (`OPEN_GAPS`) because a check group fails on any xfail; that gap is broader than the table
  says (R8-M1).

## 3. Findings

### R8-I1. The R7-I1 fix covers only a row the scan creates: a locked file moved by hand to another disk onto a path that already has a row is free until its source folder is scanned, and unlocked for good if the app touches it meanwhile

`pipeline/scan.py:237`: only the branch that creates a row appends it to `self.created`; `lock_new_copies`
(`filemgr/merge.py:423`) is given only those rows. When the destination path already has a row, the scan takes
another branch and the moved locked file is not checked:

- a **gone row** at that path (another file was there once and left, or this very file lived there before: a round
  trip by hand) is revived as "changed" (`scan.py:239`);
- a **live row** at that path (the user moved the locked file over another file of the same name) is updated as
  "changed".

In both cases L1 cannot help (another disk, another inode) and L2 at the end of the scan still looks only at locks
whose row is gone (`merge.py:320-372`), so Delete, rename, sort and the other planners offer the locked file until
the source folder is scanned (a library folder: weekly). If the app journals anything on it in that window (a sort by
the processor, a rename), L2 skips it for ever (`merge.py:364`, `busy`). This is R7-I1 again, on a narrower trigger.
Side note (not new): in the overwrite case the locked file takes the overwritten file's uid (a changed file keeps
its path's row, as always); L2 then gives it a "may be the locked file" lock once the source is scanned.

Reproductions (strict xfail): `test_r8_i1_a_locked_file_moved_back_by_hand_to_a_path_with_a_gone_row_is_free_after_the_destination_scan`
(Delete plans it: reason `None`), `test_r8_i1_a_locked_file_moved_by_hand_over_another_file_on_another_disk_is_free`,
`test_r8_i1_an_app_rename_in_the_window_leaves_the_revived_row_unlocked_after_both_scans`. Control (passes): the new
path case fix pass I fixed.

**Fix:** pass `lock_new_copies` every row the batch revived or changed as well as the rows it created (each
revived or changed row with the size of a missing locked file already needs a new fingerprint, because `_apply_stat`
cleared it), still in the batch's transaction; the batching and the no-lock fast path stay as they are. Add the two
cases to the R7-I1 test.

### R8-M1. A compress revert is not refused by the lock of a compressed file that was moved by hand and then scanned; the original comes back beside it (the open gap fix pass I names, on an ordinary trigger)

`organize/apply.py:885-913`: the revert of a `swap_in` takes the compressed file's place from `follow.here_for`,
which follows journal rows only. When that place is empty it treats the compressed file as "already gone"
(`:897-900`) and checks the lock only on that empty place. The file is not gone if it was moved by hand. Fix pass I's
`OPEN_GAPS` entry describes it with a lock held through a hard link. It also happens in ordinary use: compress, the
folder's next scan (the row takes the compressed file's stat), the user locks the compressed file, moves it by hand
within its folder, the folder is scanned (I1 merges, L3 moves the lock to the new path), then the user reverts the
compress from History.

Reproduced exactly (`test_r8_m1_a_compressed_file_locked_moved_by_hand_and_scanned_does_not_refuse_its_compress_revert`,
strict xfail). The revert plans with no refusal and runs: `{'status': 'done', 'restored': 1, 'put_back': 0, 'refused': []}`.
Every file involved:

| File | Before the revert | After the revert |
| --- | --- | --- |
| compressed file (locked; its lock is at its new path) | `Film/Film (moved).mkv`, 1500 bytes | **unchanged**: same path, size and inode; still locked; its row and uid unchanged |
| original (the swap's quarantine copy, kept 30 days) | in quarantine, 3000 bytes | **back at `Film/Film.mkv`**, out of quarantine; no `media_file` row until the next scan |
| the swap's place `Film/Film.mkv` | empty | holds the original |

- **"Never neither"** holds: both copies exist, nothing is removed or overwritten (`rename_noreplace`).
- **"The app does not act on a locked file without an Unlock"**: the locked file is not moved, renamed, replaced,
  removed or written. What the app did was revert the compress of a locked file and bring back a file the user did
  not lock. That breaks the table's rule that every action on a locked file's own change is refused. It does not
  break the safety the lock exists for. History then reports the compress as reverted while the compressed file is
  still there, which can mislead the user.
- Variants (recorded): if the lock is still on the swap's place (lock, hand move, no scan; or no scan between the
  compress and the lock, so the merge does not run), the revert **is refused**
  (`test_r8_gap_the_lock_on_the_compressed_files_own_path_still_refuses_the_revert_after_a_hand_move`). In the
  second variant the moved compressed file gets a new uid (its history stays with the old one): the uid is lost, not
  moved to a wrong file.

**Must it be fixed before this ships?** No. No locked file is changed and no copy is lost; the harm is an extra
file and History words that say less than what happened. It should be fixed in the next pass. **Fix:** in the
`swap_in` branch, when `here` is empty, look for the live row with the swap's uid (`j.uid`). If its file exists at
another path, use that path as `here`: then the lock, unchanged and fingerprint checks apply (refused when locked;
otherwise set aside from there, proven by `j.hash`). Fall back to "already gone" only when no such row or file exists.
Then add the plan-time cell to the table in place of the `OPEN_GAPS` entry.

### R8-M2. A Revert of the Undo of a copy sort makes the copy again and leaves its row gone (introduced by the R7-I2 fix)

`organize/apply.py:1113-1114` (`_undo_step`, REDO branch) re-makes the copy; `_run_steps` (`:1275-1276`) now marks
the copy's row gone on the Undo, but nothing revives it on this redo (the rollback path does revive, `:1173`). The
re-made copy has no live row until its folder's next scan: the library list does not show it and planners that start
from rows do not see it. The next scan brings the row back with its uid
(`test_r8_m2_the_next_scan_brings_the_remade_copys_row_back`), so there is a way out on its own.
Reproduction: `test_r8_m2_a_revert_of_the_undo_of_a_copy_sort_leaves_the_remade_copy_without_a_live_row` (strict
xfail). **Fix:** after the REDO step in `_run_steps`, `revive_path(db, j.dst, <the copy's uid>)`, the same call the
rollback makes.

### Not reproduced / not checked

- R7-I2 after an **import's revert** and after a **compress swap's own rollback** (a failed swap): not tested (the
  fix pass's test covers the import apply, the purge, the swap and the compress revert; mine adds the Undo
  rollback and the redo). By reading, the import revert goes through `revert_ops` → `_run_steps`, so it marks rows as
  the Undo does.
- The **restore original** of a compress after a hand move (`restore/follow.py`): not tried; it may share R8-M1's
  "already gone" reading.
- Fix pass I's unstable strict xfail in group 7 (refused once in a check run): not seen; the cell is now an
  `OPEN_GAPS` entry, and group 7 passed here (341 cases).

## 4. Check runs and timing

Each group run alone with `tools/check_phase10.sh <group>`, one after another, while my reproduction and mutation
runs shared the 2 CPUs (load 1 to 3).

| Command | Result | Pytest time (wall) |
| --- | --- | --- |
| 4a | 45 passed, 0 failed (group 1, 104 tests) | 49.8 s |
| 4b | 24 passed, 0 failed (group 2, 41 tests) | 36.3 s |
| 4c | 2 passed, 0 failed (group 3, 129 tests) | 114.7 s |
| 4d | 1 passed, 0 failed (group 4, 25 tests) | 22.8 s |
| 4e | 1 passed, 0 failed (group 5, 4 tests) | 27.4 s |
| 4f | 1 passed, 0 failed (group 6, 3 tests) | 1.4 s |
| 4g | 1 passed, 0 failed (group 7, 341 tests) | 108.2 s |
| 3a | 62 passed, 0 failed | 95.8 s |
| 3b | 2 passed, 0 failed | 19.3 s |
| 3c | 1 passed, 0 failed | 1.8 s |
| 2a | 24 passed, 0 failed (load rose to 4: another run shared the CPUs) | 90.4 s |
| 2b | 25 passed, 0 failed | 74.5 s |
| `tools/check_phase5.sh` | 15 passed, 0 failed | 69 s |
| migrations (`test_p10_migration.py`, `test_migration_0009.py`, `test_migration_0010.py`) | 6 passed | 1.8 s |

Parts 4, 3 and 2 therefore give 75, 65 and 49 passed, the same counts fix pass I reported. Each group is under
170 s; 4c (114.7 s) and 4g (108.2 s) have the least margin. Once this commit is in, part 1's item
"test_p10_review_part4_8.py is named in this script" fails, because the brief limits this commit to the report and
the test file (reviews 6 and 7 left the same item for the next fix pass).

`tests/test_p10_review_part4_8.py` alone: 5 passed, 5 xfailed, 5.5 s. It is not in `tools/check_phase10.sh` (as
with reviews 6 and 7, the next fix pass names it).

## 5. Closing: the four properties

- **(a) A restore, pick, revert or import moving a file not proven to be the record's:** none found; the import now
  proves the app's place by fingerprint, and the one revert that does not find its file (R8-M1) moves only the
  original out of quarantine to an empty place, never the file it did not find.
- **(b) The app acting on a locked file without an Unlock:** every planner and executor I tried refuses at plan and
  run time (the mutation shows the table would see a missing inode check), except a locked file moved by hand to
  another disk onto a path that already has a row, which is free until its source folder is scanned (R8-I1); and a
  compress revert runs past the lock of a compressed file that was moved by hand and scanned, without touching it
  (R8-M1).
- **(c) A uid moving to a wrong file:** not reproduced; the only uid changes seen are a uid lost (a compressed file
  moved by hand before the folder's scan gets a new uid) and the long-standing rule that a file changed in place
  keeps its path's row.
- **(d) A state the user cannot get out of:** none; the folder emptied by the app's own Undo is no longer refused,
  and R8-M2's missing row comes back at the folder's next scan.

Blockers or important findings open after this review: R8-I1.
