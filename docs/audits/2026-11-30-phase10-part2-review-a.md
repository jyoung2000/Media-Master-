> Written by the session of the 21:19Z scheduled run (review "a"), on its own code line. That line was not merged here; this copy is kept for reference by the cross-check `2026-11-30-phase10-part2-crosscheck.md`.

# Phase 10 Part 2: independent review (2026-11-30)

Scope: `git diff b1b04b3 8c730af -- backend tests tools` (commits `d643a62` … `8c730af`), checked against
`FILE_MANAGER_PROMPT.md` §6 and §10 and `docs/plans/phase10-opus-part2.md`. The repro scripts are in
`/tmp/rev-p2/` (`repro_runner.py`, `repro_orphan.py`). They drive the real `JobRunner` and `recovery` on a temp
SQLite database, using generated files only. Run them with `uv run python /tmp/rev-p2/<script>`.

## Blocker

### B1. Most writer kinds are not jobs, so "no two jobs change one folder" and the path claims hold only for sort
- Where: the builder's own list at `session-notes.md:569`. Undo, revert and restore, duplicates scan and
  removal, quarantine clear and purge (the nightly clearing too), NFO, optimize images, speech, speech model,
  dataset refresh, the identify / sort_auto split, maintenance, the chunked copy sort with `.mm-partial`, and
  `activity/items.py` were not built. The only caller of `runner.claimed_by` is `organize/apply.py:327` (sort).
  The only caller of `runner.writer_lock` is `compress/service.py:1023` (the swap).
- Effect on file safety:
  - `POST /history/{id}/revert`, `/files/{id}/undo`, `/duplicates/execute`, `/quarantine/cleanup`,
    `/compress/purge`, Restore original and NFO writing take no folder lock and never ask for a claim. Each of
    them can run in a folder while a sort job is moving files there. Each can also act on a path that a paused
    sort, or a queued or paused compress item, has claimed.
  - The compress queue never asks `claimed_by` when it queues a file or swaps one. A file claimed by a paused
    sort can therefore be swapped (the sort released its folder lock when it paused, `runner.py:491-492`).
    The sort then moves the replaced file on Resume.
  - The prompt (§6.1, "Several jobs") forbids both.
- Effect on the tests: `test_accuracy_sequence_per_kind` and `test_pause_stop_per_writer_kind`
  (`tests/test_p10_activity.py:132-210`) loop over the registry names, but every kind runs the same `_move_body`
  (a plain `os.rename`, `:58-70`). They pass for the 12 kinds that have no job code at all.
- Correction: build the missing kinds before Part 3. Until they are built, `check_phase10.sh 2` must print
  FAIL or "not built" for each one instead of PASS. Rewrite the two tests so that each case goes through that
  kind's real entry point (route or service) on a fixture tree, with the journal compared.

## Important

### I1. Stopping a job that a restart paused leaves its path claims in place
- Where: `activity/runner.py:715-731`. `_stop_without_thread` releases claims only through `ctl`, and `ctl` is
  None for a job paused by a restart. The claims were rebuilt by `rebuild_claims` (`:1057`). The same happens
  for a compress run paused by a restart.
- Repro (`repro_runner.py`, R1):
  ```
  R1 after restart: status paused claimed_by: Sorting 1 file
  R1 after Stop:    status stopped claimed_by: another job
  ```
