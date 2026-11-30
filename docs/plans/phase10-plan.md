# Phase 10 plan: file manager, activity model, restore that follows the file, backup of the organization

Status: Part 1 of 6 (plan, UI_SPEC v4 draft, implementation prompts). No code changed in this part. Revised by the fix pass after the independent review (`docs/audits/2026-11-29-phase10-plan-review.md`) and by the second fix pass (`docs/audits/2026-11-29-phase10-plan-review-2.md`); each finding's response is in `docs/plans/phase10-plan-review-response.md`.
Written 2026-11-29 by the Part 1 run (Haiku 5.5, per the 18:30Z model rule in `session-notes.md`). Inputs: `FILE_MANAGER_PROMPT.md` (all of it, including §2's choices and §14's conflicts), `SPEC.md` 0.7, `UI_SPEC.md` v3, `docs/plans/phase9-plan.md`, and the code at `da53364`, read for every name the plan uses. Results of this plan are recorded as SPEC 0.8 and UI_SPEC v4.

Where this plan and FILE_MANAGER_PROMPT.md differ, this plan says so in §12 (ambiguities). Where the prompt's words are plain, the plan follows them without repeating them.

## 0. How to use this plan

- §2 lists the choices C2 to C9 and what was built by default. No answer from Jalon exists in `session-notes.md` after 18:24Z, so every default stands and waits for him.
- §3 is the activity model and the per-kind table. Part 2 builds it.
- §4 is live sizes. Part 2 builds it.
- §5 is restore that follows the file. Parts 3 and 4 build it (identity in Part 3, the follow and the restore in Part 4).
- §6 is the organization backup. Part 4 builds it.
- §7 is folders (§8.1 of the prompt). Part 3 builds it.
- §8 is the file manager back end: locks, rename, delete, quarantine, selection, list API, compress facts, download, source links. Part 3 builds it.
- §9 is the three screens. Part 5 builds them to UI_SPEC v4 (the draft written with this plan).
- §10 is the migration chain and the tests. §11 is what each implementation prompt must check. §12 is the ambiguities, each with the safer choice taken. §13 is what stays unverified.

Names used in this plan are the ones the prompts use. Do not rename them in a later part without changing the plan and the prompt that names them.

## 1. The code as found, and what it means for the plan

Checked at `da53364` on 2026-11-29. Each line is a fact the plan depends on.

- **Migrations** end at `0011_compress_quality.py`. The next free numbers are `0012`, `0013`, `0014`. Part 2 takes `0012`, Part 3 `0013`, Part 4 `0014`.
- **Database** is SQLite (`backend/mediamaster/db.py`, WAL). Column widths are not enforced by SQLite, but the plan keeps the stated widths honest: `journal_op.op` is `String(10)`, `change_set.kind` is `String(12)`, and `job.kind` `String(16)` is too narrow for `duplicates_remove` (17 characters), so Part 2 widens it to 24, and `job.status` to 12.
- **The `job` table** (`models.Job`) has kind, status, detail, created_at, finished_at, and nothing writes to it. Part 2 extends it rather than adding a second table.
- **Events** (`backend/mediamaster/events.py`): one bus, `asyncio.Queue(100)` per subscriber, and `put_nowait` in a `try` that drops silently on full. No sequence number. Nothing replays after a reconnect. Part 2 adds a `seq` and an `epoch` to every event, turns an overflow into a `resync` event, and adds a snapshot endpoint.
- **Journal** (`JournalOp`): `media_file_id`, `op`, `src`, `dst`, `size`, `mtime`, `status`, `error`, `undone_at`, `hash` (set only on quarantine, delete, restore and compress rows), `undoes`, `unit`. `media_file.dev`, `inode`, `size`, `mtime` and a nullable `fingerprint` exist. Nothing reads `dev` or `inode` to recognise a file.
- **Revert** (`history.guard`, `blockers`, `touched`, `chain_of`; `organize/apply.py` `_inverse`, `plan_revert`, `revert_ops`, `_REVIVED`): as the prompt's §3 says. These are the code paths §9.1 replaces. Each is named there so the Phase 8 and Phase 9 tests that cover them can be found.
- **Compress** has its own tables (`compress_jobs`, `compress_candidates`, keyed by `path`). Images are candidates, not `media_file` rows, so the Files list reaches them through their path (§8.7).
- **Routes** that will become jobs (§3.9 lists them with their new behaviour): `POST /plans/apply`, `POST /history/{id}/revert`, `POST /history/ops/{op}/revert`, `POST /files/{id}/undo`, `POST /journal/{op}/undo`, `POST /duplicates/scan`, `POST /duplicates/execute`, `POST /quarantine/cleanup`, `POST /compress/scan`, `POST /compress/test`, `POST /compress/jobs`, `POST /compress/pause|resume|cancel`, `POST /compress/purge`, `POST /nfo/run`, `POST /speech/model`, `POST /speech/run`, `POST /libraries/{id}/scan`, `POST /watch-rules/{id}/scan`, `POST /local/datasets/refresh`. Two list endpoints exist for the file views: `GET /browse/files` and `GET /browse/folder` (plus `GET /browse/groups` for status views). `GET /files/{id}` is the single-file read.
- **Where the code is** (review, Minor): `plan_revert` and `revert_ops` are in `organize/apply.py`; the tidy planner is in `organize/plan.py`; `/nfo/run` and `/speech/*` are in `api/extras_routes.py`; `/quarantine/cleanup` is in `api/history_routes.py`; `hash` can be a whole-file hash on rows backfilled from the deletion audit (`duplicates/executor.py:502-505`), so a fingerprint is read from `hash` only through the `full_hash_ok` path. The category name in the code is `movie`, not `movies`.
- **Libraries**: `GET /libraries` and `PUT /libraries` hold one path per category plus one New files path. `organize/routing.py` `is_main` and `organize/views.py` `folder_counts` use "lowest id per category is the main folder", which Part 3 replaces (§7).
- **Frontend** pages: `Browse.tsx`, `Compress.tsx`, `History.tsx`, `Settings.tsx`, `Setup.tsx`, `Login.tsx`. Components include `CompressCard.tsx`, `FoldersCard.tsx`, `SettingsCards.tsx`, `PreviewPane.tsx`, `VirtualList.tsx`, `DuplicatesBar.tsx`, `DuplicateCompare.tsx`, `PreviewSwitch.tsx`. Part 5 keeps the shared dialogs and the virtual list and reshapes the rest.

## 2. Choices C2 to C9: what was built by default

No Open-question answer from Jalon on C2 to C9 exists in `session-notes.md` after 2026-11-29T18:24Z (searched for C2 to C9 and for every Decision and Open-question line after 18:24Z). Every default below stands and is recorded as waiting for him in `session-notes.md`. Each default is written in one place in this plan (the section named), so that flipping it edits that place only.

| # | Default built | Where it is written | Other reading |
| --- | --- | --- | --- |
| C2 | "How many recent changes you can undo" still decides which changes can be reverted (the latest N of the kinds sort, sort_auto, duplicates, undo, plus the new kinds rename, remove, import, restore). A later move, rename or re-sort does not block one inside that limit. Quarantined files stay restorable while they are there | §5.5 (window), §8.4 (quarantine) | Any recorded change restorable while its record is kept (180 days) |
| C3 | A restore to an earlier place goes straight from where the file is now to that place, as one new change. Its newer steps for that file become `superseded`. Other files of those changes are not touched. Reverting the restore reactivates them | §5.5 | Keep "revert it first, or revert both, newest first" |
| C4 | "Rename" (F2, one item) and "Rename to the naming pattern" (several files or a folder, with a preview) | §8.2 | Only the one-item rename |
| C5 | The six actions live in the menu only. The pane and the list header have one "Actions" button that opens the same menu. Each row has "More actions" | §9.4 | Keep the main action as a visible button |
| C6 | The activity bar, opened, lists queued jobs and recently finished ones. Each waiting or running job has Pause, Resume and Stop (Stop on a waiting job removes it from the queue). Nothing there starts work | §3.6, §9.3 | The current job only, with no list |
| C7 | The sub-header shows TV, Movies, Anime, then New files when a New files folder is set, then Quarantine | §9.2 | Only the four named |
| C8 | An import also puts back the rules in the backup (naming pattern and preset; routing rules; the library flags of §7; Files filters and column order; locks). The preview shows each differing rule as its own section, ticked. Unticked, a changed naming pattern is reported as "the next tidy may rename the files again" | §6.7 | Files only |
| C9 | The backup keeps the rules that decide where files go or are left alone: routing-rule conditions, the library folders' flags (`organize_in_place`, `deletions_allowed`, `new_titles`), locks; and the Files filters and column order in use. Folder paths are never changed by an import | §6.2, §6.7 | Only one of the two |

Three readings carried over from the 17:56Z revision, also his to change. Each stays as the prompt says: "sort" covers the Sort action and the list order by column (§9.2); clearing quarantine and Purge now are Settings actions (§9.6); Pause on a video encode acts within a few seconds (§3.8, the compress row).

## 3. The activity model (prompt §6.1; Part 2)

### 3.1 Entities

**`job`** (extended by `0012`). One row per unit of work, whoever started it.

