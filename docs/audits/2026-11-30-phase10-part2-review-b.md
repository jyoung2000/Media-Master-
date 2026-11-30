> Written by the 01:22Z session (review "b"), on its own code line. That line was not merged here; this copy is kept for reference by the cross-check `2026-11-30-phase10-part2-crosscheck.md`.

# Phase 10 Part 2: independent review (2026-11-30)

Scope: Part 2 commits `da53364..HEAD` in `backend`, `tests` and `tools` (the activity model, Pause / Resume / Stop, live sizes, events), read against `docs/plans/phase10-opus-part2.md` and plan §3, §3.9, §4, §10.1 and §11.1. Reproductions are in `docs/audits/p10-part2-repro/`. Run any of them with `uv run pytest -q -s -p no:cacheprovider -o addopts="" docs/audits/p10-part2-repro/<file>`. Each one fails on the current code.

**Summary: 4 Blockers, 6 Important, 5 Minor. 10 are CONFIRMED by a reproduction or a measurement, 5 are SUSPECTED from reading the code.**

`bash tools/check_phase10.sh 2` prints 27 PASS. That result does not mean Part 2 is done. Most of section C (putting the existing kinds under the model) was not built: `session-notes.md` lists what is missing under "Phase 10 part 2, not built". The required tests still pass because they run the runner with made-up job bodies instead of the real kinds (P2-I4).

---

## P2-B1: a writer queued behind a writer that pauses never starts, and a waiting request hangs

- Severity: Blocker (stuck job, hanging request). Verdict: CONFIRMED.
- Where: `backend/mediamaster/activity/runner.py:483-497` (`checkpoint`), `:339-354` (`_settled`), `backend/mediamaster/api/organize_routes.py:637`.
- What happens: when a writer pauses at a checkpoint, `_release_keys` frees its keys, but nothing calls `_dispatch()`. A writer already queued on the same key stays `queued` until the paused job is resumed and finishes. `_settled` only counts a job as "behind a paused job" when that paused job is in `self._queue`, and a job that has been dispatched is no longer in it. So `runner.wait(id)`, which every compatibility route calls with no timeout, does not return. `POST /plans/apply` hangs for as long as the other sort stays paused, which can be forever after a restart pause. This breaks plan §3.4 ("a job in `paused` releases its locks") and the compatibility rule ("no request hangs behind a paused writer"). `test_paused_job_releases_locks` does not catch it because it starts the second job only after the first has paused, and `start()` dispatches.
- Repro: `test_repro_paused_queue.py`. A is paused, but B is still `queued` after a 4 s wait.
- Fix: call `self._dispatch(); self._positions()` after `_release_keys` in the pause branch of `checkpoint` (and wherever else keys are released). `_settled` should treat a queued job as settled when any job that holds or held one of its keys is paused, not just jobs still in `_queue`. Add a test where B is queued before A pauses.

## P2-B2: the size hook reads `delete` and `rollback` rows wrongly

- Severity: Blocker (live sizes wrong to the byte, after normal use). Verdict: CONFIRMED.
- Where: `backend/mediamaster/sizes.py:270-275` (`_apply_row`), `:194-213` (`recount_quarantine`).
- What happens: the hook handles `delete` and `rollback` as if every such row were one of Phase 9's compress rows.
  - With quarantine off, a duplicate removal journals `delete` with `src` in the library (`duplicates/executor.py:787`). The hook calls `quarantine_remove` and leaves the folder alone. The folder keeps the deleted bytes and quarantine goes negative (−1 file, −1000 bytes in the repro). `recount_quarantine` at start-up repeats the error.
  - When an Undo step fails, it rolls back the steps already done with `rollback` rows whose `src`/`dst` are both in the library (`organize/apply.py:949-967`). The hook calls `quarantine_remove` and adds `dst` without removing `src`, so the folder gains a file and quarantine goes negative.
  - `history.py:721-738` already treats these ops by their paths.
- Repro: `test_repro_sizes_hook.py`. Both tests fail: the folder still shows 3000 bytes (expected 2000), and quarantine shows −1 file.
- Fix: decide in-folder versus in-quarantine from the row's paths (is `src`/`dst` under a trash base?), as `history.py:721-738` does. For example, `delete` removes from the folder when `src` is in a folder and from quarantine when it is in the trash. Use the same rule in `recount_quarantine`. Extend `test_scripted_series_equals_fresh_walk` with a delete while quarantine is off and a rolled-back Undo.

