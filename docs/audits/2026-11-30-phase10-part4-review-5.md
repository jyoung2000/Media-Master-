# Phase 10 part 4, fifth independent review: fix pass F (one identity rule)

Reviewer: Claude Code (Opus 5.5), independent; I did not write this code and changed no product code.
Scope: the rule given to fix pass F (merge rule 1A/1B, restore rule 2), as built in commits `f7fcdc2..c1f7a6b`
and the helper's `c251e77`, `f173e65`, `29adcc3`. Files read: `filemgr/merge.py`, `pipeline/scan.py`,
`restore/follow.py`, `filemgr/locks.py`, migration `0015`, `backup/apply.py` (R4-M4), `backup/plan.py::_locate`,
the lock route, and the fix pass F tests.
Reproduction tests: `tests/test_p10_review_part4_5.py`. There are 8 tests, all strict xfail, and all 8 xfail.
Every finding below marked "reproduced" has one. Run with `--runxfail` to see each assertion fail.

## Check results (this clone, 2 CPUs shared with another run)

| Check | Result |
| --- | --- |
| `bash tools/check_phase10.sh 4` | SUMMARY: 74 passed, 0 failed, 0 skipped in 195 s |
| `bash tools/check_phase10.sh 3` | SUMMARY: 65 passed, 0 failed, 0 skipped in 111 s |
| `bash tools/check_phase10.sh 2` | SUMMARY: 49 passed, 0 failed, 0 skipped in 162 s |
| `tools/check_phase5.sh` | SUMMARY: 15 passed, 0 failed, 0 skipped in 68 s |
| `bash tools/check_phase8.sh` | SUMMARY: 35 passed, 19 failed, 0 skipped in 520 s. All 19 failures are browser items of the History UI checklist (`ui 8.1` to `ui 8.19`, locator timeouts, then "History UI checklist (TIMED OUT)"). The brief expected these, since another run is fixing those screens. Every non-browser item passed. |
| `tests/test_p10_migration.py` (includes `test_0015_upgrade_and_downgrade`) | 4 passed |
| `tests/test_p10_review_part4_5.py` | 8 xfailed (strict) |

## 1. Differences between the rule and the code