| Column | Type | Meaning |
| --- | --- | --- |
| `id` | int | |
| `kind` | String(24) | one of the kinds of §3.8 (`scan`, `identify`, `sort`, `sort_auto`, `duplicates_scan`, `duplicates_remove`, `quarantine_clear`, `compress_scan`, `compress_test`, `compress_video`, `optimize_images`, `nfo`, `speech`, `speech_model`, `dataset_refresh`, `revert`, `undo`, `restore`, `rename`, `rename_pattern`, `delete`, `backup_export`, `backup_plan`, `backup_import`, `maintenance`, `quarantine_clear` with `who = nightly` for the nightly clearing, `probe`; a sort by copy is `sort` with the copy strategy, not a kind of its own; the registry (`activity/kinds.py`) holds this whole list in Part 2, and Parts 3 and 4 add no kind) |
| `status` | String(12) | `queued`, `counting`, `running`, `pausing`, `paused`, `stopping`, `done`, `stopped`, `failed` |
| `title` | Text | the words the bar shows, e.g. "Sorting 120 files into TV" |
| `who` | String(12) | `you`, `automatic`, `nightly` |
| `phase` | String(24) | the named step now (`moving`, `encoding`, `checking`, `swapping`, `removing folders`, `saving`, `counting`, `walking`) |
| `params` | Text (JSON) | what the job acts on: the selection, its mode, its inputs (rules, folder map, choices for an import), the encoder pid while one runs. The preview token is not stored: it is the hash of the plan (`history.token_of`, `history.py:94-115`), recomputed and checked once when the job starts (§6.8) |
| `result` | Text (JSON) | done, refused and failed counts and reasons; the change it wrote |
| `reason` | Text | the server's words when the app paused or stopped it, e.g. "The app restarted. Resume continues." |
| `lock_keys` | in `params` (no column) | the writer locks the job holds: `lr:<library_root id>` for a library folder and `wr:<WatchRule id>` for a New files folder (§4's keys). A job that changes files under several keys lists all of them, sorted (§3.4) |
| `current_path` | Text | the file it is on now |
| `total_items`, `done_items` | int | counts from `job_item` (or the open-ended walk for scans) |
| `total_bytes`, `done_bytes`, `pos_bytes` | int | bytes; `pos_bytes` is the position inside the current file |
| `total_known` | bool | false while the job is `counting` |
| `seen_items` | int | for open-ended work (a scan walk) |
| `rate_bps`, `eta_seconds` | float / int, nullable | only when a rate is really known (§3.3) |
| `change_batch` | String(32), nullable | the History change it wrote |
| `queue_pos` | int, nullable | position among waiting jobs |
| `can_pause`, `can_stop` | bool | computed by the registry and stored so a restart reads the same answer |
| `seq` | int | the event sequence number of its last published state |
| `created_at`, `started_at`, `updated_at`, `finished_at` | datetime | |

Existing columns `id`, `detail` and `created_at` / `finished_at` stay. `detail` is kept for compatibility and set to `title`.

**`job_item`** (new, `0012`). One row per unit of a plan the job runs: a file to move, a file to encode, a folder to remove, an image to optimize, a file to delete, a rule to put back. Totals and the bar's file and byte counts come from these rows, so they are exact numbers taken from the plan (§3.3).

| Column | Type | Meaning |
| --- | --- | --- |
| `id` | int | |
| `job_id` | FK job, cascade | |
| `seq` | int | order in the plan; `(job_id, seq)` unique |
| `media_file_id` | int, nullable | |
| `path` | Text | the path the plan was built for |
| `size` | int | bytes the item will process (0 when unknown) |
| `state` | String(12) | `pending`, `running`, `done`, `refused`, `failed`, `skipped`, `stopped` (left untouched by a Stop) |
| `reason` | Text, nullable | the words for `refused`, `failed`, `skipped` |
| `outcome` | String(24), nullable | the import outcome of §6.7 (one of its 13 outcome words, as a key: `already`, `move`, `match`, `not_found`, `in_quarantine`, `ambiguous`, `refused_target`, `refused_locked`, `refused_busy`, `refused_fs`, `not_in_backup`, `unchecked`, `stale`), so `GET /jobs/{id}/items?outcome=` pages the import's lists (I11). Created in `0012`, filled by Part 4 |
| `bytes_done` | int | for a long single item |
| `step_token` | String(64), nullable | a hash of the step as planned (its `src`, identity, `dst` and outcome). Apply rebuilds each step and refuses that item as `stale` when the hash differs (§6.8). Created in `0012`, filled by Part 4 |

A job's processed count is the number of items in a state other than `pending`, `running`, `stopped` (refused and failed count as processed: they are handled). Processed never decreases.

**`size_total`** (new, `0012`): §4.

### 3.2 States and transitions

```
queued ──start──► counting ──(total fixed)──► running ◄──resume── paused
   │                 │                          │  ▲                  ▲
   │                 │                          │  │                  │
 (Stop: removed)     │                    pause─┘  └─(boundary)──pausing
                     ▼                          │
                  stopping ─────────────────────┴──► stopped
                                                  
running ──last item──► done      running ──unrecoverable error──► failed
```

- `counting` means the job has started but its total is not yet known. A scan is open-ended: it never leaves `counting` as such; it reports `seen_items` and has no total. Its state moves to `done` with the walk's final count.
- `pausing` is the short state between Pause and the next safe point. It becomes `paused` at that point. A reader pauses within a second; a writer pauses at its next boundary (§3.4).
- `stopping` is the short state between Stop and the end of the step in progress. It becomes `stopped` with the counts of what was done.
- `done` means every item is processed, or the scan has finished. `100 %` appears only with `done`.
- `paused` carries `reason` in words when the app paused it itself (disk nearly full, preview mode, the run window, a restart).
- A job in `queued` may be stopped: it goes straight to `stopped` and its items are never run.

### 3.3 Accuracy, and the test that proves it

Rules (the prompt's §6.1, made concrete):

1. **No percentage before the total is known.** A job starts `counting` while its plan is built (for sort, rename, delete, backup, duplicates: the `job_item` rows; for a scan: the walk). The bar says "Counting…" with `seen_items` (a walk) or the count of items found so far. The percentage is computed only when `total_known` is true.
2. **Done never decreases.** `done_items` and `done_bytes` only grow. `percent = (done_bytes + pos_bytes) / total_bytes` when `total_bytes > 0`, else `done_items / total_items`. Because `total_*` are fixed when `counting` ends and `done_*` only grow, the percentage cannot go backwards.
3. **Work that appears later is a new job.** A file that arrives during a sort is not added to the running job's total; it waits for the next scan or the next automatic pass.
4. **Named phases with their share.** Steps after the main work have their own share, so the bar does not sit at 99 %. Each kind's phases and shares are in the registry (`activity/kinds.py`). Compress video: encode 90 %, checking the new file 8 %, swap 2 %. Sort and rename: moves 98 %, removing emptied folders 2 %. Export: records 90 %, writing the file 10 %. `done` is the only state at 100 %.
5. **Exact counts.** Files left and bytes left are `total - processed` from `job_item`, not estimates. Time left is shown only when `rate_bps` is known (at least 30 s of samples and at least two processed items), and is worded "about 12 min left".
6. **Sample the whole event sequence in tests.** `tests/test_p10_activity.py` runs one fixture job per kind (`speech_model`, `dataset_refresh` and `probe` are covered by `test_registry_has_every_kind`, which checks each kind's writer or reader, its pause and stop sentences and its phases' shares) and asserts, over every published `job` event: a `counting` state before any percentage; `done_*` non-decreasing; the final `done_*` equal to the totals; and the total bytes equal to the sum of the sizes on disk for the items.

### 3.4 Pause, Stop and the rules for all of them

- **Never a half-moved or half-written file.** A rename is done or not. A copy writes under a temporary name (`.<name>.mm-partial`, as today) and is renamed in when complete and checked; a partial copy is discarded through the executor's entry points. An encode writes its `.part` and swaps only after verifying (Phase 9). An optimized image exists only under its temporary name until complete. The journal row is written before each step, as now.
- **Pause at a boundary, not in the middle of an item, except where an item is long.** A reader (scan, duplicate hashing, compress scan, backup export or plan) checks the flag between files and every 1 MiB of a hash or copy. A writer checks it between items and between 4 MiB chunks of a copy or encode. A compress encode is paused by suspending the encoder process (§3.8). Pause takes effect within 2 s for readers and copies, within 5 s for a sort between items, and within 1 s for a suspended encode on Linux.
- **Stop ends the job at the next boundary.** The step in progress is completed or discarded, whichever is safe and quick. Items not started are left `pending`, then the job marks them `stopped` (never run). What was done stays done, is in History, and can be reverted.
- **Stop asks first** when it throws work away: a copy in progress, an encode in progress with progress above 0 %, an image optimize in progress. The question uses the words of UI_SPEC §10's Cancel question: "Stop now? The file in progress is left as it was, and N waiting files leave the queue. Files that are already done stay done." Pause and Resume never ask.
- **Locks, preview mode and tokens are unchanged.** A job starts only after the preview dialog's Apply where preview mode requires it. Resume is a say-so only where Phase 9 already made it one (the compress queue's `disk_full` and `restart` pauses).
- **Restart.** At start-up the start-up order below runs once, and its last step sets the states: a `queued`, `counting`, `running`, `pausing` or `stopping` job that changes files becomes `paused` with `reason = "The app restarted. Resume continues."`; a reader becomes `stopped` with the same reason; a `speech` detection job (automatic, reads and writes its own rows) continues by itself when its setting is on. A `paused` job stays `paused`; a queued reader is stopped as a reader is. **Start-up order** (stated once here; the other documents repeat these four steps word for word): 1. `activity.end_orphan_encoders()`: SIGKILL each recorded encoder pid whose `/proc/<pid>/cmdline` is ffmpeg and names the job's `part_path`, then wait for it to end; 2. `history.recover_interrupted()`; 3. `compress.service.recover()`; 4. `activity.recover_on_boot()`, which sets the job states above and rebuilds the path claims (below). Nothing else runs before step 4 ends, and `compress.service.recover` never runs while a job's encoder lives. Finished jobs stay listed for 14 days (`job` retention). Unfinished jobs (`queued`, `counting`, `running`, `pausing`, `paused`, `stopping`) are never pruned (`maintenance.prune` at `maintenance.py:47-48` deletes every job not running and older than 14 days today, which would drop a paused writer silently; Part 2 changes it, I14).
- **Several jobs and writer locks.** Writer locks are keyed like sizes: `lr:<library_root id>` and `wr:<WatchRule id>` (New files is a WatchRule, §4), so a sort out of New files and a rename in it are exclusive. One writer at a time per key. A job that changes files under several keys takes all of them in sorted key order, so two such jobs never deadlock; `runner.start()` takes `lock_keys`. A job in `paused` releases its locks and keeps its claims. Resume queues for the locks again, and each pending item re-checks its identity, its target and its lock before it runs (§3.8). Readers: any number, at most one per kind per root (a scan already holds one per rule). A compress encode is a reader; its swap is a writer for the moment it takes (§3.8). **Lock order:** writer locks in sorted key order, then `QUARANTINE_LOCK`. No code asks for a writer lock while holding `QUARANTINE_LOCK`. Waiting jobs are listed in order (`queue_pos`). Stop on a waiting job removes it.
- **Path claims: "in use by a running job" (B2, N-I3).** The runner keeps a registry of claimed paths. Only writer jobs and the compress and optimize queues claim; readers never claim. A writer job claims the paths of its `job_item` rows from the moment it is queued with its plan until it ends. A compress or optimize item claims its `path`, `out_path` and `part_path` from the moment it is queued until its swap ends. `runner.claimed_by(path, asking_job_id)` returns the claim another job holds on `path`, or on any path below `path` when `path` is a folder (so a folder rename or delete over a claimed file is refused). Paths are compared after `realpath`. A job's own claims never refuse that job. Every writer (a rename, move, delete, restore, import, duplicate removal, NFO write, lock change) refuses a claimed path with "In use by a running job: <title>. Wait or stop it." (§5.8). A reader (scan, hash, ffprobe, thumbnail) may read a claimed path. `recover_on_boot()` rebuilds the claims, from the `pending` `job_item` rows of unfinished writer jobs and from the queued and running compress items, before any job resumes. This is the only meaning of "in use" in this plan. The writer lock does not cover it, because an encode holds no writer lock.
- **The compress swap is one locked section (B2).** The writer lock of the file's key is taken, through `runner.writer_lock(keys)` (a context manager), from the signature check (`compress/service.py:783`, `_signature` at `:498-507`) through the last rename of `_swap_locked`. Inside the lock the signature is compared again, against the signature the encode started on (not a fresh stat). A rename or move that targets the file between the first check and the swap waits for the lock, then is refused by the claim. Test: a rename job that targets the encoded file between the check and the swap is refused or waits, and no file changes.
- **The encoder process (I1).** On Linux the encoder is a child of the app. A suspended process does not act on SIGTERM until it is continued, so **Stop sends SIGCONT and then SIGTERM** (and SIGKILL after a few seconds if it does not end). The encoder's pid is recorded in the job's `params` when it starts. The start-up order (above) runs `activity.end_orphan_encoders()` first: if the recorded pid still exists and is an ffmpeg process that names the job's `part_path`, it is sent SIGKILL and waited for, and only then does `compress.service.recover` run (it discards the `.part` through `swap.discard_part`, below). Test: kill the app with the encoder suspended; restart; no ffmpeg of the job is left and `recover` runs after it has gone. **Pause cannot reach the verification ffmpeg:** Pause and the change to `checking` happen under one lock, and SIGSTOP is sent only to the encoder pid recorded for this file's encode, never to `_procs[...]` (which the gate's check also registers in, `service.py:710`). **Paused time is not counted:** it is subtracted from the encode's `elapsed` (`service.py:862`) and from the sample test's `wall` (`service.py:986`), so fps, ETA and the speed estimate are right after a pause. **Shutdown leaves no stopped process:** `service.stop` (`:234`) sends SIGCONT before SIGTERM, as Stop does, and SIGKILL after a few seconds.
- **Pause during the check (I1).** The verification ffmpeg of the gate (`compress/quality.py:212`) has a wall-clock limit (600 s plus 4 times the duration) that keeps running while the process is stopped. So during `checking` Pause is not offered; the bar says "Checking the new file. Pause is available after the check (about N min)". Pausing before the check starts, and Resume, are unaffected. A verdict is never made by a timeout that Pause caused. Test (N-M2): a Pause requested in `checking` returns 409 with the words, and the verdict equals the verdict of an unpaused run (the gate's limit is not patched).
- **Temporary files and the single deleter (I6).** A copy writes `.<name>.mm-partial` (`organize/apply.py:158`, as today). The copy is a chunked loop of 4 MiB writes that checks the pause flag between chunks; it keeps `shutil.copy2`'s modification time and mode. The `copy` journal row is written before the copy begins, so a restart knows the partial and discards it through `executor.discard_partial`. A compress `.part` is removed only through `swap.discard_part` (N-B2): under `QUARANTINE_LOCK`, and only while `part_removable` holds, exactly as `service._discard_part` does today, at Stop and at recovery. After an unclear swap the `.part` can be the only copy (`swap.py:567-578`), so when `discard_part` returns False the `.part` stays and is logged. `discard_partial` is not used for it, and keeps its current `.<name>.mm-partial` check, unchanged. Every other temporary file of the app (compress samples, exports and downloads under `<data>/.mediamaster-tmp/`, speech and dataset downloads) is removed only through `executor.discard_app_file(path, base, suffixes)`, which checks that the path is under its base folder and that its name is one of the app's own temporary names. No second unlink is added: `tests/test_single_deleter.py` stays as it is.

### 3.5 Concurrency and the thread budget

- Worker threads stay as they are today (a thread per scan, one video thread for compress, the image pool of 2, the speech thread). The activity runner adds no idle thread. A writer waiting for a lock key waits on a `threading.Condition`, not a poll.
- The processor (`organize/processor.py`) remains one coalesced asyncio task. Its pass becomes two jobs: `identify` (reader) and `sort_auto` (writer), each reporting through the runner.
- A request that answers synchronously today waits for its job, as now (§3.9); a request that answers at once keeps answering at once. A job runs on the thread that already does that work today (the scan thread, the video thread, the image pool, the speech thread) or, for work that has none today, on one thread the runner starts for that job; that thread ends with the job. `?wait=true` makes any request wait for the job's end (§3.9).

### 3.6 API

All under `/activity` and `/jobs`. JSON; every job object has the fields of §3.1 that the UI shows.

- `GET /activity` → `{epoch, seq, current: Job | null, queued: Job[], running: Job[], finished_recent: Job[], sizes: {...snapshot of §4}}`. The single snapshot the UI reads on connect, on reconnect and on `resync`.
- `GET /jobs?status=&kind=&limit=&offset=` → paged jobs, newest first.
- `GET /jobs/{id}` → one job with its counts.
- `GET /jobs/{id}/items?state=&outcome=&offset=&limit=` → paged `job_item` rows (the job's file list; "N refused" links here).
- `POST /jobs/{id}/pause` → 202 `{job}` (state `pausing` or `paused`); 409 `{detail: words}` when the kind cannot pause (the words from the registry).
- `POST /jobs/{id}/resume` → 202 `{job}`; 409 when not paused.
- `POST /jobs/{id}/stop` body `{confirm: bool}` → 202 `{job}`; when the stop throws work away and `confirm` is false, 409 `{detail: "needs_confirm", question: words}`.

The bar's main controls act on the current job (the first running one, else the first paused one). The bar's open list controls act on each job by id.

### 3.7 Events and the stream (prompt §6.2)

- Every event published by `events.py` gets two fields: `seq` (a process-wide integer, increasing) and `epoch` (a random id made at process start). A client that sees a different `epoch`, or a `seq` that does not follow the one before, knows it missed something.
- A subscriber's queue is 1,000 events. When it is full the subscriber is flagged and the stream sends `event: resync` with the current `seq` instead of dropping events silently. The client then refetches its snapshots (`GET /activity` and the list queries it shows).
- A new event `job` carries the full job object (≤ 1 KiB). Progress is sent at most once a second per job; state changes are sent at once.
- A new event `sizes` carries the changed scopes of §4: `{scope, key, files, bytes, other_files, other_bytes, checked_at}`.
- The existing events (`files`, `scan`, `duplicates`, `history`, `settings`, `sources`, `speech`, `compress`) stay, with `seq` and `epoch`, and are kept for compatibility. The UI reads `job` and `sizes` for progress and totals.
- The client keeps one `EventSource` per tab. On connect, reconnect, `resync` or an epoch change it fetches `GET /activity`. There is no polling anywhere.
- The live region for the bar repeats progress at most every 10 seconds (UI_SPEC v4 §2).

### 3.8 The per-kind table

Read with §3.4. "Writer" changes files; "reader" only reads them or writes database rows. Every entry is decided here; tests in §11 prove them. "Restart" is the rule of §3.4 applied.

| Kind | Writer or reader | Pause does, and how fast | Stop does | Left on disk and in the database after Stop | At restart | Where its totals come from | May run beside |
| --- | --- | --- | --- | --- | --- | --- | --- |
| scan (library folder, New files, a folder, `POST /libraries/{id}/scan`, `POST /watch-rules/{id}/scan`, the timer) | reader (database rows only) | between files; within 2 s | stops at the next file; folders the walk did not finish are marked "partly checked", their totals are not corrected | rows for the files seen so far, nothing else | `stopped` ("The app restarted") | `seen_items` while walking (open-ended, no percentage); the final count is the walk's | other roots, reads, compress scan |
| identify (processor, identify half) | reader | between files; within 2 s | between files; unprocessed files stay pending | identification results for the files done | `stopped`; the next automatic pass picks them up | `job_item` of the files pending at start | other roots |
| sort (Sort, Sort all, Sort this file, `POST /plans/apply`) and sort_auto | writer (per root) | the current move finishes (a rename is atomic and takes milliseconds); the next item waits; within 5 s | the current move finishes; pending items are `stopped` | done moves stay, each a History row; pending files untouched | `paused` ("The app restarted. Resume continues."); Resume re-checks each pending item: its identity at `src`, its free target, its lock. The whole-plan token was checked once, at job start (§6.8 for the token rule) | `job_item` rows, fixed at the start | readers; writers on other roots |
| sort by copy, hard link or symlink (the `sort` kind with the copy strategy) | writer | a copy pauses between 4 MiB chunks; within 2 s; the temporary `.<name>.mm-partial` stays until resume | the copy in progress is discarded through `discard_partial` (asks first, §3.4) | nothing of the copy; the original untouched | as sort; a restart discards a partial named by its journaled `copy` row | `job_item` size | as sort |
| undo, revert, restore (history and file undo; `POST /history/{id}/revert`, `POST /history/ops/{op}/revert`, `POST /files/{id}/undo`, `POST /journal/{op}/undo`) | writer | between steps; within 5 s | the step in progress completes; the rest is `stopped` | the change is `partial`; the done steps are in History and revertible | `paused` | the change's file steps, fixed when planned | readers; writers on other roots |
| rename, rename_pattern (menu, §8.2) | writer | between files | between files | as above | `paused` | `job_item` | readers |
| delete (move to quarantine, §8.3) | writer | between files | between files; each file moved is journaled before its move | moved files in quarantine, journaled; the rest untouched | `paused` | `job_item` | readers |
| duplicates_scan (`POST /duplicates/scan`, `ScanTimer`) | reader | between files and every 1 MiB while hashing; within 2 s | stops; groups already found are kept | duplicate groups found so far | `stopped` | `job_item` count from the size pass (known before any full hash) | readers |
| duplicates_remove (`POST /duplicates/execute`) | writer | between removals | between removals; a removal in progress completes | removed copies in quarantine, journaled | `paused` | `job_item` | readers |
| quarantine_clear (`POST /quarantine/cleanup`, `POST /compress/purge`, and the nightly clearing) | writer (deletes through the single deleter) | between files | between files | files already deleted are gone, journaled; the rest stay in quarantine | `paused` | the quarantine rows due, fixed at start. `POST /compress/purge` re-checks each file's replacement at run time (`compress/swap.py:765`, `recheck=`), not at start, and so does every item | readers |
| compress_scan (`POST /compress/scan`) | reader (rows in `compress_candidates`) | between files; within 2 s | stops; candidates found so far are kept | candidate rows so far | `stopped` | open-ended (`seen_items`) | readers, other roots |
| compress_test (`POST /compress/test`) | reader (encodes samples into a temporary folder) | the sample encode pauses by suspending ffmpeg, as compress_video does; within 1 s; Pause is not offered during the check of a sample (§3.4) | SIGCONT, then SIGTERM to ffmpeg; samples removed through `executor.discard_app_file` | nothing kept | `stopped` | `job_item` (up to 20 files) | readers |
| compress_video (`POST /compress/jobs`, the queue) | reader during the encode (its paths are claimed, §3.4); writer for the swap (the writer lock of its key is held through the swap, §3.4) | **suspends the recorded encoder of this file** (POSIX: `SIGSTOP` to that pid only, never to the verification ffmpeg; `SIGCONT` on Resume); within 1 s; the `.part` stays; disk space not freed. Not offered during `checking` (§3.4). On Windows (native checks only) there is no suspend: Pause waits for the current file and the bar says so ("Pausing after this file, which can take up to an hour"). Flagged as a deviation in §13 | asks first if the encode is above 0 %; sends SIGCONT, then SIGTERM, to ffmpeg; the `.part` is discarded through `swap.discard_part` (§3.4); queued jobs become `cancelled` and their candidates return to Ready | the original untouched (Phase 9's rule); no swap | `paused` with reason `restart` in every mode (a recorded change: Phase 9 paused at restart only in preview mode, `compress/service.py:207-212`); the encoder recorded in `params` is ended first (§3.4); then `recover` discards the `.part` through `swap.discard_part` | one activity job per queue run, with `job_item` per file fixed when that job starts; files added to a running queue go to a new job queued behind it (§3.3 rule 3); the encoder's pid is kept in the `params` of the running job | readers; a writer on the same root waits for the swap only |
| optimize_images (image queue) | writer per image (temporary name, then swap) | between images | between images; an image in progress asks first | optimized images done; the rest untouched | `paused` | `job_item` | readers |
| nfo (`POST /nfo/run`) | writer (sidecar files) | between files | between files | files written so far | `paused` | `job_item` | readers |
| speech (`POST /speech/run`, automatic detection) | reader (rows only) | between files; within 2 s | stops | rows so far | continues by itself when the setting is on (automatic, §3.4) | open-ended pending count | everything |
| speech_model (`POST /speech/model`), dataset_refresh (`POST /local/datasets/refresh`) | reader (downloads to a temporary name) | **no pause**: the Pause control is not offered | stops between chunks; the temporary file is removed through `executor.discard_app_file` | nothing kept | `stopped` | bytes of the download when known; otherwise "Downloading…" with the bytes so far | everything |
| backup_export (`POST /backup/export`) | reader (writes the backup to a temporary file, then offers it) | between records; within 2 s | stops; the temporary file is removed through `executor.discard_app_file` | nothing | `stopped` | `job_item`: the file count from the database, fixed before the job starts | readers |
| backup_plan (`POST /backup/import`) | reader (no file changes) | between records | stops; the plan is discarded | nothing | `stopped` | records in the backup (header count, checked) | readers |
| backup_import (`POST /backup/import/apply`) | writer (per root) | between files; rules are written first as one step | between files; a rule being written completes | files placed so far, each in History; the rest untouched; the import change is `partial` | `paused` | `job_item`: one per file plus one per rule that differs | readers |
| maintenance (nightly, about 03:30: prunes old journal, change and finished job rows; no file) | writer (database rows only) | **not pausable**; it is quick | not offered | | runs at its next time | its own counts | everything |
| the nightly clearing of due quarantine | the `quarantine_clear` kind with `who = nightly`, not a separate kind | between files | between files | as quarantine_clear | `paused` | the rows due at start | readers |
| probe (encoder probe, thumbnails, stills, media-server refresh, webhook) | reader, short | not offered: each finishes in a few seconds | not offered | | not a job while short; if one runs longer than 2 s it is shown as a job with no Pause or Stop | none | everything |

The registry (`activity/kinds.py`) holds for each kind: the title pattern, the phases and their shares, `writer` or `reader`, whether Pause and Stop are offered, the pause and stop sentences the bar shows (from this table, in plain words), the restart policy, and whether a Stop asks.

### 3.9 Bringing existing work under the model

**Compatibility (I10), until Part 5.** Parts 2 to 4 keep every route's default answer exactly. A route that answers synchronously today waits for its job and returns its old response fields with `job` added (the `wait` shape of each route is kept: `organize_routes.py:213` and `pipeline_routes.py:249` differ, and each keeps its own). A route that answers 202 or `started` today (`POST /compress/scan`, `POST /compress/test`, `POST /compress/jobs`, `POST /libraries/{id}/scan`, `POST /watch-rules/{id}/scan`) still answers at once, with `job` added. A request sent with `?async=true` answers 202 `{job}` at once on any route. `?wait=true` waits for the job's end on any route, with the route's own wait shape. Any wait, default or `?wait=true`, returns when the job is terminal, `paused`, or `queued` behind a paused job, and the answer carries the job's state in `job`, so no request hangs behind a paused writer or a self-pause. Part 5 makes `async` the default for the routes that wait today and changes their callers in the same part. Part 6 updates the test helpers and tools that read `GET`/`PUT /libraries`. Until then `GET`/`PUT /libraries` keep their old fields (`folders` as today) alongside the new lists of §7.

Requests that now answer at once with a job (202, `{job}`) once `async` is the default (Part 5), with `?wait=true` to wait for the end (§3.5):

| Request | Job kind | Notes |
| --- | --- | --- |
| `POST /plans/apply` | sort | the preview step stays a request that changes nothing |
| `POST /history/{id}/revert`, `POST /history/ops/{op}/revert`, `POST /files/{id}/undo`, `POST /journal/{op}/undo` | revert, undo | |
| `POST /duplicates/scan` | duplicates_scan | |
| `POST /duplicates/execute` | duplicates_remove | `POST /duplicates/approve` stays a request (it only records approvals) |
| `POST /quarantine/cleanup` | quarantine_clear | |
| `POST /compress/scan`, `POST /compress/test`, `POST /compress/jobs` | compress_scan, compress_test, compress_video | the queue keeps its behaviour and self-pauses |
| `POST /compress/pause`, `/resume`, `/cancel` | act on the compress job | kept for compatibility; they call the job API |
| `POST /compress/purge` | quarantine_clear | |
| `POST /nfo/run` | nfo | |
| `POST /speech/model`, `POST /speech/run` | speech_model, speech | |
| `POST /libraries/{id}/scan`, `POST /watch-rules/{id}/scan`, the timer | scan | |
| `POST /local/datasets/refresh` | dataset_refresh | |
| `POST /backup/export`, `POST /backup/import`, `POST /backup/import/apply` | backup_export, backup_plan, backup_import | §6.9 |
| `POST /items/*` (new; Part 3, except `POST /items/restore`, Part 4) | rename, rename_pattern, delete, restore, sort, scan, duplicates, compress, optimize | §8.5, §11.1 |

`?wait=true`: the request waits for the job and returns the old response fields at the top level plus `job`. Tests that read results from responses (Phase 8, 9 and the scan test) call with `?wait=true` and keep their assertions. Any test that must change is listed in `session-notes.md` with its old and new call.

Automatic and nightly work appears in the bar with `who` set to `automatic` or `nightly`, and never shows as something the user started.

### 3.10 Footprint (SPEC §3.1)

No timer and no poll while idle: the runner sleeps on conditions. Progress events at most once a second per job. No idle thread beyond the ones that exist today; a job's own thread (§3.5) ends with the job. A test records the thread count and the RSS while idle before and after a job, and asserts they are back to the idle values within 2 s of the job's end.

## 4. Live folder sizes (prompt §6.3; Part 2)

**What is counted.** For each library folder (each `library_root` row, New files included), for each library (all Movies folders together, and so on), for Quarantine, and for everything together: `files` and `bytes` of the media files mediaMaster tracks (every `media_file` row not `gone_at`, sidecars included, because a file browser counts them), plus `other_files` and `other_bytes`: every other regular file under the folder found by the last scan (the scan already stats each file). The UI shows "and 214 other files, 1.2 GB" when `other_files > 0`.

Quarantine is not part of a media folder's figure. Its figure is the count and size of every file the journal says is in quarantine.

**Where the totals are kept.** Table `size_total` (`0012`):

| Column | Meaning |
| --- | --- |
| `scope` String(12) | `folder`, `library`, `quarantine`, `all` |
| `key` String(64) | `folder` → `lr:<library_root id>` for a library folder, or `wr:<WatchRule id>` for a New files folder (New files is a `WatchRule`, `api/organize_routes.py:100`, not a `library_root`; I9); `library` → the category name (`movie`, `tv`, `anime`, `new`); `quarantine` and `all` → `''` |
| `files`, `bytes` | the tracked files and their bytes, kept as a running total |
| `other_files`, `other_bytes` | files the last scan saw that are not tracked, set by reconciliation |
| `checked_at` | when the folder was last checked against the disk (scan completed); null = not checked yet |
| `updated_at` | |

Primary key `(scope, key)`. `library` and `all` are sums of `folder` rows, recomputed in the same transaction as any folder change (a small query on at most a few dozen rows).

**Which code changes them.** One module, `backend/mediamaster/sizes.py`, is the only writer of `size_total`:

- `sizes.add(path, size)` and `sizes.remove(path, size)`: used when a media file appears or leaves a root (scan of a new file, removal, quarantine, delete). The root is found by the longest matching `library_root.path` (cached; roots change rarely).
- `sizes.move(src, dst, size)`: a move within roots (sort, rename, folder rename below, restore, compress swap, import); updates the two folders in one transaction, or the root's own total when both are in the same root.
- `sizes.quarantine_add(size)` and `sizes.quarantine_remove(size)`: quarantine running total, changed by the journal's quarantine, restore, delete and purge rows.
- `sizes.reconcile(root, walk)`: called by the scan with what the walk saw. It sets `other_*` to the walk's untracked files and bytes, and corrects `files`/`bytes` to the walk's tracked figures; it records any difference it found (log line and a counter in the job result).
- Every writer of a media file calls one of these **in the transaction that marks its journal row `done`**, and recovery calls them when it settles a row. They are not called when the row is written: `Change.journal` commits before the move (`history.py:209-220`), so a failed move would otherwise shift the totals until the next scan (I14). The grep test `tests/test_p10_sizes.py::test_only_sizes_writes_size_total` fails if any other module writes `size_total`.

**Reconciliation and staleness.** Library disks sleep (SPEC §3.1), so folders are rescanned on their schedule or on demand only. The UI shows "Checked 3 hours ago" from `checked_at`, and "Not checked yet" when it is null (never a 0). Changes made by other programs show up at the next scan, and the wording promises no more.

**Acceptance tests** (`tests/test_p10_sizes.py`): after a scripted series of every change kind on fixtures (sort, rename, folder rename, delete to quarantine, restore, compress swap, duplicate removal, quarantine cleanup, a scan that finds new and missing files), each folder's total and the quarantine total equal a fresh walk of the fixture tree, to the byte. A change made behind the app's back is wrong until the next scan and right after it. Reading sizes lists no directory (a monkeypatched `os.scandir` fails the test).

## 5. Restore that follows the file (prompt §9.1; Parts 3 and 4)

### 5.1 Identity

- **`media_file.uid`** (`0013`): a 32-hex random id, unique, indexed. Assigned when a `media_file` row is created. A migration backfill gives every existing row a new uid.
- **Carrying identity over a move (the merge).** The scan's walk inserts a row for each new path, as today (`pipeline/scan.py:118,135`). The merge is in `pipeline/scan.py`. The walk sets `first_seen_at` of each row it inserts to the scan's start time, recorded before the walk, so "created in this scan" means `first_seen_at` equal to that time. After the walk, across all watch rules, the rows created in this scan (`N`) are compared with the rows marked `gone_at` (`G`; today these are marked after the walk, `:232`). `G` leaves out every row whose latest step row for its uid is a done `quarantine` or `delete` (the file is in quarantine or deleted for good). A removed duplicate has the keeper's size and fingerprint, so such a row must never take another file's identity. A new row `N` and a missing row `G` are the same file only when all of these hold:
  1. `size` is equal, and `mtime` is equal or `fingerprint` is equal (the fingerprint is computed for `N`, at most 2 MiB read). This is the proof, the same rule as §5.3 step 2.
  2. `dev` and `inode` are not part of the proof. They are used only to rank candidates (a row with the same dev and inode is tried first). Dev and inode alone never prove anything, because the same inode number is reused after a delete (checked on ext4 at the review: 5 of 5 reuses).
  3. The match is unique: exactly one `G` and exactly one `N` carry the key. More than one is not proof: no merge, and the restore later reports "cannot be told apart".
  When proven, `N`'s child rows (`parent_id` = `N.id`, its sidecars) are moved to `G.id` first, then `N`'s database row is deleted (it has no journal rows, and no file is touched), then `G` takes `N`'s path, dev, inode and mtime and `gone_at` becomes null. `G` keeps its uid, match, lock and history, and its lock's path moves with it. `media_file.path` is unique, which is why `N` is deleted before `G`'s path is set. A file moved between two watched folders is merged the same way. The merge runs before identification, so pending work sees the file where it is.
  Test (`tests/test_p10_follow.py`, and the identity test of Part 3): delete file A; create a file of the same size that reuses A's inode; scan. There is no merge and no restore.
- **Identity survives a compress swap.** A compressed file keeps its row's uid. Its size, mtime and fingerprint change, and the swap's journal row records the new values (§5.2).
- **Identity is not a guess.** A new file with no proof gets a new uid, and its history starts there.

### 5.2 What each journal row records

New columns on `journal_op` (`0013`): `uid` String(40) indexed (long enough for `orig-` plus 32 hex, 37 characters), `dev` int, `inode` int, `fingerprint` String(64). Existing `size`, `mtime` and `hash` stay. `hash` on quarantine, delete and restore rows is the same kind of value as `fingerprint`, and is read as `fingerprint` when `fingerprint` is null. Every row this phase writes sets `hash` and `fingerprint` to the same value, so Phase 8 and Phase 9 readers keep working.

| Row | `op` | `uid` | `size`, `mtime`, `fingerprint` | Other |
| --- | --- | --- | --- | --- |
| sort move (Sort, auto sort) | `move` | the file's uid | the file's values before the move | `src`, `dst` |
| rename (one item, to the pattern) | `move` | the file's uid | as above | `src`, `dst`; the change kind is `rename` |
| folder rename | `movedir` (7 characters) | the folder's identity `dir:<dev>-<inode>`, its directory's dev and inode at journal time (not a file); a folder renamed twice is followed through both `movedir` rows by prefix | `size` null | `src`, `dst`: every file below `src` at that moment is followed by prefix rewriting (§5.3). The same transaction rewrites `media_file.path`, `unit_path` and every `lock.path` under `src` to `dst` (its revert does the same from `dst` back to `src`). Refused when anything below is locked or claimed (§8.2). Recovery (`history._settle_pending`) treats it like `move`, and `_follow` does the same prefix rewrite |
| copy, hard link, symlink sort | `copy`, `hardlink`, `symlink` | a new uid `N`, made when the row is journaled: the new file's own identity, never the source's | as the source | `src`, `dst`; the app's own copy. The sort writes no `media_file` row for it. The scan that first lists the new path creates the row with uid `N` when a done copy, hard link or symlink row has that `dst`, no row has that path, and no row has `N`, or the only row with `N` is `gone_at` set, which is then revived at that path (§5.1). The chain of `N` starts at this row (§5.3). Its reversal (`uncopy`, `unhardlink`, `unsymlink`) carries `N`, and so does its redo (a `copy`, `hardlink` or `symlink` row with `undoes`), which starts the chain of `N` again (§5.3) |
| delete to quarantine | `quarantine` | the file's uid | as before the move | `src` (original), `dst` (quarantine path); `hash` kept for Phase 8 |
| restore from quarantine | `restore` | the file's uid | as in quarantine | `src` (quarantine path), `dst` (where it goes); never reversed (§5.5) |
| compress: the original set aside (Phase 9's `quarantine` row of the batch) | `quarantine` | `orig-<uid>`: the original's own identity. It begins `orig-`, so the file's chain, which looks up the file's uid, never reads it | as before the move | `src` = the original's path, `dst` = the quarantine path; `unit` = the compress job; `hash` kept for Phase 9 |
| compress: the compressed file takes the place (`swap_in`, as Phase 9 writes it) | `swap_in` (7 characters) | the file's uid | **the new file's** size, mtime and fingerprint | `src` = the `.mm-compress.part` path (as `swap.py:247` writes it, not the original's path); the original's path is the `src` of the batch's `orig-<uid>` `quarantine` row. `dst` = the final path. From this row the file's chain is at `dst` with these values; `unit` = the compress job |
| compress: rollback of the set-aside original (`rollback`, `swap.py:253, 322`) | `rollback` | `orig-<uid>`: it moves the original back from quarantine, so it carries the original's identity | as the original's `quarantine` row | `src` = the quarantine copy, `dst` = the original's path, `undoes` = that `quarantine` row. Never a step of the file's chain (§5.3) |
| compress: set aside and removal (`aside`, `swap_out`) | `aside`, `swap_out` | the file's uid (the compressed file that is set aside or removed) | as before | `aside` ends the file's chain (the set-aside copy is in quarantine); `swap_out` removes that copy and is not a place step (§5.3) |
| compress: restore of the original (Phase 9, §5.6) | a `restore` row with the file's uid, whose `src` is the `orig-<uid>` quarantine copy and whose `dst` is the original's place (no `swap_in` is written; `unit` = the compress job) | the file's uid | the original's size, mtime and fingerprint | the original is back; the chain starts again at the `restore`'s `dst` (§5.3) |
| match change (import, Change match) | `match` (5 characters) | the file's uid | null | `src` = the previous match as JSON, `dst` = the new match as JSON |
| setting put back (import, §6.7) | `setting` (7 characters) | null | null | `src` = the setting's key, a tab, then its previous value as JSON; `dst` = the same key, a tab, then the new value as JSON |
| lock put back (import) | `lock` (4 characters) | the file's uid | null | `src` = path, `dst` = `locked` or `unlocked`; `hash` = previous state |

Every row of a move, rename, copy, hard link, symlink, compress swap, quarantine or restore records `uid`, `dev`, `inode`, `size`, `mtime` and `fingerprint` at the time it is journaled. The fingerprint is computed then if it is not known (at most 2 MiB read), so a later restore has something to prove the file against. A reversal row (one with `undoes` set) carries the uid of the row it reverses, with one exception: the reversal of an `orig-<uid>` `quarantine` row, which brings the original back, carries the file's own uid `<uid>` with the original's size, mtime and fingerprint (the compress `restore` row above). Otherwise the chain would never restart after a Restore original. Part 3 writes this on every writer that exists today, not only on new rows: the sort and auto sort and the renames (`organize/apply.py`), the copy, hard link and symlink sorts (`organize/apply.py`), the duplicate quarantine (`duplicates/executor.py` `_dispose`), the compress swap (`compress/swap.py`), and the Phase 8 and 9 restores. Part 4 backfills nothing for rows written in this phase.

**Which uid a row carries, and never another file's.** The uid is never taken from the `media_file_id` argument alone. A sidecar's row (`organize/apply.py:379`, `duplicates/executor.py:769` and `:839`) is written with another file's `media_file_id`. Its `move` or `quarantine` row carries the sidecar's own uid, from its `media_file` row (`role` sidecar, found by its `src` path). Its `copy`, `hardlink` or `symlink` row carries a new uid of its own, like every copy row (the table above). The scan that adopts it sets its `parent_uid` to the video copy's new uid from the same change and unit. Test `test_sidecar_and_purge_rows_carry_their_own_uid`: a hard-link sort with a sidecar gives the sidecar's link a new uid, and a duplicate removal that moves a sidecar to the keeper writes that move with the sidecar's uid. A planned sidecar always has that row (`organize/plan.py:154-161` plans sidecars from those rows). A sidecar with none carries a null uid and is restored only by §5.7's rule. The purge's `delete` rows (`history.py:630, 641`) carry the uid of the `quarantine` row they purge: the file's uid for a deleted or removed copy, `orig-<uid>` for a compressed original. The chain of a file never reads a row whose uid is `orig-<uid>` (§5.3). Test `test_sidecar_and_purge_rows_carry_their_own_uid`.

**Status words** (`status` String(10)): `pending`, `done`, `failed`, `undone` (existing) and `superseded` (new, Part 4, §5.5). Also existing and not listed before: `undoing`, `refused`, `rolled_back`, `purged` and `kept`. `superseded_by` (String(32), `0014`) is the batch of the restore that superseded the row.

**Change kinds** (`change_set.kind` String(12)): existing `sort`, `sort_auto`, `duplicates`, `undo`, `revert`, `restore`, `cleanup`, `compress`; new `rename` (6), `remove` (6), `import` (6). Each fits. Which part adds what, and where:
- **Part 3** adds `rename` and `remove` to `KINDS` (`history.py:35`), `WINDOW_KINDS` (`:38`; `window_ids` reads only this, so without it a new change is refused "Too old to revert" from the start), `REVERTIBLE_KINDS` (`:39`) and `WORKING` (`:131`: "Renaming files", "Moving files to quarantine"). Part 3 also teaches `counts_of` (`:136-172`) the `movedir` op (counted as `folders_renamed`), teaches `_inverse` and `_run_steps` (`organize/apply.py:548`, `:913`) the `movedir` op (the inverse is `rename_noreplace(dst, src)`, journaled first with `undoes`; refused with OCCUPIED when `src` exists, and with "Something inside is locked: <name>. Unlock it first." when a lock lies under `dst`), and adds `movedir` to `REVERSIBLE_OPS` (`:46`) so that `mark_reverted` counts it.
- **Part 4** adds `import` to `KINDS`, `WINDOW_KINDS` and `REVERTIBLE_KINDS`, and `WORKING` gets "Importing a backup". It adds `restore` to `WINDOW_KINDS` and `REVERTIBLE_KINDS` for a restore made of `move` rows only (the restore of §5.4 to an earlier place). **A change with a `restore` row is not revertible** (decided at the fifth review, §5.5): it brought a file back from quarantine (a Quarantine restore, a duplicates Restore, or Phase 9's Restore original). Its files go back into quarantine by deleting them again (a new `remove` change, revertible), or to an earlier place by "Restore this name and place" on an earlier change of the file. `REVERSIBLE_OPS` gains `movedir` (Part 3) and the import's `setting`, `match` and `lock` rows (Part 4), and never `restore`. Phase 9's Restore original (`aside`, `restore`, `swap_out`) is therefore never revertible, as today.
- **Which kinds are where, after Part 4** (test `test_kind_sets_after_part4` checks each row):

| Kind | in `KINDS` | in `WINDOW_KINDS` | revertible | reverted by |
| --- | --- | --- | --- | --- |
| `sort`, `sort_auto`, `duplicates`, `undo` | yes | yes | yes | today `plan_revert` and `revert_ops` (`organize/apply.py`) through `_inverse`; after Part 4 `plan_restore` (§5.4). A duplicates change's Restore is a change of kind `restore` (`api/history_routes.py:105`), covered by the `restore` row below |
| `revert` | yes | no | no | none: a revert is not reverted |
| `compress` | yes | no (Phase 9's rule) | yes, today and after | Phase 9's Restore original, gated by `_compress_why_not` (`history.py:304-322`), not by the window. `compress` stays in `REVERTIBLE_KINDS`: `why_not` returns NOT_KIND for any kind outside that set before it reaches `_compress_why_not` |
| `cleanup` | yes | no | no | none |
| `restore` | yes | yes, only for a change of `move` rows (Part 4) | yes, only for a change of `move` rows (Part 4) | `plan_restore` (§5.4) for `move` rows. A change with a `restore` row is not revertible (NOT_REVERTIBLE_RESTORE, §5.5). A change with an `aside` or `swap_out` row is not revertible (NOT_KIND, as today) |
| `rename`, `remove` (Part 3) | yes | yes | yes | today `_inverse` and `_run_steps` for `move`, `movedir` and `quarantine` (a quarantine's inverse is a `restore` row of a `revert` change, which is not revertible); after Part 4 `plan_restore` |
| `import` (Part 4) | yes | yes | yes | `plan_restore` for the files, and the reversal of its `setting`, `match` and `lock` rows (§6.8) |

- Each folder rename is undone as one `movedir` step, and each file below it follows by prefix (§5.3).

**Sidecars** (§5.4, §6.5). A sidecar is a `media_file` row with its own uid, and carries its video's uid as `parent_uid` (a column on `media_file`, `0013`). Its journal rows carry its own uid. A restore or import moves exactly the sidecars the change recorded, each found by its own chain, and does not re-derive them by stem.

### 5.3 Finding the file

For a change being restored, and for each file in it, in this order. The first step that proves the file stops the search.

1. **The journal's chain.** Start from the file's uid and the change's own step. Follow the file with two indexed queries per step: the rows with the file's uid (`journal_op(uid, id)`), and the `movedir` rows with an id after the current step whose `src` is a prefix of the expected place (`journal_op(op, id)`). Follow every row that ran on disk, in id order: status `done`, `undone` or `superseded`, and also `purged` or `kept` for a quarantine row. `undone` and `superseded` describe History, not the disk: the step did run, and the reversal or restore that came later is the next step. Skip `pending`, `failed` and `refused` rows. Follow `undoing` like `undone`, and `kept` on any row like `done`. Skip a `rolled_back` row together with the `rollback` row that reverses it (the pair cancels out). A step applies only when its `src` is the expected place. The first step that does not apply stops this chain, and the search goes on to step 3; "cannot be found" is the answer only when step 3 also finds nothing. Rules per row kind:
   - `move`, `rollback` and `restore` (a file's own rows) set the expected place to their `dst`.
   - `movedir` rewrites the expected place when it lies under its `src`. A folder's identity is its directory's dev and inode at journal time, carried in its `uid` (`dir:<dev>-<inode>`), so a folder renamed twice is followed through both `movedir` rows.
   - `swap_in` applies only when the expected place equals the `src` of the `quarantine` row of the same `unit` and `batch` (the `orig-<uid>` row, whose `src` is the original's path). The `swap_in` row's own `src` is the `.mm-compress.part` path and is never compared. It sets the expected place to its `dst` and the expected size, mtime and fingerprint (§5.2, compress).
   - `aside` ends the chain: Phase 9 has set the file aside into quarantine (`ended = "set_aside"`). `swap_out` removes that set-aside copy; it is not a place step and never ends or breaks a chain. A `restore` whose `src` is the `dst` of an earlier `orig-<uid>` `quarantine` row is the original brought back (§5.6). It starts the chain again at its `dst`, with its own size, mtime and fingerprint, because the chain ended at `aside`.
   - `copy`, `hardlink` and `symlink` rows are never steps of the source file's chain. They carry the new file's uid, and the source's chain does not read them.
   - Rows of the `orig-<uid>` identity (the compress original) are never steps of the file's chain (§5.2).
   - **Steps:** `move`, `restore`, `rollback`, `movedir`, `swap_in`, `aside`, `quarantine` and `delete` move the expected place. `delete` ends the chain as a permanent delete (`ended = "deleted"`, §5.8). `uncopy`, `unhardlink` and `unsymlink` end the chain of the copy they remove (`ended = "removed"`). A removal row keeps the copy row's `dst`, which is the copy's place (`organize/apply.py:939-941` writes the copy row's own paths for it), so it matches on `dst` and applies only when that is the expected place. A `copy`, `hardlink` or `symlink` row with `undoes` set (the redo written when an Undo of such a removal is reverted) starts the chain of its uid again at its `dst`, as the `restore` of an `orig-<uid>` copy does, whether or not the chain had ended. An ended `removed` chain answers "mediaMaster removed this copy; the original is still at <source>." Every other op (`mkdir`, `rmdir`, `nfo`, `unnfo`, `match`, `lock`, `setting`, `swap_out`) is skipped: it never moves the expected place and never ends the chain. `copy`, `hardlink` and `symlink` are never read by the chain of the source file, because their rows carry the new file's uid. Each is the start row of its own new file's chain (the change's own row for a new file made by a copy, hard link or symlink sort). A `rollback` whose `undoes` row is not a step taken in this chain (it is `rolled_back`, `failed`, or of the `orig-<uid>` identity) is skipped too: it put the file back where the chain already has it.
   - **The change's own row for the file** is the first row of that file in the change whose op is a step (never a `mkdir`, which `_makedirs` writes before the move).
   - **The `movedir` prefix test** is `expected == src or expected.startswith(src + "/")`. In SQL it is written with `LIKE … ESCAPE`, escaping `%` and `_`, because media names often contain `_`.
   The result is the place the app last left the file, and its expected values.
2. **Proof at that place.** The file must exist there, and its size must equal the expected size, and either its mtime equals the expected mtime or its fingerprint equals the expected fingerprint (computed now). Then the file is the one. If the size differs, or mtime differs and no fingerprint was recorded, the file is "changed since" (§5.8). The expected fingerprint is `fingerprint`, else `hash` (Phase 8 and Phase 9 rows carry their fingerprint in `hash`, §5.2). For a row of a backfilled change, `hash` may be a whole-file hash (§1, `full_hash_ok`): it is compared through `quarantine_copy_problem(…, full_hash_ok=True)` only. For a file whose chain ends in `quarantine` (the source is in `.mediamaster-trash`), `quarantine_copy_problem` (Phase 8, `duplicates/executor.py:501-523`) is used unchanged: size, mtime and fingerprint must all match, and the user is never offered Confirm.
3. **Found by identity among scanned rows.** Look up `media_file` by the uid. If the scan merged the row (§5.1), its current path is where the file is now; prove it as in 2. If no live row has this uid, the row whose uid is the file's (`gone_at` set) is the subject, and the candidates are live rows (`gone_at` null) created or merged (§5.1) after the file's last journaled place, inside the roots, matching by dev and inode (the candidate choice) and then proven as in 2, or matching by size and fingerprint. Exactly one proven candidate is proof; more than one is "cannot be told apart" (§5.8). Dev and inode alone never prove anything (B3). Nothing is walked. If the folder has not been checked since the file went missing, the answer is "Scan <folder>, then try again" and "Scan" is offered (it is a job).
4. **Not found.** Otherwise the file is reported as cannot be found (§5.8).

Legacy rows (no uid, written before this phase): the chain is followed by `media_file_id` and by path equality, as today, and proof is size and mtime (today's rule). The uid of the `media_file` row is used as the identity for these rows: it is the recorded link, not a guess. The fingerprint of a legacy row is computed lazily on a restore that needs it, only when the file is still where the row left it.

### 5.4 The restore step

For each file, one move from the place found in §5.3 to the original place the change recorded (`src` of the change's first step for that file), with:

- the original place: the change's own `src` for the file, rewritten through each `movedir` row with a higher id whose `src` is a prefix of it (the §5.3 prefix test), whether or not the file's chain passed through that `movedir`. This is the same rule as §5.6 for a compressed original. The folder is never made again under its old name, and the preview says "restored to the folder's new name <name>". Test `test_quarantine_restore_after_folder_rename_goes_to_new_folder`.
- parent folders made again, only inside a configured root, each with a `mkdir` journal row;
- the sidecars the change recorded move with the video, each as its own move from its own chain (§5.2, sidecars); they are not re-derived by stem;
- folders left empty by the move removed (`rmdir`, journaled);
- the target checked to be free, using `rename_noreplace`: if something is there, the file is refused with "Something else is at the original place", and the offer is "Restore as '<name> (restored).<ext>'" (never overwrite).
- a case-only restore (the earlier name differs only in case) runs the two steps of §8.2 through the hidden name `.<name>.mm-rename`. The file itself is not "something else" at the original place, so the target check does not refuse it.

The preview shows "From (where it is now) → To (where it was)" per file. The restore is one new change (kind `restore`), its rows carry the file's identity, so a restore can itself be followed and restored (the restore of a restore).

**Routes (I11).** `POST /history/ops/{op}/restore` restores one file step: body `{mode: "original" | "renamed" | "to_folder", folder?, pick? (the media_file id chosen among several), confirm_changed?: true, preview, preview_token}`. `POST /history/{change}/restore` restores every file of a change the same way (the earlier state of each file). `POST /quarantine/restore` (§8.4) and `POST /items/restore` (§8.5) use the same plan. Part 4 builds all of them, with the plan `plan_restore` (the name the code uses for §5.3 and §5.4), and `POST /history/{id}/revert` and `POST /history/ops/{op}/revert` keep working on top of it. Their answers are as §3.9 says.

### 5.5 Newer changes, superseded steps, and what replaces the overlap rule (C2, C3)

- **Window (C2).** A change can be reverted while it is among the latest `history_keep` changes of the kinds `sort`, `sort_auto`, `duplicates`, `undo`, `rename`, `remove`, `import`, `restore`, is `done` or `partial`, and is not reverted, backfilled, or a permanent delete. Compress changes keep their Phase 9 rule. A `restore` change takes a place only when it is made of `move` rows: `window_ids` leaves out every other restore change. `why_not` refuses a change with an `aside` or `swap_out` row (Phase 9's Restore original) with NOT_KIND, as today, and a change with a `restore` row with NOT_REVERTIBLE_RESTORE (the bullet below; the table of kinds in §5.2). Moves and renames after the change do not affect the window.
- **Not revertible: a file brought back from quarantine (decided at the fifth review).** A change with a `restore` row is not revertible, and no reversal row is written for a `restore` row (`_inverse` keeps refusing it). `why_not` returns NOT_REVERTIBLE_RESTORE, whose words are the same here, in P4 §C and in §9.7: "Files brought back from quarantine can't be taken back as one change. To send them to quarantine again, delete them. To put a file back where it was before, use 'Restore this name and place' on an earlier change of that file." Why: the reversal first written for a `restore` row would be a `quarantine` row with `undoes`, and it leaves two `done` quarantine rows of one file. `quarantine_summary` then counts the file twice, and `_purge_candidates` protects a row only while its own change is in the window, so the purge could delete a copy whose delete change is still revertible. The reading that cannot lose a file is taken instead. The files come back through the Quarantine view (delete them again: a new `remove` change), or through the restore to an earlier place of §5.4. Phase 9's Restore original is the same kind of change and stays as it is today.
- **Which rows are superseded (C3).** Restoring a file to an earlier place does not revert its newer steps for other files. For that file only, the later rows that are file-place rows of its uid become `superseded` with `superseded_by` = the restore's batch. Those are `move`, `quarantine` and `restore` rows of the file (and its `swap_in` rows only when they are not part of a compress change). **Never superseded:** compress rows of any kind (`swap_in`, `aside`, `swap_out`, `rollback`, the original's `quarantine`), `match`, `lock` and `setting` rows, and `movedir` rows (a folder rename is shared by other files; the chain follows it by prefix instead). Restoring past a compress moves the compressed file; only Phase 9's Restore original brings the original back.
- **The restored change's own row** for that file is set to `undone` (today's revert sets `undoing`, then `undone`), so that it is not offered again for that file. The restore's own rows are new `done` rows, carrying the file's uid (§5.4).
- **History code.** `mark_reverted` (`history.py:427-437`) and `counts_of` (`:150`) learn the `superseded` status: a change whose rows are all superseded is not marked reverted by the restore that superseded it, and keeps its counts. `Change()` (`:194`) accepts the new kinds.
- **Reverting the restore** sets `superseded_by = batch` rows back to `done`, which brings the newer change back into effect for that file, as `_REVIVED` does for undo today.
- **`guard`, `blockers`, `touched` and `chain_of` are removed from the revert path**, and the `with_newer` parameter is accepted and ignored. `history.why_not` keeps the window and the permanent-delete rules. The "Revert both" button becomes "Revert the newer changes first", which is only a link to the newer change in the list (no second action). The Phase 8 tests that assert the overlap refusal are rewritten and listed in `session-notes.md`.
- **What stays of the overlap rule.** The check that a step's `src` is still free, and the check that nothing sits at the original place, both stay (they are §5.4's refusals).

### 5.6 Compress restore (Phase 9) after a rename or a move

"Restore original" on a compressed file finds the compressed file by the uid (§5.3), not by the swap's path. The compressed file is set aside into quarantine and removed by Phase 9's steps at its current place, and the original comes back from quarantine to where it was. The quarantine lock, the "compressed file was changed" refusal and the verification gate are unchanged. Order, as Phase 9 does it (N-I7): (1) the compressed file is set aside into quarantine (`aside`); (2) the original comes back from its `orig-<uid>` quarantine copy to where it was (`restore`, with the file's uid and the original's values); (3) the set-aside copy is removed last (`swap_out`). If (2) fails, (1) is rolled back. Because the set-aside copy exists until the original is back, there is never a moment with neither file, and a compressed file still at the swap's path does not block the original.

Phase 9's helpers `swap._current_path` (`swap.py:659-672`), `replacement_problem` (`:675-691`) and `_in_place` (`:694-707`) are replaced by the chain of §5.3. Today they follow only `move` rows that are `done`, by path text; they do not see `movedir`, `restore` or `superseded` rows, so after a folder rename, or a C3 restore, the original would be held with the wrong words ("the compressed file is gone") and "both files on disk" could follow. Part 4 replaces them and states so in its prompt. The original is purged only when the chain gives the compressed file's place and `quarantine_copy_problem(place, size, mtime, fingerprint)` is None there, that is size, mtime and fingerprint all equal, as Phase 9 requires today (`replacement_problem`, `swap.py:675-691`). `prove`'s "mtime or fingerprint" rule (§5.3 step 2) never permits a purge, because the fingerprint reads only the first and last 1 MiB and a same-size edit in the middle would pass it. `_in_place` (the totals) keeps size and mtime at the chain's place. Test: compress a file; rename its folder; purge: the original is purged only when the compressed file is proven in place, and otherwise stays with "the compressed file is gone".

**Where the original goes after a folder rename.** "Where it was" is the `orig-<uid>` `quarantine` row's `src`, rewritten through each `movedir` row after that row whose `src` is a prefix of it (the §5.3 prefix test). Its name is the original's own name, not the compressed file's current name. The folder is never recreated by guess. If that place is occupied, the step is refused with "Something else is at the original place, so this file is not restored." and nothing moves; the preview shows the place. Test `test_compress_folder_renamed_then_restore_original_goes_to_new_folder`.

### 5.7 Legacy rows

Rows written before Part 3 have no uid or fingerprint. Their chains are followed as §5.3 says for legacy rows. A restore of a legacy row that cannot be proven says so: "This change was made before mediaMaster recorded file identities. It can be restored only while the file is still where the change left it." No backfill is done in bulk (that would walk the library).

### 5.8 Every case that ends in "cannot be found" or "cannot be told apart", with its words

| Case | Result and words | Changes nothing |
| --- | --- | --- |
| The file is where the chain says, proven | restorable | |
| Moved or renamed in the app; chain followed | restorable: "Now at …" shown | |
| Moved or renamed outside the app; the folder was scanned since | found by identity, restorable | |
| Moved outside the app; folder not scanned since | "mediaMaster can't find this file yet. Scan <folder>, then try again." with Scan | yes |
| No scanned file matches and the file is not on disk | "mediaMaster can't find this file. It is not where it was left and no scanned file matches it." | yes |
| The file is on disk but its content changed (size differs, or mtime differs with no fingerprint to prove it) | "This file was changed after that change. Confirm that this is the file to restore its name and place." with Confirm and Cancel. Confirm restores it. Not offered when the file is the copy in quarantine: there the answer is the next row's words | yes until confirmed |
| The quarantine copy is changed | "The copy in quarantine is missing or changed, so it can't be restored." No Confirm | yes |
| The file is now on another drive than its earlier place | "The file is now on another drive than its earlier place, so it can't be moved back safely." | yes |
| Two or more files with the same identity (true duplicates) | "More than one file matches this one: <list with paths>. Choose which to restore." The user picks; nothing is picked for them | yes |
| Something sits at the original place | "Something else is at the original place, so this file is not restored." with "Restore as '<name> (restored).<ext>'" | yes |
| Original place outside the configured roots | "The original folder is not one of your folders. Restore to…" | yes |
| Original folder renamed since (a later `movedir` whose `src` is a prefix of the original place, §5.4) | restored to the folder's new name, and the preview says so | |
| Locked file or locked original place | "Locked: unlock it first." | yes |
| File in use by a running job | "In use by a running job: <title>. Wait or stop it." | yes |
| Permanent delete | "This was deleted permanently and can't be restored." | yes |
| Quarantine copy gone or changed | "The copy in quarantine is missing or changed, so it can't be restored." | yes |
| The file is already at the place the restore would put it | "It is already at this name and place. Nothing to do." | |
| A change made of a `restore` row (a file brought back from quarantine) is asked to be reverted | NOT_REVERTIBLE_RESTORE words (the bullet in §5.5) | yes |
| Legacy row not provable | §5.7's words | yes |

### 5.9 Indexes and cost

- `journal_op(uid, id)` (`0013`) for the chain; `journal_op(media_file_id, id)` already exists in practice (index on `media_file_id`).
- `media_file(uid)` unique; `media_file(dev, inode)` exists.
- A restore plan of a 5,000-file change reads the chain for each file (indexed, so microseconds each) and computes at most one fingerprint per file that has no proof by mtime. The plan costs seconds, lists no directory, and is tested on the scale fixture.

### 5.10 Safety rules that stay

Journal before each step. `rename_noreplace` for every move. Real paths resolved and inside the configured roots before every write. The preview token covers the current paths, so a file that moved between preview and Apply makes its token stale. Locks checked at plan and at run. One refused file never stops the others. `history.recover_interrupted` understands every new row and status (`movedir`, `swap_in`, `aside`, `swap_out`, `match`, `setting`, `lock`, `superseded`, and the `copy` partial of §3.4).

### 5.11 Walk-through of the chain rule, on the rows the code writes

Each case is traced on paper with the rules of §5.2 to §5.5 as written here, in id order. `U` is the file's uid, `S` a sidecar's, `N` a new copy's, `orig-U` the compress original's. `→` is `src → dst`. Each case is a test in Part 4 (§B, the test names in brackets). A case that did not come out right is the reason a rule changed; the rules that changed are named in the last column.

| # | Case | Rows written, in id order (op, uid, src → dst, status) | Where the chain says the file is, and what restores it | Rules this case needed |
| --- | --- | --- | --- | --- |
| 1 | A plain sort [`test_walk_plain_sort_restores_in_one_move`] | `move` U: s0 → p1 (`sort`, done) | p1. Restore the sort: one move p1 → s0 | none |
| 2 | Sort, rename, re-sort, rename to the pattern [`test_walk_sort_rename_resort_pattern`] | `move` U: s0 → p1 (sort); `move` U: p1 → p2 (rename); `move` U: p2 → p3 (`sort_auto`); `move` U: p3 → p4 (rename to the pattern); all done | p4. Restore of each change: one move p4 → that change's own `src` (s0, p1, p2 or p3); the later rows of U are `superseded` for it (§5.5) | §5.3 step 1 |
| 3 | Sort, rename, revert the rename, revert the sort [`test_revert_newer_then_older_follows_reversal`] | `move` U: s0 → p1 (sort, `undone` after its revert); `move` U: p1 → p2 (rename, `undone`); `move` U: p2 → p1 (reversal of the rename, `undoes`, done); `move` U: p1 → s0 (reversal of the sort, `undoes`, done) | After the first three rows: p1. Revert of the sort, before its reversal row exists: the chain passes the `undone` rename and its reversal, reaches p1, and one move p1 → s0 is planned. Afterwards: s0 | §5.3 step 1: `undone` rows are followed, not skipped |
| 4 | A compress swap, then a folder rename [`test_walk_compress_swap_then_folder_rename`] | `quarantine` orig-U: Film/film.avi → Q (compress, done); `swap_in` U: .mm-compress.part → Film/film.mkv; `movedir` dir:Film → Film2 (done) | Film2/film.mkv. The `swap_in` is the change's own row, so the chain starts at Film/film.mkv; the `movedir` prefix test moves it into Film2. Restore original puts the original at Film2/film.avi (the `orig-U` row's `src`, rewritten through the `movedir`, §5.6) | §5.6 folder rename |
| 5 | Phase 9's Restore original after a changed extension [`test_restore_original_after_extension_change_chain_restarts`] | sort: `move` U: s0 → Film/film.avi; `quarantine` orig-U: Film/film.avi → Q; `swap_in` U: .mm-compress.part → Film/film.mkv; Restore original: `aside` U: Film/film.mkv → Q2; `restore` U: Q → Film/film.avi (its `src` is the `orig-U` copy); `swap_out` U (removes Q2) | Film/film.avi, with the original's size, mtime and fingerprint. The `swap_in` is followed (expected place Film/film.avi equals the `orig-U` row's `src`), the `aside` ends the chain, and the `restore` of the `orig-U` copy starts it again. Restore of the sort: one move Film/film.avi → s0 | §5.3 step 1 (`undone` `swap_in` is followed); §5.3 (a `restore` whose `src` is the `orig-U` copy's `dst` restarts) |
| 6 | Delete to quarantine, then a quarantine restore [`test_walk_delete_then_quarantine_restore`] | delete change: `quarantine` U: P → Q (done); restore change: `restore` U: Q → P (done). The restore change has a `restore` row, so it is not revertible (§5.5) | P, while restored. "Restore this name and place" on the delete change: already at P, nothing to do. Deleting the file again sends it back: a new `quarantine` U: P → Q2 (done) | §5.4 (already at the place); §5.5 (a `restore` row is not revertible) |
| 7 | A case-only rename, a.mkv → A.mkv [`test_walk_case_only_rename`] | rename change: `move` U: dir/a.mkv → dir/.a.mkv.mm-rename, then `move` U: dir/.a.mkv.mm-rename → dir/A.mkv (both done) | dir/A.mkv. Restore: two steps through `.A.mkv.mm-rename`, ending at dir/a.mkv (§5.4). The hidden name is never listed by the scan (`pipeline/discover.py` skips dot-files). A kill between the two steps is finished by `recover_interrupted`, as a pair (§8.2; `test_case_only_rename_killed_between_steps_is_finished`) | §5.4 case-only restore; §8.2 pair recovery |
| 8 | A hard-link sort and a copy sort, source stays [`test_walk_hardlink_and_copy_sort`] | sort change: `hardlink` N1: s0 → p1 (uid N1, done); `copy` N2: s0 → p2 (uid N2, done). The source U has no row in this change | N1 at p1 and N2 at p2, each by its own chain: each copy row is the start row of its chain. U stays at s0. Revert: `unhardlink` N1 (p1 removed) and `uncopy` N2 (p2 removed), each carrying its N and ending that chain (`removed`), each run only while the source's chain still finds the source at its place | §5.2 (new uid per copy, the scan adopts it); §5.3 (copy rows are start rows, uncopy ends) |
| 9 | A sorted video with a sidecar [`test_walk_sorted_video_with_sidecar`] | one sort change: `move` U: s0.mkv → p1.mkv; `move` S: s0.srt → p1.srt (S is the sidecar's own uid, from its `media_file` row) | p1.mkv by U's chain, p1.srt by S's chain. A restore moves each by its own chain. U's chain never reads S's row, so the sidecar's move does not stop it | §5.2 (sidecar uid, §5.2 "Which uid a row carries") |
| 10 | A compressed file after its original was purged [`test_walk_compressed_after_original_purged`] | compress change: `quarantine` orig-U: O.avi → Q (`purged`); `swap_in` U: .mm-compress.part → O.mkv (done); the purge's `delete` orig-U: Q → "" (done) | O.mkv, by the `swap_in` as the chain's start. The purge row carries `orig-U` and is never read by U's chain. Restore original is refused "The originals were cleared from quarantine, so this can't be restored." (`_compress_why_not`, `history.py:320-321`) | §5.2 (the purge row's uid is `orig-U`); §5.3 (`purged` quarantine rows are followed) |
| 11 | Undo of a move sort, revert of the Undo, restore of the sort [`test_walk_undo_revert_then_restore`] | `move` U: s0 → p1 (sort; `done` again after `_restore_prior`); `move` U: p1 → s0 (the Undo, `undone` once its reversal ran); `move` U: s0 → p1 (the reversal of the Undo, `undoes`, done) | p1. Restore of the sort: one move p1 → s0 | §5.3 step 1 (`undone` rows are followed) |
| 12 | A duplicate removed to quarantine, its folder renamed, then restored [`test_quarantine_restore_after_folder_rename_goes_to_new_folder`] | duplicates change: `quarantine` U: D/x → Q (done); `movedir` dir:D → D2 (rename, done). The restore is a `restore` row (kind `restore`, not revertible) | Q, by the quarantine row: the `movedir`'s `src` D is not a prefix of Q. Restore: one move Q → D2/x. The original place D/x is rewritten through the later `movedir`, so the file goes to the folder's new name and D is not made again | §5.4 (the original place is rewritten through later `movedir` rows) |
| 13 | A hard-link sort, Undo of it, revert of the Undo, restore of the sort [`test_walk_hardlink_undo_revert_then_restore`] | sort change: `hardlink` N: s0 → p1 (done). Undo: `unhardlink` N (`src` s0, `dst` p1, `undoes`; `undone` after its revert). Revert of the Undo: `hardlink` N: s0 → p1 (`undoes`, done; the sort's row is `done` again through `_restore_prior`) | p1. The chain starts at the `hardlink` row (expected p1). The `unhardlink` matches on its `dst` p1 and ends the chain as `removed`. The redo row carries N and starts the chain again at p1. Restore of the sort removes the link at p1 only while the source U is at s0 (§5.4) | §5.3 (removal rows match on `dst`; a redo row restarts the chain); §5.2 (the scan revives a `gone` N) |

Every case is also a Part 4 test under the name in its brackets (Part 4 §B). Kinds the cases write are the ones in the table of §5.2. The thirteen rows were checked against the code they describe (`organize/apply.py:364-381`, `:548-617`, `:939-941`; `compress/swap.py`; the purge in `history.py`; `duplicates/executor.py:769` and `:798`); each gives the file's real place.

## 6. The organization backup (prompt §9.2; Part 4)

### 6.1 Format

- **One file**, named `mediamaster-backup-<YYYY-MM-DD>.mmbackup`. It is **gzip-compressed JSON Lines** (UTF-8, one JSON object per line, no media). Python's standard `gzip` and `json`: no new dependency.
- **Lines, in order:**
  1. the header: `{"type":"header","format":"mediamaster-backup","version":1,"created_at":"…","app_version":"…","install_id":"…","counts":{"files":N,"rules":M},"roots":[{"category","path","new_titles","organize_in_place","deletions_allowed"}…]}`;
  2. one `{"type":"file", …}` per file (§6.2);
  3. one `{"type":"rule", "key": …, "value": …}` per rule (§6.2);
  4. the trailer `{"type":"trailer","lines":L,"sha256":"<hex of the uncompressed bytes of lines 1 to L>"}`.
- **Limits, refused whole when exceeded:** the file (uncompressed) at most 128 MiB (R2-I1: an import holds every record, so the size is set by what the memory can hold: 300,000 minimal records held 291 MiB and 31,500 records of 3.8 KB paths held 258 MiB, both measured with `tracemalloc`; the episode numbers of all the matches at most 1,000,000, held as tuples: R3-M5 measured 54,000 records of 1,000 episode numbers as a list at +514 MiB, about twice the figure above, and as tuples the cap bounds them to about 36 MiB by arithmetic, 28 bytes an int and 8 a pointer); a line at most 64 KiB; a string field at most 4 KiB; a title at most 1,024 bytes; a path at most 4,096 bytes; a match at most 16 external ids; a rule's value at most 4,096 values, and at most 200,000 values in all the rules; nesting at most 16; the header's counts must equal the lines read, and a record beyond the count is refused before it is held. A record keeps only the keys of the format: an unknown key is dropped as the line is read. The header's counts also cap at 300,000 files and 10,000 rules.
- **Version.** `version` is 1. An unknown version is refused: "This backup was made by a newer mediaMaster. Update mediaMaster to import it."

### 6.2 What a backup holds

- **For each file** (videos, and the sidecars that travel with them; Quarantine files are not included): `uid`; `parent_uid` (for a sidecar, its video's uid); `name`; `category` (movie, tv, anime, new); `root` (the library folder's path at export, and the root's category); `rel` (the path below the root, NFC); `status`; the match (`source`, `external_ids`, `title`, `year`, `season`, `episode`, `absolute`, the other known IDs); `size`, `mtime`, `fingerprint` (computed at export when missing, at most 2 MiB each); `dev` and `inode` (trusted only when the backup's `install_id` equals this install's); `locked` (true/false, and `locked_by` = the folder path if inherited).
- **Rules** (C8, C9): the naming pattern and preset (`naming` setting); the routing rules (the `routing_rules` setting, JSON, `organize/routing.py:34,44`; there is no `routing_rule` table, I9), with their conditions; the library flags of each folder (`organize_in_place`, `deletions_allowed`, `new_titles`), by root path; the Files filters and column order (`files_prefs` setting, §8.6); the locks on folders and files (as `locked` above).
- **Never:** media bytes, thumbnails, stills, passwords, API keys, source credentials, session data, the History list, the journal, or the install's private settings. The export writes an allow-list of setting keys; a key not on the list is not read.
- **`install_id`**: a random id in the `setting` table, made on first use (Part 4). It is the only install value the backup holds besides paths.

### 6.3 Export

- A job (`backup_export`). Total = the file count in the database, fixed before it starts. Fingerprints missing in the database are computed during the export (§6.2).
- Writes to `<data>/.mediamaster-tmp/export-<id>.mmbackup`, then offers the file for download (`GET /backup/export/{job_id}/download`, the same auth; the temporary file is removed when downloaded or after a day).
- Changes no file and no setting. It is not a History change. Preview mode does not apply.
- The confirmation says when each library was last checked ("TV: checked 3 hours ago") and offers "Scan first".

### 6.4 Import: validation

- The file is untrusted input. Reading it: gzip, then line by line, with the limits of §6.1. A truncated file (no trailer, or the trailer's line count or hash differs) is refused whole: "This backup is incomplete or damaged. Nothing was changed."
- Every field is validated for type and length. Nothing in it is executed.
- Every target path is rebuilt from a configured root of this install plus `rel`, where every part of `rel` passes §8.2's name rules (no `..`, no leading `/`, no drive letter, no control characters, NFC, at most 255 bytes per part), and the result must resolve inside the root. An absolute path, a path with `..`, or a path that climbs out is refused whole with its reason.

### 6.5 Recognising files

For each record, in order, the first step that proves the file is used:

1. **Same install, same device and inode, then proof** (the record's `install_id` equals this install's). Dev and inode choose the candidate only; the file is proven as in §5.3 step 2 (size equal, and mtime equal or fingerprint equal). Dev and inode alone never prove anything (B3).
2. **The uid is known to this database** (the backup came from this install, or the same database): the file's chain (§5.3) gives where it is and its expected values; proof as in §5.3 step 2. This is how a file compressed since the backup is recognised.
3. **Size and fingerprint**: the live `media_file` rows (`gone_at` null) inside the configured roots with the record's size, whose fingerprint (computed now when null, and stored on the row) is equal. The records and the candidate rows are grouped by (size, fingerprint). A group with as many candidates as records is paired: each candidate already at a record's target takes that record (`already`), the rest in path order (`move`), so identical copies are placed with the fewest moves. A group with fewer records than candidates, or more records than candidates, is "cannot be told apart" for each of its records: the candidates are listed, and nothing moves until `choices` gives each record one candidate, no candidate twice, or `null` (that record is left out). With two records and one copy the user gives the copy to one record and `null` to the other. No directory is walked.
4. Otherwise: not found.
A sidecar record is recognised by the same steps on its own identity; it is never matched by stem (I8).

Folders not checked since the backup was made: the preview says so and offers "Scan first" (a job). A guess is never acted on, and nothing walks a library to search.

### 6.6 Folder mapping

- A backup root path equal to one of this install's roots of the same category maps to it.
- Any other root is asked about in the preview: "The backup's TV folder /mnt/media/TV is not one of your folders. Use which folder?" with the configured folders of that category to choose from, or "Leave these files out". The answer goes in `folder_map` on apply.
- An import never adds, removes or changes a library folder's path.

### 6.7 The plan and its outcomes (the preview)

The plan is a job (`backup_plan`) whose items are the records that need something. Its result is a plan with `preview_token` (stored in `params`, valid until applied or for one day). Per record one of these outcomes, counted and listed, with its words:

| Outcome | Words in the preview | Changes on Apply |
| --- | --- | --- |
| Already as in the backup | "Already as in the backup." | nothing |
| Will be renamed, moved, or both | "Will be moved: <from> → <to>" | one move (§5.4) |
| Match will be put back | "Match will be put back: <now> → <backup>" | a `match` row and the match change, in the same import |
| Not found | "This file is in the backup but mediaMaster can't find it." | nothing |
| In quarantine now | "In Quarantine now. Restore it from the Quarantine view." with a link | nothing (the import does not take files out of quarantine) |
| Cannot be told apart | "Several files match this one. Choose which one: <list>." When there are as many places in the backup as copies, "Any pairing gives the same result; the plan takes the one with the fewest moves." When there are more places than copies, the user picks which place each copy goes to (the plan never picks: a backup with two records and one copy on disk is "user picks") | nothing until the user picks |
| Refused: something at the target | "Something else is at <target>, so this file is not moved. It is not overwritten." | nothing |
| Refused: locked now | "Locked: unlock it first." | nothing |
| Refused: in use by a running job | "In use by a running job: <title>." | nothing |
| Refused: another filesystem | "The target is on another filesystem, so this file can't be moved safely." | nothing |
| Not in the backup (on disk, added since) | "Not in the backup. Left as it is." | nothing |
| Folder not checked since the backup | "This folder has not been checked since the backup was made. Scan first." | nothing |

The lists are paged from the server; the counts are exact (they are the plan's `job_item` counts).

### 6.8 Apply and the History change

- **Re-plan and Apply (I7).** `POST /backup/import/{plan_job_id}/plan {rules, folder_map, choices}` → 202 `{job}` (kind `backup_plan`): it re-plans from the upload kept for `plan_job_id`, and its result holds the new `preview_token`. `POST /backup/import/apply {plan_job_id, preview_token, rules, folder_map, choices}` → 202 `{job}` (kind `backup_import`), where: `rules` is the list of rule keys the user left ticked; `folder_map` is `{"<backup root path>": <library_root id> | null}` (null leaves those files out); `choices` is `{"<record uid>": <media_file id> | null}`, one candidate per record and no candidate twice (§6.5 step 3). When the upload is gone (its day is over, or it was applied), the answer is 404 "This preview has expired. Upload the backup again."
- **Token and choices (I5, N-B1).** The preview's `preview_token` has two parts. `inputs_token` is the hash of the backup file's SHA-256 with the `rules`, the `folder_map` and the `choices` of the preview; a choice made in the preview (a folder, a candidate, a rule ticked or unticked) builds a new plan and a new `inputs_token`. Apply sends the final `inputs_token` with its `rules`, `folder_map` and `choices`. When it differs, the whole Apply is refused with 409 ("Something changed since the preview. Preview again."). Each planned file step also stores its own `step_token` in its `job_item` (a hash of the step's `src`, identity, `dst` and outcome). At run time the job rebuilds each step; a step whose `step_token` differs, or whose file is now locked, claimed (§3.4) or moved, is refused for that file only, with outcome `stale` and the words "This file changed since the preview. Preview again to include it.", and the other files go ahead (prompt §9.2). Sorts and restores keep the whole-token rule (`history.token_of`). The uploaded backup is kept at `<data>/.mediamaster-tmp/import-<job>.mmbackup` until Apply or for one day.
- Order: the ticked rules are written first, each through its own function: a `setting` row for a setting, the `routing_rules` setting through a function that refuses any destination that is not a configured root (so a rule can never add a library folder, I9), and a flag row for a library flag (journaled, §5.2). Then the file moves, each through the restore step (§5.4) with its identity, journaled, `rename_noreplace`, locks checked again. Then the match rows. Then the lock rows. Tidy and routing then agree with the result.
- **Reverting the import** puts back each `setting` row only while the current value equals that row's `dst`; a row whose value the user has since changed is refused with "This setting was changed after the import, so it is left as it is". `_inverse` and `_run_steps` (`organize/apply.py`) gain the three cases: `setting` writes `src`'s value back under that test; `match` writes the previous match from `src` (JSON); `lock` sets the previous lock state from `hash`. Each is journaled first, with `undoes`. `movedir`, `setting`, `match` and `lock` join `REVERSIBLE_OPS` (`history.py:46`; `restore` never does, §5.5), so that `mark_reverted` counts them: without that an import that changed only rules would be marked reverted at once. `history._settle_pending` settles `setting`, `match` and `lock` as database-only rows: `done` when the database shows `dst`, otherwise `failed`.
- **One change** of kind `import`, title "Imported a backup from 12 Nov: 1,204 files renamed or moved", listing every step and every rule it changed. Revert (§5.5 window) puts every file, match and rule back: the reverse of each row in reverse order.
- Stop between files leaves the files already placed, in History, and the rest untouched; a second import finishes the rest (the outcome of the rest is recomputed, so already-placed files show "Already as in the backup").
- Importing the same backup twice finds everything "Already as in the backup" and offers nothing to apply.

### 6.9 API

- `POST /backup/export` → 202 `{job}`; `GET /backup/export/{job_id}/download`.
- `POST /backup/import` (the backup file as the raw request body, `application/octet-stream`; no multipart, so no new dependency) → 202 `{job}` (kind `backup_plan`); its result holds `preview_token`, counts and the first page of each outcome. `GET /jobs/{id}/items?state=&outcome=` pages the rest (Part 2's route; `outcome` is the key of §3.1).
- `POST /backup/import/{plan_job_id}/plan {rules, folder_map, choices}` → 202 `{job}` (re-plan, §6.8).
- `POST /backup/import/apply {plan_job_id, preview_token, rules, folder_map, choices}` → 202 `{job}`.
- `POST /backup/import/apply` returns 409 with the words "Something changed since the preview. Preview again." only when its `inputs_token` differs (§6.8). A file that changed since the preview is `stale` for that file alone, and the other files go ahead.

### 6.10 Cost

Planning costs database lookups and at most one fingerprint per file with none. A 50,000-file backup plans without walking any folder, as a job with an exact total. The preview pages from the server.

## 7. Folders (prompt §8.1; Part 3)

- **Data** (`0013`): `library_root.origin` String(10) (`folders` | `routing`) and `library_root.new_titles` bool. Backfill: the lowest id per category is `folders` with `new_titles` true; each routing destination is `routing` with `new_titles` false. `routing.is_main` and `views.folder_counts`'s "main" are replaced by these columns. Every caller of `is_main` moves to `new_titles`.
- **API.** `GET /libraries` → `{movie: [{key, id, path, new_titles, organize_in_place, deletions_allowed}], tv: […], anime: […], new: [{key, id, path}], warnings}`, plus the old fields (`folders` as today) until Part 6 (I10). `key` is `lr:<id>` for a library folder and `wr:<id>` for a New files folder (a `WatchRule`, `id` is its id). `PUT /libraries` takes the same shape; New files entries change the watch rules, library entries the `library_root` rows. The `folders` list is written with its validation (below). Existing `PATCH /libraries/{id}`, `DELETE /libraries/{id}` and `POST /libraries/{id}/scan` keep their paths.
- **Routing.** A new title (no folder yet for its identity) goes to the folder marked `new_titles` of its category, unless a routing rule (SPEC §6.3) matches first. A movie or series that already has a folder in one of its category's folders goes there: looked up by identity (an existing sorted file of the same identity), then by the planned folder name on disk. The series is never split.
- **Tidy in place** works inside each folder on its own and never moves files between two folders of the same category. A title found in more than one of them gets a note in the pane ("This show is in two of your TV folders: …") and is not merged.
- **Validation on save**, across all folders of every category: exists, writable, not inside or containing any other chosen folder, routing-rule folder or watched folder, one folder belongs to one category, no folder twice. Messages in plain words that name both folders. Keep the different-filesystem warning.
- **Removing a folder** asks first ("Stop using this folder? Files in it stay where they are. mediaMaster stops watching and sorting it."). Its files leave Files, its History rows stay. Refused while a job is running or queued in it.
- **Sidebar** (Part 5): a heading per category; each folder under it shown as its last two path parts (full path on hover), with live count and size (§4).

## 8. The file manager back end (prompt §8.2 to §8.8; Part 3)

### 8.1 Locks

- **Table `lock`** (`0013`): `id`, `path` (Text, unique), `kind` (`file` | `folder`), `dev` and `inode` (files), `uid` (files, nullable), `created_at`. Indexed on `path` and on `(dev, inode)`.
- **`is_locked(path)`** (`backend/mediamaster/filemgr/locks.py`) is the one function every planner uses. It is true when the path has a file lock, or any folder lock is a prefix of it (the path is inside a locked folder). The lookup is indexed, so it is cheap at 50,000 files. It returns a `LockInfo` (the stub of Part 2, §11.1), whose `by_folder` names the locking folder for the words "Locked by folder <name>".
- **The stub (I11).** Part 2 creates `backend/mediamaster/filemgr/locks.py` with `is_locked(path) -> LockInfo | None`, returning `None`, and every later planner imports that one function. `LockInfo` has `kind` (`file` | `folder`) and `by_folder` (the folder's name when the lock is inherited, else null). Part 3 fills it in; the signature does not change.
- **Following a file.** A file lock is keyed by path and carries the uid; the scan merge of §5.1 moves the lock's path with the file.
- **Lock and Unlock change no file.** Not a History change; preview mode does not apply. `POST /items/lock {selection, locked: true|false}`.
- **A lock stops**: sort, tidy, rename to the naming pattern, move, routing move, duplicate removal (a locked file can be the keeper, never the copy removed), compress and image optimizing, NFO and sidecar writing, quarantine cleanup, and any History revert, restore or Undo that would move it. Reading is fine.
- **Checked twice:** at plan and at run. A lock added between preview and Apply refuses that file with "Locked since the preview".

### 8.2 Rename

- **Name rules** (one path component): refuse `/ \ : * ? " < > |`, control characters, an empty name, `.` or `..`, a name ending in a space or a dot, and names over 255 bytes. NFC (SPEC §6.4).
- **Extension change** asks first: "Change the extension from .mkv to .mp4? The file may stop playing."
- **Never overwrite:** a name that exists in the folder, compared case-insensitively, is refused: "There is already a file called …".
- **Sidecars** that share the video's stem (subtitles with language and forced/sdh suffixes, .nfo, artwork) are renamed with it, and listed in the preview.
- **Folders:** the folder is renamed and every file below it keeps its row, with paths updated in one transaction, and a `movedir` row (§5.2). A library folder itself cannot be renamed here. Refused, touching nothing, when the folder or anything below it is locked ("Something inside this folder is locked: <name>. Unlock it first.") or claimed by a running job (§3.4). The order is: journal the `movedir` row, rename, then in one transaction rewrite `media_file.path`, `unit_path` and every `lock.path` under `src` to `dst` by prefix (`expected == src or startswith(src + "/")`, `LIKE … ESCAPE`). A kill between the rename and that transaction is settled by recovery, which rewrites the same rows (§5.2).
- **Case-only rename and clash (I15).** The clash check leaves out the item itself, so `a.mkv → A.mkv` is not refused by its own name. A case-only rename runs as two journaled `rename_noreplace` steps (`move` rows with the file's uid) through a hidden name in the same folder, `.<name>.mm-rename`. That hidden name is the user's file, not a partial copy, so no discard function accepts it (`discard_partial` accepts only `.mm-partial`), and nothing removes it. If the second step fails, the first is reversed (`rename_noreplace(tmp, original)`, journaled as `rollback`); if that fails too, the file stays at the hidden name and the row's error says where. Both `move` rows of the pair are journaled `pending` before the first rename runs. `recover_interrupted` settles a pair as one unit, before it settles single pending rows: when the first row is `done`, or `pending` with its `dst` present, and the second row is not `done`, the hidden file moves to the second row's `dst` when that is free (the second row then `done`), otherwise back to the original name (both rows `failed`, with the words). Test `test_case_only_rename_killed_between_steps_is_finished` (a kill after step 1 commits). `rename_noreplace` with equal source and target is never called.
- **Folder rename needs renameat2.** Without `renameat2`, `rename_noreplace` falls back to `os.link`, which cannot link a directory, so a folder rename would fail with `NO_SAFE_MOVE`. A folder rename therefore requires `renameat2` and is refused otherwise, with the words "This system can't rename a folder safely here, so the folder was not renamed."
- **Lock checkbox** "Lock it, so mediaMaster keeps this name", on by default; unchecked, "The next tidy may rename it back to the naming pattern."
- **Journal and History.** `move` rows before the rename, one change of kind `rename`: "Renamed 'a.mkv' to 'b.mkv'". Honours preview mode and its token.
- **Rename to the naming pattern** (C4): for several files or a folder, each identified and unlocked file is renamed, where it is, to what the naming pattern gives it, through the existing tidy planner (one implementation). The preview lists old and new names; not identified, locked or already right files are "skipped" with the reason. One change of kind `rename`.

### 8.3 Delete

- Always asks first: "Move 3 items to quarantine?" with the names (then "and N more"), the number of files including those inside folders, the total size, and "You can restore them from Quarantine until <date>." Buttons "Move to quarantine" and "Cancel" (Cancel focused; Escape cancels). In preview mode this dialog is the preview dialog with the same wording.
- **Never removes anything permanently.** Each file moves into quarantine on its own filesystem, through `rename_noreplace`, exactly as duplicates do (`executor._trash_target` and `_dispose(trash=True)`): `<parent of its library folder>/.mediamaster-trash/<date>/<path relative to that parent>`, not under `<data>`, which would be another filesystem and a folder the purge never sees. A file in a New files folder goes beside that watch rule's folder, so `_trash_target` takes that folder as a `LibraryRoot`-like object with `.path`. `history.trash_bases` is extended to the parents of the watch rule folders, so that the purge, the quarantine list and the summary see those files. This works when the duplicates' quarantine setting is off and in folders where "Deletions allowed" is off, because moving to quarantine is not a deletion. Only the retention purge, through the single deleter, removes files for good.
- Each file is journaled (`quarantine`, with size, mtime and fingerprint) before it moves. A video's sidecars go with it. Folders left empty are removed (`rmdir`). One change of kind `remove`: "Moved 3 files to quarantine", revertible.
- Refused per file, touching nothing: locked; outside the configured roots; changed since the dialog opened (the token does not cover mtime, `history.token_of` hashes `[op, src, dst, size, will]`, so the run also re-checks size and mtime before each move); in use by a running job; quarantine on another filesystem. Each refusal is listed in plain words.
- Deleted files leave the list. Their rows keep identity and match (`gone_at`, as Phase 8 does), so a restore brings them back as they were. `history._follow` (`history.py:760`) sets `gone_at` for a `quarantine` row of a `remove` change, as it does for `duplicates`.
- `POST /items/delete {selection, preview, preview_token}`.

### 8.4 Quarantine

- **Where:** a view in the Files sidebar (Part 5), with a live count and size; the sub-header's figure opens it.
- **API:** `GET /quarantine?why=&q=&limit=&offset=` (each item: journal op id, name, original path, quarantine path, size, removed_at, why, purge_after, and `kept` words: "Leaves quarantine on <date>" or "Kept while it's among your last N changes"). `POST /quarantine/restore {selection | op_ids, mode: "original" | "renamed" | "to_folder", folder?, preview, preview_token}`. Existing `GET /quarantine/summary` and `POST /quarantine/cleanup` remain.
- **Restore** uses the restore step (§5.4) through `POST /quarantine/restore` (Part 4; Part 3 builds the list only), and the Phase 8 code (`plan_revert` / `revert_ops`, extended, not forked). For a compressed file's original, Phase 9's restore (§5.6). One change of kind `restore`. Works for any recorded file still in quarantine, whether or not its change is inside the window. Refusals and their fixes as the prompt's §8.7 says.
- **Unrecorded files** inside a `.mediamaster-trash` folder (no journal row) are listed read-only: "No record of where this came from", with their path, and cannot be restored from the view.
- **Retention** stays as it is (`duplicate_trash_days`, and the 180-day journal retention). Settings › Quarantine holds the setting and the clearing (§9.6).

### 8.5 Selection and actions: one resolver

- **Selection object**: `{view, folder?, q?, filters?, ids?, except?}`. Small explicit selections send `ids` (up to 500). "Everything in this view" sends `view` with its `q` and `filters` plus `except` (the ids left out), never tens of thousands of ids.
- **One function** resolves a selection to media ids in order (`filemgr/selection.py`). Every batch action uses it: scan, sort, rename to the pattern, compress, optimize, test, look for duplicates, lock, delete, restore. A test asserts that a view query with filters and exceptions resolves to the same ids as listing that view (`GET /browse/files` with the same filters).
- **Actions** (all jobs except lock and the preview steps): `POST /items/scan`, `POST /items/sort` (sort the selection: the existing plan path), `POST /items/rename`, `POST /items/rename_pattern`, `POST /items/delete`, `POST /items/duplicates` (look for duplicates in the selection), `POST /items/compress`, `POST /items/optimize`, `POST /items/test`, `POST /items/check_compress` (the "Check what can be made smaller" job), `POST /items/lock`. Each one with `{selection, preview, preview_token}` where it changes files. `POST /items/restore` is not here: it is built in Part 4 with the restore that follows the file (§11.1).
- **Selection summary (I11).** `POST /selection/summary {selection}` → `{files, bytes, by_status: {…}, locked, folders}`, resolved by the same resolver, so the pane's "N items selected" and the count after Ctrl+A are exact. Built in Part 3.

### 8.6 List API: ordering, filters, compress facts

- **Extend `GET /browse/files`** (and `GET /browse/folder`, `GET /browse/groups` where they apply) with `order` (`name`, `size`, `changed`, `status`, `saving`) and `dir` (`asc`, `desc`), and filters `status`, `kind`, `library`, `locked`, `compress` (`can_shrink`, `queued`, `compressed`, `skipped`, with `skipped_reason`). Ordering and filters are on the server, paginated, with the scale fixture as the test.
- **Preferences.** The last-used filters and column order are stored in the `setting` table as `files_prefs` (JSON). The backup's C9 rule reads it.
- **Row facts** for each file row, from one left join on `compress_candidates` by `path` and the latest `compress_jobs` row by path: codec, resolution, bitrate, estimated saving or test result, and the compress state chip with its reason.

### 8.7 How compress facts reach a Files row, and how images are reached

- Candidates are keyed by path and not joined to `media_file` today. The join is by path (as above). A candidate whose path has no `media_file` row (an image) is shown only in the Files compress views ("Pictures to optimize", and the compress filter) as a row with `kind = image`; it is not in the ordinary folder views, which stay videos only (a deliberate limit, recorded in §12).
- The pane shows "what was checked and measured" for a compressed file from Phase 9's stored quality result (the same fields the Compress screen shows today).
- The Compress screen's candidates table becomes these row facts; its Scan becomes "Check what can be made smaller" (a job); its Queue card becomes the activity bar; its Totals card moves to Settings › Compress (saved so far, purge), and the Quarantine view (originals waiting).

### 8.8 Download and source links

- **Download** `GET /files/{id}/download`: `Content-Disposition: attachment`, with the file name (RFC 6266 `filename`, and RFC 5987 `filename*` for non-ASCII names), HTTP Range (206), the same auth as every endpoint, only files known to the database whose real path is inside a configured root. Unknown id: 404. A path outside the roots: refused (403). No zips.
- **Source links** (`GET /files/{id}` adds `links: [{label, url, kind: "episode"|"series"|"movie"}]`). URLs are built on the server, one function per source in its provider module (`sources/tmdb.py`, `sources/omdb.py` for IMDb, `sources/anilist.py`, `sources/anidb.py`, `sources/jikan.py`, `sources/kitsu.py`, and the local dataset in `anime/datasets.py`; TVmaze and TVDB are built in their own modules under `sources/` by Part 3, which adds one URL function per module). Only `https` URLs built from stored IDs. Templates as the prompt's §8.3 lists them, recorded in `docs/providers.md`, with "not live-verified" where the build cannot reach the site. A test asserts that a non-http value is never returned.

## 9. The three screens (prompt §7; Part 5; UI_SPEC v4)

### 9.1 Layout

- **1280 px:** header (56 px: Files · History · Settings, the Preview mode switch, the search box on Files); sub-header (one line, 36 px); activity bar (one line, 44 px when quiet, the opened list above it when open); then the content. Files: sidebar 240 px, list flexible, pane 360 px.
- **390 px:** the header links and the sub-header stack; the sub-header wraps or scrolls inside itself; the activity bar sticks under it; the sidebar becomes a "Views" sheet opened from the header; the pane is a sheet; the list is full width; no sideways scroll; touch targets 44 px.
- Routes: `/` (Files), `/history` (History; `?kind=`, `?file=`/`?folder=` filter), `/settings`. `/compress` redirects to `/?view=compress&kind=video` (the compress view; `kind=image` for pictures), `/quarantine` to `/?view=quarantine`, `/activity` to `/history`, `/sorted` and `/duplicates` as today. Parameter names are fixed (I11): `view` is the view (`compress` and `quarantine` among them), `kind=image|video` is the kind of file in the compress view, and `compress=` is only the state filter of §8.6 (`can_shrink`, `queued`, `compressed`, `skipped`). Nothing else uses `compress=`.

### 9.2 Sub-header (C7)

- One line under the header on all three tabs: for each library its name and total size (sum over its folders, §4), then "New files" (only when a New files folder is set), then "Quarantine". Example: "TV 1.84 TB · Movies 3.20 TB · Anime 612 GB · New files 48.1 GB · Quarantine 12.4 GB".
- Each figure is a real button or link. It opens the library or the Quarantine view in Files. Its hover and screen-reader text add the file count, each folder's size and the "checked" time.
- "Not checked yet" is shown until a library has been checked, never 0.
- Sizes use one unit rule everywhere: three significant digits, binary units as the app already uses.

### 9.3 Activity bar (C6)

- Under the sub-header, on every tab, the same place. Quiet: "Nothing is running". Active: the job's title, the file it is on (cut in the middle), the bar (`role="progressbar"` with `aria-valuenow`), the words "40 of 120 files · 31.2 of 96.0 GB · 80 files and 64.8 GB left · about 12 min left", and Pause or Resume and Stop. "Counting…" with the count so far, and no percentage, until the total is known. Paused: the reason in the server's words and what Resume will do.
- Opened (a "Jobs" control): the waiting jobs in order, the other running jobs, and the recently finished with their results and a link to their History change. Each waiting or running job has Pause, Resume and Stop and nothing more.
- No button starts work. A live region repeats progress at most every 10 s. The bar's three buttons are at least 44 px on touch. The keyboard reaches the bar with one documented shortcut, **F8**, which moves focus to the bar; from there Tab reaches its controls. Alt+letter keys are not used: on Windows and Linux they open browser and system menus (a Minor finding of the review).

### 9.4 The menu (the one place to act; C5)

- **Opens** on a folder row, a file row, a selection of several files or folders, a sidebar folder, a library heading and a row of Quarantine or History. Mouse: right-click (a row outside the selection is selected alone first; inside it is kept). Keyboard: Shift+F10 or the Menu key on the focused row; the list header's and the pane's "Actions" button. Every row has "More actions" (⋯). Touch: a long press on a row, or "More" on the selection bar; it opens as a sheet from the bottom.
- **The order and the items (I12, prompt §8.5).** Only items that apply to the selection are shown; the groups are in this order.
  1. What mediaMaster does: **Scan**; **Sort** ▸ (Sort this file, or Sort the N ready files; Change match; Undo); **Rename** (F2, one item) and **Rename to the naming pattern** (several files or a folder, C4); **Look for duplicates**; **Remove the approved duplicates**; **Filter** ▸; **Compress** ▸ (Check what can be made smaller; Test compression; Compress video (audio and subtitles untouched); Optimize images (lossless); **Restore original**).
  2. The file-browser basics: **Watch** (one file); **Lock** or **Unlock** (Lock when any selected item is unlocked, otherwise Unlock); **Download** (one file); **Show history**; **Delete** (Del).
- **For a folder** (in the list or the sidebar): group 1 and 2 items that apply to a folder: Scan, Sort the N ready files, Rename to the naming pattern, Rename (F2, for a folder that is not a library folder), Look for duplicates, Remove the approved duplicates, Filter, Compress, Lock or Unlock, Show history, Delete. A library folder: its Rename and Delete are disabled with "This is one of your library folders; change it in Settings" (not Remove, which the Folders card does).
- **For several files:** the same actions that apply, with "Rename" disabled ("Rename one item at a time, or use Rename to the naming pattern"), Watch disabled for several, Download disabled for several, plus Lock or Unlock and Delete.
- **For one file:** Watch; Sort this file; Change match; Undo; Rename (F2); Rename to the naming pattern; Compress ▸ items (including Restore original when the file is compressed); Look for duplicates; Remove the approved duplicates when it is in an approved group; Lock or Unlock; Download; Show history; Delete (Del).
- **For a sidebar folder or library heading:** Scan, Sort all ("Sort all" is Sort on a library heading or on Left to sort), Check what can be made smaller, Look for duplicates, Filter ▸, Show history.
- **For a quarantine row:** Restore, Restore to…, Watch, Download, Show history. No Rename, Lock or Delete.
- **For a History row:** Revert or Restore (as the History list offers), Show history for the file.
- **Disabled items keep their reason:** "Download one file at a time", "Folders can't be downloaded; open the folder and pick a file", "Locked: unlock it first", "This is one of your library folders; change it in Settings", and the server's words for Compress.
- **Behaviour:** `role="menu"`, `menuitem`s, real submenus (Right opens, Left closes), Home and End, Enter, first-letter jump; Escape closes and returns focus to where it was opened from; flips up or left near the edges; closes on outside click, scroll, resize or view change, but not on a live update; items 44 px tall on touch.

### 9.5 Files: list, selection, pane, row colours

- **List header:** the view title and count; search; the chips of active filters (each removable); when something is selected, "N selected" and one "Actions" button. No other action buttons.
- **Columns:** name (with a lock icon and the word "Locked" beside it when locked), status chip, size, changed, compress state (in the compress views), saving. Each column header is a button that sets the order; `aria-sort` and an arrow show the order.
- **Selection:** Explorer rules (prompt §8.2): click, Ctrl and Shift clicks, the selection box with its 4 px threshold, auto-scroll within 40 px of the edges, keyboard (arrows, Shift, Ctrl+arrows and Ctrl+Space, Home, End, Ctrl+A, Escape, Enter, F2, Delete, Shift+F10, `/`). Touch: a long press starts selection mode with a checkbox on each row and a bottom bar "N selected · More". Colours: selected `#DCE7FA`, hover `#F0F4FA`, focus a 2 px accent outline, selection box border 1 px `#1F5FD1`, fill `rgba(31, 95, 209, 0.15)`.
- **Sorted rows** get background `#F3F9F5`; unsorted rows stay `#FFFFFF`; selection and hover win; the status word stays (§6 tokens).
- **Pane:** one file: the player area, the stills, the status chip, the Matched-to block with its links (§8.8), "Where it is now", "Where it will go" and facts. Several items: "N items selected" with total size, counts by status, locked count, and the "Actions" button.

### 9.6 Settings (prompt §7.5)

- **Folders** card: four lists (Movies, TV, Anime, New files), each row a path box, Browse and Remove, "Add another … folder", the "New titles go here" radio.
- **Compress** card (everything of UI_SPEC v3 §4's Compress list, plus saved so far and Purge now with what it would free).
- **History** card: "How many recent changes you can undo", with a help line: "A later move or rename of a file does not stop an earlier change from being restored."
- **Quarantine** card: quarantine on or off with its question; how long files are kept; what is there now (count and size); "Clear old files from quarantine".
- The Advanced card loses these controls. The "Activity" card goes. The clearing actions keep their confirmations and preview, and run as jobs.

### 9.7 History tab (prompt §7.4)

- Everything of UI_SPEC v3 §8 that still holds, with the following changes: each row's title; a `file` or `folder` filter ("Show history" sets it); the pane shows, for each file of a change, "Now at …" when it differs from where the change left it; the preview lists each step as "From (where it is now) → To (where it was)"; a file that cannot be found or told apart shows its §5.8 words; superseded steps are marked.
- A change made of a `restore` row (a file brought back from quarantine) has no Revert. Its pane shows the NOT_REVERTIBLE_RESTORE words of §5.5 ("Files brought back from quarantine can't be taken back as one change. To send them to quarantine again, delete them. To put a file back where it was before, use 'Restore this name and place' on an earlier change of that file."). Deleting the file again is the way to send it back to quarantine.
- Header buttons **Export backup** and **Import backup** (this tab's own; not Files actions). Export: a confirmation with "How your content is organized: names, folders, matches and rules. No media.", runs as a job, ends in a download. Import: the file, then the preview dialog (plan: counts; the lists by outcome, §6.7; the rules as sections, ticked, C8; the folder mapping questions, §6.6), Apply runs as a job; the result links to its change, which is a row of the History list with Revert.
- The banner keeps "You can revert your last N changes" and the quarantine line, and has no setting controls: the number and clearing are in Settings, one link away.

## 10. Migrations and the tests

### 10.1 Migration chain

| Number | Part | Changes | Downgrade |
| --- | --- | --- | --- |
| `0012_activity` | 2 | `job`: `kind` to String(24), `status` to String(12), new columns of §3.1; `job_item` table, with `outcome`; `size_total` table, created empty (the migration does not walk a library; the figures fill in at the next scan of each folder, and the sub-header says "Not checked yet" until then) | drops the new tables and columns (SQLite: table rebuild) |
| `0013_identity_folders_locks` | 3 | `media_file.uid` (unique, backfilled with uuid4 hex) and `media_file.parent_uid` (nullable); `journal_op.uid`, `dev`, `inode`, `fingerprint`, indexes `journal_op(uid, id)` and `journal_op(op, id)`; `lock` table; `library_root.origin`, `new_titles` (backfilled per §7) | drops them; `uid` columns removed |
| `0014_restore_backup` | 4 | `journal_op.superseded_by` (String(32), nullable); no table for the backup (the file is the record) | drops `superseded_by` |

The `setting` table holds `install_id` and `files_prefs`; no migration needed. Each migration has a tested downgrade on a database that has routing folders and history (Part 3 and Part 4 tests).

**Backfill for rows written before this phase (§5.7).** No bulk backfill of journal rows is done. Their uids are absent (legacy: followed by `media_file_id` and path, as §5.3 says). `media_file.uid` is backfilled for every existing row in `0013` (a row-by-row update in the migration, no walk of any folder). The downgrade of `0013` removes the columns; the `uid` values are lost on downgrade, which is why `0013`'s downgrade test runs on a database with routing folders and history.

### 10.2 Tests

Test files and their subjects. Each part writes its tests first. The tests named in the prompt's §10 are the list; these are the file names the check script runs.

| File | Part | Subject |
| --- | --- | --- |
| `tests/test_p10_activity.py` | 2 | accuracy sequence per kind; Pause and Stop per kind with snapshots of tree and journal; a reload and a restart at each state; a killed step is settled; queue order and "no two jobs change one root"; locked files skipped (once Part 3's lock exists: marked skip here); preview mode and tokens unchanged |
| `tests/test_p10_events.py` | 2 | `seq`, `epoch`, `resync` on overflow; a dropped event or a reconnect is noticed and repaired; snapshot after reconnect |
| `tests/test_p10_sizes.py` | 2 | §4's three tests; the only-writer grep test; the quarantine total |
| `tests/test_p10_footprint.py` | 2 | idle thread count and RSS; no timers while idle |
| `tests/test_p10_folders.py` | 3 | §7's tests (two Movies and two TV folders saved and read back; nested, duplicate and cross-category refused with names; new titles to the "New titles" folder; a new episode into the second TV folder; tidy never moves between two TV folders; migration backfill and downgrade with routing folders) |
| `tests/test_p10_lock.py` | 3 | §8.1: Sort, Sort all, tidy, rename to pattern, the watcher, duplicate removal, NFO, revert, restore, Undo and compress each leave a locked file untouched (tree snapshot before and after); a lock added between preview and Apply refuses; after Unlock handled again |
| `tests/test_p10_rename.py` | 3 | §8.2 tests |
| `tests/test_p10_delete.py` | 3 | §8.3 tests |
| `tests/test_p10_quarantine.py` | 3 | §8.4 tests |
| `tests/test_p10_selection.py` | 3 | §8.5 resolver |
| `tests/test_p10_listapi.py` | 3 | ordering and each filter against the scale fixture, paginated; compress facts join |
| `tests/test_p10_download_links.py` | 3 | §8.8 |
| `tests/test_p10_identity.py` | 3 | §5.1: the merge of a moved file (a file moved between two watched folders, a file moved outside the app and scanned), the same-inode-reuse test (no merge, no restore), uniqueness (more than one candidate: no merge) |
| `tests/test_p10_follow.py` | 4 | §5 tests, all of the prompt's list, including the compress-then-rename-folder-then-purge test (B1) and the chain's `movedir` and `swap_in` steps |
| `tests/test_p10_backup.py` | 4 | §6 tests, all of the prompt's list |
| `tests/test_p10_migration.py` | 2, 3, 4 | each migration's upgrade and downgrade on a database with jobs, routing folders, history and locks: `0012` (Part 2), `0013` (Part 3), `0014` (Part 4) |
| `tests/test_p10_ui_static.py` | 5 | no `window.location` to `/compress` tabs; sub-header and bar in the layout; no action button in bar, list header or pane (a static scan of the built components) |
| `tools/ui_files.cjs` | 6 | the browser checklist (§11 of this plan, the prompt's §10) |

Existing tests that call the endpoints of §3.9 keep passing with `?wait=true`. Phase 8's and Phase 9's revert and overlap tests are rewritten to §5.5, and each rewritten one is listed in `session-notes.md` with its old and new wording.

### 10.3 Fixtures

`tests/p10_fixtures.py` (Part 2) builds a fixture tree in `tmp_path` (Linux filesystem only): library folders with generated videos (ffmpeg `lavfi` short clips or byte-generated files of set size where ffprobe is not needed), sidecars, a quarantine folder, and a journal. The scale fixture is the same generator with a flag (`scale="large"`, 5,000 files in tests; 50,000 only when `measure.sh --50k` is run, as the prompt says). Byte-identical files come from a seed.

## 11. What each part checks, and the check script

`tools/check_phase10.sh` is the single script. It takes a part argument (`1`, `2`, `3`, `4`, `5`, `6a`, `6b`). Each part runs its test files in **groups**, one pytest call per group, as its implementation prompt's Check lines name them (a group is one file or a few files, each group under 180 s on 2 CPUs; the Part 3 and Part 4 groups are split so that the Part 2 activity and sizes tests, whose real pauses are slow, run in a group of their own). Each call is written with `--junitxml=<log under /tmp>`, and the script prints one line per test case read from those files: `PASS  part N: <test id>`, `FAIL  part N: <test id>` (with the first lines of its failure), or `SKIP  part N: <reason>`. A `-k` filter is not used; each item names its test by its full id, and a test id that matches nothing is a FAIL (exit code 5 is not hidden). Unbuilt parts print exactly `SKIP part N: not built yet`. A final `SUMMARY: P passed, F failed, S skipped in T s`. The exit status is non-zero on any FAIL. Every part alone runs in under 180 s on 2 CPUs; Part 6 is split into `6a` (`tools/ui_files.cjs`) and `6b` (the earlier checklists, each run from its own script) for that reason (I13).

Items per part (the implementation prompts repeat their own):

- **Part 1 (real now):** the plan, the UI_SPEC v4 draft and the five implementation prompts (`phase10-opus-part2.md`, `phase10-opus-part3.md`, `phase10-opus-part4.md`, `phase10-ui-part5.md`, `phase10-part6.md`) are committed; no `backend`, `frontend` or `tests` file changed in a part 1 commit; the plan names C2 to C9; the plan has the per-kind table (rows beginning `| scan |`, `| sort |`, `| compress_video |`, `| backup_import |`, `| maintenance |`); each implementation prompt names its test files and its check items; the rules of §11 of the prompt are named in each implementation prompt; the response to the review (`docs/plans/phase10-plan-review-response.md`) names each finding; every route and field named by the review's I11 is assigned in §11.1.
- **Part 2:** `uv run pytest tests/test_p10_activity.py tests/test_p10_events.py tests/test_p10_sizes.py tests/test_p10_footprint.py -q --junitxml=<log>` (one pytest call; items read from the junit file); `tests/test_single_deleter.py` still passes; `alembic` upgrade and downgrade for `0012`.
- **Part 3:** `tests/test_p10_identity.py`, `tests/test_p10_folders.py`, `test_p10_lock.py`, `test_p10_rename.py`, `test_p10_delete.py`, `test_p10_quarantine.py`, `test_p10_selection.py`, `test_p10_listapi.py`, `test_p10_download_links.py`; migration `0013` upgrade and downgrade.
- **Part 4:** `tests/test_p10_follow.py`, `tests/test_p10_backup.py`; the Part 3 files that a restore or an import depends on (`tests/test_p10_lock.py`, `tests/test_p10_identity.py`, `tests/test_p10_migration.py`), and the Part 2 files `tests/test_p10_activity.py` and `tests/test_p10_sizes.py`, each in a group of its own (Part 4's Check lines name the groups); the rewritten Phase 8 and 9 overlap tests, named here: `tests/test_history.py::test_overlap_blocks_the_older_change_and_revert_both_works`, `tests/test_compress_history.py::test_overlap_sort_then_compress`, `tests/test_compress_history.py::test_compress_change_is_blocked_by_a_newer_sort_of_the_new_file`, `tests/test_phase8_review.py::test_old_undo_endpoints_refuse_too_old_backfilled_and_overlapping`; and migration `0014`.
- **Part 5:** `npm run typecheck` and `npm run build` clean; first-load JS gzip within 300 KB, measured by the Phase 9 measurement (`check_phase9.sh` item 20, about 104 KB today; no new bundle script, I-minor); `tests/test_p10_ui_static.py`.
- **Part 6a:** `tools/ui_files.cjs` (the browser checklist, SKIP when Chromium or Playwright is missing).
- **Part 6b:** `tools/ui_acceptance.cjs`, `ui_history.cjs`, `ui_compress.cjs` updated and run from their own scripts, each under 180 s (`check_phase8.sh` runs `ui_history` with a 270 s timeout today, so it is run from its own script with its own timeout and its counts do not go down without a line saying why). Test helpers and tools that read `GET`/`PUT /libraries` (`organize_util.py:71`, `dup_util.py:26`, `compress_util.py:327`, `check_phase3.sh:175`, `check_phase6.sh:178`, `check_phase8.sh:151,227`, `measure.sh`, `check_phase9_live.py`, `docker/smoke.py`) are updated here (I10).

### 11.1 Who builds what (I11)

Every route, field and table the prompts name is built by one part. A part that uses another part's piece says so.

| Item | Built by | Notes |
| --- | --- | --- |
| `activity` tables, the registry, `GET /activity`, `GET /sizes`, `/jobs/*`, the `job` events, `resync` | 2 | §3.1, §3.6, §3.7 |
| `job_item.outcome` (column) | 2 (in `0012`) | filled by Part 4 |
| `size_total` and `sizes.*` (the only writer), the sizes events | 2 | §4 |
| `filemgr/locks.py` `is_locked` stub (returns `None`) | 2 | filled by Part 3 |
| `media_file.uid`, `parent_uid`, journal identity columns, `(uid, id)` and `(op, id)` indexes | 3 (in `0013`) | §5.1, §5.2 |
| The scan merge (§5.1) and the identity writers (§5.2) | 3 | every existing writer |
| `lock` table, `is_locked`, `POST /items/lock` | 3 | §8.1 |
| `library_root.origin`, `new_titles`, `GET`/`PUT /libraries` lists, the folder validation | 3 | §7 |
| `POST /items/scan`, `/items/sort`, `/items/rename`, `/items/rename_pattern`, `/items/delete`, `/items/duplicates`, `/items/compress`, `/items/optimize`, `/items/test`, `/items/check_compress` | 3 | §8.5 (each as a job) |
| `POST /selection/summary` and the resolver `filemgr/selection.py` | 3 | §8.5 |
| `GET /quarantine` (list, filters, paging) | 3 | §8.4 |
| `POST /quarantine/restore`, `POST /history/ops/{op}/restore`, `POST /history/{change}/restore`, `POST /items/restore` | 4 | §5.4, §8.4, §8.5 (they need `plan_restore`) |
| `GET /history` with `file=`, `folder=`, a `now_at` per file step, `superseded` on a change | 4 | §5.5, §7.4 (Part 5 consumes them) |
| `POST /backup/export`, its download, `POST /backup/import`, `POST /backup/import/{plan_job_id}/plan` (the re-plan), `POST /backup/import/apply`, the rules writer that refuses non-root destinations | 4 | §6 |
| `GET /files/{id}` links and `GET /files/{id}/download` | 3 | §8.8 |
| `GET /browse/*` ordering, filters, the compress facts join | 3 | §8.6 |
| The Settings cards, the sub-header, the bar, the menu, the Quarantine view, the History tab's export and import buttons | 5 | §9 |
| `POST /compress/purge` run-time re-check, the nightly clearing as `quarantine_clear` | 2 | §3.8 |

Every check runs under 180 s on 2 CPUs. Items that cannot run on a machine print SKIP with the reason, never PASS.

## 12. Ambiguities and the safer choice taken

| Ambiguity | Choice taken | Why |
| --- | --- | --- |
| The prompt's §3 says Rename in the list header; §7.3 says menu only | Menu only (C5) | His 18:13Z words |
| Read-only jobs after a restart: continue by themselves, or stop | Stop, with the restart reason; the user starts them again. Exception: speech detection (its setting) | A scan that reads a 50 TB share should not resume unseen; the user decides |
| Pause of a compress encode on Windows | Waits for the current file, stated in words | Windows has no portable suspend; the product runs on Linux (Unraid). Recorded in §13 |
| A file sits in an identity clash after a scan (two identical files, one gone) | No carry; "cannot be told apart" at restore | §5.1 (the merge needs a unique key) |
| Ordinary folder views show videos only | Images appear in the compress views only | The prompt does not say images belong in folder views; changing that widens the list's data |
| A rename, delete or restore of one file | Still a job (one item) | Uniform bar, uniform History, uniform Stop |
| Stop asks | Asks whenever work is thrown away, else never | Prompt's rule |
| `with_newer` | Accepted and ignored | Old clients keep working; tests rewritten |
| Backup records the library flags of folders (C9) | Included as rules, not paths | An import never changes a folder path |
| `wait=true` shape | Old fields at the top level plus `job` | Keeps the older tests' reads |
| The Part 1 model | Haiku 5.5 (the 18:30Z rule), not Fable 5.2 (the phase table) | The 18:30Z rule supersedes the table, per `session-notes.md` |
| Duplicates: several roots per job | The job holds every root it touches, in id order | No deadlock, no second writer in one folder |
| **Fix pass (review of 2026-11-29, `docs/audits/2026-11-29-phase10-plan-review.md`).** Pause during `checking` | Not offered; the bar says when it will be (§3.4) | The gate's wall-clock limit keeps running while suspended, so a pause would fail the job (I1) |
| Stop on a suspended encode | SIGCONT, then SIGTERM, then SIGKILL after a few seconds (§3.4) | A stopped process does not act on SIGTERM until continued (I1) |
| Copy pause | Chunked 4 MiB copy with the pause checked between chunks (§3.4) | The 2 s pause rule holds for a large copy; the alternative (pause between files only) was not chosen |
| Stale apply | Sorts and restores: the whole apply is refused (409) when the token differs (`history.token_of`). Imports: the whole apply is refused only when the inputs token differs; a file whose step changed is `stale` alone, with its words (§6.8) | The code's rule for sorts and restores; prompt §9.2 for imports (N-B1), so no import deviation is recorded |
| Compress paused at restart | Paused in every mode, not only preview mode (§3.8) | A writer must not resume unseen; a change from Phase 9's behaviour, recorded in `session-notes.md` as a deviation |
| Original's identity after a compress | `orig-<uid>` (§5.2) | Keeps the original's rows out of the file's chain |
| Folder rows superseded | Never (movedir rows are followed by prefix, §5.5) | A folder rename is shared by other files |
| New files identity | `wr:<WatchRule id>` keys and `new` entries of `GET /libraries` (§4, §7) | New files is a WatchRule, not a library_root (I9); no new library_root rows |
| Old API answers until Part 5 | Synchronous answers as today, `?async=true` for 202 (§3.9) | Keeps checks 6, 8 and 9 green while the old frontend runs (I10) |
| Activity bar shortcut | F8 focuses the bar (§9.3) | Alt+letter keys open browser menus (Minor) |
| Import choices | A choice in the preview is a new plan and token (§6.8) | Apply rebuilds the plan with the same inputs, so the token is checked once |
| Single cross-filesystem case in tests | Written as "copied and the original removed outside the app, so the inode is new on the same filesystem"; an actual `EXDEV` move is refused with §5.8's words (I16) | `rename_noreplace` raises EXDEV and `tmp_path` is one filesystem; listed in `session-notes.md` as a deviation from prompt §10 |

## 13. Not verified, and what it depends on

- Pause of a hardware encoder (Quick Sync, NVIDIA) and on Unraid's shares; Windows pause as in §12.
- Real kill or power loss mid-job (forced in tests only).
- Folder sizes against changes made by other programs between scans.
- Identity across real network mounts (device and inode change on Unraid's shares): only size plus fingerprint is proven, on a local filesystem.
- Fingerprints that differ only in the middle of a file (the fingerprint reads the first and last 1 MiB).
- A backup imported on a second real install with different folder paths; a 50,000-file backup (export time, planning time, the paged preview).
- Time-left figures on real media.
- Source link templates for sites the build cannot reach ("not live-verified", `docs/providers.md`).
- Docker: no Docker in this environment.
- Anything the per-kind table marks as decided without a test (it is listed in the tests of §10.2 as far as the plan can say).
- Browsers other than headless Chromium; a real phone (long press, sheet); dark theme.