## P2-B3: two writers creating a `size_total` row at once: the move happens on disk but its journal row never becomes `done`

- Severity: Blocker (disk and database disagree, job fails). Verdict: CONFIRMED.
- Where: `backend/mediamaster/sizes.py:69-80` (`_row`), `organize/apply.py:489-490`.
- What happens: `_row` adds a new `SizeTotal` when it finds none. Two sessions that commit their first `done` row at the same time both insert (`folder`, `library` or `all`), and the second commit fails with `UNIQUE constraint failed: size_total.scope, size_total.key`. That commit is the one that marks the journal row `done` after the rename has already happened (`j.status = "done"; db.commit()`). The file is moved, its row is rolled back to `pending`, and the job fails with an IntegrityError (not an OSError, so `_apply_all` does not catch it). This happens on every fresh install and after migration `0012`, which creates the table empty, as soon as two writers run in different folders. It can also happen inside Phase 9's swap commit.
- Repro: `test_repro_sizes_lost_update.py::test_two_writers_on_two_folders_keep_the_all_row` (errors: `IntegrityError ... size_total.scope, size_total.key`).
- Fix: never insert from inside the hook. Create the rows when roots are created and in migration `0012`, or use `INSERT ... ON CONFLICT DO NOTHING` followed by a relative `UPDATE size_total SET files = files + :d`. Together with P2-I1 this makes the hook a set of relative SQL updates.

## P2-B4: the earlier checks now run the Part 2 tests and go over the 180 s cap

- Severity: Blocker (a check over 180 s on the PC). Verdict: CONFIRMED (measured here: 2 CPUs, ffmpeg 6.1).
- Where: `tools/check_phase0.sh:141` and `tools/check_phase2.sh:111` do not ignore `tests/test_p10_*.py`. Phase 2's "rest of the suite" also has a 120 s limit.
- Measurements:
  - `time bash tools/check_phase10.sh 2`: 71 s, 27 PASS. Margin on the PC is thin with ffmpeg 4.4.
  - check_phase0's own pytest set (same ignores, `--durations=40`): **191 s**. The test files that were in the suite before Part 2 take roughly 120 s; the Part 2 tests add about 70 s.
  - Slowest tests, with the reason:
    - `test_compress_swap_is_one_locked_section`, 19.8 s: two full real encodes plus the real gate, and a fixed `th.join(0.5)`.
    - `test_pause_suspends_the_encoder_and_resume_continues`, 14.0 s: a full encode of the `long` fixture, `time.sleep(1.0)`, and it waits for the encode to finish.
    - `test_pause_during_check_verdict_unchanged`, 3.1 s: two encodes.
    - `test_stop_of_a_paused_encode_leaves_the_original`, 2.7 s.
    - `test_pause_stop_per_writer_kind`, 16 parameters at about 1.0 s each: 0.15 s `sleep` per item plus a fixed `time.sleep(0.5)` in each.
    - `test_scripted_series_equals_fresh_walk`, 2.5 s, and `test_behind_the_back_wrong_until_scan`, 2.0 s: four scans per step.
  - No test leaves a thread running that I could see. The cost is real encodes and fixed sleeps.
- Fix: add `--ignore=tests/test_p10_activity.py --ignore=tests/test_p10_sizes.py --ignore=tests/test_p10_events.py --ignore=tests/test_p10_migration.py` (or a `--ignore-glob='tests/test_p10_*'`) to check_phase0 and check_phase2, as Phase 9 did for its own files. Encode the `mkv2` fixture instead of `long` where the length does not matter. Replace fixed sleeps with event waits, and run `test_pause_stop_per_writer_kind` for one writer kind plus the registry check.

## P2-I1: lost updates in the running totals when two writers run at once

