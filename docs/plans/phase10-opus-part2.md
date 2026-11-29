# Phase 10, Part 2: the activity model, Pause / Resume / Stop, live sizes, the event stream (backend)

Run on: Haiku 5.5 (the 18:30Z model rule in `session-notes.md`; the file name keeps the phase table's name). Commit messages start `phase 10 part 2:` and end with the attribution lines the run's own system reminder gives. Never push. Do not start Part 3.

This prompt is standalone for what it builds. The decisions behind it are in `docs/plans/phase10-plan.md`: §3 (activity model, per-kind table, API, events), §4 (live sizes), §3.9 (compatibility), §10.1 (migration `0012`), §10.3 (fixtures), §11.1 (who builds what). Do not re-decide them. If one looks wrong, take the plan's choice, and record the doubt under Open questions in `session-notes.md`.

## Goal and done means

Every piece of work that can take longer than about two seconds is a job in one registry, whoever started it. One snapshot endpoint and one event keep it current. Folder and quarantine totals are running totals, correct to the byte after any scripted series of changes. The event stream notices what it missed. Done means: the tests named under "Tests" pass in one pytest call; every check item under "Check lines" prints PASS; every earlier check still passes (run `tools/check_phase0.sh` … `check_phase9.sh` natively if you can, else say so); migration `0012` upgrades and downgrades; `tests/test_single_deleter.py` still passes.

## Read first

1. `session-notes.md`: the first three bullets under "## State"; the whole "## Build environment"; Decisions dated 2026-11-29T17:35Z and later. Use grep for anything else; the file is about 230 KB with long lines.
2. `docs/plans/phase10-plan.md` §0 to §4, §10 and §11.1.
3. `FILE_MANAGER_PROMPT.md` §6 is the source of the plan's §3 and §4; you do not need to read it again.
4. The code: `backend/mediamaster/models.py` (`Job`, table `job`; `JournalOp`; `ChangeSet`; `MediaFile`; `LibraryRoot`); `events.py`; `watcher.py` (`scan_now`); `pipeline/scan.py` (`scan_rule`); `organize/processor.py` (`run_once`); `organize/apply.py` (`apply_plans`, `undo_file`, `undo_batch`, `revert_ops`, `rename_noreplace`, the copy at `:157-166`); `history.py` (`recover_interrupted`, `purge_quarantine`, `quarantine_summary`, `Change.journal` at `:209-220`); `duplicates/scan.py`, `duplicates/executor.py` (`scan`, `execute_approved`, `_dispose`, `discard_partial` at `:84-92`); `compress/service.py` (`scan_now`, the video thread, `recover`, pause, resume, cancel, `disk_full`, `preview`, restart pause at `:207-212`, `_signature` at `:498-507`, `_swap_and_finish` at `:783`); `compress/swap.py`, `compress/scan.py`, `compress/images.py`, `compress/quality.py` (the check's wall-clock limit at `:212`); `speech/worker.py`, `speech/model.py`; `anime/datasets.py`; `organize/nfo.py`; `maintenance.py` (`prune` at `:47-48`); the routes in `backend/mediamaster/api/` (`history_routes.py`, `duplicate_routes.py`, `compress_routes.py`, `organize_routes.py` for `/plans/apply`, `/libraries/{id}/scan` at its wait shape `:213`, `/journal`, `/files/{id}/undo`, `/nfo/run`; `extras_routes.py` for `/nfo/run` and `/speech/*`; `pipeline_routes.py` for `/watch-rules/{id}/scan` at its wait shape `:249`; `routes.py` for `/events`); `app.py` (start-up: where recovery runs).
5. The tests that call those endpoints (`tests/`, grep for `plans/apply`, `history`, `duplicates/scan`, `compress/scan`, `watch-rules`, `libraries`). Their assertions must keep passing unchanged, through the compatibility rule below.

## What to build

### A. Migration `0012_activity` (`backend/mediamaster/migrations/versions/`)

- `job`: widen `kind` to `String(24)` and `status` to `String(12)` (SQLite: batch mode). Add the columns of plan §3.1: `title` (Text), `who` (String(12)), `phase` (String(24)), `params` (Text, JSON), `result` (Text, JSON), `reason` (Text), `current_path` (Text) (the writer lock keys are kept in `params.lock_keys`, not in a column), `total_items`, `done_items`, `total_bytes`, `done_bytes`, `pos_bytes` (int), `total_known` (bool), `seen_items` (int), `rate_bps` (float, nullable), `eta_seconds` (int, nullable), `change_batch` (String(32), nullable), `queue_pos` (int, nullable), `can_pause`, `can_stop` (bool), `seq` (int), `started_at`, `updated_at` (datetime). Keep `detail` (set to `title`), `created_at`, `finished_at`. Existing rows get defaults.
- `job_item`: `id`, `job_id` (FK `job.id`, cascade), `seq` (int), `media_file_id` (int, nullable), `path` (Text), `size` (int), `state` (String(12): `pending`, `running`, `done`, `refused`, `failed`, `skipped`, `stopped`), `reason` (Text, nullable), `outcome` (String(24), nullable, used by Part 4 only), `step_token` (String(64), nullable, used by Part 4 only), `bytes_done` (int). Unique `(job_id, seq)`; index `(job_id, state)`.
- `size_total`: `scope` String(12) (`folder`, `library`, `quarantine`, `all`), `key` String(64) (`lr:<library_root id>` or `wr:<WatchRule id>` for a folder; the category name for a library; `''` for quarantine and all), `files`, `bytes`, `other_files`, `other_bytes` (int), `checked_at` (datetime, nullable), `updated_at`. Primary key `(scope, key)`. Created empty: the migration walks nothing.
- Downgrade restores the old shape and drops the new tables. Test both directions on a database that has jobs, routing folders and history.
- Models in `models.py` match the migration.

### B. The activity package `backend/mediamaster/activity/`

- `kinds.py`: the registry. One entry for each kind in plan §3.1's list: `scan`, `identify`, `sort`, `sort_auto`, `undo`, `revert`, `restore`, `rename`, `rename_pattern`, `delete`, `duplicates_scan`, `duplicates_remove`, `quarantine_clear`, `compress_scan`, `compress_test`, `compress_video`, `optimize_images`, `nfo`, `speech`, `speech_model`, `dataset_refresh`, `backup_export`, `backup_plan`, `backup_import`, `maintenance`, `probe`. A sort by copy, hard link or symlink is `sort` with a copy strategy, not a kind. Each entry carries: `writer` or `reader`; `can_pause`, `can_stop`; the pause sentence and the stop sentence in plain words, copied from plan §3.8's row for the kind; the restart policy (`paused` for writers, `stopped` for readers, `continue` for `speech` when its setting is on); whether Stop asks; its phases and their shares (plan §3.3 rule 4); its title pattern (`"Sorting 120 files into TV"`). Parts 3 and 4 add no kind, and no kind-specific code goes anywhere else.
- `runner.py`: `JobRunner`.
  - `start(kind, title, who, items, params, lock_keys, wait=False)` creates the `job` row and its `job_item` rows and returns the job. `lock_keys` are the keys of the folders the items are in, found by the root lookup of section D (`lr:<id>` for a library folder, `wr:<id>` for a New files folder); the caller passes them, and a writer whose items are in no folder passes none. `items` is a list of `(media_file_id | None, path, size)`. The job starts in `counting` while its items are listed, then `running` with `total_known = true`.
  - State machine per plan §3.2: `queued`, `counting`, `running`, `pausing`, `paused`, `stopping`, `done`, `stopped`, `failed`.
  - Writer locks per key (`lr:<library_root id>` and `wr:<WatchRule id>`, plan §3.4 and §4): a `threading.Condition` each. A job holding several keys takes all of them in sorted key order. Readers: any number, at most one per kind per root. A job that cannot start is `queued` with `queue_pos`. Stop on a queued job sets it to `stopped` and removes it from the queue; its items never run. **Lock order:** writer locks in sorted key order, then `QUARANTINE_LOCK`; no code asks for a writer lock while holding `QUARANTINE_LOCK`. A job in `paused` releases its locks and keeps its claims; Resume queues for the locks again, and each pending item re-checks its identity, its target and its lock before it runs. `runner.writer_lock(keys)` is a context manager; the compress swap takes its lock through it (section C).
  - **Path claims** (plan §3.4). Only writer jobs and the compress and optimize queues claim; readers never claim. A writer job claims the paths of its `job_item` rows from the moment it is queued with its plan until it ends. A compress or optimize item claims `path`, `out_path` and `part_path` from its queueing until its swap ends. `runner.claimed_by(path, asking_job_id)` returns the claim another job holds on `path`, or on any path below `path` when `path` is a folder; paths are compared after `realpath`; a job's own claims never refuse that job. A writer that is about to change a path asks it, and a claimed path is refused with the words "In use by a running job: <title>. Wait or stop it." Readers may read a claimed path. `recover_on_boot()` rebuilds the claims before any job resumes.
  - `checkpoint(job, item=None, bytes_done=None)`: a worker calls it between items and between chunks. It blocks while paused, raises `Stopped` when Stop was requested, and returns when resumed. Pause and Stop set flags that `checkpoint` reads. Each state change is written to the `job` row in the same transaction as the change it reports where there is one.
  - Progress is published at most once per second per job.
- `items.py`: bulk insert of `job_item` rows; counts; the processed rule: an item is processed when its state is not `pending`, `running` or `stopped` (`refused` and `failed` count as processed).
- `recovery.py`: the start-up order, once. **Start-up order** (word for word as plan §3.4): 1. `activity.end_orphan_encoders()`: SIGKILL each recorded encoder pid whose `/proc/<pid>/cmdline` is ffmpeg and names the job's `part_path`, then wait for it to end; 2. `history.recover_interrupted()`; 3. `compress.service.recover()`; 4. `activity.recover_on_boot()`, which sets the job states below and rebuilds the path claims (plan §3.4). Nothing else runs before step 4 ends, and `compress.service.recover` never runs while a job's encoder lives. Rules for step 4:
  - A `queued`, `counting`, `running`, `pausing` or `stopping` job that changes files becomes `paused` with `reason = "The app restarted. Resume continues."`, and a `paused` job stays `paused`. A reader in one of those states becomes `stopped` with the same reason, except `speech`, which continues by itself when its setting is on. A queued reader is stopped the same way; nothing starts by itself after a restart except `speech`.
  - A recorded encoder pid (in `params`) that still exists and is an ffmpeg process is sent SIGKILL and waited for before `compress.service.recover` runs, so `recover` never runs while the encoder lives.
  - Every unfinished job (`queued`, `counting`, `running`, `pausing`, `paused`, `stopping`) is kept. Finished jobs are pruned after 14 days. This replaces `maintenance.prune` at `maintenance.py:47-48`, which deletes every job that is not running and is older than 14 days, paused ones included.
- `api/activity_routes.py`: the endpoints below, registered in `app.py`.

**Shapes (inline, so this prompt stands alone).**

- A job object: `{id, kind, status, title, who, phase, current_path, total_known, total_items, done_items, total_bytes, done_bytes, pos_bytes, seen_items, files_left, bytes_left, percent, rate_bps, eta_seconds, can_pause, can_stop, pause_words, stop_words, stop_asks, reason, queue_pos, change_batch, result, seq, created_at, started_at, finished_at}`. `percent` is null until `total_known`. `files_left = total_items - processed`; `bytes_left = total_bytes - done bytes`.
- `GET /activity` → `{epoch, seq, current: Job | null, queued: Job[], running: Job[], finished_recent: Job[], sizes: Sizes}`. `current` is the first running job, else the first paused one.
- `GET /sizes` → `Sizes` = `{rows: [{scope, key, files, bytes, other_files, other_bytes, checked_at}]}`, one row per `size_total` row, including the library and `all` rows. `checked_at` null means "Not checked yet".
- `GET /jobs?status=&kind=&limit=&offset=` → `{items, total}`, newest first. `GET /jobs/{id}` → one job. `GET /jobs/{id}/items?state=&outcome=&offset=&limit=` → `{items, total}` of `job_item` rows.
- `POST /jobs/{id}/pause` → 202 `{job}`, state `pausing` or `paused`. 409 `{detail: pause_words}` when the kind cannot pause (for example during the `checking` phase of a compress job, with its own words).
- `POST /jobs/{id}/resume` → 202 `{job}`; 409 when not paused.
- `POST /jobs/{id}/stop` with body `{confirm: bool}` → 202 `{job}`. When the stop would throw work away and `confirm` is false: 409 `{detail: "needs_confirm", question: "Stop now? The file in progress is left as it was, and N waiting files leave the queue. Files that are already done stay done."}`.

### C. Put the existing work under the model (plan §3.9)

**Compatibility rule (I10), until Part 5.** Every route keeps today's default answer exactly. A route that answers synchronously today waits for its job and returns its old response fields with `job` added (each route keeps its own `wait` shape: `organize_routes.py:213` and `pipeline_routes.py:249` differ). A route that answers 202 or `started` today (`POST /compress/scan`, `POST /compress/test`, `POST /compress/jobs`, `POST /libraries/{id}/scan`, `POST /watch-rules/{id}/scan`) still answers at once, with `job` added. `?async=true` answers 202 `{job}` at once on any route. `?wait=true` waits for the job's end on any route, with the route's own wait shape. Any wait, default or `?wait=true`, returns when the job is terminal, `paused`, or `queued` behind a paused job, with the job's state in `job`, so no request hangs behind a paused writer or a self-pause. Part 5 makes `async` the default for the routes that wait today. Do not change the frontend in this part.

Convert these, one kind at a time, each with its test first:

- **Sort** (`POST /plans/apply`): plan rows become `job_item`s at start. Pause and Stop act at item boundaries. The preview step is a request that changes nothing and is not converted.
- **Copy, hard link and symlink sorts** (`sort` with a copy strategy): the copy is a chunked loop of 4 MiB writes to `.<name>.mm-partial` (`organize/apply.py:158`, as today), checkpointed between chunks, which keeps `shutil.copy2`'s mtime and mode. The `copy` journal row is written before the copy begins. Renamed in when complete and checked. A partial is discarded through `executor.discard_partial`, which keeps its `.<name>.mm-partial` check unchanged; no second unlink is added. Recovery discards a partial named by a journaled `copy` row.
- **Undo, revert, restore** (`POST /history/{id}/revert`, `POST /history/ops/{op}/revert`, `POST /files/{id}/undo`, `POST /journal/{op}/undo`): writer jobs; plan steps are items.
- **Duplicates scan** (`POST /duplicates/scan`, `ScanTimer`): reader; checkpoint between files and every 1 MiB while hashing; totals from the size pass.
- **Duplicates removal** (`POST /duplicates/execute`): writer; items are removals; the single-deleter rule stays.
- **Quarantine cleanup** (`POST /quarantine/cleanup`, `POST /compress/purge`, and the nightly clearing): kind `quarantine_clear`, writer; items are the due rows. `POST /compress/purge` re-checks each file's replacement at run time (`compress/swap.py:765`, `recheck=`), and so does every item.
- **Compress scan** (`POST /compress/scan`): reader, kind `compress_scan`; `seen_items` open-ended.
- **Compress test** (`POST /compress/test`): reader, kind `compress_test`. Its sample encode pauses as the encode does (the recorded encoder pid, within 1 s), and Pause is not offered during the check of a sample, with the same words as §3.4. Samples are removed through `executor.discard_app_file`. Stop: SIGCONT, then SIGTERM, then SIGKILL after a few seconds.
- **Compress video** (`POST /compress/jobs`, the queue; kind `compress_video`): the queue keeps its behaviour and its self-pauses (`disk_full`, `preview`, the run window). Its paths are claimed (above). The pause rules:
  - **Pause** suspends the encoder: POSIX `SIGSTOP` on the recorded encoder pid of this file's encode only, never on the gate's verification ffmpeg; `SIGCONT` on Resume. Within 1 s. On Windows there is no suspend: Pause waits for the current file, and the job's reason says "Pausing after this file, which can take up to an hour". Skip the suspend tests on Windows with a SKIP reason.
  - **Pause is not offered during `checking`** (the gate's verification ffmpeg has a wall-clock limit at `compress/quality.py:212` that keeps running while suspended). The `can_pause` of the job is false then, and `pause_words` says "Checking the new file. Pause is available after the check (about N min)."
  - **Stop** asks when the encode is above 0 %. It sends SIGCONT, then SIGTERM, and SIGKILL if ffmpeg has not ended after a few seconds. It discards the `.part` only through `swap.discard_part`, under `QUARANTINE_LOCK` and only while `part_removable` holds, exactly as `service._discard_part` does today; when that returns False the `.part` stays and is logged. It cancels the queued candidates back to Ready (today's `cancel`).
  - The encoder's pid is recorded in the `params` of the queue's activity job when it starts and cleared when it ends. The queue is one activity job per queue run; items added to a running queue go to a new job queued behind it, so the running job's total is fixed (plan §3.3 rule 3).
  - **Pause and the change to `checking` happen under one lock.** SIGSTOP goes only to the pid recorded for this file's encode, never to `_procs[...]`, so Pause can never suspend the verification ffmpeg (`service.py:710` registers it in the same slot). Paused time is subtracted from the encode's `elapsed` (`service.py:862`) and from the sample test's `wall` (`service.py:986`). `service.stop` (`:234`) sends SIGCONT before SIGTERM, as Stop does, and SIGKILL after a few seconds, so shutdown never leaves a stopped ffmpeg behind.
  - **Restart**: every mode comes back paused with reason `restart` (a recorded change: Phase 9 paused at restart only in preview mode, `compress/service.py:207-212`).
- **Optimize images** (kind `optimize_images`): writer per image; items are images; the image is written under a temporary name and swapped in when complete.
- **NFO** (`POST /nfo/run`): writer, kind `nfo`; items are files.
- **Speech** (`POST /speech/run`): reader, kind `speech`; continues by itself when its setting is on.
- **Speech model and dataset refresh** (`POST /speech/model`, `POST /local/datasets/refresh`): readers, kinds `speech_model` and `dataset_refresh`; no Pause control; Stop removes the temporary download through `executor.discard_app_file`.
- **Scans** (`POST /libraries/{id}/scan`, `POST /watch-rules/{id}/scan`, the timer, `watcher.scan_now`): reader, kind `scan`; the walk counts `seen_items` (open-ended, no percentage); the final count is fixed at its end. The processor (`organize/processor.py` `run_once`) becomes two jobs: `identify` (reader) and `sort_auto` (writer), each with `who = automatic`.
- **Maintenance** (`maintenance.py`): kind `maintenance`, `who = nightly`, not pausable, no Stop. The nightly clearing of due quarantine is a `quarantine_clear` job with `who = nightly`.
- **Probes** (thumbnails, stills, encoder probe, media-server refresh, webhook): requests. If one runs longer than two seconds it is shown as a job of kind `probe` with no Pause and no Stop.
- **Export and import** are not in this part (Part 4).

### D. Live sizes (plan §4)

- `backend/mediamaster/sizes.py` is the only writer of `size_total`. Functions: `add(path, size)`, `remove(path, size)`, `move(src, dst, size)`, `quarantine_add(size)`, `quarantine_remove(size)`, `reconcile(root, walk)`, `snapshot()`. The folder of a path is found by the longest matching `library_root.path` or `watch_rule.path` (cached; refreshed when roots change). New files folders are `WatchRule`s: their key is `wr:<id>` and their folder is the watch rule's path.
- **When they are called:** in the transaction that marks a journal row `done`, and when recovery settles a row. Not when the row is written: `Change.journal` commits before the move (`history.py:209-220`), so a failed move must not shift the totals. Writers to call them: sort and undo (`organize/apply.py`), duplicates removal and quarantine (`duplicates/executor.py`), the compress swap and purge (`compress/swap.py`), and the scan (new and missing files, `pipeline/scan.py`).
- `reconcile(root, walk)` is called by the scan with what its walk saw, where `walk` is a list of `(path, size, tracked)` for every regular file under the folder (`tracked` true for a file the database has a live `media_file` row for). It sets `other_files` and `other_bytes` to the untracked files the walk saw, corrects `files` and `bytes` to the walk's tracked figures, and records any difference (a log line and a counter in the job's `result`). The scan sets `checked_at` when it completes.
- `library` and `all` rows are sums of `folder` rows, recomputed in the same transaction as any folder change.
- Quarantine: `quarantine_add` when a quarantine row is done; `quarantine_remove` when a restore or purge row is done.
- Reading sizes lists no directory.

### E. Events (plan §3.7)

- `events.py`: every published event gets `seq` (a process-wide counter) and `epoch` (a random id made at process start). The subscriber queue holds 1,000 events. When it overflows the subscriber is flagged, and the stream yields `event: resync` with the current `seq` instead of dropping events silently.
- New events: `job` (the job object; state changes at once, progress at most once a second per job) and `sizes` (the changed rows: `{scope, key, files, bytes, other_files, other_bytes, checked_at}`).
- Existing event names stay (`files`, `scan`, `duplicates`, `history`, `settings`, `sources`, `speech`, `compress`), with `seq` and `epoch`.
- The stream's heartbeat stays. No new polling anywhere.

### F. The lock hook

Create `backend/mediamaster/filemgr/locks.py` with `is_locked(path) -> LockInfo | None` that returns `None`. `LockInfo` is a dataclass with `kind` (`"file"` or `"folder"`) and `by_folder` (str or None). Every later planner imports this one function. Part 3 fills it in; the signature does not change. Do not add a lock table in this part.

## Tests (write them first, watch them fail)

One pytest call runs the files below. Each test name is required: the check script finds it by its id in the junit file.

- `tests/p10_fixtures.py` (new): builds fixture trees in `tmp_path` (library folders with small generated video files of set sizes, sidecars, a quarantine folder, a journal). Byte-identical files from a seed. Linux only; skip with a reason elsewhere.
- `tests/test_p10_activity.py`:
  - `test_accuracy_sequence_per_kind`: one fixture job per kind, except `speech_model`, `dataset_refresh` and `probe`, which `test_registry_has_every_kind` covers; over the whole `job` event sequence: `counting` before any percentage; `done_items` and `done_bytes` never decrease; the final values equal the totals; the total bytes equal the sum of the sizes of the items on disk.
  - `test_registry_has_every_kind`: each kind in the registry has a writer or a reader, pause and stop sentences (`null` for a kind that cannot pause), a restart policy, and phase shares that sum to 100 %.
  - `test_pause_stop_per_writer_kind`: Pause and Stop per writer kind with the tree and the journal snapshotted before and after: no partial file; nothing outside the plan touched; done work is in the journal and revertible.
  - `test_pause_timing`: readers and copies pause within 2 s, a sort between items within 5 s, a suspended encode within 1 s (POSIX only; SKIP on Windows).
  - `test_reload_and_restart`: `GET /activity` gives the same snapshot after a reload and after a restart at each state; a job killed mid-step is settled by recovery, and a second run works.
  - `test_queue_order_and_writer_exclusion`: queue order; two writers on one root never overlap; a job over two roots takes both in id order; Stop on a queued job removes it.
  - `test_stop_asks_preview_tokens`: Stop asks when work would be thrown away (`409 needs_confirm`; with `confirm: true` it proceeds); a sort with preview mode on still needs Apply; tokens unchanged.
  - `test_path_claims_refuse_writers`: a claimed path (a queued compress item) refuses a rename with the words of §3.4; a folder rename whose folder contains a queued compress item is refused; a reader may read a claimed path; the claims are rebuilt after a restart before any job resumes.
  - `test_compress_swap_is_one_locked_section`: a rename that targets the encoded file between the signature check and the swap is refused or waits, and no file changes.
  - `test_pause_during_check_not_offered`: `can_pause` is false in `checking`, with the words.
  - `test_pause_during_check_verdict_unchanged`: a Pause requested in `checking` returns 409 with the words, and the verdict equals the verdict of an unpaused run (the gate's limit is not patched).
  - `test_restart_pauses_compress_in_every_mode`: a restart with the queue not in preview mode comes back `paused` with reason `restart`.
  - `test_encoder_killed_before_recover`: with a suspended encoder recorded in `params`, restart sends SIGKILL and waits before `recover` runs (POSIX only).
  - `test_earlier_endpoints_keep_their_answers`: the existing tests of `/plans/apply`, history revert, duplicates and compress scan pass unchanged through the compatibility rule.
  - `test_unfinished_jobs_are_kept`: `maintenance.prune` keeps every unfinished job, however old.
  - `test_paused_job_releases_locks`: a paused writer releases its lock keys and keeps its claims; Resume queues for the locks again and re-checks each pending item before it runs.
  - `test_start_up_order`: the four start-up steps run in the order of plan §3.4 (a recording stub for each).
- `tests/test_p10_events.py`:
  - `test_seq_epoch_and_resync`: `seq` increases; a stream whose queue overflows gets `resync`; no event is dropped silently.
  - `test_reconnect_repairs_picture`: a reconnect after a missed event is noticed (epoch or gap); `GET /activity` repairs the picture.
- `tests/test_p10_sizes.py`:
  - `test_scripted_series_equals_fresh_walk`: after a scripted series (sort, rename by `os.rename`, folder rename, quarantine, restore, compress swap, duplicate removal, quarantine cleanup, a scan that finds new and missing files), each folder total and the quarantine total equal a fresh walk of the fixture tree, to the byte.
  - `test_behind_the_back_wrong_until_scan`: a change made behind the app's back is wrong until the next scan and right after it.
  - `test_reads_list_no_directory`: `os.scandir` is monkeypatched to fail; reading sizes still works.
  - `test_only_sizes_writes_size_total`: a grep-style test; only `sizes.py` writes `size_total`.
- `tests/test_p10_footprint.py`:
  - `test_idle_threads_and_memory_return`: idle thread count and RSS return to the idle values within 2 s of a job's end.
  - `test_no_timer_while_idle`: no timer is registered while idle.
- `tests/test_p10_migration.py`:
  - `test_0012_upgrade_and_downgrade`: `0012` upgrades and downgrades on a database that has jobs, routing folders and history.
- `tests/test_single_deleter.py`: the existing file, unchanged, must pass.

## Check lines (`tools/check_phase10.sh 2`)

The script runs one pytest call for the files above with `--junitxml`, then prints one line per required test id: `PASS  part 2: <id>`, `FAIL  part 2: <id>` (with the first lines of its failure, or "not run" when the id is missing from the junit file), or `SKIP  part 2: <reason>` (for the POSIX-only and Windows-only tests). Required ids: every test name above; `tests/test_single_deleter.py` as one item; `test_0012_upgrade_and_downgrade`. Each part's pytest call runs under 180 s on 2 CPUs; if a test is slow, mark it `@pytest.mark.slow` and keep it in this part's call only if it stays under the limit.

## Rules that apply (`FILE_MANAGER_PROMPT.md` §11, SPEC §13)

- Never overwrite: `rename_noreplace` for every rename, quarantine move and restore.
- The single deleter stays the only code that removes a media file. Discarding a partial file after Stop goes through `executor.discard_partial` (copies), `executor.discard_app_file` (the app's other temporary files) or, for a compress `.part`, `swap.discard_part` (plan §3.4).
- Journal before every write. In this part record `size`, `mtime` and `dst` as now; Part 3 adds the identity columns.
- Preview mode is on by default and is not weakened. Pause, Resume and Stop change no media file beyond discarding the app's own partial output, so they need no preview.
- Every planner checks locks: the hook `is_locked` of §F returns `None` in this part.
- Phase 9's verification gate is not relaxed, bypassed or made optional by anything here, including Pause, Stop and restart recovery.
- Generated fixtures only, in `tmp_path` on a Linux filesystem. Never real media, never the mapped media drives.
- No new dependencies. Stay inside the footprint budget (SPEC §3.1). Lists stay paginated. No library is walked to answer a request.
- Do not push. Commit locally in logical steps: migration and models; the registry and runner; each converted kind (with its test first); sizes; events; the lock hook; check lines and notes.

## Record in `session-notes.md`

- Decisions: the commit list; the per-kind choices that differ from the plan, with why; the requests converted and their `?wait=true` shape.
- Deviations from SPEC: anything that departs from SPEC §3.1 or §13 (restart pause in every mode; a chunked copy).
- Open questions: anything the plan left open that you had to decide.
- Do not edit the Phase log rows.

## Report (under 200 words)

The commit hashes; the pytest counts; the check lines and their results; anything unverified (Windows pause, real kill, 50,000 files); what Part 3 needs to know (the runner API, `claimed_by`, the `sizes` functions, the `is_locked` hook).
