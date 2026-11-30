# Phase 10 part 4: sixth independent review (fix pass G: identity only on inode proof; fail-safe locks)

Reviewer: Opus 5.5, cloud copy (2 CPUs, shared with two other runs), 2026-11-30. Code at `632c7fe` (last
`phase 10 fix G:` commit). No product code was changed. Reproduction tests: `tests/test_p10_review_part4_6.py`
(9 tests, each strict xfail; each fails at its own assertion, checked with `--runxfail`). Where a test simulates
another filesystem or inode reuse it rewrites stored values and says so in its docstring.

Read: `filemgr/merge.py`, `pipeline/scan.py`, `restore/follow.py`, `filemgr/locks.py`, migration `0015`, and every
caller of `is_locked` (sort plan and apply, rename and pattern rename, folder rename, delete, compress plan, encode
start and swap, image optimize (same swap path), duplicate removal, restore, revert, import, NFO write, selection).

## 1. Built as written? Differences from the rules

| Rule | As written | As built | Safe? |
| --- | --- | --- | --- |
| I1 proof | equal size, equal mtime **and** the fingerprint of n now equals g's valid stored one; no valid fingerprint, no proof | size and mtime alone when g has no valid fingerprint (G's deviation 1). Scans store no fingerprint, so in practice the proof is (dev, inode) + size + mtime | **Not quite.** Inode reuse by a different file with the same size and mtime merges (R6-M2). Unlikely; the harm is a wrong match, wrong history (a restore then moves the wrong file) and a lock on the wrong file. Rows with history or a lock could take the proof from the journal's fingerprint instead |
| I1 candidates | rows of another uid with n's (dev, inode) whose file is no longer at their path | as written (`_eligible_gone`: gone, lstat fails, or another inode); gone-for-good rows excluded | Yes |
| I1 n | a row this scan created | also requires n "fresh" (no history, no lock at its path) | Yes (stricter). Costs 2 queries per created row (R6-M3) |
| I1 twins | no merge when two rows created in this scan share the inode | as written (`first_seen_at == scan_start`) | Yes. Two rules scanned in parallel get two scan starts (R5-M7, still open) |
| I1 removals | rule 1B, its budget, the 30-day pass, the switched-off branch, "gone row looks for a fresh row" | all gone (`merge_weak` and the reverse direction are absent) | Yes |
| I2 | missing, not a folder, cannot be listed, or empty while it has live rows: fail, mark nothing gone, set no time, given words | as written. The job ends `failed` with the words (runner keeps `str(exc)`), with a traceback in the log on every timer run | Yes, but a folder emptied on purpose, or a disk that never comes back, blocks every step-2 restore, and the words send the user to a scan that cannot succeed (R6-I4). A union share with one disk missing is not empty, so that disk's rows are marked gone. That is safe: they come back by path, and locks stay on their paths |
| I2 deviation 2 | (consequence of the rule) | a hand move that empties the source is carried only when the destination is scanned first | Safe (nothing moves wrongly), see R6-I4 for the way out |
| I3 | candidates in enabled folders, proven now by a fingerprint computed from disk; nothing restored automatically; a pick must be a candidate | as written. When the journal place has no fingerprint (legacy rows), a candidate proves by size and mtime. That is pick-only, so it is safe. Capped at 50 same-size rows in path order (deviation 5) | Yes. The cap can hide the real file (rare, the words say so). The run does not prove the file again between plan and run; it only checks `lexists` (not reproduced) |
| I3 step 1 | "as fix pass F built it" | the uid's live row proves by size and mtime; a "changed" row is offered with CHANGED and moved on confirm | See R6-I2: after a replace at the path, the app knows that the file has another inode, size and content, but asks as if the file had been edited |
| L1 | path or ancestor lock; or the file at the path has a lock's (dev, inode); words name the lock path | as written; one "is there any file lock" query on every call, then one lstat and one indexed lookup | Yes for blocking. Unlock only removes locks by path, so a lock that holds a file through its inode cannot be removed from that file (R6-I3) |
| L1 refresh | refresh (dev, inode) when the scan finds the locked path with the same uid **and content** and a new inode | same size and mtime only; the row's fingerprint is then cleared (`_apply_stat`) | **No**, see R6-M1: a different file with the same size and mtime at the locked path takes the lock's inode, and the real locked file elsewhere loses its protection |
| L2 | at the end of a completed scan, copies **in the scanned folder** of locked files whose rows are gone | as written, plus: zero-byte files excluded (deviation 4); a lock now stores the file's fingerprint (deviation 7) | Built as written, but the rule has a gap: when the destination folder is scanned before the source, the copy stays unlocked until the destination is scanned again (R6-I1). Locks made before G have no fingerprint, so they get no L2 protection until set again (deviation 3, R6-M5) |
| L2 unlock memory | a table or column in 0015 | `lock_dismissed` table and `lock.may_be_of` | Yes. A "may be" lock is never removed when the locked file comes back. The user unlocks each copy, which is not a stuck state |
| L3 | the lock goes with the uid (path, dev, inode) | as written (`_merge`) | Yes |
| Cost | one indexed lookup per created row; per scan one query, then by size | 4 queries per created row; L2 runs one query per gone lock, plus 3 queries and a fingerprint read for each same-size fresh row, on every scan | Linear, not quadratic, but well above the rule (R6-M3) |
| Migration 0015 | add the L2 table or column | `lock.may_be_of`, `lock_dismissed`; `ix_lock_dev_inode` already exists (0013) | Yes. `test_0015_upgrade_and_downgrade` does not check the two new objects (R6-M5) |