- Severity: Important (totals wrong; plan §4 "correct to the byte"). Verdict: CONFIRMED.
- Where: `backend/mediamaster/sizes.py:88-92` (`_bump`) together with `:288-301` (`_before_flush`).
- What happens: the hook reads the row (`db.get`) in `before_flush`, before the flush's own write transaction begins, then writes absolute values (`files = <value read> + 1`). Writer locks are per folder, so a sort in Movies and a sort, swap or quarantine in TV run at the same time. Both bump `all` (and `quarantine`), and one overwrites the other.
- Repro: `test_repro_sizes_lost_update.py::test_rows_exist_increments_race`. 2 × 150 moves in two folders give `all` = 251 and 234 (expected 300). Each folder row alone is right.
- Fix: issue `UPDATE size_total SET files = files + :df, bytes = bytes + :db WHERE scope=:s AND key=:k` through `session.execute` in the hook (the same transaction), instead of changing ORM attributes. Then publish the rows read back after commit.

## P2-I2: Pause during a compress file's preparation reports `paused` but the encode then runs

- Severity: Important (Pause ignored for up to a whole file; the bar says the opposite). Verdict: CONFIRMED (at runner level).
- Where: `runner.py:612-616` (`_pause_external`, branch with no encoder), `runner.py:953-959` (`set_encoder`), `compress/service.py:1088-1094` (`_encode`).
- What happens: when no encoder is recorded yet, Pause persists `paused` at once and the queue's hook stops further files. This covers `_precheck`, `_source_picture`, `_constant_rate` (which reads the whole file), `.part` creation and swapping. The current file then goes on: `_encode` starts ffmpeg and `set_encoder` records the pid without looking at the job's state, so it is never suspended. The job shows `paused` while ffmpeg runs at full speed. A later Resume sends no SIGCONT because `suspended` is false.
- Repro: `test_repro_pause_and_claims.py::test_encoder_started_after_pause_is_not_suspended` (job `paused`, encoder state `S`).
- Fix: in `set_encoder`, if the job is paused (or `pause_req` is set), SIGSTOP the new pid at once and mark it suspended. Alternatively, keep the job `pausing` until an encoder exists or the file ends, and have `_run_video` call a checkpoint before `_create_part`.

## P2-I3: path claims are overwritten by a second writer, so a claimed path is not refused

