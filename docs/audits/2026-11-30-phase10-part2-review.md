# Phase 10, Part 2: independent review (activity model, Pause / Resume / Stop, live sizes, events)

Reviewer: Opus 5.5, 2026-11-30, cloud copy (2 CPUs). Product code was not changed.
Reviewed: the `phase 10 part 2:` commits since `da53364` (d643a62, 79a199f, 2029e90, 79ab6b1, 2b1e3a1,
0f4c6df, 5d158ec, 7bc66bb, 8c730af, 28e3fbd), against `docs/plans/phase10-opus-part2.md` and
`docs/plans/phase10-plan.md` §3, §4, §10.1 and §11.1.
Reproduction tests: `tests/test_p10_review_part2.py`. Each one is `xfail(strict=True)`: it fails today,
and the fix pass removes the mark when it fixes the finding. `pytest tests/test_p10_review_part2.py
--runxfail` shows the 7 failures.

Timings are noisy: a Part 3 run in another clone (`/home/claude/work/mm-p3`) used the same 2 CPUs for
the whole review.

## Summary

- **No blocker reproduced.** I found no path that loses, overwrites or corrupts a media file. The
  single-deleter test passes. The compress `.part` still goes only through `swap.discard_part`. SIGSTOP
  goes only to the recorded encoder pid, which is cleared before the gate's check starts, so the
  verification ffmpeg is never suspended. The swap still compares the signature again inside the
  folder's writer lock.
- **Six important findings, all reproduced** (P2-I1 to P2-I6): a writer can take over another job's
  path claim; `size_total` loses concurrent changes and counts a revert of a revert twice; a normal
  shutdown turns a running writer into `stopped`, so it cannot resume; the item in progress at a crash
  is never settled; and start-up can SIGKILL an ffmpeg that is not the job's.
- **Part 2 is about half built.** Of section C, sort, scans, compress scan, compress test and compress
  video are converted. Eleven conversions that the prompt (and plan §11.1, for purge and the nightly
  clearing) give to Part 2 are missing. The run's notes say so. Several required tests are weaker
  stand-ins: they drive the runner with a made-up body, not the real kind. All 27 check lines still
  print PASS.
- **Suite time:** the Part 2 tests add about 90 s to each general pytest call. About 58 s of that is
  five real ffmpeg encode tests in `test_p10_activity.py`. Fix: move them, and the other slow p10 tests,
  out of the general calls (details below).

## Findings