## 2. Findings

### R6-B1. A revert moves a locked file (pre-existing since part 4, `138e7dd`)

`organize/apply.py:807-809` (`_inverse`) and `:959` (`_busy_for_revert`) call `is_locked` on the journal row's
`src` and `dst`. The move itself starts from `here = follow.here_for(db, j)` (`:818`), the chain's place, and that
path is never checked. Reproduction:
`test_r6_b1_a_revert_moves_a_locked_file_from_where_its_chain_left_it`. A sort, then an app rename, then the user
locks the renamed file. Reverting the sort moves it back to `incoming/` without an Unlock. A restore of the same
change is refused, because `follow.plan` checks the chain's place. The same pattern applies to `swap_in`
(`:880`), by reading.
**Fix:** in `_inverse`, check `is_locked(here)` (and `home`) for `move` and `swap_in`, and pass `[here, home]` to
`_busy_for_revert`; the job re-plans, so the run-time check follows.

### R6-I1. L2 looks only in the scanned folder, so destination-first order leaves a moved locked file unlocked

`filemgr/merge.py:231-239`. L2 runs only for locks whose row is already gone, and only over rows of the folder
being scanned. Take a locked file moved by hand to another filesystem:

- The destination is scanned first. The new row is created while the locked row is still live, so L2 adds nothing.
- The source is scanned next. The locked row goes gone, and L2 looks only in the source folder.