- Severity: Important (§3.4 claims do not protect a paused job's paths). Verdict: CONFIRMED.
- Where: `runner.py:313-315` (`start`), `:749-758` (`claim`), `:461-463` (`_finish`).
- What happens: claims are a `dict path -> job id`. `start()` neither refuses nor checks an existing claim; it overwrites it. A paused writer A releases its keys (by design), so a writer B on the same folder runs. B's claim replaces A's, so `claimed_by(path, B)`, the check sort itself runs in `_claimed_by_other`, returns None, and B changes A's file. When B ends, its `_finish` deletes the claim, and A holds nothing on that path. No data is lost, because A re-checks `m.path` when it resumes. But the refusal "In use by a running job" never happens, and the claim registry no longer matches the database.
- Repro: `test_repro_pause_and_claims.py::test_second_writer_takes_over_a_paused_writers_claim` (B `done`; claim afterwards `None`).
- Fix: keep `path -> set(job ids)`. `start()` of a writer whose items are claimed by another unfinished job either refuses those items (`refused`, with the words of §3.4) or queues behind that job. Release only your own entry.

## P2-I4: required tests that pass without testing what their name says; most of section C not built

- Severity: Important (hollow required tests; the check reports PASS for work that does not exist). Verdict: CONFIRMED by reading, file:line below.
- What is not built (`session-notes.md`, "Phase 10 part 2, not built"):
  - the chunked copy sort with checkpoints and `.mm-partial`;
  - undo, revert and restore as jobs;
  - duplicates scan and removal;
  - quarantine clear and purge;
  - NFO;
  - optimize images;
  - speech, speech model and dataset refresh;
  - probe;
  - the identify / sort_auto split;
  - the maintenance job.
- Hollow or partial required tests in `tests/test_p10_activity.py` and `tests/test_p10_sizes.py`:
  - `test_accuracy_sequence_per_kind` (`:132-166`) and `test_pause_stop_per_writer_kind` (`:180-210`) run every kind with the synthetic `_move_body` (`:58-70`). No real kind code runs, and the journal is never checked ("done work is in the journal and revertible").
  - `test_pause_timing` (`:213-231`): synthetic readers only. No copy, no sort between items.
  - `test_reload_and_restart` (`:368-392`): no job killed mid-step, no second run.
  - `test_stop_asks_preview_tokens` (`:297-320`): checks no preview and no token, and accepts `stopped` or `done`.
  - `test_path_claims_refuse_writers` (`:323-345`): no compress item claim, no refused rename or folder rename, no rebuild after a restart.
  - `test_compress_swap_is_one_locked_section` (`:494-557`): the "rename" is the test itself taking `runner.writer_lock`. No writer path asks the lock or the claim.
  - `test_earlier_endpoints_keep_their_answers` (`:451-468`): does not run the existing tests. Its main branch is the preview answer, and the `?async=true` branch is not reached in preview mode.
  - `test_idle_threads_and_memory_return` (`:437-442`): measures no RSS. It lives in `test_p10_activity.py`; `tests/test_p10_footprint.py` was never created.
  - `test_no_timer_while_idle` (`:445-448`): looks only for `threading.Timer` objects. `CompressService._terminate` starts a 5 s Timer on every stop.
  - `test_start_up_order` (`:98-109`) asserts the implementation's order, not the prompt's word-for-word order (see P2-M1).
  - `test_scripted_series_equals_fresh_walk` (`test_p10_sizes.py:73-121`): sort, undo, sort only. None of the following is covered: `os.rename` rename, folder rename, quarantine, restore, compress swap, duplicate removal, quarantine cleanup, a scan with new and missing files. Quarantine is never compared with a walk. `_assert_match_walk` checks `files + other_files`, and always right after a scan has reconciled.
- Fix: either build the missing conversions with tests that drive the real routes (`/history/.../revert`, `/duplicates/execute`, `/quarantine/cleanup`, a copy-strategy sort), or record each missing kind as a SKIP line with a reason in `tools/check_phase10.sh`, so the part is not reported done. Rewrite the scripted-series test to cover the prompt's full series, with no scan between steps.

## P2-I5: a writer killed mid-item is left `running` and never retried after a restart

- Severity: Important. Verdict: SUSPECTED (reading).
- Where: `activity/recovery.py:91-121`, `runner.py:449-458`.
- What happens: `recover_on_boot` turns `running` items back to `pending` only for external reader jobs (the compress queue). For writer jobs (sort and the rest) the item in progress stays `running`. On Resume, `pending_items` skips it and `_finish` marks it `stopped`. The job ends `done` (since `pending_left` is 0), with that file's plan step never re-checked or retried, `done_items < total_items`, and percent 100. If `history.recover_interrupted` found that the move had not happened, the file is silently left unsorted under a "done" job.
- Fix: in `recover_on_boot`, set a writer's `running` items back to `pending`. Resume re-checks identity and target anyway. The job should end `stopped` (or say "N not done") when any item is not processed.

## P2-I6: Pause of a compress Test between the encode and the check is accepted and then ignored

- Severity: Important (Pause shown but not done; same class as P2-I2). Verdict: SUSPECTED (reading).
- Where: `compress/service.py:1279-1290`.
- What happens: `_test` calls `runner.set_encoder(owner, None)`, then later `runner.set_phase(owner, "checking")`. These are two steps, not the one locked step that `end_encoder` gives the video queue. A Pause in between finds neither an encoder nor `checking`, and persists `paused`. `_test` never checks `_test_paused` between samples, so the next sample's encode runs while the job says `paused`. The gate is not affected.
- Fix: use `end_encoder(owner, check_words)` here too, and check for a pause before each sample.

## P2-M1: start-up order differs from the prompt's "word for word" order

- Severity: Minor (recorded deviation; needs the orchestrator's decision). Verdict: CONFIRMED.
- Where: `activity/recovery.py:134-140`. The order is `end_orphan_encoders`, `compress.service.recover`, `history.recover_interrupted`, `recover_on_boot`. The plan and the prompt have history before compress. Part 2 kept Phase 9's order because a Phase 9 test needs it (`session-notes.md` Deviations), and rewrote the required test to match.
- Fix: decide which order is right. If Phase 9's order is right, update plan §3.4 and the Part 3 and 4 prompts, which repeat the order word for word.

## P2-M2: the job object's `seq` is overwritten by the bus `seq` in `job` events

- Severity: Minor. Verdict: CONFIRMED by reading (`events.py:57-58` merges `seq` into every dict; `runner.py:245` sends the job's own `seq`, which is never written and is always 0).
- What happens: `GET /jobs/{id}` says `seq: 0`, while a `job` event for the same job says `seq: 1234`.
- Fix: put the bus fields in an envelope (`{"seq", "epoch", "data"}`), or rename the job field, before Part 5's client relies on it.

## P2-M3: `maintenance` is a writer with restart policy `stopped`, but recovery pauses every writer

- Severity: Minor. Verdict: SUSPECTED (reading).
- Where: `recovery.py:96` checks `spec.writer` before `spec.restart`.
- What happens: an interrupted maintenance job would come back `paused` with no resumer. Its Resume then answers "cannot continue after a restart". The same applies to any writer without a resumer: today that is everything except `sort` and `sort_auto`.
- Fix: follow `spec.restart` first, and stop any writer that has no resumer, with a reason.

## P2-M4: the scan walks each folder a second time to reconcile sizes

- Severity: Minor (footprint; plan §4 says reconcile takes the walk the scan saw). Verdict: CONFIRMED by reading.
- Where: `pipeline/scan.py:243-248`, `sizes.py:170-191`.
- What happens: `reconcile_folder` does its own `os.walk` of the whole folder, with no checkpoint, after every scan. This doubles the I/O on a 50,000-file library, and Pause and Stop do not reach it.
- Fix: collect `(path, size, tracked)` during `walk_rule` and pass that list to `sizes.reconcile`.

## P2-M5: speech restart policy leaves a `queued` row that nothing picks up

- Severity: Minor. Verdict: SUSPECTED (reading).
- Where: `recovery.py:105-106`.
- What happens: a speech job is set to `queued` with no control object and no resumer, so it would show as queued forever. Speech is not converted yet, so no such rows exist today.
- Fix: when speech is converted, register a resumer and start it from `recover_on_boot`.

---

## Checked, no defect found

- No new file removal: `git diff` adds no `unlink`, `remove`, `rmtree` or rename outside existing paths, and `tests/test_single_deleter.py` passes. A compress `.part` is still discarded only through `service._discard_part` and `swap.discard_part`.
- Phase 9's gate: Pause is refused while `checking`, both on the runner's flag and in the 409 route. Stop during the check kills the verification ffmpeg, but `_run_video` checks `jid in self._cancel` before it reads the verdict, so no swap follows. The preview-mode re-check before a swap is unchanged, now inside the writer lock. The gate's time limit is not patched.
- Lock order: the only `writer_lock` caller (`service.py:1023`) is not under `QUARANTINE_LOCK`, and `swap.swap` takes `QUARANTINE_LOCK` inside it.
- Preview mode for `POST /plans/apply`: the preview answer comes before any job is created. `sort_auto` runs only with preview mode off.
- Events: `seq` and `epoch` are on every dict event. Overflow sends `resync`, and `test_seq_epoch_and_resync` exercises it for real.
- `maintenance.prune` keeps unfinished jobs.

## Earlier checks

- Ran `bash tools/check_phase10.sh 2`: 27 PASS in 71 s.
- Ran check_phase0's pytest set directly: 191 s, no failure shown in the log (`-qq` hid the count line).
- Ran the Phase 8 and 9 test files that Part 2 touches (`test_compress_api`, `test_compress_video`, `test_compress_safety`, `test_compress_history`, `test_phase9_review`, `test_history`, `test_preview_mode`): 162 passed, 0 failed, in 157 s.
- Did not run `check_phase1.sh` to `check_phase9.sh` themselves, for lack of time.

## Not checked

- Migration `0012` beyond its test (the downgrade on a database with Part 2 rows; the batch-mode type widening).
- The Windows pause path (no SIGSTOP); a real kill of the process mid-job.
- `duplicates`, `history` and `quarantine` routes under load, since they are not converted.
- Memory and RSS budget; thread counts during a compress run.
- `GET /jobs` pagination limits and the 1 KiB job-object limit.
- Frontend (unchanged by Part 2).
- A full `uv run pytest` run, and `check_phase1.sh` to `check_phase9.sh`.