| # | Rule | Code | Safe? |
| --- | --- | --- | --- |
| D1 | 1A proof: equal dev, inode and size, plus equal fingerprints when both are known. | `_same_file` (merge.py:109-116) also needs an equal mtime, or both fingerprints known and equal. | **Safe, keep it.** It is stricter. An inode reused after a delete never merges unless the bytes look the same. This also matters on FUSE shares (Unraid shfs), where inode numbers may not be stable; not verified here. The cost: a file touched after the move does not merge by inode, and the restore then offers it as a candidate to pick. |
| D2 | 1A counts every fresh row with g's inode as a partner. | Built as written (merge.py:138-140). | Safe for identity, but see **R5-I5**: a hard link that was already there counts as a second partner, so hard-linked files never merge. |
| D3 | A switched-off watch rule "is never required and never searched". | Fix pass F's judgment (R4-I3): no weak merge (1B) at all while any watch rule is switched off (merge.py:282). | Safe for uids. **Unsafe for locks** (R5-I3): with one candidate, the locked file is never locked at its new place while a folder is off. |
| D4 | 1B merges when G = {g}, C has one row, and that row is fresh. | Also needs `_same_file` (merge.py:307), the "equal mtime or fingerprint" judgment. | **Safe.** When g has a fingerprint, the candidate's fingerprint is computed, so equal content is enough. When g has none, an equal mtime is needed instead of size alone. That is stricter than the rule. |
| D5 | Zero-byte files: no weak merge when more than one exists. | Zero-byte gone rows are never considered (merge.py:286). | Safe (stricter). |
| D6 | G holds the gone, unmerged rows with that content. | G holds every gone row of that size and fingerprint, including rows gone for good and rows older than 30 days (merge.py:225-227). | Safe (stricter). It can block a merge for good, for example when a quarantined duplicate has the same content; the restore's pick still works then. |
| D7 | C holds every live row with that content, and a switched-off folder is never searched. | C holds every live row of that size, including rows of a **removed** watch folder (they stay live for ever with `watch_rule_id` NULL) and rows outside the library (merge.py:229). | **Unsafe**: R5-I4. |
| D8 | "Same content" uses the stored fingerprint. | The stored fingerprint is used without checking `fingerprint_key` against the row's current stat (merge.py:102-106, 231-245), and the scan never clears it when the stat changes (scan.py:160-164). | **Unsafe**: R5-I2. |
| D9 | Lock: when g is locked and C has 2 or more rows, or 1 row that is not fresh, lock every fresh row of C. | Also locks when G has 2 or more rows, and handles locked rows before the whole library is scanned (merge.py:295, 311). It does not lock when C has exactly 1 fresh row and the merge cannot run. | The extra cases are safe. The missing case is R5-I3. |
| D10 | (not in the rule) | When the fingerprint budget runs out, a locked g locks **every** live row of its size (merge.py:298-303). | Safe (it locks too much). See R5-M2. |
| D11 | "The user removes it with the normal Unlock." | Unlock writes no journal row, so the unlocked row is fresh again, and the next scan locks it again (merge.py:250-266, 311-312). | **Unsafe**: R5-I1. The user cannot get rid of the lock. |
| D12 | The surviving row keeps g's lock. | `_merge` *moves* the lock off g's old path (merge.py:202-204), for a weak merge as well. | **Unsafe for weak merges**: part of R5-B1. |
| D13 | Rule 2 step 1, as written. | A row in a switched-off folder is skipped unless it proves `ok` (follow.py:233), which is R4-M1. | Safe. |
| D14 | Step 2: "scanned since the row's `gone_at`". | Uses the later of the gone mark and the place's journal time (follow.py:245-246). | Safe (stricter). It is also the reason the user must scan the same folder twice (R5-M1). |
| D15 | (not in the rule) | A record of size 0 answers NOT_FOUND straight away (follow.py:243). | Safe. |
| D16 | Step 2 candidates are *fresh* rows (which excludes locked ones). | Locked rows are listed with their lock's words, and the pick is refused by `plan` with LOCKED (follow.py:290-311, 463-464, 513). | Safe: the pick is refused, and the "may be" copies are shown. |
| D17 | Candidates must prove `ok`. | Above 50 rows of the same size, the first 50 are listed unproven (follow.py:301-302). | Safe, because a pick must still prove. R5-M3. |
| D18 | Pick: "run the same merge code". | `follow_rows` (follow.py:575-610) uses `_absorb` or a direct uid change, not `_merge`. The record's row keeps the old file's dev, inode, size, mtime and fingerprint until the next scan. | Safe in practice: locked picks are refused. Not reproduced as harmful. R5-M4. |
| D19 | Delete dead code. | The first_seen candidate search, the lone-row branch and `_unchecked_folder` are gone. `_like_escape` (follow.py:66) is now unused. | Nit. |
| D20 | Migration 0015: `last_scan_started_at`. | Also adds `lock.note` and `ix_media_file_size`. | Safe. The upgrade and downgrade test passes. The deviation is recorded in the notes. |
| D21 | Locks "with a note the UI can show"; `is_locked` reports it. | `is_locked` returns no note (locks.py:40-60), and the API does not expose it (an open question in the notes). | Open. R5-M6. |
| D22 | Tests: "a sort and a compress plan and a duplicate removal refuse them". | Not written; fix pass F checked these by reading only (notes, "not verified"). | Test gap. They are ordinary file locks and `is_locked` covers them. I did not run them either. R5-M5. |
| D23 | (helper) P2-M8 test now waits for the body's report and accepts counting or running. | Part 6a (`719c772`, merged in `0810520`) made a job stay `counting` until its first item starts. The test's point (result and batch kept after Stop) is still asserted. | **Safe. I confirm the change.** |
| D24 | (R4-M4) An import moves the file under its own row's uid when the record's uid is unknown. | backup/apply.py:151-157. The row was found by trusted dev, inode and proof (`plan._locate`). | Safe. But `plan._proves` also trusts the stored fingerprint, which can be stale (R5-I2): a file changed in place can pass as proven. |

