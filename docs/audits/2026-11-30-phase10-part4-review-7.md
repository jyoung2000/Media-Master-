# Phase 10 part 4: seventh independent review (fix pass H: locks everywhere, the way out of an emptied folder)

Reviewer: Opus 5.5, cloud copy (2 CPUs, shared with two other runs; load 4 to 6 during the checks), 2026-11-30.
Code at `d8102a7` (last `phase 10 fix H:` commit). No product code was changed. Reproduction tests:
`tests/test_p10_review_part4_7.py` (5 tests, each strict xfail; each fails at its own assertion, checked with
`--runxfail`). Where a test simulates another filesystem or inode reuse it rewrites stored values and says so in its
docstring. Mutation runs were made in a scratch copy of the tree (never in this clone), with the repository's venv.

**Headline.** The four properties hold better than after fix G: every sampled action refuses a locked file at plan and
at run time, and removing any one action's check makes its cells fail. But fix pass H did not finish its own check
run, and **check parts 2, 3 and 4 fail** (R7-I3): one failure is a product bug its new 409 made visible (R7-I2), two
are tests it broke. The lock table is real (it calls the product's planners and executors), with gaps in its inode
column and in its coverage of the encode start (R7-M3, R7-M4). A locked file moved by hand to another disk is still
free when the destination is scanned first (R7-I1).

## 1. Verification of the fixes

Each reproduction from review 6 now passes as a plain test (`tests/test_p10_review_part4_6.py`, 9 passed). The
variation is a scratch test of mine (not committed), run on `d8102a7`.

| Item | Reproduction (review 6) | Variation tried here | Result |
| --- | --- | --- | --- |
| R6-B1 revert checks where the file is now | passes | (a) sort, then an app **folder** rename of the sorted folder, then lock the file: revert and restore refused, file stays. (b) the lock is held through a **hard link** elsewhere (lock path is neither the chain's place nor home): revert refused. (c) compress swap, app rename of the compressed file, lock, revert of the compress: refused, compressed file kept | **Fixed.** (c) is refused by `_busy_for_revert` on the inverse's `src` even when the new `swap_in` check (`organize/apply.py:894`) is removed, so that line is a second guard, not the only one |
| R6-I1 L2 over every enabled folder | passes (and the source-first test in `test_p10_fix_h.py`) | destination scanned first, then the planners asked **before** the source is scanned; and an app rename in that window | **Not fixed for the window** (R7-I1): free until the source folder is scanned, and unlocked for good once the app acts on it in the window |
| R6-I2 import and restore prove the record's file | passes (both) | import: the file at the app's journal place replaced by other bytes with the **same size and the same mtime** | **Partly.** The row's path is proven by fingerprint, the journal place still by size and mtime (R7-M1). The restore's `other` state works (another inode and size); same-size replacements stay "changed" with confirm, as the notes say |
| R6-I3 Unlock removes every lock that holds the file | passes; route returns `unlocked` | the lock's stored inode is stale and reused by another file while the lock's own path still holds its file | Unlock works; but it also unlocks the file still at the lock's path (R7-M2, contrived) |
| R6-I4 a way out of an emptied folder | passes; `test_p10_fix_h.py` I4 tests pass | confirm with the root replaced by a **regular file**: refused; confirmed empty scan of a folder whose locked file was moved out: lock row and journal history kept | **Fixed** as asked. But a folder emptied by the app's own Undo is refused too (R7-I2) |
| R6-M1 copy-back keeps the lock only on the same content | passes | a true copy-back (`cp -p` over the path, new inode, same bytes): the lock's (dev, inode) follows | **Fixed** (`filemgr/merge.py:294-306`, `pipeline/scan.py:229-234`) |
| R6-M2 proof by the journal's fingerprint | passes | row with history and no row fingerprint; inode reuse with same size and mtime, other bytes | **Fixed**: the sort's journal fingerprint refuses the merge |
| R6-M3 batched lookup | no test was added (the notes say "to add with the table"; `test_p10_fix_h.py` has none, `test_p10_fix_g.py`'s cost test is unchanged) | measured, §5 | Batched as asked (`merge.py:261-291`); the asked test is missing (R7-M5) |
| R6-M4 folder rename by inode | passes | the locked file moved by hand two levels deep (`Show/S1/x.mkv`) | **Fixed** (`locks.py:174-201` walks the folder) |
| R6-M5, R6-M6, R5-M7 | pass | not varied | as the notes say |

## 2. The lock table (`tests/test_p10_locks_everywhere.py`)

**Real or stand-in?** Real. Every row calls the product's own planner and executor (`A.plan_sort`/`apply_plans`,
`RN.plan_one`/`check_pairs_now`/`apply_pair`, `plan_folder`/`check_folder_now`/`apply_folder`, `DEL.plan_items`/
`run_items`, `SW.plan_jobs`, `SW.swap`, `X.plan_group`/`execute_group`, `plan_revert`/`revert_ops`, `undo_file`,
`undo_batch`, `F.plan`/`F.run`, `POST /items/restore`, `POST /items/rename_pattern`, `nfo.write_for_files`,
`backup.plan.build` and `backup.apply._move_step`, `history.purge_rows`). Before/after snapshots compare path, size,
mtime and inode of every entry under the library's parent. It ran here: 226 cells pass (group 7, 126 s).

**Mutation runs** (a lock check removed in the scratch copy, that row's cells run):

| Mutation (checks removed) | Cells | Caught (fail) | Not caught |
| --- | --- | --- | --- |
| revert/undo: `apply.py:834` and `_busy_for_revert`'s `is_locked` | Revert, UndoFile, UndoBatch: 33 | 33 | 0 |
| revert: only the check on `here` (home kept) | Revert: 11 | 8 | `inode` (plan), `dst` (plan, run) |
| restore: `follow.py:545, 570, 766, 795` | Restore, ItemsRestore, QuarantineRestore, CopyRestore, LinkRestore: 46 | 46 | 0 |
| import apply: `backup/plan.py:365`, `backup/apply.py:140` | BackupImport: 11 | 11 | 0 |
| compress and optimize swap: `swap.py:218, 237` | Swap, OptimizeSwap: 14 | 14 | 0 |
| compress and optimize plan: `swap.py:111` | CompressPlan, OptimizePlan: 14 | 14 | 0 |
| duplicate removal: `executor.py:743, 748, 779, 823` | Duplicate: 9 | 9 | 0 |
| folder rename: `rename.py:158, 270, 272, 276` | FolderRename: 7 | 7 | 0 |
| folder rename: only the by-inode walk | FolderRename: 7 | 1 (`inode`) | the six path cells (expected) |
| movedir revert: `apply.py:808-809` | FolderRevert: 7 | 5 | `folder` ×2 (the ancestor lock is caught by `_busy_for_revert`, expected) |
| NFO write: `nfo._locked` returns False | Nfo: 7 | 7 | 0 |
| rule L1 (b) removed from `is_locked` (`locks.py:74`) | every `inode` cell: 24 | 15 | **9**: Revert, UndoFile, UndoBatch, Restore, ItemsRestore, QuarantineRestore, QuarantineRevert (their lock path is the destination), FolderRename, FolderRevert (own inode walk, expected) |

So the sampled actions (revert, restore, import apply, compress swap, duplicate removal, folder rename, optimize images,
NFO write) are honestly tested for the file, folder, maybe, late and dst columns. The weak spots are listed in R7-M3.

**Writers missing from the table** (grep of `rename_noreplace`, `os.rename`, `os.replace`, `shutil.*`, `os.link`,
`os.symlink`, `open(…, "w…")`, and the callers of the single deleter `executor._remove_file`):

- the **encode start** (`compress/service.py:728`; it writes the `.part` beside the original): `CompressPlanRow.run`
  calls the planner again, so no cell reaches it (by reading; the check exists);
- **revert of a compress** (`swap_in` → `swap_out`, `apply.py:884-910`, the R6-B1 swap branch): no row; safe by my
  scratch test (§1, R6-B1 (c));
- **symlink sort** (`apply.py:158`), the restore modes **renamed** and **to_folder** (`follow.py:556-559`), the
  **`POST /quarantine/restore`** route (the row calls `follow` directly), and the duplicate removal's **subtitle move
  to the keeper** (`executor.py:462-466`, covered only through the sidecar column's `move_to` check);
- the start-up completion of a case-only rename (`history.py:1002`): not a user action, it finishes a step whose
  checks ran before the crash. Not a gap in my view.

Not media writers: `media.py:201` (thumbnail cache), `backup/plan.py:773` and `api/backup_routes.py:83` (upload
staging), `speech/model.py`, `sources/scheduler.py:846` (dataset downloads), `backup/format.py` (export file).

## 3. Findings

### R7-I1. A locked file moved by hand to another disk is free until its source folder is scanned (R6-I1, the other order)

`filemgr/merge.py:343-345`: L2 looks for copies only of locks whose row is **already gone**. When the destination
folder is scanned first, the locked row in the source is still live, so nothing is locked. Rule L1 covers a hand move
on the same disk; on another disk nothing holds the file until the source folder is scanned (a library folder: weekly).
If the destination is a New files folder, the processor runs right after its scan. Worse: anything the app does to
the file in that window gives it a journal row, and L2 skips every candidate with history (`merge.py:357-364`), so the
file is **never** locked again.
Reproductions: `test_r7_i1_a_locked_file_moved_to_another_disk_is_free_between_the_two_scans` (Delete's planner
offers it), `test_r7_i1_an_app_action_in_the_window_leaves_the_locked_file_unlocked_for_good`.
**Fix:** at the end of every completed scan, treat a file lock whose row is live but whose file is not at its path
(one lstat per file lock: missing, or another inode) like a gone one for L2. Cost: one lstat per file lock per scan.
Optionally let L2 also consider a candidate whose only history is after the lock's row stopped being at its path.

### R7-I2. An Undo (or History restore) of a link or copy sort leaves live rows for the copies it removed; a folder emptied that way is refused as "offline" for ever

`organize/apply.py:1109-1111` (`_undo_step`) and `restore/follow.py:776` remove the app's own copy
(`executor.remove_own_copy`) and leave the copy's `media_file` row live. `pipeline/scan.py:100-103` (`_check_empty`,
rule I2) counts live rows by `watch_rule_id`, so when that removal empties a library folder, every scan of it is
refused: the timer's job fails each time, and a user's scan answers 409 `needs_confirm` with "… is not there or is
empty. If its disk is offline, connect it and scan again …", which is not true. Restores that need step 2 then wait
on that folder. The way out exists (confirm, or switch the folder off) but the UI does not offer confirm yet.
This is what fails `test_p10_sizes.py::test_scripted_series_equals_fresh_walk` in check parts 2, 3 and 4 (a link
sort, then Undo of the batch). Before fix H the same scan failed inside its job; fix H's route check
(`api/pipeline_routes.py:261-266`) turned it into the 409.
Reproduction: `test_r7_i2_a_folder_emptied_by_the_apps_own_undo_is_refused_as_offline`.
**Fix:** the step that removes the app's own copy marks that copy's row gone (same transaction as the journal row
going `done`), in `_undo_step`, the roll-back's removal of a re-made copy (`apply.py:1172-1174`; its re-copy at
`:1170-1171` must bring the row back) and `follow.run`. Then
also check other removals by the app (quarantine marks gone already).

### R7-I3. Fix pass H left check parts 2, 3 and 4 failing (its closing report stopped while they ran)

Runs here (`tools/check_phase10.sh`, on `d8102a7`):

| Part | Result | Failing items |
| --- | --- | --- |
| 4 | 73 passed, **2 failed** | group 1: `test_p10_review_part4.py::test_p4_i4_a_sidecar_is_not_moved_when_its_video_is_refused` (`'refused_changed' == 'refused_locked'`); group 4: `test_scripted_series_equals_fresh_walk` (409) |
| 3 | 64 passed, **1 failed** | `test_p10_sizes.py` (the same test) |
| 2 | 47 passed, **2 failed** | `test_scripted_series_equals_fresh_walk`; `test_p10_shutdown_wait.py::test_closing_the_client_ends_a_request_that_waits_for_a_scan` |
| `check_phase5.sh` | 15 passed, 0 failed | |
| migrations (`test_p10_migration.py`, `test_migration_0009.py`, `test_migration_0010.py`) | 6 passed | |

- `test_closing_the_client…`: the test's stub `slow_scan_rule(_sf, _rule_id, *, threshold, ctx)`
  (`tests/test_p10_shutdown_wait.py:248`) does not take the new `confirm_empty` keyword, so the scan body raises
  `TypeError` and the scan never runs (fails alone, twice). Fix: the stub takes `**_kw`.
- `test_p4_i4…`: its records carry `"fingerprint": None`; since R6-I2 such a record can never be proven, so the locked
  video reads `refused_changed` before the lock is looked at. Exports always write a fingerprint when the file is
  readable (`backup/export.py:216`), so the test should give its records one; the words for an unprovable record are
  R7-M6.
- `test_scripted_series_equals_fresh_walk`: R7-I2 (product).

### R7-M1. The import proves the app's journal place by size and mtime alone

`backup/plan.py:334-335` → `_proves` (`:278-289`) accepts an equal size and mtime before it looks at the fingerprint.
The journal place always has a fingerprint (the sort's or the swap's), but it is not required. A file replaced by
hand with other bytes of the same size and mtime is moved. Narrow (same class as R6-M1), but fix pass H was told
"proven by size and a fingerprint computed now".
Reproduction: `test_r7_m1_an_import_moves_another_file_with_the_same_size_and_mtime_at_the_apps_place`.
**Fix:** for the app's place, require `place.fingerprint` equal to the fingerprint computed now when the journal has
one; size and mtime only for legacy rows without one.

### R7-M2. Unlock through a stale inode also unlocks the file still at the lock's path

`filemgr/locks.py:118-130` deletes every file lock whose stored (dev, inode) is the unlocked file's. When that inode is
stale (the locked path's file was copied back by another tool before a scan, so it has a new inode, and the old inode
went to another file), unlocking the other file deletes the lock on the path, which still holds its file. The answer
names the removed path, so the user can see it. Contrived (copy-back and inode reuse before any scan).
Reproduction: `test_r7_m2_unlock_through_a_stale_inode_unlocks_the_file_still_at_the_locks_path`.
**Fix:** when a lock found by inode has a file at its own path, keep the lock and refresh (or clear) its stored
(dev, inode) to the file at its path; delete it only when its path holds nothing.

### R7-M3. Lock table: the inode column of the history rows, run-time inode cells, positive controls, loose words

- `SortedBase.build` and `QuarantineBase.build` (`tests/test_p10_locks_everywhere.py:547-548, 698-699`) lock the file
  at its **original** path before the app moves it, and the action moves it back there, so the `inode` cell is
  satisfied by a path lock on the destination. With rule L1 (b) removed, those 7 cells still pass (§2). A lock held
  through a hard link elsewhere would test it (my scratch test: refused, so the product is right).
- Run-time cells skip column `inode` for every row (`:1036`); a lock added after the plan on a hard link would do.
- `SwapRow` and `OptimizeSwapRow` run without the app, so `MEDIAMASTER_BROWSE_ROOTS` is unset and a free swap fails
  with "The quarantine folder would be outside …". The cells pass only because the lock check comes first; the
  mutation was caught by the words check, not by the tree. Give the bare world the browse roots, and add one free cell
  that shows the action works.
- `_words_ok` (`:62-65`) accepts any text with "lock" and "unlock" or "left in place" ("blocked … left in place"
  passes). Prefer the exact lock words, or `LockInfo.words`.

### R7-M4. Writers missing from the table

The encode start (`compress/service.py:728`), the compress revert (`swap_in`), symlink sort, the restore modes renamed
and to_folder, `POST /quarantine/restore`, and the subtitle move to the keeper (§2). By reading and my scratch test the
product checks each; the table should still name them.

### R7-M5. R6-M3's query-count test was not added

Item 6 asked to extend fix pass G's query-count test to a first scan of 50,000 new files. `test_p10_fix_g.py`'s cost
test is unchanged (2,000 gone rows) and `test_p10_fix_h.py` has none, although the notes point to it. My measurement
is in §5.

### R7-M6. Small things

- An import record without a fingerprint reads "This file changed since the backup, so it stays where it is."
  (`backup/plan.py:74`, `:337-338`): the file did not change, it cannot be proven. Suggested words: "The backup has no
  fingerprint for this file, so mediaMaster cannot prove it is the same file; it stays where it is."
- `tools/check_phase10.sh:402`: group 3's label still says "lock, identity, migration, fix G, review 5"; it also runs
  review 6 and fix H.
- `tests/test_p10_review_part4_7.py` is not named in `tools/check_phase10.sh` yet, so part 1's "is named" item fails
  for it until the next fix pass adds it (as with review 6's file).

## 4. `confirm_empty`

- **Who can trigger it.** Only the three user routes take it (`api/filemgr_actions.py:306`,
  `api/organize_routes.py:173`, `api/pipeline_routes.py:252`), and they pass it to one job. The timer
  (`watcher.py:158`, `_scan_quiet`) never passes it; the watcher loop uses the timer path; no maintenance, retry,
  import or processor code calls `scan_rule` (grep). It is not stored in the job's params, so a restarted or resumed
  job cannot carry it. The UI does not send it yet (`frontend/src` has no `confirm_empty`).
- **Missing or unreadable root.** `_check_folder` (`scan.py:85-88`) refuses a root that is not a directory before the
  walk, and `_check_empty` refuses one that cannot be listed whatever `confirm_empty` says. Tested: missing root
  (`test_i4_confirm_does_not_pass_a_missing_folder`) and a root replaced by a regular file (scratch). An unreadable
  root could not be made here (root user); by reading it raises `FolderUnavailable`.
- **What a confirmed empty scan does.** Marks the rule's live rows gone (`_mark_gone`), nothing else: lock rows stay at
  their paths with their (dev, inode) (so L1 still holds the files by inode, and L2 then looks for copies of each
  locked file in every enabled folder), journal history stays, quarantine is untouched (scratch test). If the disk was
  in fact offline, the next scan finds the files at their paths and revives the rows with their uids (`_upsert`,
  same key), so a wrong confirm is recoverable. The route asks only when the folder is empty at the time of the
  request; between the question and the confirm the state is not re-asked (the user has just said it is empty).

## 5. Cost

Measured in the scratch copy with the repository's code, on the shared 2 CPUs (load about 4.5), counting SQL statements
with a `before_cursor_execute` listener.

- **`is_locked` in a sort of 1,000 files** (planned moves, locks on 0, 1 or 500 other files):

  | file locks | `plan_sort` | `apply_plans` |
  | --- | --- | --- |
  | 0 | 3.9 s, 5,003 statements | 31.0 s, 32,016 statements |
  | 1 | 6.8 s, 6,003 statements | 37.4 s, 33,016 statements |
  | 500 | 6.7 s, 6,003 statements | 31.0 s, 33,016 statements |

  One more statement per file once any file lock exists (the inode lookup, indexed), and no growth with the number of
  locks. The times are noisy (the 50,000-file run below ran at the same time). Most of `apply_plans`'s 32 statements
  per file are not lock checks. Each `is_locked(path)` without a session opens its own (`locks.py:59-63`); the sort's
  executor calls it that way, which is linear but not free.
- **First scan of 50,000 new files** (256-byte `.mkv` files in 50 folders, one watch rule, empty database): the whole
  scan took 594 s and 100,528 statements (almost all of it parse, classify and the row writes); `merge_moved` took
  **201 statements and 4.7 s** (100 chunks of 500: one id read and one inode query each, plus the id list), and
  `lock_may_be_copies` 3 statements and 0.2 s. So the batched lookup is what R6-M3 asked for: no statement per file.
  Note that `_candidates` (`merge.py:219-226`) selects by `inode` only and groups by (dev, inode) in Python, so each
  chunk's query also returns the chunk's own rows; correct, and cheap at this size.

## 6. Check runs and timing

`tools/check_phase10.sh 4` groups, timed here with load 4 to 6 on 2 CPUs (my mutation runs shared the CPUs during
part 4): group 1 64 s, group 2 40 s, group 3 63 s, group 4 25 s, group 5 26 s, group 6 2 s, group 7 126 s (the lock
table). Each is under 170 s; group 7 has the least margin. Part 3's first group took **more than 175 s** (killed by its
`timeout`, so "pytest wrote no junit file") while three of my mutation runs shared the CPUs, and 101 s on a re-run at
load about 4: it is at risk when another run shares the machine. Results of each part: §3, R7-I3.

## 7. Closing: the four properties

- **(a) A restore, pick, revert or import moving a file not proven to be the record's:** revert and restore are safe in
  every case I tried, and the import proves the row's path by fingerprint, but the import still proves the app's
  journal place by size and mtime alone, so a same-size, same-mtime replacement is moved (R7-M1).
- **(b) The app acting on a locked file without an Unlock:** every action sampled refuses at plan and run time (the
  mutation runs prove the table would see a missing check), except a locked file moved by hand to another disk, which
  is free from the destination's scan to the source's scan and unlocked for good if the app touches it meanwhile
  (R7-I1).
- **(c) A uid moving to a wrong file, and the harm:** not reproduced; the merge needs inode proof plus the row's or the
  journal's fingerprint, and a row with a lock or history and no fingerprint never merges (R6-M2 holds; inode reuse
  with same size and mtime is refused).
- **(d) A state the user cannot get out of:** the emptied folder now has a way out (`confirm_empty`, or switch the
  folder off), but the app's own Undo of a link or copy sort produces that state with untrue "disk offline" words and
  no confirm in the UI yet (R7-I2); offline disks, "may be" locks, `unchecked` restores and switched-off folders each
  have a stated way out.
