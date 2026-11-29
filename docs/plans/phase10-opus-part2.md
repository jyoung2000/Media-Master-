# Phase 10, Part 2: the activity model, Pause / Resume / Stop, live sizes, the event stream (backend)

Run on: Haiku 5.5 (the 18:30Z model rule in `session-notes.md`; the file name keeps the phase table's name). Commit messages start `phase 10 part 2:` and end with the attribution lines the run's own system reminder gives. Never push. Do not start Part 3.

This prompt is standalone. The decisions behind it are in `docs/plans/phase10-plan.md`: §3 (activity model, per-kind table, API, events), §4 (live sizes), §10.1 (migration `0012`), §10.3 (fixtures). Do not re-decide them. If one looks wrong, take the plan's choice, and record the doubt under Open questions in `session-notes.md`.

## Goal and done means

Every piece of work that can take longer than about two seconds is a job in one registry, whoever started it. One snapshot endpoint and one event keep it current. Folder and quarantine totals are running totals, correct to the byte after any scripted series of changes. The event stream notices what it missed. Done means: the tests of §Tests pass; the check lines of §Check pass; every earlier check still passes (run `tools/check_phase0.sh` … `check_phase9.sh` natively if you can, else say so); migration `0012` upgrades and downgrades; `tests/test_single_deleter.py` still passes.

## Read first

1. `session-notes.md`: the first three bullets under "## State"; the whole "## Build environment"; Decisions dated 2026-11-29T17:35Z and later. Use grep for anything else; the file is about 230 KB with long lines.
2. `docs/plans/phase10-plan.md` §0 to §4 and §10.
3. `FILE_MANAGER_PROMPT.md` §6 (it is the source of the plan's §3 and §4).
4. The code: `backend/mediamaster/models.py` (`Job` at the table `job`, `JournalOp`, `ChangeSet`, `MediaFile`, `LibraryRoot`); `backend/mediamaster/events.py`; `backend/mediamaster/watcher.py` (`scan_now`); `backend/mediamaster/pipeline/scan.py` (`scan_rule`); `backend/mediamaster/organize/processor.py` (`run_once`); `backend/mediamaster/organize/apply.py` (`apply_plans`, `undo_file`, `undo_batch`, `revert_ops`, `rename_noreplace`); `backend/mediamaster/history.py` (`recover_interrupted`, `purge_quarantine`, `quarantine_summary`); `backend/mediamaster/duplicates/scan.py` and `executor.py` (`scan`, `execute_approved`, `_dispose`); `backend/mediamaster/compress/service.py` (`scan_now`, the video thread, `recover`, pause, resume, cancel, `disk_full`, `preview`, restart pause) and `compress/swap.py`, `compress/scan.py`, `compress/images.py`; `backend/mediamaster/speech/worker.py` and `speech/model.py`; `backend/mediamaster/anime/datasets.py`; `backend/mediamaster/organize/nfo.py`; `backend/mediamaster/maintenance.py`; the routes in `backend/mediamaster/api/` (`history_routes.py`, `duplicate_routes.py`, `compress_routes.py`, `organize_routes.py` for `/plans/apply`, `/libraries/{id}/scan`, `/journal`, `/files/{id}/undo`, `/quarantine/cleanup`, `/nfo/run`, `/speech/*`; `pipeline_routes.py` for `/watch-rules/{id}/scan`; `routes.py` for `/events`); `backend/mediamaster/app.py` (start-up: where recovery runs).
5. The tests that call those endpoints (`tests/` — grep for `plans/apply`, `history`, `duplicates/scan`, `compress/scan`, `watch-rules`): their assertions must keep passing, through `?wait=true` (plan §3.9).

## What to build

### A. Migration `0012_activity` (`backend/mediamaster/migrations/versions/`)

- `job`: widen `kind` to `String(24)` and `status` to `String(12)`; add the columns of plan §3.1 (`title`, `who`, `phase`, `params`, `result`, `reason`, `library_root_id`, `current_path`, `total_items`, `done_items`, `total_bytes`, `done_bytes`, `pos_bytes`, `total_known`, `seen_items`, `rate_bps`, `eta_seconds`, `change_batch`, `queue_pos`, `can_pause`, `can_stop`, `seq`, `started_at`, `updated_at`). Keep `detail`, `created_at`, `finished_at`. Existing rows get defaults.
- `job_item` (plan §3.1): `id`, `job_id` (FK, cascade), `seq`, `media_file_id` (nullable), `path`, `size`, `state`, `reason`, `bytes_done`; unique `(job_id, seq)`; index `(job_id, state)`.
- `size_total` (plan §4): `scope String(12)`, `key String(64)`, `files`, `bytes`, `other_files`, `other_bytes`, `checked_at` (nullable), `updated_at`; primary key `(scope, key)`. Created empty; the migration does not walk anything.
- SQLite: use Alembic batch mode for the widened columns. Write a downgrade that restores the old shape and drops the new tables. Test both directions.
- Models in `models.py` to match.

### B. The activity package `backend/mediamaster/activity/`

- `kinds.py`: the registry. One entry per kind of plan §3.8 (scan, identify, sort, sort_auto, copy-sort, undo, revert, restore, rename, rename_pattern, delete, duplicates_scan, duplicates_remove, quarantine_clear, compress_scan, compress_test, compress_video, optimize_images, nfo, speech, speech_model, dataset_refresh, backup_export, backup_plan, backup_import, maintenance, probe). Each entry: `writer` or `reader`; `can_pause`, `can_stop`; the pause sentence and the stop sentence (plain words, from the plan's table); the restart policy (`paused` for writers, `stopped` for readers, `continue` for speech); whether Stop asks; the phases and their shares (plan §3.3 rule 4); the title pattern. Part 3 and Part 4 add their kinds to the same registry; do not put kind-specific code elsewhere.
- `runner.py`: `JobRunner`. Starts a job (`start(kind, title, who, items, params, library_roots, wait)`), returns the job. Holds the state machine of plan §3.2. Writer locks per library root (plan §3.4): a `threading.Condition`, taken in id order; readers unlimited, one per kind per root. A waiting job is `queued` with `queue_pos`. Boundaries: a worker calls `runner.checkpoint(job, item=None, bytes_done=None)` between items and between chunks; `checkpoint` blocks while paused, raises `Stopped` when stop is requested, and returns when resumed. Pause and Stop requests set flags that the checkpoint reads. Persist state changes to the `job` row in the same transaction as the change it reports where there is one.
- `items.py`: bulk-insert of `job_item` rows for a plan; counts; the processed rule of plan §3.1 (refused and failed count as processed).
- `recovery.py`: `recover_on_boot()`, called once from start-up after the existing recovery (`history.recover_interrupted`, `compress.service.recover`). Rules: plan §3.4 "Restart".
- `api/activity_routes.py`: the endpoints of plan §3.6 (`GET /activity`, `GET /jobs`, `GET /jobs/{id}`, `GET /jobs/{id}/items`, `POST /jobs/{id}/pause|resume|stop`). Stop with `confirm: false` on a kind that asks returns 409 `{detail: "needs_confirm", question: words}`. Register the router in `app.py`.

### C. Put the existing work under the model (plan §3.9)

Convert, one kind at a time, the work listed in plan §3.9 and §3 of the table. Each converted request returns 202 with `{job}`; with `?wait=true` it waits for the job's end and returns its old response fields at the top level plus `job`. Keep every existing route path. The compress queue keeps its behaviour and its self-pauses (`disk_full`, `preview`, `restart`, the run window); it reports through the model; `GET /compress/status` and the `compress` event stay for compatibility.

Specific requirements:

- **Sort** (`POST /plans/apply`): plan rows become `job_item`s at start; Pause and Stop at item boundaries; the preview step is untouched.
- **Copy-sort**: the copy is written under `<name>.mm-part` and renamed in when complete and checked. If the code writes directly today, change it so; a partial copy is discarded through the executor's entry points. Checkpoint between 4 MiB chunks.
- **Undo, revert, restore** (`POST /history/{id}/revert`, `POST /history/ops/{op}/revert`, `POST /files/{id}/undo`, `POST /journal/{op}/undo`): writer jobs; plan steps as items.
- **Duplicates** (`POST /duplicates/scan`, `ScanTimer`): reader; checkpoint between files and every 1 MiB while hashing; totals from the size pass.
- **Duplicates removal** (`POST /duplicates/execute`): writer; items are removals; the executor's single-deleter rule stays.
- **Quarantine cleanup** (`POST /quarantine/cleanup`, `POST /compress/purge`, nightly in `maintenance.py`): writer; items are the due rows.
- **Compress**: scan as reader (`compress_scan`), test as reader (`compress_test`), queue as `compress_video` and `optimize_images`. Encode Pause suspends the encoder process: POSIX `SIGSTOP` on the ffmpeg process and `SIGCONT` on resume; on Windows there is no suspend, so Pause waits for the current file and the job's reason says so ("Pausing after this file, which can take up to an hour"). Skip the suspend test on Windows with a SKIP reason. Stop asks when the encode is above 0 %; it terminates ffmpeg, discards the `.part` through the executor, and cancels the queued candidates back to Ready (today's `cancel`).
- **NFO** (`POST /nfo/run`): writer; items are files.
- **Speech** (`POST /speech/run`, the worker): reader; continues by itself when its setting is on (plan §3.4).
- **Speech model and dataset refresh** (`POST /speech/model`, `POST /local/datasets/refresh`): reader, no Pause control; Stop removes the temporary download.
- **Scans** (`POST /libraries/{id}/scan`, `POST /watch-rules/{id}/scan`, the timer, `watcher.scan_now`): reader; the walk counts `seen_items` (open-ended, no percentage); the final count is fixed at its end. The processor (`organize/processor.py` `run_once`) becomes two jobs, `identify` (reader) and `sort_auto` (writer), with `who = automatic`.
- **Maintenance** (`maintenance.py`): kind `maintenance`, `who = nightly`, not pausable, no Stop.
- Probes and short calls (thumbnails, stills, encoder probe, media-server refresh, webhook) stay requests. If one runs longer than two seconds it is shown as a job with no Pause and no Stop (kind `probe`).

### D. Live sizes (plan §4)

- `backend/mediamaster/sizes.py`: the only writer of `size_total`. Functions: `add(path, size)`, `remove(path, size)`, `move(src, dst, size)`, `quarantine_add(size)`, `quarantine_remove(size)`, `reconcile(root, walk)`, `snapshot()`. Root lookup by longest matching `library_root.path`, cached and refreshed when roots change.
- Every writer of a media file calls the right function in the same transaction as its journal row: sort and undo (`organize/apply.py`), duplicates removal and quarantine (`duplicates/executor.py`), compress swap and purge (`compress/swap.py`), the scan (new and missing files, `pipeline/scan.py`). The scan calls `reconcile(root, walk)` with what its walk saw, and records any difference it found (log line and a counter in the job's `result`).
- `library` and `all` totals are sums of `folder` rows, recomputed in the same transaction.
- Quarantine total: `quarantine_add` on quarantine rows, `quarantine_remove` on restore and purge rows; the journal says what is in quarantine.
- `checked_at` is set when a scan of the folder completes; null means "Not checked yet".
- `GET /sizes` → the snapshot (`{scope, key, files, bytes, other_files, other_bytes, checked_at}` for each row, plus the library and all totals).

### E. Events (plan §3.7)

- `events.py`: every published event gets `seq` (a process-wide counter) and `epoch` (a random id per process start). Subscriber queue size 1,000. On overflow the subscriber is flagged; the stream then yields `event: resync` with the current `seq` instead of dropping events silently. Existing event names stay.
- New events: `job` (the job object; state changes at once, progress at most once a second per job) and `sizes` (changed scopes).
- The stream's heartbeat stays. No new polling anywhere.

## Tests (write them first, watch them fail)

Files and what they prove. Test names are yours; the check script runs the files.

- `tests/p10_fixtures.py` (new): builds fixture trees in `tmp_path` (library folders with small generated video files of set sizes, sidecars, a quarantine folder, a journal). Byte-identical files from a seed. Linux only; skip with a reason elsewhere.
- `tests/test_p10_activity.py`: (a) one fixture job per kind runs, and over the whole `job` event sequence: `counting` before any percentage; `done_items` and `done_bytes` never decrease; the final values equal the totals; the total bytes equal the sum of the sizes of the items on disk. (b) Pause and Stop per writer kind, with the tree and the journal snapshotted before and after: no partial file; nothing outside the plan touched; the done work is in the journal and revertible. (c) Pause takes effect within the plan's time (2 s readers, 5 s writers). (d) Reload and restart at each state give the same snapshot; a job killed mid-step is settled by recovery, and a second run works. (e) Queue order; two writers on one root never overlap; a job over two roots takes both in id order. (f) Stop on a queued job removes it. (g) Stop asks when work would be thrown away: `409 needs_confirm`, and with `confirm: true` it proceeds. (h) Preview mode and tokens unchanged: a sort with preview on still needs Apply. (i) The pre-existing tests of `/plans/apply`, history revert, duplicates and compress scan pass with `?wait=true`.
- `tests/test_p10_events.py`: `seq` increases; a stream whose queue overflows gets `resync`; a reconnect after a missed event is noticed (epoch or gap) and `GET /activity` repairs the picture; no event is silently dropped without `resync`.
- `tests/test_p10_sizes.py`: after a scripted series (sort, rename by os, folder rename, quarantine, restore, compress swap, duplicate removal, quarantine cleanup, a scan that finds new and missing files), each folder total and the quarantine total equal a fresh walk of the fixture tree, to the byte. A change made behind the app's back is wrong until the next scan and right after it. Reading sizes lists no directory (monkeypatch `os.scandir` to fail). A grep-style test: only `sizes.py` writes `size_total`.
- `tests/test_p10_footprint.py`: idle thread count and RSS before and after a job return to the idle values within 2 s; no timer is registered while idle.
- Migration: `0012` upgrades and downgrades on a database that has jobs, routing folders and history.

## Check lines (`tools/check_phase10.sh`)

Replace the `part 2` SKIP line with a function `part2` that prints one line per item: `PASS  part 2: <item>` / `FAIL  part 2: <item>` (first lines of its log) / `SKIP  part 2: <reason>`. Items:

1. activity: accuracy sequence per kind (`uv run pytest tests/test_p10_activity.py -k accuracy -q`)
2. activity: Pause and Stop per writer kind (`-k pause_stop`)
3. activity: pause timing (`-k timing`)
4. activity: reload and restart (`-k restart`)
5. activity: queue order and writer exclusion (`-k queue`)
6. activity: stop asks, preview mode, tokens (`-k stop_asks or preview`)
7. activity: earlier endpoints keep their tests (`-k wait`)
8. events: seq, epoch, resync (`tests/test_p10_events.py`)
9. sizes: scripted series equals a fresh walk (`tests/test_p10_sizes.py -k series`)
10. sizes: reads list no directory and only sizes.py writes (`-k reads or only_writer`)
11. footprint: idle threads and memory (`tests/test_p10_footprint.py`)
12. migration 0012 upgrade and downgrade
13. `tests/test_single_deleter.py` still passes

Each item's command has a timeout that keeps the part under 180 s on 2 CPUs. Split the pytest calls so no single one is long; if a file is slow, mark its slowest test with a marker and run the rest in this part.

## Rules that apply (`FILE_MANAGER_PROMPT.md` §11, SPEC §13)

- Never overwrite: `rename_noreplace` for every rename, quarantine move and restore.
- The single deleter stays the only code that removes a media file. Discarding a partial file after Stop goes through the executor's entry points.
- Journal before every write, with the file's identity where the row moves a file (Part 3 adds the identity columns; in this part record `size`, `mtime` and `dst` as now).
- Preview mode is on by default and is not weakened. Pause, Resume and Stop change no media file beyond discarding the app's own partial output, so they need no preview.
- Every planner checks locks when it plans and when it runs. Locks are Part 3; in this part leave a hook `is_locked(path)` that returns False, and do not add a lock table.
- Phase 9's verification gate is not relaxed, bypassed or made optional by anything here, including Pause, Stop and restart recovery.
- Generated fixtures only, in `tmp_path` on a Linux filesystem. Never real media, never the mapped media drives.
- No new dependencies. Stay inside the footprint budget (SPEC §3.1). Lists stay paginated. No library is walked to answer a request.
- Do not push. Commit locally in logical steps: migration and models; the registry and runner; each converted kind (with its test first); sizes; events; check lines and docs notes.

## Record in `session-notes.md`

- Decisions: the commit list; the per-kind choices that differ from the plan, with why; the requests converted and their `?wait=true` shape.
- Deviations from SPEC: anything that departs from SPEC §3.1 or §13.
- Open questions: anything the plan left open that you had to decide.
- Do not edit the Phase log rows.

## Report (under 200 words)

The commit hashes; the pytest counts for each file; the check lines and their results; anything unverified (Windows pause, real kill, 50,000 files); what Part 3 needs to know (the runner API, `sizes` functions, the hook `is_locked`).