- Effect: every later writer on those paths (sort now, and Part 3's rename and delete) is refused with
  "In use by a running job: another job" until the next restart.
- Correction: in `_stop_without_thread` and `_finish`, remove every `_claims` entry whose value is the job id,
  whether or not a `ctl` exists. Add a test for it.

### I2. The percentage goes backwards on a compress run of more than one file, and sits at 99 %
- Where: `runner.py:216-225` and `_phase_share` (`:251`). The phase shares (encoding 90 / checking 8 /
  swapping 2) apply to the whole job, but the service sets the phase again for every file.
- Repro (R2: two 1000-byte items, following the service's calls in order):
  ```
  R2 percent sequence: [0.0, 0.0, 0.0, 0.0, 44.5, 94.0, 94.0, 99.0, 99.0, 99.0, 45.0, 89.5, 98.0, ...]
  R2 decreases: [(99.0, 45.0)]
  ```
  The bar shows 99 % during the first file's check, then drops to 45 %. This breaks §6.1 ("never goes
  backwards", "does not sit at 99 %"). No test covers a compress job with more than one item.
- Correction: apply the phase shares inside each item. Compute
  `percent = (done_bytes + item_size * (before + share * pos/item_size)/100) / total_bytes`.
  Add an accuracy-sequence test with two or more encodes.

### I3. A step cut off by a kill is never settled in the job, and the resumed job ends "done" with files left
- Where: `activity/recovery.py:96-103` leaves a writer's `running` item as it is. `rebuild_claims` and
  `_claimed_paths` claim only `pending` items, and `pending_items` skips the cut-off item. `_finish`
  (`runner.py:452-458`) then reports `done`, because only `pending` items count.
- Repro (R3):
  ```
  R3 claims after restart: running item None | pending item Sorting 2 files
  R3 final: {'status': 'done', 'percent': 100, 'done_items': 1, 'total_items': 2, 'files_left': 1, 'bytes_left': 50}
  ```
  The file that was cut off is not claimed while the job is paused, and it is never retried. The bar reads
  100 % done with 1 file left.
- Correction: at step 4, after `history.recover_interrupted`, settle each `running` item from its journal row:
  `done` if the row is done, otherwise `pending`, rechecked when it runs. Claim the item. Report `done` only when
  processed equals the total. `test_reload_and_restart` should kill a real step and resume it.

### I4. Start-up recovery can SIGKILL another program's ffmpeg
- Where: `compress/service.py` `_test` calls `runner.set_encoder(owner, proc.pid)` without a path.
  `recovery.end_orphan_encoders` (`recovery.py:73-75`) skips the part-path check when `part` is empty, so any
  process with that pid and "ffmpeg" in its command line is killed. After a reboot, pids are reused.
- Repro (`repro_orphan.py`: a foreign `python … ffmpeg -i /srv/other/stream.ts` whose pid matches a recorded
  `compress_test` job):
  ```
  ended the encoder 26947 left by the last run
  ended: [26947] foreign process returncode: -9
  ```
- Correction: record the sample path as `part_path` for samples. Refuse to kill when `part` is empty.

### I5. Pausing a compress test does not stop the samples that follow
- Where: in `_test`, `set_encoder(owner, None)` and `set_phase(owner, "checking")` are separate locked steps.
  A Pause that lands between them, or between one sample's check and the next encode, takes the branch at
  `runner.py:615-616`: the job is marked `paused` at once. The `pause` hook only adds the job to
  `_test_paused`, and `_test` checks `_test_stop`, not `_test_paused`, so the next sample encodes at full speed
  under a "paused" bar.
- This was read from the code, not reproduced. The verification ffmpeg is never suspended on this path,
  because no pid is recorded for it.
- Correction: use one locked step, as `end_encoder(check_words)` already does for video. Make `_test` wait while
  `owner in _test_paused` before each sample.

### I6. Compatibility: `POST /compress/pause` changed its answer
- Where: `compress/service.py` `pause()` now calls `runner.pause`. During a check that raises, and the route
  answers 409 (`compress_routes.py:294-297`). Phase 9 answered 200 and paused after the file.
- With no `kind` in the body, the exception leaves the loop before the image queue is paused, so only part of
  the request takes effect.
- The current frontend's Pause button and `tools/ui_compress.cjs` call this route.
- Correction: keep Phase 9's answer on the old route. During a check, set the queue pause (no next file) and
  answer 200. Pause the other kinds in every case.

### I7. Compatibility: some 202 answers carry the job only in a header
- Where: `compress_routes.py` `_job_header`. `POST /compress/scan` and `/compress/test` keep their old body
  and put the job only in `X-Job-Id`. `/libraries/{id}/scan` and `/watch-rules/{id}/scan` put `job` in the body.
  This departs from plan §3.9 (recorded at `session-notes.md:566`).
- `?async=true` exists only on `/plans/apply` and the watch-rule scan, not "on any route".
- Correction: add `job` to these bodies. Adding a field does not break the existing tests if they compare only
  the fields they assert; rewrite any test that compares the whole body. Then Part 5 has one shape to read.

### I8. The tests assert less than their names say, and required tests are missing
- `tests/test_p10_footprint.py` is missing. `test_idle_threads_and_memory_return` (`:437`) measures threads only,
  not RSS. `test_no_timer_while_idle` checks after a job with no body; `_terminate` starts a `threading.Timer`.
- `test_reload_and_restart` (`:368`):
  - It compares two `snapshot()` calls with nothing in between.
  - Recovery runs on rows inserted directly into the database; there is no app restart and no state "at each
    state".
  - No killed step is settled, and there is no second run.
- `test_path_claims_refuse_writers` (`:323`) uses a sort holder, not a queued compress item. It has no folder
  rename and no rebuild of claims after a restart. Its "reader may read" part starts a reader on a different
  key.
- `test_pause_timing` (`:213`) covers readers only. There is no copy within 2 s and no sort within 5 s.
- `test_stop_asks_preview_tokens` (`:297`) contains nothing about preview mode or tokens.
- `test_earlier_endpoints_keep_their_answers` (`:451`) calls only `/plans/apply` in preview, not history revert,
  duplicates or compress scan.
- `test_start_up_order` (`:98`) compares the hard-coded `order` list in `recovery.startup` with itself.
- No test compares the journal before and after (§10).
- No test covers a locked file being skipped. That is acceptable while `is_locked` returns None, but say so.
- No accuracy test covers scan or compress_scan (open-ended `seen_items`).
- Correction: write the tests as named in the prompt, on real kinds (see B1).

### I9. The Part 2 tests break the time limits of the earlier checks
- Timed one file at a time on 2 CPUs, with another check running:

  | File | Time |
  |---|---|
  | `test_p10_activity.py` | 96 s |
  | `test_p10_sizes.py` | 10 s |
  | `test_p10_migration.py` | 4 s |
  | `test_p10_events.py` | 2 s |

- The slow tests in `test_p10_activity.py`:
  - `test_compress_swap_is_one_locked_section`: 37.3 s (two real encodes plus the quality gate).
  - `test_pause_suspends_the_encoder_and_resume_continues`: 18.1 s (a real encode).
  - `test_pause_during_check_verdict_unchanged` and `test_stop_of_a_paused_encode_leaves_the_original`:
    4.6 s each.
  - 13 cases of `test_pause_stop_per_writer_kind` at about 1 s each (sleeps of 0.15 s per item).
- Total: about 112 s of new tests inside `check_phase2.sh`'s 120 s "rest of pytest suite" limit
  (`tools/check_phase2.sh:111`), and inside `check_phase0.sh`'s 400 s run (`:141`).
- Correction:
  - Earlier phases kept their later tests out of the earlier checks. Add
    `--ignore=tests/test_p10_activity.py --ignore=tests/test_p10_sizes.py --ignore=tests/test_p10_events.py --ignore=tests/test_p10_migration.py`
    (or `--ignore-glob='tests/test_p10_*'`) to the suite run of `check_phase0.sh` through `check_phase9.sh`.
  - Mark the four ffmpeg tests `@pytest.mark.slow`; `check_phase10.sh 2` runs them.
  - Make each `_move_body` delay 0.02 s.

## Minor

- M1. `runner.py:609`: `_wait_stopped` polls `/proc` for up to 1 s while holding the runner lock `_mu`.
  `claimed_by`, `start` and the dispatch block meanwhile. Wait outside the lock.
- M2. `kinds.py`: `compress_video` is registered as a reader (`writer=False`). Recovery and claims special-case
  it (`recovery.py:91`, `runner.py:1066`). Part 3 code that filters on `spec.writer` will miss the compress
  queue. Add an explicit `claims` / `external` attribute.
- M3. `recovery.py:104-105`: speech is set back to `queued` with no control and no thread, so it never starts.
  `runner.wait` on it blocks until its timeout.
- M4. `runner.start` has no `wait=` parameter, and `run=` is required in practice. The prompt's signature is
  `start(kind, title, who, items, params, lock_keys, wait=False)`.

## What Parts 3 and 4 need that is missing or named differently

- `activity/items.py` (bulk insert, counts, the processed rule) does not exist. Parts 3 and 4 name it. The
  processed rule lives in `runner.PROCESSED`.
- No writer except sort consults `claimed_by`; see B1. The lock keys come from `activity.keys.keys_for(db, paths)`.
  Part 3 should use that name.
- The `sizes` functions exist with the prompt's names (`add`, `remove`, `move`, `quarantine_add`,
  `quarantine_remove`, `reconcile`, `snapshot`). They are applied by a before-flush hook on journal rows that
  become `done` (`sizes.py:288`), so Part 3's new journal ops (rename, folder rename, delete) must be added to
  `_apply_row` (`sizes.py:245`). Otherwise the totals do not follow them.
- I did not check the event names `job` and `sizes` against Part 5's UI plan.

## Not checked

- I did not check the sizes series beyond reading the test. In particular I did not verify independently that
  Phase 9's swap, restore and purge rows reconcile to the byte.
- I did not run Phase 9's own tests (`tests/test_phase9*.py`, `tests/test_compress*.py`) against the changed
  `compress/service.py`, or `tests/test_single_deleter.py`. Running Restore original and purge "exactly as
  before" is therefore unverified. Only the start-up order was read: it matches Phase 9 (compress recover, then
  history recover, then reconcile).
- I did not check whether a real SIGSTOP of the encoder followed by app shutdown leaves no stopped ffmpeg. From
  the code, `service.stop` → `_terminate` sends SIGCONT, then SIGTERM, then SIGKILL after 5 s.
- I did not run the event-stream resync with a slow client.
- I did not repro the migration 0012 downgrade on a database with routing folders.
- I did not check job_item cascade on prune (`PRAGMA foreign_keys=ON` is set in `db.py:26`).
- Not checked: Windows, 50,000 files, a real kill -9 of the app process, and the frontend.