## 2. New findings

### R5-B1 (blocker, reproduced): a file that is away for a while loses its uid, history and lock to a lone identical copy, and a restore then moves the copy

`pipeline/scan.py:254-273`, `filemgr/merge.py:269-314`, `filemgr/merge.py:202-204`.

A scan of a watch folder that is not there completes normally. Examples: an unmounted share, a stopped array, an unplugged USB disk, an empty mount point. The scan walks nothing, marks every row of the folder gone, and stamps `last_scan_started_at`. After the next round of scans, rule 1B counts "the whole library scanned since". If a `cp -p` copy (a backup) sits in any other watch folder, it is the one fresh row with that content, and it is merged into X's row: it takes X's uid, history, match and **lock** (the lock is moved off X's path). When the disk comes back, X's path has no row any more (the row now stands at the copy's path), so X gets a new uid and **no lock**.

If X had been renamed by hand before (rule 1A correctly carried its uid), the restore of its sort finds the chain's place empty. Step 1 then finds the record's uid live at the backup copy, the copy proves, and **the backup copy is moved from the backup disk into the library**, while X sits in the library.

Reproduction: `test_r5_b1_a_file_whose_folder_was_offline_keeps_its_uid_and_lock` fails on `the backup copy took X's uid while X's disk was offline`, and `test_r5_b1_after_the_disk_comes_back_the_restore_does_not_move_the_backup_copy` fails on `the restore moved the backup copy …/disk2/backup/x.mkv to …/lib/Movies/incoming/x.mkv`. In a manual run of the locked case, X came back unlocked and the copy held the lock. Without the hand rename, the chain's place proves and X itself is restored, so step 2 is not involved.

Expected fix (all three parts):
1. A scan whose folder is missing, or empty while it has live rows, does not complete. It marks nothing gone, stamps nothing, and fails with plain words ("… is not reachable").
2. A weak merge does not take a row that was already live while g was still seen at its own place (`first_seen_at <= g.last_seen_at`). A file that existed beside X while X was still seen at its own place is a copy, not X moved. This test only removes candidates, so it can never give a uid to another file.
3. A weak merge copies the lock instead of moving it, so the old path keeps a lock with the note.

### R5-B2 (blocker for locks, reproduced): a hand swap, or a replace at the same path, keeps the lock and the uid on the path, not on the file

`pipeline/scan.py:143-167` (`_upsert` matches by path first), `filemgr/locks.py:40-60` (path only; `Lock.dev` and `Lock.inode` are never read).

A is locked. The user swaps A and B by hand (A→tmp, B→A, tmp→B, on one filesystem). The scan finds both paths, so it creates no row and marks none gone, and rule 1A never runs. Each row takes the other file's stat: A's uid, history, match and lock now stand for B, and **A is unlocked** at B's old path. A sort, rename, compress or duplicate removal may then act on A. The same happens when A is moved away and another file is put at A's path, for example a re-download with the same name.

The restore of A's sort then finds A's uid live at a.mkv (now B). It proves `changed`, and the CHANGED words ("This file was changed after that change. Confirm …") ask the user to confirm moving B. That is a different file, not a changed one. This needs the user's confirmation, so it is a wrong prompt, not a silent move.

Reproduction: `test_r5_b2_a_hand_swap_keeps_the_lock_and_the_uid_on_the_files` fails on `A is unlocked after the swap`.

Expected fix:
- When a known path's (dev, inode) changes and the row has a lock or history, treat it as a different file. Retire the old row (gone, with a placeholder path, as for gone-for-good rows) and insert a fresh row. Rule 1A then pairs the swap by inode, and the lock follows through `_merge`.
- At the least, `is_locked` or the scan should notice a lock whose stored inode has left its path, and lock the file that now has that inode (by the dev/inode index).
- Trade-off for the orchestrator: a tool that rewrites a file by write-and-rename changes its inode, so such a file would then need a pick on restore.

### R5-I1 (important, reproduced): the user's Unlock of a "may be the locked file" copy is undone by the next scan

`filemgr/merge.py:250-266, 311-312`; `filemgr/locks.py:63-66` (Unlock deletes the row and journals nothing).

The note asks the user to unlock the copy that is not the locked file. After the Unlock, the copy is fresh again. On the next scan, C still has two rows, and `_lock_fresh` locks the copy again. This repeats on every scan for 30 days. Fix pass F's own test unlocks and checks without a scan in between.

Reproduction: `test_r5_i1_unlock_of_a_may_be_copy_survives_the_next_scan` fails on `the next scan locked the copy again`.

Fix: `_lock_fresh` must not lock again a row the user unlocked for this g. Record the decision, for example as a journal row of op `lock` on that uid, which also makes the row not fresh. Or store the g id on the lock and keep a "dismissed" marker.

### R5-I2 (important, reproduced): a stale stored fingerprint proves "same content" for a changed file

`filemgr/merge.py:102-106, 225-246`; `pipeline/scan.py:160-164` (the stat changes, but `fingerprint` and `fingerprint_key` are kept); `backup/plan.py:255-281` (same trust).

X is sorted. A plain copy C exists, and both rows have fingerprints (the duplicates scan stores them). C is then edited in place at the same size (a tag editor rewrites its header). The scan updates C's stat but keeps the old fingerprint. X is deleted by hand. Rule 1B finds C "the same content" by the stale fingerprint and merges it: C, a different file, takes X's uid, history and match (and its lock, if X was locked). The duplicates scan checks `fingerprint_key`; merge.py does not.

Reproduction: `test_r5_i2_a_changed_copy_with_a_stale_fingerprint_never_takes_the_uid` fails on `the changed copy took X's uid by its stale fingerprint`. The fingerprints are set the way the duplicates scan sets them; the test says so.

Fix: trust a stored fingerprint only when `fingerprint_key == stat_key` of the row's current stat. Otherwise treat it as missing: compute it within the budget, or "unknown" for a gone row. Better still, the scan clears `fingerprint`, `fingerprint_key` and `full_hash` when the key changes.

### R5-I3 (important, reproduced): a locked file moved to another filesystem stays unlocked while a folder is switched off (and, by the rule itself, until every folder is scanned)

`filemgr/merge.py:280-283, 307-312`.

Fix pass F withholds rule 1B while any watch rule is switched off (D3). `merge_weak` locks the fresh rows of C only when C has two or more rows (or one that is not fresh). With exactly one fresh candidate, neither the merge nor the lock happens. The moved file stays unlocked for as long as the folder is off. The rule itself has the same gap for a shorter time: between the move and the whole-library scan, one candidate is never locked, although two candidates are.

Reproduction: `test_r5_i3_a_switched_off_folder_does_not_leave_a_moved_locked_file_unlocked` fails on `X is unlocked at its new place`. The test simulates the other filesystem by rewriting the stored dev and inode.

Fix: when g is locked and the merge does not run for any reason (library not fully scanned, a switched-off folder, or C with one fresh row), lock every fresh row of C with the note, as in the two-candidate case.

### R5-I4 (important, reproduced): rule 1B searches rows outside the library (a removed watch folder), and the restore then moves that copy

`filemgr/merge.py:229`; `api/pipeline_routes.py:239-245` (removing a watch rule keeps its rows: `watch_rule_id` becomes NULL, and they stay live for ever because `_mark_gone` filters by rule).

A backup copy (`cp -p`) sits in a watch folder W2, and the user removes W2. X is moved by hand out of the library, for example to a USB disk. After two library scans, C holds only the copy's stale row, and the copy takes X's uid. The restore finds the uid live at the copy (step 1) and moves the backup copy into the library.

Reproduction: `test_r5_i4_a_copy_in_a_removed_watch_folder_never_takes_the_uid` fails on `the copy in the removed folder took X's uid`. I also ran the same steps in a scratch script without that first assertion. The restore answered `ok` and moved `backup/x.mkv` to `lib/Movies/incoming/x.mkv`, and the backup folder's tree changed.

Fix:
- C and G only take rows inside enabled watch folders, as `_candidates` does.
- Removing a watch rule marks its rows gone, or they are excluded by `watch_rule_id IS NULL`.
- The R5-B1 fix 2 (`first_seen_at <= g.last_seen_at` excludes the candidate) also covers this case.

### R5-I5 (important, reproduced): a hand move of a file that has a hard link elsewhere never carries its uid

`filemgr/merge.py:132-143`.

On Unraid with the *arr apps, a library file usually has a hard link in the download client's seeding folder. When both folders are watched, the link has its own fresh row. Rule 1A counts every fresh row with g's inode as a partner, including the link that was there all along. So a hand move or folder rename of any such file finds "two partners", and nothing merges. The uid, history, match and lock are lost. The restore asks the user to pick between the moved file and the seeding link: moving the seeding link would break seeding. A locked file locks both, and R5-I1 then keeps the seeding link locked.

Reproduction: `test_r5_i5_a_hand_move_of_a_hard_linked_file_keeps_its_uid` fails on `X lost its uid`.

Fix: a live row that is still at its own path and was first seen at or before `g.last_seen_at` is another link, not g's new place. Leave it out of `ns`. It has the same inode, so it is the same bytes, and leaving it out can never give the uid to another file.

### R5-I6 (important, measured): rule 1B's cost on every scan is proportional to all gone rows of 30 days, and quadratic within one size

`filemgr/merge.py:269-314`, called at the end of every `scan_rule` (scan.py:275), so once per watch rule per pass.

Measured with `merge_weak` on synthetic databases (scratch script; CPUs shared with check runs, so the times are high):

| Live rows | Gone rows (30 days) | Gone rows of one size | Queries per call | Time per call |
| --- | --- | --- | --- | --- |
| 50,000 | 300 | 0 | 1,502 | 0.58 s |
| 50,000 | 300 | 300 | 1,203 | 1.26 s |
| 50,000 | 1,000 | 1,000 | 4,003 | 9.8 s |
| 50,000 | 2,000 | 2,000 | 8,003 | 42.3 s |
| 30,000 | 20,000 | 0 | 100,002 | 38.8 s |

- The question's case (50,000 rows, a few hundred gone rows): about 5 queries per gone row per scan, no `lstat`, and at most 20 fingerprints. That is acceptable.
- But every gone row is checked again on every scan for 30 days, even when nothing changed. Most gone rows are files the user deleted, and those never merge.
- Inside one size class, every g loads all k same-size gone rows, so the cost grows with k². Examples: identical tracker `.txt` or `.jpg` sidecars deleted in a clean-up.
- A missing folder (R5-B1) with 50,000 rows costs about 250,000 queries per scan, per watch rule.
- `merge_moved` is linear: one dev/inode query per created and per gone row, and `lstat` only for live partners.

Fix:
- Run `merge_weak` once per scan pass, or only when a stamp moved past a gone row's mark.
- Check each gone row once after the whole library is scanned past it, then remember the outcome until a same-size row is created.
- Load G and C with one grouped query per size, capped (as `SAME_SIZE_CAP` is).

### Minor

- **R5-M1** (by reading, matches fix pass F's changed test `test_deleted_outside_app_says_cannot_find`): step 1 answers "Scan W1, then try again". After the user scans W1, the answer names W1 again (and every other folder), because the scan that set the gone mark started before it. This follows from the rule and a second round lifts it, but the words should say "again" so the user does not think the first scan was lost.
- **R5-M2** (merge.py:298-303): when the fingerprint budget runs out (or g has no fingerprint), a locked g locks every live row of its size. The note "This may be the locked file …" then lands on files that do not match it. Together with R5-I1, those locks come back after each Unlock while g has no fingerprint.
- **R5-M3** (follow.py:301-302): above 50 rows of the same size, AMBIGUOUS lists 50 unproven paths as "This may be one of these files".
- **R5-M4** (follow.py:449-458, 575-610): the pick is checked against `cands`, which holds folder paths for `unchecked` and the record's own path for `changed`. It is safe only because `proves` then fails. The picked file takes the uid through `follow_rows`, so the record's row keeps the old file's dev, inode, size and mtime until the next scan, and to rule 1A it looks as if its file has left. Not reproduced as harmful.
- **R5-M5**: the tests the rule asked for on sort, compress plan, duplicate removal and rename refusing the "may be" locked copies are missing (D22). An Unlock-then-scan test is missing too; it would have caught R5-I1.
- **R5-M6**: `is_locked` and the API do not return `lock.note` (D21), so the UI cannot show the words yet.
- **R5-M7** (not reproduced): two scans of different watch rules can run `merge_moved` and `merge_weak` at once in two sessions. A double merge of one g would raise StaleDataError after the stamp commit: the scan fails, and no file moves.
- **Nit**: `follow._like_escape` is unused.

### Checked and found sound (no finding)

- **The four earlier blockers.** P4-B1: an older identical file is offered, never moved. R2-B1: a twin is offered, never restored as X. R3-B1: a copy plus a hand move in one scan merges by inode. R4-B1: a `cp -p` copy while X sits unscanned in W2 does not merge. The xfail-free R4 tests pass, and I re-ran these paths by reading.
- **Hand moves inside one filesystem** (source first, destination first, both in one scan), with a `cp`/`cp -p` copy made before or after: rule 1A carries the uid (fix pass F's tests). The only exception is hard links (R5-I5).
- **"Across filesystems"** (stored dev and inode rewritten): weak merge only once the whole library is scanned. One candidate merges, two are offered, and a candidate with history is not offered.
- **Inode reuse**: covered by D1. Same size plus the same mtime or fingerprint is needed, so different bytes on a reused inode never merge.
- **A file modified after the move**: no proof, so no merge. The restore answers NOT_FOUND or `changed`.
- **A folder renamed by hand with many files**: merged one by one by inode, and linear (except hard links, R5-I5).
- **Picks** of a locked, claimed, outside or unlisted path are refused (LOCKED, BUSY, PICK_NOT_A_MATCH). A pick that no longer proves is refused (PICK_NOT_PROVEN).
- **Watch rules**: a rule added after the record is named until it is scanned. A switched-off rule is not required by the restore. A removed rule is not required, but its rows are searched (R5-I4).
- **A scan stopped half-way**: `ctx.checkpoint` raises before `_mark_gone` and the stamps, so it does not count as scanned since.

## 3. Can the user get stuck?

- **After an Unlock of a "may be" copy, yes (R5-I1).** The lock comes back on every scan for 30 days. Doing what the note asks is undone.
- **While a folder is switched off (R5-I3).** No weak merge ever happens. The restore still offers the candidates to pick, so a restore is not stuck. The lock, however, is not restored.
- **"Scan W1"** (R5-M1) is lifted after a second round of scans. The words should say so.
- **A locked "may be" candidate** is refused with "Locked: unlock it first". The user can unlock it and pick, and the pick is accepted (Unlock writes no history, so the row is still a candidate).
- **Every other refusal I tried** is either lifted by the scans it names or replaced by a true reason (NOT_FOUND once every folder is scanned and nothing matches).

## 4. Cost

See R5-I6.

## 5. Closing

- (a) **Yes**: a restore can move a file that is not proven to be the record's file. After a library disk was offline for two scan rounds, a lone `cp -p` backup copy took the record's uid, and the restore moved that backup copy into the library (R5-B1, reproduced). A copy in a removed watch folder takes the uid the same way (R5-I4, reproduced). After a hand swap, the restore asks the user to confirm moving the other file as "changed" (R5-B2; this needs the user's confirmation).
- (b) **Yes**: a locked file can become unlocked without the user unlocking it. A hand swap or a replace at the same path leaves the lock on the path, which now holds the other file (R5-B2). An offline disk plus a backup copy moves the lock to the copy, and X comes back unlocked (R5-B1). A locked file moved to another filesystem while a watch folder is switched off is never locked at its new place (R5-I3). All three are reproduced.
- (c) **Yes**: a uid can move to the wrong file. To a backup copy while the original's disk is offline (R5-B1). To a copy in a removed watch folder (R5-I4). To a changed copy through a stale stored fingerprint (R5-I2). And the uid stays on the path after a hand swap (R5-B2). All four are reproduced.
