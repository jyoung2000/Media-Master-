# Phase 10 part 4: fourth independent review (fix pass E)

Reviewer: Claude Code (Opus 5.5), cloud copy, 2026-11-30, 10:20Z to 11:02Z. Reviewed state: `8b96ba1` (fix pass E, commits `phase 10 fix E:`). I changed no product code in this run.

Reproduction tests are in `tests/test_p10_review_part4_4.py`: four tests, each marked `@pytest.mark.xfail(strict=True, reason="<id>")`. With `--runxfail`, each fails on the assertion its docstring names, not on an error (checked: `4 failed`). Run normally: `4 xfailed in 3.5 s`.

**The orchestrator must add `tests/test_p10_review_part4_4.py` to `tools/check_phase10.sh` (part 4, group a).** Part 1 checks that every `tests/test_p10_*.py` is named in the script. I was asked to commit only this report and the test file.

## 1. Verification of fix pass E

| Finding | Verdict | Evidence | Variations tried |
| --- | --- | --- | --- |
| **R3-B1** (a restore moved a later copy while the record's own file was moved by hand and not yet scanned) | **Fixed for the case reported. Fix pass E's merge change reopens the same harm by another path (R4-B1). The "every folder scanned" check can be passed by a scan that walked past the file (R4-I2).** | Step 1 (`restore/follow.py:217-225`): a live row of the uid whose file is missing answers UNCHECKED with that row's folder, and no search runs. Step 3 (`:241-257`): `_unscanned_folders` (`:275-291`) lists every enabled watch folder whose `last_scan_at` is older than the record's `gone_at`. The review-3 test passes. | See §1.1. |
| **R3-I1** (a file moved by hand between watched folders lost its uid and lock when the destination was scanned first) | **Fixed for both scan orders, but the wider new-row set is a regression (R4-B1, R4-I1).** | `merge_moved` (`filemgr/merge.py:96-108`) adds to N every history-free live row with `first_seen_at >= cutoff`, where `cutoff` is the *earliest* `last_seen_at` of *any* gone row in the database (`:100`). A scan does not refresh `last_seen_at` for an unchanged file (`pipeline/scan.py:143-149`; it is refreshed only when the row was gone or its unit or role changed). So N holds copies that sat beside the record for a long time. Both review-3 orders pass. | See §1.1. Both R4-B1 and R4-I1 **pass with the pre-fix-E `merge.py` (`ef687b6`)**, checked by monkeypatching `pipeline.scan.merge_moved` with the old function: `2 passed`. |
| **R3-I2** (an older `job` snapshot arrives after a newer one) | **Fixed.** | `_publish` (`activity/runner.py:291-305`) reads the row, builds the dict and calls `bus.publish` under `_pub_mu`. The only `bus.publish("job", …)` is at `:305`. All 18 `_publish` call sites go through it, including `start_external` (`:1071`), `mark_item` (`:1195`, or `progress` → `:651`), pause (`:682`), resume (`:755`) and stop (`:800`). `_pub_mu` never takes `_mu` inside, so there is no lock-order cycle. | See §3. |
| R3-M1 (an empty record restored by search) | Fixed | `find` returns `missing` when `place.size == 0` (`follow.py:233`). Review-3 test passes. | |
| R3-M2 (a restored candidate's row is left live) | Fixed | `follow_rows` → `_absorb` (`follow.py:611-639`). Review-3 test passes. | Code reading only. |
| R3-M3, R3-M5 (backup budgets) | Fixed per their tests | `test_p10_backup.py` 40 passed as `nobody`. | I did not re-probe these with hostile files. |
| R3-M4 (one live path called "ambiguous") | Fixed | APART words (`follow.py:344-345`). | |
| R3-M6 (a revert of a revert does not revive) | Fixed per its test | | Code reading only. |
| Temporary folder fallback and the `/data` guard | **Fixed. No test writes to `/data`.** The guard gives false failures when another process writes there (R4-M3). | See §5. | |

### 1.1 R3-B1 and R3-I1: what each attempt did

Each scenario uses real scans (`scan_rule`) and the review-3 helpers: sort X, act on disk, then plan and run the restore. "Wrong move" means a file other than X changed place. "Lock lost" means the moved X is not locked afterwards.

| Scenario | Result | Wrong move? | Lock lost? |
| --- | --- | --- | --- |
| R3-B1 as reported: a later copy (new mtime) is scanned, then X is moved by hand, not scanned | UNCHECKED, nothing moves | no | n/a |
| The same, then the user runs the scan the answer asks for | X merged at its new place; restore moves X back | no | no |
| **The same with a same-mtime copy** (`cp -p`, `rsync -a`, or Windows Explorer over SMB), then the scan the answer asks for | **No merge: two new rows prove X.** X gets a new uid; the restore is AMBIGUOUS | no | **yes (R4-I1)** |
| **X moved by hand into a second watch folder W2 (not scanned); a same-mtime copy exists in W1; W1's timer scans first** | **The copy is merged into X.** It takes X's uid, history and lock. If X was unlocked, the restore moves the copy (step 1); if X was locked, the restore answers Locked. When W2 is scanned, the real X gets a new uid | **yes (R4-B1)** | **yes** |
| The same with a new-mtime copy (no stored fingerprint on X's row, so the copy cannot prove X in the merge) | no merge; restore UNCHECKED until W2 is scanned | no | no |
| Three watch folders, one never scanned (`last_scan_at` null) | UNCHECKED naming it | no | n/a |
| A watch folder added after the record went gone | UNCHECKED until it is scanned (null `last_scan_at`) | no | n/a (code reading) |
| **W2's scan is running and has listed new/; X is moved into new/; W1 marks X gone; W2's scan ends** | **W2 counts as scanned (its `last_scan_at` is the end time). The lone copy is restored; X stays in new/** | **yes (R4-I2)** | n/a |
| Restore asked while W2's scan is still running | UNCHECKED (W2's `last_scan_at` is still the previous scan's) | no | n/a |
| **The watch folder that holds X's row is switched off; X is moved by hand to W2; W2 scanned** | **UNCHECKED "Scan <library>", for good (R4-M1)** | no | n/a |
| A watch folder switched off, and X moved by hand *into* it | The restore ignores the switched-off folder, so a lone later copy is restored | yes, by the rule as built | code reading only (R4-I3) |
| A library folder no watch rule covers (organize in place off), X moved by hand into it | Not held up (fix pass E's reading), so a lone later copy is restored | yes, by the rule as built | code reading only (R4-I3) |
| Two gone rows and two new rows of the same content | No merge (`g_to_n` has two rows per G) | no | the locks stay on the old paths (by design) |
| Locked X moved by hand within one watch folder, either scan order, no copy | merged, lock follows (review-3 test, both orders) | no | no |
| Locked X moved by hand, then modified (size changes) | no merge (the proof needs equal size); new uid, lock stays on the old path | no | yes, by design (plan §5.1 proof) |

On the lock: every action checks `is_locked(path)` by path (sort, compress plan, duplicate removal, rename and restore). So "lock lost" means any of them may act on the moved file. I checked the lock state, not each action.

**The plan reading (task item 1).** Plan §5.3 step 3 asks for "the folder" to be scanned since the file went missing. §7 forbids a library folder inside or around a watched folder. So a library folder is scanned only by its own internal rule (`organize_in_place`, `libraries.sync_library_rule`). It is never covered by a New-files rule. Fix pass E's clause "a library folder blocks only when a watch folder covers it" therefore only ever adds the internal rule's path, which is already in the list. A library folder with organize-in-place off is never scanned. A file moved by hand into it can never be seen, and the restore goes ahead. The same holds for a switched-off watch folder. So yes: a restore can go ahead while a folder that could hold the real file has not been scanned, and these folders can never be scanned. Holding the restore up would refuse it for good, so this is a design question (R4-I3), not a coding slip.

## 2. Can a restore be refused for good?

Yes: **R4-M1**. A record whose live row is under a watch folder that is now switched off is answered "Scan <folder>, then try again". `_folder_of` (`follow.py:261-272`) skips switched-off rules, so the words name the library folder or the file's own folder. No scan the user can run marks that row gone. The answer stays after every enabled folder is scanned, even when X has its own new row in W2. Before fix pass E, step 3 found X there and restored it. Nothing wrong moves; the user is asked for something they cannot do.

I found no other permanent refusal. `last_scan_at` is written at the end of a scan (`scan.py:268`) and `gone_at` before it (`:297`), so the scan that marks a row gone also counts as a scan after it. No extra scan is needed. `gone_at` is never refreshed on a gone row (`_mark_gone` takes only live rows). An enabled rule whose folder is offline still gets `last_scan_at`. A rule whose scan always raises would keep its folder in the list. I did not test that case.

## 3. R3-I2: `rev`

- **Monotonic per job within a process: yes.** `_revs[job]` rises by one under `_pub_mu` at each publish (`runner.py:302-304`). Pause, resume, stop, checkpoints, `mark_item`, `start_external`, `requeue_external` and `_finish` all publish through `_publish`. The snapshot served by `GET /activity` carries the last published `rev` (`_job_dict`, `:256`). It is read outside `_pub_mu`, so a GET can carry rev N with state newer than event N. An event N+1 read before the GET can then still arrive after it. That is harmless: N+1 is never older than N, and the last event is always the latest read.
- **After a restart:** `_revs` is empty, so `rev` starts again at 1 under a new `bus.epoch` (`events.py:34`). Recovery (`recover_on_boot`) writes states without publishing, and the first publish of each job then has rev 1. A client must reset its last-seen `rev` when the epoch changes. No client in this clone reads `rev` (grep of `frontend/src`). The ordering under `_pub_mu` alone fixes the race on the server.
- `_revs` is never pruned (one int per job id per process). This is negligible.
- **What a merge with the UI clone's changes to `_run`, `start_external`, `mark_item`, `_mark_running` and `_job_dict` must keep:**
  1. every job snapshot leaves through `_publish`, with no direct `bus.publish("job", …)` and no `bus.publish` of a dict built outside `_pub_mu`;
  2. `_publish` holds `_pub_mu` across `new_session()`, `_job_dict` and `bus.publish`, and nothing under `_pub_mu` takes `_mu`;
  3. `_job_dict` keeps `"rev": self._revs.get(job.id, 0)` and does not take `_mu`;
  4. `start_external` and `mark_item` (the external path with no `ctl`) still end in `_publish`;
  5. if the UI clone's client drops events by `rev`, it must reset on a new `epoch`.

  After merging, grep `bus.publish("job"` (one hit expected) and run `test_r3_i2_the_last_job_event_is_the_final_state` and `test_accuracy_sequence_per_kind`.

## 4. The flake `test_p10_activity.py::test_encoder_killed_before_recover`

**Not reproduced.** It passed in four runs of `tests/test_p10_activity.py` here, at load average 4.8 to 5.0 (19 passed each time), and in part 3 as `nobody` (65 passed). The notes record no failure message, so I cannot tell which assertion failed.

`recovery.end_orphan_encoders` (`activity/recovery.py:56-91`), read line by line:
- It runs first at start-up, before any thread exists. It kills only a pid whose `/proc/<pid>/cmdline` contains `ffmpeg` and the job's own part path, and whose start ticks match when they were recorded.
- A stopped process gets SIGCONT then SIGKILL. A zombie counts as ended (`_alive`).
- In one process at start-up I see no race that kills the wrong process or misses a live encoder.

There is one real gap (R4-M2): after the 10 s wait the pid is put in `ended` and start-up goes on **even if the process is still alive**. An encoder in uninterruptible sleep on a hung network share (Unraid over SMB or NFS) survives SIGKILL for that long. `compress.service.recover()` then runs beside a live encoder writing the part file, which is the thing step 1 exists to prevent.

What the test can fail on, from the code:
1. **(likely, not proven) Another test's job thread writes into this test's database.** `runner` is a process-wide singleton. Each test's `activity_db` makes a fresh database, where job ids start again at 1. The test's own `Job` row gets id 1. The fixture's `runner.shutdown(timeout=10)` stops joining after 10 s. A job thread of an earlier test that is still alive under load then calls `_persist(<its id>, status=…)` through `new_session()`, which is bound to the current (new) database. That changes this test's row from `paused` to `stopped` or `done`. `end_orphan_encoders` selects only active statuses, so it skips the row and the encoder lives: `seen["alive"] is False` fails. This fits "only under load, passes alone". The conftest change in fix pass E (keep the data folder set because "a job thread may still read the settings") shows that such threads outlive their tests.
2. The 10 s wait running out under heavy load. This is unlikely for a stopped `sleep`.

**Fix.**
- Product: when the process is still alive after the wait, do not report it as ended. Keep its job and part file out of `compress.service.recover()` and log it (R4-M2).
- Test:
  - Insert the job with an id no other test uses (for example `id=10_000 + os.getpid() % 1000`).
  - Assert the row's status just before calling `startup`.
  - Assert the returned `ended` list.
  - Have the fixture fail when `runner.shutdown` leaves a live job thread, rather than letting it run into the next test.
  - Run with `-rA`, so the next failure names its assertion.

## 5. The `/data` guard (task item 5)

I ran the checks as `nobody` in a copy at `/home/claude/r4-nonroot/repo`. It has the interpreter copied out of `/root` and a `uv run` shim, and `/data` is owned by root with mode 755, so the tests could not write there. A `sitecustomize` audit hook logged every audit event whose arguments name a path under `/data`, other than listing and stat. A self-test confirmed the hook fires on an `open('/data/…', 'w')`.

| Run as `nobody` | Result | `/data` events logged by the hook |
| --- | --- | --- |
| `check_phase10.sh 4`, first run | 69 passed, **5 failed** in 181 s. All five are the guard at teardown ("the test changed the files in /data/.mediamaster-tmp"): group 1 `test_p10_follow.py` and three tests in it, and group 4 activity and sizes | (hook not on for this run) |
| `check_phase10.sh 4`, again (after the other runs' servers had stopped writing) | **74 passed, 0 failed** in 157 s | **none** |
| `check_phase10.sh 3` | **65 passed, 0 failed** in 93 s | **none** |
| `check_phase10.sh 2` | **49 passed, 0 failed** in 250 s | **none** |
| `test_p10_backup.py` (part 4 group 2) | 40 passed (the temporary folder fell back to `<config>/tmp`) | |

The five part-4 failures are not caused by the tests:
- `nobody` cannot write `/data`, so a test that tried would have raised `PermissionError` there and failed in its body.
- During that run, `import-22.mmbackup` and `import-25.mmbackup` in `/data/.mediamaster-tmp` changed (root-owned, 10:40Z and 10:45Z). The two test servers of other runs write those files.

The guard compares the folder before and after each test, so it fails whichever test is running when another process writes there (R4-M3). **No test touched `/data`.**

## 6. Code read for wrong moves (task item 6)

- `restore/follow.py`
  - Every move goes through `move_row`: journaled first, `rename_noreplace`, never over a file. `_run_plans` re-checks locks, claims, existence and occupancy per file.
  - Step 1 now refuses when the uid's live row is missing.
  - The remaining ways a non-record file moves are R4-B1, which goes through step 1 after a wrong merge, R4-I2 and R4-I3.
- `filemgr/merge.py`
  - The uniqueness rule is sound. The new-row set is not (R4-B1, R4-I1): the cutoff is a global minimum (`:100`), and it is compared with a `last_seen_at` that scans do not refresh.
  - N is now re-collected on every scan over all history-free rows since the oldest gone row in the database. It reads a fingerprint for each such row that has a same-size gone row and no equal mtime. This is cost only.
- `backup/plan.py` and `backup/apply.py`
  - The target is checked with `is_allowed` at plan time and again before the move. The step token is re-checked. Locks, claims, existence, occupancy and device are checked again in `_move_step`. Moves go through `follow.move_row`.
  - For a record from another install, `uid=rec["uid"]` is a uid this database does not have. `follow_rows` then finds no row of it, marks the moved file's own row gone at the old path (`follow.py:620-622`) and moves no row to the target. The next scan merges the file back only when the match is unique. For identical copies, which is the very case §6.5 step 3 pairs, it is not unique, so the files lose their uid, lock and history (R4-M4; code reading, not run). Nothing moves wrongly.
  - The import's `_locate` (`plan.py:283-311`) still tries the chain place after the uid's live row fails. This is the plan's §5.3 step 2 proof, and restore does the same. I note it, but it is not a finding.

## 7. New findings

| Id | Where | What goes wrong | Reproduction | Expected fix |
| --- | --- | --- | --- | --- |
| **R4-B1** | `backend/mediamaster/filemgr/merge.py:100-108` (the N set: the global `cutoff`, `first_seen_at >= cutoff`); `pipeline/scan.py:143-149` (`last_seen_at` not refreshed for an unchanged file) | **The merge gives the record's identity to a copy while the record sits in a watch folder not yet scanned. A restore then moves the copy.** This is R3-B1's harm, through the merge, past the "every folder scanned" guard.<br><br>X is sorted. The user copies X with its mtime kept (`cp -p`, `rsync -a`, an Explorer copy over SMB), and the copy is scanned. The user then moves X by hand into a second watch folder, and the first folder's timer scans first. X's row goes gone. The copy is a history-free live row first seen after X's stale `last_seen_at`, so it is in N. It is the only N that proves X, so it is merged: the copy takes X's uid, history and lock. The restore finds X's uid live at the copy's path (step 1) and moves the copy (if X was locked, the copy now is, and the restore says Locked). When the second folder is scanned, the real X gets a new uid, unlocked. **Regression of fix pass E**: it passes with the pre-fix-E merge. | `test_r4_b1_a_copy_is_not_merged_into_the_record_while_the_record_sits_in_an_unscanned_folder`. Output: `AssertionError: the copy took X's uid`. With the lock and the uid assert removed: `the copy was moved to …/incoming/x.mkv; X is in new/`. | A new row may pair with a gone row G only if it can have appeared after G was last seen:<br>(a) Keep a real "last seen" for G. Either refresh it on every scan that sees the row, or take the start of the last scan of G's rule before the one that marked it gone. Compare per pair, `n.first_seen_at > g_last_confirmed`, never against a minimum over all gone rows.<br>(b) Give the merge the same guard as step 3: pair G only once every enabled watch folder has finished a scan that **started** after `G.gone_at`. Until then G waits, and a later scan merges it (N already includes earlier scans' history-free rows).<br>Test both review-3 orders and this one. |
| **R4-I1** | `backend/mediamaster/filemgr/merge.py:100-108` (same cause) | **Following the "Scan, then try again" advice loses the file's uid and lock when a same-mtime copy exists.**<br><br>R3-B1's own scenario, with the copy made by `cp -p`. The user scans as told. Before fix pass E, the scan's one new row (X's new place) merged. Now the copy is a new row too, two new rows prove X, and nothing merges. X gets a new uid, its lock stays on the empty sorted path, and the moved X is unlocked, so a sort, compress, duplicate removal or rename can act on it. The restore then says AMBIGUOUS (nothing moves). **Regression of fix pass E**: it passes with the pre-fix-E merge. | `test_r4_i1_a_locked_file_moved_by_hand_keeps_its_lock_when_a_later_copy_exists`. Output: `AssertionError: X lost its uid: the copy competed in the merge`. | The R4-B1 fix (a). A row that was live and seen while G was still seen is never in N for G. |
| **R4-I2** | `backend/mediamaster/pipeline/scan.py:268` (`last_scan_at` is the scan's end time); `restore/follow.py:283-284` (`fresh` compares it with `gone_at`) | **A scan whose walk passed the destination before the file arrived counts as "scanned after the record went gone".**<br><br>W2's scan has listed `new/`. X is moved by hand into `new/`, and W1's timer marks X gone. W2's scan ends later, so its `last_scan_at` is after `gone_at`. Every folder looks scanned, the copy is the lone candidate, and it is moved while X sits in `new/`. The same can happen inside one folder: the walk passes `a/` before X moves from `b/` to `a/`. The window is a scan running while the user moves files. The scans run on independent timers. | `test_r4_i2_a_scan_that_walked_past_the_moved_file_does_not_count_as_a_scan_after_it`. It is deterministic: the move and W1's scan run inside W2's first `checkpoint`. Output: `AssertionError: the copy was moved to …/incoming/x.mkv; X is in new/`. | Store each rule's last *finished* scan's **start** time (the `scan_start` recorded before the walk) and compare that with `gone_at`. The scan that marks a row gone then does not count for itself, so one more scan of that folder is needed. The words already ask for it. The same start time serves the R4-B1 (b) merge guard. |
| R4-I3 | `backend/mediamaster/restore/follow.py:275-291` (`_unscanned_folders`: switched-off watch folders and library folders without organize-in-place are not considered) | A record's file moved by hand into a switched-off watch folder, or into a library folder with organize-in-place off, can never be seen by a scan. The restore of a lone later copy then goes ahead and moves the copy. The rule cannot wait for these folders without refusing for good (R4-M1). Plan §5.3 step 3 accepts a lone later history-free copy as the file. That holds only if every place the file could be is scanned, and here they cannot be. | Code reading (both folders are skipped by the code shown). No test. | A design decision for the orchestrator. Either (a) say so in the preview: the restore of a file found by search names the folders it could not check ("mediaMaster did not check …: it found an identical file at …") and asks for Confirm, as CHANGED does; or (b) never restore by search when such a folder exists. Record the choice in plan §5.8. |
| R4-M1 | `backend/mediamaster/restore/follow.py:217-224` (step 1 UNCHECKED) and `:261-272` (`_folder_of` names a folder no enabled rule covers) | **A restore refused for good.** X's row lives under a watch folder the user has switched off. X is moved by hand into another watched folder and scanned there. Step 1 answers "Scan <library folder>, then try again" after every scan the user can run, because no enabled rule can mark that row gone. Before fix pass E, step 3 found and restored X. Nothing moves wrongly. | `test_r4_m1_a_record_under_a_switched_off_watch_folder_is_not_refused_forever`. Output: `AssertionError: refused for good: mediaMaster can't find this file yet. Scan …/lib/Movies, then try again.` | In step 1, answer UNCHECKED only when an enabled watch folder covers the row's path. Otherwise treat the row as gone and go on to step 3 with its guards. Or name what the user can do ("Turn watching on for …"). |
| R4-M2 | `backend/mediamaster/activity/recovery.py:86-90` | After SIGKILL, start-up waits 10 s, then puts the pid in `ended` and goes on even if the process still runs. An encoder in uninterruptible I/O on a hung network share outlives the wait. `compress.service.recover()` then runs beside it, which step 1 is there to prevent. | Code reading. Not run (it needs a process in D state). | If `_alive(pid)` is still true after the wait, log it, leave it out of `ended`, and have compress recovery leave that job's part file and job state alone (or wait longer). |
| R4-M3 | `tests/conftest.py`, the `/data` guard | The guard compares `/data/.mediamaster-tmp` before and after each test. Any other process writing there fails whichever test is running. Five false failures in part 4 here; the fix pass E notes report the same. | §5: part 4 as `nobody` (who cannot write `/data`): five guard failures, all from other runs' servers. | Detect this process's own writes: a `sys.addaudithook` on `open` with a write mode, `os.mkdir`, `os.rename`, `os.replace` and `os.remove`, for paths under the default data folder. Fail the test that made such a call. No false failures from other processes. |
| R4-M4 | `backend/mediamaster/backup/plan.py:355` (`uid=rec["uid"]`); `restore/follow.py:617-622` (`follow_rows`) | An import from another install moves a file under the backup's uid, which this database does not have. `follow_rows` finds no row of it, marks the file's own row gone at the old path, and moves no row to the target. The next scan merges the file only if the match is unique. For identical copies (the §6.5 step 3 pairing case) it is not, so the files lose their uid, lock and history. No file moves wrongly. | Code reading. Not run. | Pass the found row's uid (`found.fid`'s uid) to `move_row` when the record's uid has no row here, and keep the record's uid only in the journal row's text if wanted. |

## 8. Check results

All runs were in this clone or its `nobody` copy, one check script at a time in the background, on 2 CPUs shared with other runs (load average 4.7 to 5.5).

| Check | Result | Time | Notes |
| --- | --- | --- | --- |
| `check_phase10.sh 4` (as `nobody`) | 69 passed, 5 failed, 0 skipped | 181 s | All 5 failures are the `/data` guard tripped by other runs' servers (§5, R4-M3). `test_p10_backup.py` 40 passed. |
| `check_phase10.sh 4` again (as `nobody`, audit hook on) | 74 passed, 0 failed, 0 skipped | 157 s | No `/data` event. `/data/.mediamaster-tmp` unchanged during the run. |
| `check_phase10.sh 3` (as `nobody`, audit hook on) | 65 passed, 0 failed, 0 skipped | 93 s | No `/data` event. `test_encoder_killed_before_recover` passed. |
| `check_phase10.sh 2` (as `nobody`, audit hook on) | 49 passed, 0 failed, 0 skipped | 250 s (the script's figure; above the 180 s target under this load, and each pytest call stayed under its 175 s timeout) | No `/data` event. |
| `tests/test_p10_activity.py` (root, 4 runs) | 19 passed each time | 10 s each | The flake was not reproduced. |
| `tests/test_p10_review_part4_4.py` | 4 xfailed; with `--runxfail` 4 failed on their named assertions | 3.5 s | R4-B1 and R4-I1 with the pre-fix-E merge: 2 passed. |

Not done in this run:
- `check_phase10.sh 5`, and checks 0 to 9 of earlier phases.
- The hostile backup files were not re-measured.
- R4-I3, R4-M2 and R4-M4 rest on code reading only.
- Each action on an unlocked file (sort, compress plan, duplicate removal, rename) was not run one by one; I checked the lock state they all read.

**Closing.** Yes, there are remaining ways. A restore can still move a file that is not proven to be the record's:
- **R4-B1**: a copy is merged into the record's identity while the record sits in an unscanned watch folder. This is a regression of fix pass E.
- **R4-I2**: a scan that walked past the moved file counts as a scan after it.
- **R4-I3**: folders no scan can reach are not waited for.

A revert locates the file through the journal chain only (`follow.here_for`, `organize/apply.py:818`, `:880`), never through a merged media row. So R4-B1 does not reach it, and I found no way for a revert to move a file that is not the record's (code reading). An import does not move a non-record file by any path I found (R4-M4 loses identity only). R4-I1 loses a moved file's lock after the scan the new words ask for.