| Id | Where | What goes wrong | Reproduced by | Expected fix |
| --- | --- | --- | --- | --- |
| P2-I1 | `activity/runner.py:313-316` (`start`), also `:870-871` and `:896` | A claim is a single `realpath -> job id` entry, and `start()` writes its own job id over any claim already there. A sort started on a file whose compress item is queued takes the claim over. The sort's own check (`apply._claimed_by_other`, which asks `claimed_by(path, own_id)`) then finds nothing and moves the file. When the sort ends, it deletes the entry, so the compress item's claim is gone as well. Plan §3.4 says a claimed path refuses every writer with "In use by a running job: …". (No media file is lost: Phase 9's signature check then skips the swap. But the claim rule is defeated.) | `test_writer_job_is_refused_by_a_queued_compress_claim`: the refusal is `None` and the compress claim is gone after the sort | Keep the claim per path for every job that holds it (path → set of job ids). A job's own claim must never hide another job's. Better still, have `start()` refuse or mark `refused` the items another job already claims. Release only your own entry. |
| P2-I2 | `sizes.py:69-92` (`_row`, `_bump`), `:162-167` | Totals are read, then changed in Python, then written back as absolute values (`row.files += d`). pysqlite starts the write transaction only at the first UPDATE, so another thread can commit between the SELECT and the UPDATE, and that commit is lost. Two writers often run at once: a sort job and the compress swap or a scan, on different folders. Both always touch the shared `library` and `all` rows. | `test_size_totals_keep_a_change_committed_between_read_and_write` (the interleaving is made deterministic): folder `(2, 40)`, expected `(3, 60)` | Change the totals in SQL: `INSERT … ON CONFLICT(scope,key) DO UPDATE SET files = files + :d, bytes = bytes + :b`. Recompute `library` and `all` with one `UPDATE … SELECT sum()` in the same transaction, or take the write lock first (`BEGIN IMMEDIATE`) before reading. |
| P2-I3 | `sizes.py:235-242` (`_entered_done`) with `organize/apply.py:798-804` (`_restore_prior`) | The hook counts every journal row that *enters* `done`. Reverting a revert writes a new done row, and `_restore_prior` also brings the original row from `undone` back to `done`. That revived row moves the totals a second time. In the same way, reviving a quarantine row counts `quarantine_add` twice. | `test_revert_of_a_revert_counts_the_move_once`: TV folder shows `(2, 200)` for one file of 100 bytes | Count only rows that are a real step on disk. Do not count the revival of an old row (for example, `_restore_prior` sets a flag the hook skips). Or count from the new row alone. `recount_quarantine` already counts such a row once, so after a revival the running total and the start-up recount disagree. |
| P2-I4 | `activity/runner.py:785-805` (`shutdown`), called from `app.py:181` | When the app stops normally, every job gets Stop. A sort in progress therefore ends `stopped`, and its pending items become `stopped`. At the next start-up nothing is left unfinished, so the plan's restart rule never applies (§3.4, prompt B: a writer comes back `paused`, "The app restarted. Resume continues."). A restart drops the user's half-done sort. Only a crash keeps it. | `test_shutdown_leaves_a_running_writer_resumable`: status `stopped`, expected `paused` | At shutdown, ask every writer to pause at its next boundary (or mark it `paused` with the restart reason without running Stop), and leave its pending items `pending`. Queued writers stay queued, so step 4 turns them into `paused`. Readers may stop. |
| P2-I5 | `activity/recovery.py:87-122` (`recover_on_boot`), `runner.py:1074-1076` (`rebuild_claims`), `:524-527` (`pending_items`) | After a crash, the item that was `running` stays `running`. Only an external reader's running item goes back to `pending`. `rebuild_claims` claims pending items only, so that file has no claim. Resume runs pending items only, so the item is never re-checked or run. `_finish` then marks it `stopped`, and the job ends `done` with `done_items < total_items`. Plan §3.3 says the final done figures equal the totals; prompt B says a job killed mid-step is settled and a second run works. | `test_item_running_at_a_crash_is_settled_after_resume`: the claim on the running item is `None` | In step 4, put a writer's `running` item back to `pending`. History recovery has already settled its journal row, and the item re-checks its identity and target when it runs. Claim it in `rebuild_claims`. Never end a job `done` while it has a `stopped` item. |
| P2-I6 | `activity/recovery.py:72`, with `compress/service.py:1276` | `end_orphan_encoders` skips the part-path test when no `part_path` is recorded. The compress test records its sample encoder with no path (`set_encoder(owner, proc.pid)`). After a crash and a reboot, any ffmpeg that gets the same pid gets SIGKILL, for example a media server's transcoder. Plan §3.4 says to kill only a pid whose cmdline is ffmpeg **and names the job's part_path**. | `test_end_orphan_encoders_spares_an_ffmpeg_that_is_not_the_jobs`: the foreign `… ffmpeg -i someone-elses.mkv` process is killed | Record the sample path with the sample encoder, and require a path match always. A job with no recorded path kills nothing. Also store the process start time (`/proc/<pid>/stat` field 22) and compare it. |
| P2-M1 | `api/organize_routes.py:228-232` (`scan_library`) | `POST /libraries/{id}/scan` (no wait) used to answer 200 `{"status": "started"}` while that folder was already being scanned. The background task swallowed `ScanBusy` (da53364 `organize_routes.py:212-224`). It now answers 409. That breaks the compatibility rule (plan §3.9). The watch-rule route already answered 409 before. | `test_background_library_scan_of_a_busy_folder_keeps_its_old_answer`: 409, expected 200 | Keep 200 `{"status": "started", "job": <the running scan's job>}` (or `job: null`). |
| P2-M2 | `compress/service.py:1117-1118` | The encode loop subtracts `runner.paused_seconds(owner)`, which is the paused time of the **whole queue run**, from this file's elapsed time. After a pause during file 1, file 2's elapsed time is too small and is clamped to 1 ms, so its ETA shows near 0 and a computed fps is far too high. The sample test does it right (`paused0` delta, `:1268`). | Not reproduced by a test (it needs two real encodes); found by reading the code | Take `paused0 = paused_seconds(owner)` when the encode starts and subtract the difference, as `_test` does. |
| P2-M3 | `activity/runner.py:1085-1096` (`snapshot`) | `GET /activity` reads the jobs first and `bus.seq` last. An event published between the two has a seq at or below the snapshot's, so a client that drops events with `seq <= snapshot.seq` drops a change the snapshot does not contain. | Not reproduced (a race); found by reading the code | Read `bus.seq` (under its lock) before reading the jobs and sizes. |
| P2-M4 | `events.py` `publish` | `seq` is assigned on the publishing thread, before `call_soon_threadsafe`. Events from two threads can reach a subscriber out of order (6 before 5). A client that checks gaps then refetches when nothing was missed. Events whose data is not a dict get no seq. | Not reproduced (a race) | Assign seq and enqueue in one step on the loop (inside the callback), or under one lock that covers both. |
| P2-M5 | `activity/runner.py:327-354` (`wait`), `watcher.py` `_scan_quiet` | `wait()` wakes every 0.5 s and opens one or more DB sessions each time. The timer scan now holds two threads (an `asyncio.to_thread` worker blocked in `wait`, plus the job's thread) where it used one. Plan §3.5 and §3.10 say no polling and no extra thread. | Code reading | Wait on `ctl.done_ev` or the state condition without a timeout. Have the timer start the job and go back to sleep instead of blocking a worker. |
| P2-M6 | `activity/runner.py:1087` | `snapshot()` loads every `job` row on each `GET /activity`, then filters in Python. With 14 days of retention this grows without bound. | Code reading | Query unfinished jobs, plus the last 20 finished, in SQL. |
| P2-M7 | `activity/recovery.py:78` | `os.kill(pid, SIGKILL)` is not guarded. If the process ends between the cmdline check and the kill, `ProcessLookupError` stops the start-up. | Code reading | `try/except ProcessLookupError`. |
| P2-M8 | `organize/apply.py:399-431`, `runner.py:423-439` | A stopped sort raises `Stopped` out of `_run_sort`, so its stats are lost. The job's `result` and its `change_batch` stay null, and the waiting `POST /plans/apply` answers `applied: 0, batch: null` after files were moved. `change_batch` is never set for sort jobs at all (plan §3.1: "the History change it wrote"). | Code reading | Catch `Stopped` in the body, store the stats and the batch, then re-raise. Pass the batch to the job when it is known. |
| P2-M9 | `runner.py:572-713` | Pause, Resume and Stop of a job id that does not exist answer 409 "Job not found", not 404. (The Windows path, Pause after the current file, is not tested: there was no Windows run.) | Code reading | Answer 404. |

Deviations the Part 2 run recorded, which need a decision rather than a fix by the next run:

- **Start-up order** (`recovery.py:137-138`): the run kept Phase 9's order (compress recovery, then
  history recovery). The prompt asks for the plan's order "word for word" (history first). The run's
  reason is that the Phase 9 test `test_unclear_swap_at_startup_keeps_the_original_restorable` needs
  compress recovery first. I did not verify that claim. `test_start_up_order` asserts the order the
  run chose, so it does not test the plan. The plan owner should choose one order and record it.
- **202 answers** of `POST /compress/scan` and `POST /compress/test` carry the job id in an `X-Job-Id`
  header, not in the body as plan §3.9 asks. `?async=true` exists only on `/plans/apply`. The
  watch-rule scan has no `?async=true` either: it already answers at once.

## Completeness

### What to build

| Item | State | Note |
| --- | --- | --- |
| A. Migration `0012`, models | built | `test_0012_upgrade_and_downgrade` passes both ways. |
| B. `kinds.py` (26 kinds, words, restart, phases) | built | |
| B. `runner.py`: states, writer locks in sorted order, readers, queue, claims, checkpoint, progress once a second | built, with defects | P2-I1, P2-I4, P2-M5. `start()` has no `wait=` parameter. |
| B. `items.py` | **missing** | Its functions live inside `runner.py`. Part 2 item; minor. |
| B. `recovery.py`, the start-up order | built, order deviates | P2-I5, P2-I6, the deviation above. |
| B. `maintenance.prune` keeps unfinished jobs | built | |
| B. `api/activity_routes.py` | built | P2-M9. |
| C. Sort (`/plans/apply`), `sort_auto` | built | P2-M8. |
| C. Chunked copy sort, `.mm-partial`, checkpoints between chunks | **missing** (Part 2) | Listed by the run as not built. The copy is still one `shutil.copy2`, so Stop asks only when a test sets `discarding` by hand. |
| C. Undo, revert, restore as writer jobs | **missing** (Part 2) | |
| C. Duplicates scan and removal | **missing** (Part 2) | |
| C. Quarantine cleanup, `POST /compress/purge` re-check per item, the nightly clearing | **missing** (Part 2; plan §11.1 names purge and the nightly clearing for Part 2 explicitly) | |
| C. Compress scan | built | |
| C. Compress test (sample encode suspends, no Pause during the check, Stop) | built | P2-I6. I did not check that samples are removed through `discard_app_file` on Stop. |
| C. Compress video (SIGSTOP / SIGCONT, `checking` refusal, Stop sends SIGCONT then SIGTERM then SIGKILL, `.part` through `discard_part`, pid in `params`, restart pause in every mode, paused time subtracted) | built | P2-M2. |
| C. Optimize images | **missing** (Part 2) | |
| C. NFO | **missing** (Part 2) | |
| C. Speech, speech model, dataset refresh | **missing** (Part 2) | The registry has the kinds; no route runs as a job. |
| C. Scans (library, watch rule, timer, `watcher.scan_now`) | built | P2-M1. |
| C. Processor split into `identify` and `sort_auto` | **partly built** | Only `sort_auto` is a job; `identify` is not. |
| C. Maintenance as a job | **missing** (Part 2) | |
| C. Probes longer than 2 s as jobs | **missing** (Part 2) | |
| D. `sizes.py` as the only writer, the hook on journal rows that become done, scan reconciliation, `library` / `all`, quarantine | built, with defects | P2-I2, P2-I3. `reconcile` takes a key rather than a root (fine). |
| E. Events: seq, epoch, queue of 1,000, resync, `job` and `sizes` events | built | P2-M3, P2-M4. |
| F. `filemgr/locks.py` `is_locked` stub | built | |

All the "not built" items in the run's notes (`session-notes.md`, "Phase 10 part 2, not built") are
Part 2 items, except the backup kinds, which belong to Part 4 (fine). Each missing Part 2 item counts
as a finding against completeness.

### Required tests

| Test | State | Note |
| --- | --- | --- |
| `tests/p10_fixtures.py` | partly | Seeded files and tree hashes only. No library tree with sidecars, no quarantine folder, no journal, no Linux-only skip. |
| `test_accuracy_sequence_per_kind` | **weak stand-in** | Runs the writer kinds only, each with the same made-up `_move_body`. No reader kind, and no kind's own code. It checks the runner's counters, not the kinds. |
| `test_registry_has_every_kind` | built | |
| `test_pause_stop_per_writer_kind` | **weak stand-in** | Uses the made-up body. No journal, so "done work is in the journal and revertible" is not checked. |
| `test_pause_timing` | partly | Readers only, with a made-up body. No copy timing. The suspended-encode timing is in another test and allows 1.5 s, where the prompt says 1 s. |
| `test_reload_and_restart` | **weak stand-in** | No `GET /activity`, no restart at each state, no job killed mid-step, no second run. P2-I4 and P2-I5 are what it misses. |
| `test_queue_order_and_writer_exclusion` | partly | Checks the start order. It does not measure that two writers never overlap, or that a job over two roots takes them in order. |
| `test_stop_asks_preview_tokens` | **weak stand-in** | Sets `ctx.discarding` by hand, because the chunked copy is not built. Preview mode and tokens are not exercised. |
| `test_path_claims_refuse_writers` | **weak stand-in** | No queued compress item, no rename refused with the words, no folder rename, no rebuild after a restart. P2-I1 shows the gap it misses. |
| `test_compress_swap_is_one_locked_section` | built | A writer-lock request waits for the swap; a changed source is refused inside the lock. |
| `test_pause_during_check_not_offered` | built | |
| `test_pause_during_check_verdict_unchanged` | built | Wraps `quality.measure`; the gate's limit is not patched. |
| `test_restart_pauses_compress_in_every_mode` | built | |
| `test_encoder_killed_before_recover` | built | It uses a recorded part path. The no-path case is P2-I6. |
| `test_earlier_endpoints_keep_their_answers` | partly | Checks the preview answer, `?async=true` and the snapshot shape. It does not run the earlier revert, duplicates or compress-scan tests (the earlier check scripts do). |
| `test_unfinished_jobs_are_kept` | built | |
| `test_paused_job_releases_locks` | partly | Locks are released and taken again. The re-check of each pending item is not tested. |
| `test_start_up_order` | built, asserts the deviation | Uses stubs and asserts the order the run chose, not the plan's. |
| `test_seq_epoch_and_resync` | built | |
| `test_reconnect_repairs_picture` | partly | Shows the seq gap and the epoch change. It never calls `GET /activity`. |
| `test_scripted_series_equals_fresh_walk` | **weak stand-in** | The series is sort, undo, sort. Missing: rename by `os.rename`, folder rename, quarantine, restore, compress swap, duplicate removal, quarantine cleanup, and a scan that finds new and missing files. Each walk comparison runs after a reconciling scan, which passes whatever the running totals were (`files + other_files`). The quarantine total is not compared with a walk. `test_compress_rows_move_the_totals` covers the compress rows at unit level. |
| `test_behind_the_back_wrong_until_scan` | built | |
| `test_reads_list_no_directory` | built | |
| `test_only_sizes_writes_size_total` | built | |
| `test_idle_threads_and_memory_return` | **weak stand-in**, wrong file | Lives in `test_p10_activity.py`; `tests/test_p10_footprint.py` does not exist. Counts threads only, never RSS. |
| `test_no_timer_while_idle` | weak | Looks only for `threading.Timer` objects after a job. It would not catch the 0.5 s `wait()` poll (P2-M5). |
| `test_0012_upgrade_and_downgrade` | built | |
| `tests/test_single_deleter.py` | passes | 3 tests. |

## Suite time

I measured the pytest call of `check_phase0.sh` (same `--ignore` list) with `--durations=40` and a
junit file: **255 s wall, 249 s of test time**. The `test_p10_*` files take **89.7 s** of that
(`test_p10_activity` 81.7 s, `test_p10_sizes` 7.9 s). Without them the call is about 160 s in the
cloud, which matches the 96 to 168 s Jalon's PC took before Part 2. The same p10 files also run in
`check_phase2.sh`'s "rest of the suite" call (120 s limit), which explains why that item timed out.

The slow Part 2 tests, and why:

| Test | Time | Why |
| --- | --- | --- |
| `test_compress_swap_is_one_locked_section` | 28.6 s | Two real ffmpeg encodes (`mkv2` and `long`) with the gate's check |
| `test_pause_suspends_the_encoder_and_resume_continues` | 19.0 s | A real encode of `long`, suspended, then encoded to the end after Resume |
| `test_stop_of_a_paused_encode_leaves_the_original` | 4.4 s | A real encode to above 0 %, then a stop |
| `test_pause_during_check_verdict_unchanged` | 4.1 s | Two real encodes and checks |
| `test_pause_during_check_not_offered` | 2.3 s | A real encode and check |
| `test_pause_stop_per_writer_kind[…]` (13 kinds) | about 13 s | Real sleeps: 0.15 s per item plus a 0.5 s "numbers stop" wait, for each writer kind |
| `test_scripted_series_equals_fresh_walk`, `test_behind_the_back_wrong_until_scan` | 6.3 s | Real app and scans of the e2e tree |
| `test_pause_timing` (5), other runner tests | about 8 s | Real sleeps of 0.05 s per item |

The fix I expect:

1. Move the five ffmpeg tests into `tests/test_p10_compress.py`. Add that file to the `--ignore` lists
   of `check_phase0.sh` and `check_phase2.sh`, the same way Phase 9's compress files are ignored. Run
   it from `check_phase10.sh` part 2's call. In `test_pause_suspends_…`, stop the encode once progress
   moves after Resume instead of encoding to the end (saves about 15 s).
2. Since `check_phase10.sh 2` already runs every `test_p10_*` file, ignore all of them in
   `check_phase0.sh` and `check_phase2.sh` (or mark them `slow`, register the marker in
   `pyproject.toml`, and add `-m "not slow"` to those two calls). That brings both calls back to their
   pre-Part-2 time, about 160 s in the cloud for phase 0. Phase 0 is still close to the 180 s limit on
   the PC, so later parts should follow the same rule.
3. Cut the parametrization of `test_pause_stop_per_writer_kind` to the bodies that differ, and lower
   the sleeps. Better, once the real kinds are converted, test each kind with its real body on small
   fixtures.

`check_phase10.sh 2` with every p10 file took 94 s, under its 175 s limit.

## Check results

Run one after another in the background, each with its own log, while the Part 3 run used the same
CPUs.

| Check | SUMMARY line | Time |
| --- | --- | --- |
| `tools/check_phase10.sh 2` | `SUMMARY: 27 passed, 0 failed, 0 skipped in 94 s (part 2)` | 94 s |
| `tools/check_phase0.sh` | `SUMMARY: 17 passed, 0 failed, 1 deferred (image size)` (its pytest line: 497 passed, 8 skipped, 7 xfailed in 256 s, under that call's 400 s limit but over 180 s) | 284 s |
| `tools/check_phase2.sh` | `SUMMARY: 17 passed, 1 failed, 1 skipped`: **FAIL** `rest of pytest suite (offline): TIMED OUT (hang?)` at its 120 s limit (61 % done; the p10 files are in that call) | 158 s |
| `tools/check_phase8.sh` | `SUMMARY: 53 passed, 0 failed, 0 skipped in 199 s` | 199 s |
| `tools/check_phase9.sh` | `SUMMARY: 95 passed, 0 failed, 1 skipped in 325 s (part 1: 231 s, part 2: 94 s)` | 325 s |

check_phase9's one SKIP is item 11, the VMAF column: there is no libvmaf in this ffmpeg, as before Part 2. check_phase0's pytest call already includes the review file (its 7 xfailed).

`tests/test_p10_review_part2.py`: 7 xfailed in about 2 s (with `--runxfail`: 7 failed).