The copy stays unlocked, and can be deleted, renamed, sorted or compressed, until the destination folder's next
scan. If the destination is a New files folder, the processor runs right after that first scan.
Reproduction: `test_r6_i1_…_destination_is_scanned_first` (other filesystem simulated with `_other_filesystem`;
Delete's planner returns no refusal).
**Fix:** when a scan marks a locked row gone, run the same-size search over fresh live rows of **every enabled
folder** (the size index makes it one query per lock). Or, at each scan, also treat a locked row whose file is not
at its path (one lstat per file lock) as missing.

### R6-I2. A file replaced at its path keeps the row's uid; an import moves it without a question, and a restore moves it on confirm

`pipeline/scan.py:193-201` keeps the uid on the path when the file there has another (dev, inode) **and** another
size or mtime. This is the case R5-B2 named ("a replace at the same path"). G kept it for copy-backs, but a
copy-back has the same size and mtime.

- `backup/plan.py:304-317` (`_locate`, uid step) proves the uid's row against the **row's own** size and mtime.
  After a scan that is always true. The record's size, mtime and fingerprint are never compared, so the import
  plans "Will be moved" for the other file.
  Reproduction: `test_r6_i2_an_import_moves_a_different_file_that_sits_at_the_uid_rows_path`.
- `restore/follow.py:237` and `:491-492`: the restore answers CHANGED ("This file was changed after that change.
  Confirm …"), which tells the user it is the same file, edited. On confirm it moves the other file.
  Reproduction: `test_r6_i2_a_restore_confirm_moves_a_different_file_put_at_the_place`.

**Fix:** in `_locate`, prove the uid's row against `rec["size"]`, `rec["mtime"]` and `rec["fingerprint"]` (as the
trusted dev and inode step already does); otherwise answer "changed" with words. In the restore, when the file at
the place has another (dev, inode) than the journal recorded and another size, say "Another file is at this place
now; it is not the file that change moved." and do not offer confirm (or offer it with those words).

### R6-I3. Unlock removes locks by path only: a file locked through its inode cannot be unlocked from that file

`filemgr/locks.py:106-111`, `api/filemgr_routes.py:71-79`. Take a lock whose file was deleted by hand. Its row goes
gone, but the lock (path, dev, inode) stays for ever. When the filesystem reuses the inode (ext4 and xfs do), the new
file is "Locked as …/old.mkv". The user selects the new file and presses Unlock: nothing is deleted, the answer
says `files: 1`, and the file stays locked. The old path has no live row, so the UI cannot select it either.
Reproduction: `test_r6_i3_unlock_of_a_file_locked_through_a_stale_inode_does_nothing` (reuse simulated by
rewriting the lock's inode). The same silent no-op happens for a seeding hard link of a locked library file, and
for b.mkv after a hand swap; there the user can unlock the named path, so neither is stuck.
**Fix:** Unlock of a path removes the lock that `is_locked(path)` returns (its own path), and the answer names it.
Also, when a scan marks a locked row gone, keep the lock's path but clear its (dev, inode). Or clear them when L2
finds no copy after the library has been scanned since. Either way, a stale inode can no longer lock a stranger.

### R6-I4. An emptied or offline folder blocks every step-2 restore, and the words send the user to a scan that fails

`restore/follow.py:244-249`, `:279-285`, `pipeline/scan.py:77-87`. Rule I2 refuses every scan of a folder that is
empty while it has live rows, with no confirm, and keeps its rows live. `_unscanned_rules` then names that folder
in every step-2 restore of the whole library: "Scan {lib}, {W1} …, then try again." Scanning W1 always answers "…
is not there or is empty …".
Reproduction: `test_r6_i4_a_folder_emptied_on_purpose_blocks_restores_with_words_that_cannot_be_followed`.
The ways out exist but nothing says so: put any entry in the folder, or switch the folder off or remove it in
Settings. A disk that never returns is the same.
**Fix:** a confirmed "Scan anyway, it is empty on purpose" (the scan then completes and marks the rows gone), and
restore words that name a folder whose last scan failed: "{folder} is not there or is empty. Scan it anyway, or
switch it off in Settings, then try again."

### R6-M1. The copy-back refresh moves a lock's inode on size and mtime alone

`pipeline/scan.py:195-196`, `filemgr/locks.py:138-142`. Rule L1 says "same uid and content". The code compares
size and mtime only. A different file with the same size and mtime at the locked path takes the lock's (dev, inode).
The real locked file, moved elsewhere by hand, loses its inode protection, and the scan of its new folder creates a
fresh unlocked row for it (I1 finds no partner, because the old row now holds the impostor's inode).
Reproduction: `test_r6_m1_…_takes_the_locks_inode`. Unlikely in practice: it needs an equal byte size and an mtime
equal to the millisecond. After any copy-back, `_apply_stat` also clears the locked row's fingerprint, so L2 has no
proof for that lock from then on.
**Fix:** refresh only when the fingerprint computed now equals the locked row's valid stored one (a lock stores
one since G), and store the new fingerprint and key on the row.

### R6-M2. Inode reuse with the same size and mtime carries history, match and lock (the I1 deviation)

`filemgr/merge.py:188-195`. Without a valid stored fingerprint, I1 merges on (dev, inode), size and mtime.
Reproduction: `test_r6_m2_…` (reuse simulated by rewriting the deleted row's inode). It needs a freed inode
reused by a file with the identical byte size and an mtime equal to the millisecond. Different content and the same
mtime happens only when a tool sets mtimes (`cp -p`, rsync, archive extraction at 2 s resolution), so this is very
unlikely. The harm if it happens:

- The new file shows the deleted file's match, so a sort names it as that title.
- Its history: a restore of the deleted file's change proves it in step 1 by size and mtime and moves it to that
  file's original place.
- Its lock: the new file is locked, which is fail-safe.

**Fix:** keep the size-and-mtime proof only for rows with no history and no lock. For a row with history, take the
fingerprint from its newest journal place (`JournalOp.fingerprint`/`hash`, recorded at move time). A locked row
already stores one.

### R6-M3. Cost above the rule: 4 queries per created row; L2 per gone lock on every scan

Measured on synthetic rows (`before_cursor_execute` counter, `os.lstat` and fingerprint counters; 2 shared CPUs):

| Case | Queries | lstat | Fingerprints | Time |
| --- | --- | --- | --- | --- |
| `merge_moved`, 50,000 rows, 2,000 marked gone, none created | 1 | 0 | 0 | 11 ms |
| `merge_moved`, first scan: 50,000 rows created | 194,001 (≈ 4 per row) | 0 | 0 | 61–69 s |
| `lock_may_be_copies`, 500 locks of gone rows, 3 fresh same-size rows in the folder | 5,001, the same on every scan | 0 | 1,500, the same on every scan | 1.5 s |
| `is_locked` ×1000, 0 / 1 / 500 file locks | 2,000 / 2,000 / 2,000 (+1 per call when the lstat succeeds) | 0 / 1,000 / 1,000 | 0 | 0.52 / 0.70 / 0.65 s |
| `is_locked` for 50,000 rows (the selection summary's loop), 0 / 1 file lock | 100,000 / 99,999 | 0 / 49,999 | 0 | 30.0 / 36.3 s |

Nothing is quadratic, and the number of locks does not change the cost of `is_locked`.

- `_pair_for` runs `_fresh` (2 queries) and `db.get` before the one lookup the rule allows. A first scan of 50,000
  files therefore pays about a minute extra here. Lookup first, then `_fresh` only on a hit, or one self-join for
  all created rows.
- L2 re-reads the same non-matching same-size files on every scan (their fingerprint is not stored, against "do
  work once"). It costs one query per gone lock per scan, and gone locks never go away.
- `is_locked` always runs the "any file lock" query (2 queries even with no file lock; 1 before G). On a network
  share every per-row lstat is a round trip.

**Fix:** batch `merge_moved` into one join; in L2, join gone-lock rows to same-size fresh rows in one query and
store the fingerprints it computes, with their key. In loops (selection summary, sort plan), let callers pass a
precomputed "has file locks" flag.

### R6-M4. A folder rename sees locks by path only

`filemgr/rename.py:261-266`, `:149` (`check_folder_now`). Also the `movedir` revert, `organize/apply.py:800-805`.
Take a locked file moved by hand into a folder, before any scan. `locks_under(folder)` misses it, because its lock
path is still the old one, so renaming the folder moves the locked file. The file stays locked by inode at its new
path.
Reproduction: `test_r6_m4_a_folder_rename_moves_a_locked_file_moved_into_it_by_hand`.
**Fix:** before a folder rename, also check `_lock_by_inode` for the file locks whose stored path is not under the
folder (one lstat per file lock, or a walk-free check of lock inodes against the folder's rows).

### R6-M5. Migration test and old locks

`tests/test_p10_migration.py:184` checks neither `lock.may_be_of` nor `lock_dismissed` (upgrade or downgrade).
Locks made before G have no stored fingerprint, so L2 never protects their copies until the user sets them again
(G's deviation 3). A scan that sees a locked row with no valid fingerprint could compute one, once.

### R6-M6. The selection summary fails above 32,766 ids (pre-existing)

`filemgr/selection.py:25-26`: `MediaFile.id.in_(ids)` with a 50,000-row "all" view raises `sqlite3.OperationalError:
too many SQL variables`. Found while measuring R6-M3; not caused by G. Chunk the `IN` list (as `scan.py` does by
500).

### Not reproduced, by reading only

- The restore and import runs do not prove the file again between plan and run; they check `lexists` only.
- The sort, compress and duplicate-removal refusals of a "may be" or swapped file call `is_locked` on the path they
  touch (`organize/plan.py:284`, `organize/apply.py:242,530`, `compress/swap.py:111,218,237`,
  `compress/service.py:728`, `duplicates/executor.py:743,748,816`, `organize/nfo.py:202`,
  `backup/plan.py:337`, `backup/apply.py:140`); not tested here.
- R5-M7 (two folders scanned in parallel merging one row twice) is still open, as G says.

## 3. Can the user get stuck?

- **A folder emptied on purpose:** its scans fail for ever, and its rows stay live. Every step-2 restore names it.
  The way out is real but unstated: add any entry, or switch the folder off or remove it (R6-I4).
- **A disk that never returns:** the same, plus a traceback in the log on every timer run.
- **A "may be the locked file" lock after Unlock:** the Unlock is remembered (`lock_dismissed`; G's test runs three
  scans). It is not stuck. When the original comes back, the "may be" locks stay until each one is unlocked.
- **A restore that answers `unchecked`:** fine while the named folders can be scanned. With an emptied or offline
  folder it never clears (R6-I4).
- **A file locked through a stale inode:** stuck in the UI. Unlock on it does nothing, and the lock's own path has no
  live row to select (R6-I3).

## 4. Checks

Run in this clone at `632c7fe` plus the two review files, with two other runs sharing the 2 CPUs:

- `bash tools/check_phase10.sh 4`: SUMMARY: 74 passed, 0 failed, 0 skipped in 196 s.
- `bash tools/check_phase10.sh 3`: SUMMARY: 65 passed, 0 failed, 0 skipped in 106 s.
- `bash tools/check_phase10.sh 2`: SUMMARY: 49 passed, 0 failed, 0 skipped in 167 s.
- `bash tools/check_phase5.sh`: SUMMARY: 15 passed, 0 failed, 0 skipped in 55 s.
- Migration tests (`test_migration_0009.py`, `test_migration_0010.py`, `test_p10_migration.py`): 6 passed in 3 s.
- `bash tools/check_phase0.sh`: SUMMARY: 16 passed, 1 failed, 1 deferred (image size), in 192 s. Re-run alone: the same,
  in 194 s. The failed item is `pytest`. Its 170 s timeout interrupts the run, and the run ends in a pytest teardown
  `KeyError` (the interrupt). This is a timing failure. The same pytest set without the timeout: 436 passed,
  8 skipped, 0 failed in 260 s, at load average 8 on 2 CPUs (the two other runs). It is not attributable to G: the
  largest scan test (`test_anime_scale_1000_episodes_zero_calls`) took 26 to 41 s both at `852b2da` (before G) and
  at `632c7fe`, which is noise. Check 0 should be re-run on the PC.
- `tests/test_p10_review_part4_6.py`: 9 xfailed (strict) in 2 s; with `--runxfail` all 9 fail at their own
  assertion.

Fix pass G's own claims (checks 4, 3, 2, 5 green; the eight review-5 tests pass without xfail) hold here.

## 5. Closing answers

- **(a)** Yes. An import moves a file replaced at the uid's path, proven only against the row's own stat, without
  asking (R6-I2). A restore moves such a file after a confirm whose words call it "changed". Inode reuse with the
  same size and mtime lets a restore move the wrong file (R6-M2, very unlikely). I found no way through a pick.
- **(b)** Yes. A revert moves a locked file that a later app move took elsewhere (R6-B1, pre-existing). A locked
  file moved to another disk is unprotected when the destination is scanned first (R6-I1). A same-size, same-mtime
  file at the locked path takes the lock's inode (R6-M1). A folder rename moves a locked file moved into the folder
  by hand (R6-M4).
- **(c)** Yes, in two ways, both without a merge or both unlikely:
  - The uid stays on a path whose file was replaced (R6-I2). The harm: an import or a confirmed restore moves the
    other file.
  - Inode reuse with an identical size and mtime (R6-M2). The harm: the new file gets the old file's match, so a
    sort names it wrongly, and its history, so a restore moves it; its lock is fail-safe.
- **(d)** Yes. A file locked through a stale inode cannot be unlocked from the UI (R6-I3). A folder emptied on
  purpose, or a disk that never returns, blocks every step-2 restore until the user guesses to switch the folder off
  or put something in it (R6-I4).
