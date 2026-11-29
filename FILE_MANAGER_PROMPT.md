# Claude Code prompt: Phase 10, everything in Files (one screen for all work, live activity bar with Pause / Resume / Stop, live folder sizes, file manager)

You are working in the mediaMaster repo: FastAPI + SQLAlchemy/Alembic backend in `backend/mediamaster`, React 19 + Vite + TanStack Query frontend in `frontend/src`. SPEC.md and UI_SPEC.md are the source of truth; this prompt amends them. The phase records its result as SPEC 0.8 and UI_SPEC v4 (or the next free versions, if Phase 9 took those).

Read in this order before changing anything: `session-notes.md` (its Build environment section overrides this prompt, including where things run and which model builds what; its newest Decisions lines override this prompt where they are later than 2026-11-29T17:56Z), then this whole prompt, then the files named in §3.

Written 2026-11-29 from Jalon's 08:30Z request; revised the same day for his 17:56Z request, which changes the shape of the app. Phase 10 has not started. It builds on Phase 8 (History, quarantine, preview mode) and Phase 9 (Compress, including the "no lost frames or picture quality" gate and the polish pass over existing screens, both still being built when this was written).

## 1. Goal, in Jalon's words

Jalon owns the project. At 2026-11-29T17:56Z he wrote:

> "Compress shouldnt be a separate tab than files, you should be able to sort, filter, compress, de-duplicate, and rename media all in the files tab, adding more tabs make the software take longer to use, like the filebrowser, everything should be able to be done in the file tab. Move compression and history / quarntine settings to the settings tab Also ensure buttons and text in buttons are inline and borders are fully completed, the ui on some elements still looks a bit weird. Also let users see live the amount of data in the media parent folder, data updates should update on the UI live and we should have a live and accurate progress bar with a resume and pause button so we can see whats going on whenever media master is doing something and exactly how much more is left and the choice to pause, resume, or stop the current job"

At 17:35Z he also wrote: "Ensure compression doesnt lose fps or video quality". Phase 9 builds that (a verification gate in the backend). Phase 10 keeps it intact and shows its results.

What he is asking for, and why. Use this to decide wherever the prompt is silent:

- **Fewer places to go.** A file browser has one window: you find the files, select them and act on them there. Every extra tab is a place the user has to learn and travel to. So there are two tabs, Files and Settings. Files is where all work happens. Settings is where every setting lives. Nothing else is a destination.
- **Always see what the app is doing, and be able to stop it.** mediaMaster moves, deletes and re-encodes a media library. The user should never wonder whether it is busy, on what, or for how long, and should be able to pause, resume or stop it at any moment without harming a file.
- **Numbers that can be trusted.** Sizes, counts and progress change on screen as things happen, and they are right. A bar that guesses is worse than no bar.
- **A finished look.** Every button reads on one line and every border closes.

The eight requirements this phase delivers:

1. **Two tabs only: Files and Settings.** The Compress and History screens stop being tabs. Their routes redirect into Files.
2. **Everything is done in Files.** Sort, filter, compress, de-duplicate and rename act on whatever is selected there, through the multi-select, drag-select and right-click menu of §8, without leaving the screen.
3. **History and Quarantine are views inside Files** (see §2 for the one open choice), where a change can be reverted and a file restored.
4. **Settings holds every setting**: compression, History (how many changes can be reverted) and Quarantine (how long files are kept, clearing), as cards in the Settings page's style.
5. **Live folder sizes**: for each media parent folder and each library, how much data it holds (size and number of files), following changes as they happen, accurate and cheap.
6. **The UI updates live**: lists, counts, statuses, sizes and progress, with no reload, over the existing server-sent events.
7. **One activity bar for everything mediaMaster does**, with exact progress and Pause, Resume and Stop. This is new backend architecture (one activity model that every worker reports to), not a UI strip.
8. **The polish rule** on every control this phase builds or rebuilds: a button's label is on one line, centred, inline with its icon and with the controls beside it; every border is closed on all sides at every corner.

## 2. The one open choice: where the History and Quarantine lists live

**Default, to be built unless Jalon said otherwise: History and Quarantine are views in the Files sidebar, below the folders, the way Trash sits in a file browser's sidebar. Selecting one shows its list in the Files main area with the header, sidebar and activity bar unchanged. The other choice: the two lists are sections of the Settings page, each directly under its settings card, and the Files sidebar has no entry for them.** Jalon was asked at 18:03Z which he prefers and had not answered when this was written. Before the plan (Part 1) and again before the Files screen is built (Part 4), look in `session-notes.md` (Decisions and Open questions, lines after 17:56Z) for his answer and follow it. If there is none, build the default and record under Open questions that it is waiting for him. To flip the choice, edit this paragraph only: everything else in this prompt says "the History view" and "the Quarantine view" and holds for either placement. Build both lists as self-contained components that take no layout from their surroundings, so moving them later is a change of where they are mounted and of two redirects, nothing more.

## 3. What exists today

Seen on 2026-11-29 at commit `1b1d467` (Phase 9 after its second fix pass; the quality gate and the polish pass were not in yet). Re-check each point in the code before relying on it, and read what the quality pass and the polish pass added.

**Navigation.** Four lazy routes in `frontend/src/App.tsx`: `/` (Browse), `/compress`, `/history`, `/settings`. `HeaderLinks` (`components/PreviewSwitch.tsx`) shows Files · Compress · History · Settings. `/sorted`, `/duplicates` and `/activity` already redirect.

**Files** (`pages/Browse.tsx`, `components/VirtualList.tsx`, `components/PreviewPane.tsx`, `organize/views.py`).
- One selected row (`selected: number | null`), arrow keys, Enter runs the primary action, rows 56 px, virtualized, paginated on the server. Folder views list folders, then files; status views group files by series.
- The list shows video rows only (`MediaFile.role == "video"`). There is no column ordering in the UI and no filter beyond the sidebar views and search.
- "Sort all N ready files" and the per-file actions are in the list header and the preview pane. Duplicates are a sidebar view with `DuplicatesBar` and a compare view in the pane.
- The pane has a "Season · Episode · Title" line and "Matched by" as `source · N% sure`, with no link to the source. `Identity` has source, ext_id, title, year and external_ids (JSON).
- Nothing renames, locks, downloads or deletes a file at the user's request.

**Folders.** `LibraryRoot` (category, path unique, organize_in_place, deletions_allowed). The Folders card and `GET/PUT /libraries` hold one path per category plus one New files path. Extra folders exist only as routing-rule destinations (`organize/routing.py`); `routing.is_main` and `views.folder_counts` treat the lowest id per category as the main folder. The destination is chosen in `organize/plan.py` through `libraries.root_for`, else `routing.pick_root`. `folder_counts` returns file counts (total, sorted) per folder and no sizes. No endpoint returns how much data a folder holds.

**Compress** (`pages/Compress.tsx`, 1,110 lines; `compress/service.py`, `scan.py`, `swap.py`, `verify.py`; UI_SPEC §10; `docs/plans/phase9-plan.md` §5 and §7).
- Its own screen with an encoder strip, Videos and Images tabs, a candidates table (filter chips, search, order list, quality cards, Test, Compress / Optimize), a Queue card (progress, Pause / Resume, Cancel) and a Totals card (Saved so far, Reclaimable with Purge now, Reclaimed).
- Candidates are their own table, `CompressCandidate`, keyed by path, filled by a manual scan. They are not joined to `media_file`, and image candidates are not rows of the Files list at all. Folding Compress into Files has to bridge this.
- Its settings are already a Settings card (`components/CompressCard.tsx`). The quality and video format on the screen are per-run choices that start from the Settings values.

**History and quarantine** (`pages/History.tsx`, `history.py`, `organize/apply.py` `plan_revert` / `revert_ops`, `duplicates/executor.py` `_dispose`).
- `/history` lists changes with filters and a pane per change. Its banner shows the quarantine's count, size and folder and has "Clear old files from quarantine".
- A removed copy is renamed to `<data>/.mediamaster-trash/<date>/<relative path>` with `rename_noreplace`, journaled as `quarantine`. `history.quarantine_summary` and `purge_quarantine` exist. No page lists the files in quarantine.
- Their settings are inside the Advanced card (`components/SettingsCards.tsx`): quarantine on / off, `duplicate_trash_days`, `history_keep`. An "Activity" card only links to the History page.

**Live events** (`backend/mediamaster/events.py`, `frontend/src/lib/events.ts`).
- One in-process bus and one `EventSource` per signed-in tab. Events: `files`, `scan`, `duplicates`, `history`, `settings`, `sources`, `speech`, `compress`.
- Each subscriber has a queue of 100 events, and an event that does not fit is dropped silently. Events have no sequence number and nothing is replayed after a reconnect.
- The client mostly answers an event by refetching whole queries. Only compress job progress and compress scan progress are written into the cache directly.

**Preview mode** (SPEC §17.1): every file-changing action has a plan step and a run step built by the same code, the shared preview dialog (UI_SPEC §9) and its token.

**Column widths:** `journal_op.op` is String(10); `change_set.kind` is String(12); `job.kind` is String(16), `job.status` String(10).

**Long-running work, and what each reports and allows today.** There is no shared model. The `job` table exists (`models.Job`: kind, status, detail, created_at, finished_at) and nothing writes to it.

| Work | Code | How it runs | Progress today | Pause / Stop today |
| --- | --- | --- | --- | --- |
| Scan a library or New files | `watcher.py` `scan_now`, `pipeline/scan.py` `scan_rule` | a thread per scan, one lock per rule; a timer loop per rule, or `POST /watch-rules/{id}/scan` (202, or `wait=true`) | `scan` started / finished / failed. Nothing in between, no total | none (a second scan gets 409) |
| Identify, plan, sort automatically | `organize/processor.py` `Processor.run_once` (`identify_pending`, `plan_pending`, incremental duplicates, `apply_plans` when preview mode is off) | one coalesced asyncio task, kicked after scans | one `files` event at the end | none |
| Sort / Sort all | `POST /plans/apply`, `organize/apply.py` `apply_plans` | inside the HTTP request, after waiting for the processor | none until the response | none |
| Undo, Revert, Restore | `apply.py` `undo_file`, `undo_batch`, `revert_ops`; `api/history_routes.py` | inside the request | none | none |
| Look for duplicates | `duplicates/scan.py` `scan` (fingerprints, full hashes on collisions); `POST /duplicates/scan`; `ScanTimer` on a schedule | inside the request, or a scheduled thread | one `duplicates` event at the end | none |
| Remove approved duplicates | `duplicates/executor.py` `execute_approved` | inside the request | one event at the end | none |
| Clear quarantine | `history.purge_quarantine`; `POST /quarantine/cleanup`; nightly in `maintenance.py` | inside the request, or the nightly task | none | none |
| Compress scan | `compress/service.py` (thread `compress-scan`), `compress/scan.py` (2 ffprobe workers) | a thread | `compress` scan events with `seen`, at most 1 per second, no total | none found |
| Compress test (sample encodes) | the video thread | between jobs | `compress` test events | none |
| Compress video | `compress/service.py` video thread, one ffmpeg | a queue, one job at a time | `compress` job events at most 1 per second: percent, fps, `eta_seconds`; "Checking the new file" while verifying | Pause: no new job starts, the file in progress runs to its end (that can be an hour). Held in memory only; after a restart the queue comes back paused with reason `restart`. The queue also pauses itself (`disk_full`, `preview`). Cancel: ffmpeg is terminated, the `.part` is discarded through the executor, queued jobs become `cancelled` |
| Optimize images | image pool, 2 threads | a queue | job events | the same controls, per kind |
| Purge now (compressed originals) | `compress/swap.py` | inside the request | a `totals` event after | none |
| Detect spoken language | `speech/worker.py`, one thread | a sleeping task | `speech` {state, processed}; a pending count on request | only the on / off setting |
| Download the speech model; refresh the anime datasets | `speech/model.py`; `anime/datasets.py` | tasks | a state word; one event at the end | none |
| Write NFO files for sorted files | `POST /nfo/run`, `organize/nfo.py` | inside the request | none | none |
| Nightly maintenance | `maintenance.py`, about 03:30 | one sleeping task | the log only | none |

Thumbnails, stills, the encoder probe and the media-server refresh are short and on demand. Look for anything else that can run longer than a few seconds and add it to the table in the plan.

## 4. How this phase is built

Phase 10 is large, so it is built in five ordered parts. Each part ends in commits whose messages start with `phase 10 part N:` and in its own lines in `tools/check_phase10.sh`. A run that takes the phase over from another reads `git log`, runs the check, and continues at the first part that is not done; it does not start again.

| Part | What | Built by (session-notes "Which model does what") | Done means |
| --- | --- | --- | --- |
| 1 | Plan, UI_SPEC v4 draft, implementation prompts | Fable 5.2 | §5's files are committed; no code changed |
| 2 | Backend: the activity model, Pause / Resume / Stop, live sizes, the event stream | Opus 5.5 from the plan's prompt | §6's tests pass; part 2 check lines pass; every earlier check still passes |
| 3 | Backend: file manager (several folders, locks, selection, rename, delete, quarantine list and restore, download, source links, the list API for ordering, filters and compress facts) | Opus 5.5 from the plan's prompt | §8's backend tests pass; part 3 check lines pass |
| 4 | The Files screen and the Settings cards | Fable 5.2 | §7 and the UI of §8 are built; typecheck and build clean; first-load JS within budget |
| 5 | Browser checklist, earlier checklists updated, SPEC and UI_SPEC, session notes | Fable 5.2 for the checklist and UI_SPEC; Opus 5.5 for the rest | §9 and §12 hold |

Order matters for safety: Part 2 comes before any UI, because the bar must report what the workers really do, and before Part 3, because rename, delete and restore are born as jobs of the activity model instead of being converted afterwards.

`tools/check_phase10.sh` follows the earlier checks: self-contained, one `PASS` / `FAIL` / `SKIP` line per item, a final `SUMMARY:` line. It takes a part as its argument (`tools/check_phase10.sh 2`); without one it runs every part. Each part alone runs in under 180 seconds on a 2-CPU machine, because a shell call there is capped at 180 seconds. A part that is not built yet prints one line, `SKIP part N: not built yet`; the phase is done only when no such line is left.

## 5. Part 1: the plan

Write `docs/plans/phase10-plan.md` and one implementation prompt per backend part (`docs/plans/phase10-opus-part2.md`, `phase10-opus-part3.md`), update UI_SPEC.md to v4 as the design the later parts build to, and commit. No code changes.

The plan is where the hard decisions are made. It must contain:

- **The activity model** (§6.1): states, fields, persistence, the API, the events, and how each row of the §3 table is brought under it.
- **A table with one row per kind of job** that answers, in plain words the UI can show: what Pause does and how fast; what Stop does; what is left on disk and in the database after each; what happens to it at a restart; where its totals come from; whether it may run beside other jobs.
- **Live sizes** (§6.3): what is counted, where the totals are kept, which code paths change them, how they are reconciled.
- **The Files screen** (§7): layout at 1280 px and 390 px, the sidebar, where the activity bar sits, where each piece of today's Compress and History screens goes (start from §7.3 and §7.4), the menu, the filters and columns.
- **How compress facts reach a Files row**, and how images that can be optimized are reached from Files, given that candidates are keyed by path and images are not in the list today.
- **Which requests become jobs**, and how the earlier tests and check scripts, which call those endpoints and read the result from the response, keep passing.
- Its own list of ambiguities, each with the safer choice taken.

## 6. Part 2: one activity model, Pause / Resume / Stop, live sizes (backend)

### 6.1 The activity model

**Outcome.** Every piece of work that can take longer than about two seconds is a job in one registry, whoever started it (the user, the watcher, a schedule, the nightly task). One endpoint returns the whole picture, and one event keeps it current. The UI never has to ask a worker-specific endpoint what is running.

Each job reports at least:

- what it is, in the words the bar shows ("Sorting 120 files into TV", "Looking for duplicates in Movies", "Compressing video"), and who started it (You / Automatic / Nightly);
- its state: queued, counting, running, pausing, paused (with the reason, in words, when the app paused it itself), stopping, done, stopped, failed;
- the file it is on now (path, shown cut in the middle);
- done and total, in files and in bytes, and for a long single file (an encode, a hash, a copy) the position inside it;
- a rate and the time left, only when a rate is really known;
- whether Pause and Stop are possible right now, and one sentence each saying what they will do for this job (from the plan's table);
- its result when it ends (done, refused and failed counts with reasons), and the History change it wrote, if any.

**"Accurate" is a requirement, with tests:**

- No percentage before the total is known. Until then the state is "counting" and the bar says "Counting…" with what has been counted so far. Work whose total cannot be known cheaply (walking a folder for the first time) stays in an honest open-ended state ("Scanning: 12,400 files seen") instead of inventing a total. Do not walk a library twice to get one.
- Done never decreases and the percentage never goes backwards. A total is fixed when the job leaves "counting". Work that arrives later becomes a new queued job or is shown as added, never by shrinking the bar.
- It does not sit at 99 %. Steps that follow the main work (verifying an encode, the swap, removing emptied folders, the final database write) are named phases with their own share of the bar, and 100 % appears only with state done.
- Files left and bytes left are exact numbers taken from the plan the job runs, not estimates. Time left is always worded "about".
- A test per kind of job drives a fixture run and asserts over the whole event sequence: counting before any percentage, monotonic done, the final done equal to the total, and the reported bytes equal to the bytes on disk.

**Pause, Resume, Stop.** For every kind of job the plan defines them and tests prove them. Rules that hold for all:

- **Never a half-moved or half-written file.** SPEC §13 and §17 and Phase 9's rules stay in force. A job stops only between atomic steps: a rename is done or not done; a copy, an encode or an optimized image exists only under its temporary name until it is complete and checked, and a partial one is discarded through the executor's existing entry points (`tests/test_single_deleter.py` stays green). The journal row is written before each step, as now.
- **Pause takes effect within a few seconds** and frees the CPU and the disk. Today Pause on a video encode waits for the file to finish, which can be an hour; that is not what Jalon asked for. Suspending the encoder process and continuing it on Resume is the natural design (the app runs on Linux); the plan confirms it is safe with the `.part` rules and the free-space guard, or says why not. Where a job truly cannot pause quickly, the bar says exactly what it is waiting for and for about how long, and Stop is offered.
- **Stop ends the job now**: the step in progress is completed or rolled back, whichever is safe and quick; everything not started is left untouched and leaves the queue. What was already done stays done, is in History, and can be reverted there. The bar then says so in numbers: "Stopped. 40 of 120 files sorted; the other 80 were not touched."
- **Stop asks first** when it throws work away (an encode 80 % done), with the words of UI_SPEC §10's Cancel question as the model. Pause and Resume never ask.
- **Locks, preview mode and tokens are unchanged.** A job starts only after the preview dialog's Apply where preview mode requires it. Resume is a say-so only where Phase 9 already made it one.
- **Restart and reload.** The state is persisted (the unused `job` table is the obvious home; extend or replace it by migration). After a page reload the bar is rebuilt from the endpoint and shows the same numbers. After a restart, every job that was running or paused comes back visible. A job that changes files comes back paused, with the reason in words, and does nothing until Resume, as the compress queue does today. A job that only reads may continue by itself. A step that was cut off by a kill is settled first by the existing recovery code (`compress.service.recover`, Phase 8's journal recovery). Finished jobs stay listed for a while (retention is already 14 days for the `job` table).
- **Several jobs.** The plan says which may run side by side (for example a read-only scan beside an encode) and which wait. Jobs that change files in the same folder never overlap. Waiting jobs are listed in order, and one can be removed from the queue before it starts. Pause, Resume and Stop act on one job; the bar's main controls act on the current one.

**Bringing the existing work under it.** All rows of the §3 table, and whatever else the plan finds. In particular:

- Work that today runs inside an HTTP request (Sort, Undo, Revert, Restore, duplicate scan and removal, quarantine cleanup, Purge now, NFO writing) becomes a job: the request answers at once with the job, and the result arrives through the activity model. The preview step stays a plain request that changes nothing. Earlier tests and checks read results from these responses, so keep a way to wait for the result (as `POST /watch-rules/{id}/scan?wait=true` does) and keep them passing unchanged where possible.
- Scans, the processor (identify, plan, automatic sort), duplicate scans and removals, and the speech worker gain real progress and safe points between files or groups.
- The compress queues keep their behaviour and their self-pauses (disk nearly full, preview mode, restart, the run window) and report through the model. The `compress` event and `GET /compress/status` may stay for compatibility, but the UI reads one model.
- Automatic and nightly work appears in the bar too. It must not look like something the user started.

**Footprint (SPEC §3.1).** No polling and no timers while idle. Progress events at most once per second per job. No thread per job beyond what exists. A test asserts idle RAM and idle CPU are where they were.

### 6.2 The event stream

Live updates must not go stale silently. Today a slow tab drops events and a reconnect replays nothing, and nothing tells the client. Give the stream a way for the client to know it missed something (a sequence number, or a version in the snapshots), and have the client refetch the snapshots when it connects, reconnects or sees a gap. Keep one `EventSource` per tab. Nothing in the UI polls.

Where an event can carry the changed values (a job's progress, a folder's new size, a count), carry them, so the UI updates without a request. Lists refetch only the pages on screen, and a live update never moves the scroll position, drops the selection or closes a dialog.

### 6.3 Live folder sizes

**Outcome.** For each media parent folder (every folder of §8.1's lists, New files included), for each library (all Movies folders together, and so on) and for everything together, the API and the events give the size in bytes and the number of files, and the figure changes the moment mediaMaster changes something: a sort, a rename, a delete to quarantine, a restore, a compressed file taking an original's place, a removed duplicate, a scan that finds new or missing files.

**Accurate and cheap, both.**

- Never re-walk a library on a timer, and never walk to answer a request. A 50,000-file library must cost nothing while idle. Keep running totals and change them in the same transaction as the change that causes them.
- Reconcile with the disk so the totals cannot drift: every scan already stats each file, so it corrects the totals for what it saw and records any difference it found. The UI shows when each folder was last checked against the disk ("Checked 3 hours ago") and offers "Check now", which is a scan job in the activity bar. Library folders are rescanned on their schedule or on demand only, so that library disks stay asleep (SPEC §3.1); changes made there by other programs appear at the next check, and the UI words must not promise more than that.
- Say what is counted. A file browser's figure is everything in the folder. If the totals cover only the files mediaMaster tracks, the scan also records what else is there, and the UI shows it ("and 214 other files, 1.2 GB"). The quarantine folder is not part of a folder's figure; it has its own (count and size, shown with the Quarantine view).
- Tests: after a scripted series of every kind of change on fixtures, each folder's total equals what a fresh walk of the fixture tree measures, to the byte; a change made behind the app's back is wrong until the next scan and right after it; reading sizes lists no directory.

## 7. Part 4: the Files screen and the Settings cards

### 7.1 Navigation

- The header links are Files · Settings and nothing else. No button anywhere leads to a Compress or History screen.
- `/compress` redirects to Files with the compress filter on; `/history` (keeping `?kind=`) to the History view; `/quarantine` to the Quarantine view; `/activity` follows `/history`. The view, folder, filters, order and search are in the URL, so a reload or a shared link shows the same thing.
- The History view, the Quarantine view, the player dialog and anything else heavy are lazy chunks. First-load JavaScript stays at or under 300 KB gzipped.

### 7.2 Layout

Header; the activity bar; then the three columns of today (sidebar, list, pane), stacking at phone width.

- **Sidebar**: the status views with live counts (All files, Left to sort, Needs you, Sorted, Duplicates, Problems, Locked); Folders (§8.1) with each folder's live file count and size, a heading per library with the library's total, and the grand total; then, per §2, History and Quarantine with live counts.
- **List header**: the view title and count; filters; and when something is selected, the actions that apply to the selection.
- **Ordering.** "Sort" means two things here and Files does both. The action Sort (put files into the library, the app's main job) stays under that name. Putting the list in an order is done by clicking a column header: name, size, date changed, status, and estimated saving where known; ordered on the server, shown with an arrow and `aria-sort`.
- **Filters** combine with the view and the search, on the server: status, kind of file, library, locked, and what compression can do (can be made smaller, in the queue, compressed, skipped with the reason). Each active filter is a chip that can be removed. A filter with no match says so and offers to clear it.

### 7.3 The actions, all on the selection

One rule: select, then act. Every action below is offered in the right-click menu (§8.5), in the pane (one item, or "N items selected") and in the list header, only when it applies to everything selected, with the reason shown when it does not. A whole-view selection goes to the server as the view plus exceptions (§8.2), never as a list of ids. Every action that changes files keeps its confirmation, then the preview dialog while preview mode is on, then runs as a job in the activity bar.

- **Sort**: Sort this file, Sort the N ready files, Sort all, Change match, Undo, as today.
- **Compress** and **Optimize** (Phase 9's two fixed labels stay: "Compress video (audio and subtitles untouched)" and "Optimize images (lossless)"; video compression is never called lossless):
  - "Check what can be made smaller" on a selection, a folder or a library replaces the Scan button. It is a job.
  - Compress, Optimize and Test (up to 20 videos, sample encodes) act on the selected files. Selecting a folder means the files in it.
  - Quality and video format are chosen in the Compress confirmation, starting from the Settings values. The request the question was made from is the one Apply sends, as in UI_SPEC §10.
  - The candidates table's columns become a Files row's facts: codec and resolution, bitrate, estimated saving or the test result, and the compress state as a chip with the reason. They show in the list while a compress filter is on, and always in the pane.
  - The Queue card becomes the activity bar: the same states and words, including the Needs-you box with the server's words when the queue paused itself.
  - The Totals card's figures move without loss: saved so far (with the folder sizes), the originals waiting in quarantine and what a purge can clear now (the Quarantine view), and Purge now (Settings, §7.5).
  - "Restore original" on a compressed file, and the "not finished, the original is safe in quarantine" state with its Restore, are a row state and a menu item in Files.
  - The encoder line and Re-detect live in Settings › Compress only. Files mentions the encoder only when it matters: no working encoder disables Compress with that sentence; CPU mode is said in the confirmation.
  - **Show the 17:35Z gate's results.** For a compressed file the pane says what was checked and measured, in plain words, from what Phase 9's quality pass stored. A file whose result was discarded says why and that the original was not touched.
- **De-duplicate**: "Look for duplicates" on a selection, a folder or a library (a job; `duplicates.scan` already takes file ids); the compare view and the keeper choice in the pane, as today; "Remove the approved duplicates" as a job. The rules of SPEC §8.4 and §8.5 are unchanged.
- **Rename, Lock / Unlock, Download, Watch, Delete**: §8.5.

### 7.4 The History view and the Quarantine view

- **History view**: everything UI_SPEC §8 specifies (rows, filters, the pane per change, Revert / Restore with their confirmations and result summaries, the compress entries), shown inside Files. Its banner keeps the sentence about how many changes can be reverted and loses the controls: the number and the clearing are in Settings, one link away.
- **Quarantine view**: §8.7. It lists every file in quarantine with why it is there (removed duplicate, deleted by you, original kept after compressing) and restores them.
- Both use the same list, selection and menu behaviour as the Files list, so they do not feel like other screens.

### 7.5 Settings holds every setting

- **Compress** card: everything in UI_SPEC §4's Compress list, the encoder line with Re-detect, and Purge now with what it would free.
- **History** card: "How many recent changes you can undo".
- **Quarantine** card: quarantine on / off with its question, how long files are kept (duplicates and deleted files; originals of compressed files), what is there now (count and size), and "Clear old files from quarantine".
- These replace the same controls in the Advanced card, the History banner and the Compress screen; the "Activity" card goes. The clearing actions keep their confirmations and preview dialog, and they run as jobs, so the activity bar is on the Settings page too, in a compact form.
- Card style, help lines and the page's one Save as in UI_SPEC §4. No setting is left on a screen where a list is.

### 7.6 The activity bar

- In the same place on every view of Files, visible without scrolling at 1280 px and at 390 px. While nothing runs it is one quiet line ("Nothing is running") so that its silence means something. Design it; it is the most-looked-at part of the screen after the list.
- For the current job: what it is doing, the file it is on, the bar, "40 of 120 files · 31.2 of 96.0 GB · 80 files and 64.8 GB left · about 12 min left", and Pause or Resume, and Stop. For "counting": the words and the count so far, no percentage. For paused: why, in the server's words, and what Resume will do.
- It opens to show the queue (in order, each removable), other jobs running beside it with their own controls, and what finished recently with its result and a link to its change in the History view.
- Every job of §6.1 appears here and nowhere else. No screen keeps a second progress display, except a row's own state chip.
- `role="progressbar"` with its values; a live region that repeats progress at most every 10 seconds; Pause, Resume and Stop are real buttons, at least 44 px on touch, reachable by keyboard from anywhere with one documented shortcut.

### 7.7 The polish rule

On everything this phase builds or rebuilds: a button's label is on one line, centred, on the same line as its icon, and the button lines up with the controls beside it (same height, same centre line); every border is closed on all four sides and at every corner, and nothing is clipped by its container. Fix it in the shared styles (`frontend/src/styles.css`), where Phase 9's polish pass put its rules, not control by control. §9's checklist measures it.

## 8. Parts 3 and 4: the file manager (the 08:30Z request)

Kept from the first version of this prompt, with the choices recorded in the 08:30Z decision line. Part 3 builds the backend of this section, Part 4 the UI.

### 8.1 Several folders per library

- **Folders card.** Movies, TV, Anime and New files are each a list. Each row: path box, Browse (the folder browser of SPEC §4.9), Remove. Under each list: "Add another Movies folder" (TV, Anime, New files likewise). Movies, TV and Anime need at least one folder; New files zero or more. One folder per category is marked "New titles go here" (a radio; the first by default), with the help line "New movies go to this folder. Movies already in another of your Movies folders stay where they are." (TV and Anime likewise.)
- **Validation on save**, across all folders of every category: exists, writable, not inside or containing any other chosen folder, routing-rule folder or watched folder, one folder belongs to one category, no folder twice. Keep the warning about different filesystems. Messages are in plain words and name both folders.
- **Where files go.** A movie or series that already has a folder in one of that category's folders goes there, so a series is never split: look it up by identity first (an existing sorted file of the same identity), then by the planned folder name on disk. Otherwise it goes to the "New titles go here" folder. A matching routing rule (SPEC §6.3) still wins. Tidy in place works inside each folder on its own and never moves files between two folders of the same category; a title found in more than one gets a note in the pane ("This show is in two of your TV folders: …") and is not merged automatically.
- **Data and API.** Add `library_root.origin` (`folders | routing`) and `library_root.new_titles` (bool) in a migration with the next free Alembic number. Backfill: the lowest id per category becomes origin `folders` with new_titles true; routing destinations become origin `routing`. Replace `routing.is_main` with these columns. Each folder keeps its own library scan rule (`sync_library_rule`). `GET /libraries` returns lists: `{movie: [{id, path, new_titles, organize_in_place, deletions_allowed}], tv: […], anime: […], new: […], warnings}`; `PUT /libraries` takes the same shape. The first-run wizard uses the new card.
- **Removing a folder** asks first: "Stop using this folder? Files in it stay where they are. mediaMaster stops watching and sorting it." Its files leave Files; History rows stay. It is refused while a job is running or queued in that folder.
- **Sidebar.** Under Folders, a heading per category and each of its folders beneath it, shown as the last two parts of its path (full path on hover), each with its live count and size (§6.3).

### 8.2 Explorer-style selection

Model the list on Windows File Explorer in Details view.

- **Mouse.** Click selects one row, clears the rest and sets the anchor. Ctrl+click (Cmd+click on macOS) toggles a row. Shift+click selects from the anchor to the row; Ctrl+Shift+click adds that range. Double-click opens a folder, or the player for a file. Clicking the empty space below the rows clears the selection.
- **Selection box.** Pressing the primary button on a row's non-interactive area, or on the empty space below the rows, and moving more than 4 px draws a box: 1 px solid accent `#1F5FD1` border, fill `rgba(31, 95, 209, 0.15)`. Every row the box touches is selected live as it grows or shrinks. Without Ctrl the box replaces the selection; with Ctrl it toggles the touched rows against the selection as it was when the drag began. A press and release without moving is a normal click. Pressing on a button, link, input or a row's "More actions" button never starts a box.
- **Auto-scroll.** Dragging within 40 px of the list's top or bottom edge scrolls the list, faster nearer the edge, and the box keeps growing, so rows that were off screen are selected too. The list is virtualized, so work out which rows the box touches from its position in list coordinates (row offsets and heights, including folder and group rows), never from rendered DOM nodes.
- **Keyboard.** Arrows move and select; Shift+arrows extend; Ctrl+arrows move focus without selecting and Ctrl+Space toggles; Home and End; Ctrl+A selects everything in the current view, including rows not loaded yet; Escape clears; Enter opens a folder or runs a single file's primary action; F2 renames; Delete deletes (with the dialog); Shift+F10 or the Menu key opens the menu; `/` focuses search.
- **What can be selected.** Files and folders in folder views; files and series group rows in status views (a group row stands for all its files). Mixed selections are allowed; only actions that apply to every selected item are offered.
- **Large selections.** "Everything in this view" goes to the server as the view query, with its filters, plus the ids left out (`{view, folder, q, filters, except: […]}`), never as tens of thousands of ids. One server function resolves a selection, and every batch action uses it: Sort, Compress, Optimize, Test, Look for duplicates, Lock, Delete, Restore.
- **Touch and phone width.** A long press on a row starts selection mode: a checkbox on every row, tap to toggle, and a bar that sticks to the bottom with "N selected" and the actions. The selection box is for mouse and pen only.
- The selection survives scrolling, live updates and page loads, and clears when the view or folder changes. Rows that disappear (moved, deleted) leave the selection.
- **Several items selected.** The pane shows "N items selected": total size, counts by status, how many are locked, and the actions that apply. With one item it is the single-file pane.
- **Look.** Selected row `#DCE7FA` (text 14:1, muted text 4.95:1), hover `#F0F4FA`, keyboard focus a 2 px accent outline. The list is `role="grid"` (or `listbox`) with `aria-multiselectable="true"` and `aria-selected` on rows.

### 8.3 Info pane: what the file was identified as

- **A "Matched to" block** when the file is identified. TV and anime: series title (year), "Season N" (or "Specials"), "Episode N" (or the range for a multi-episode file), episode title, and air date when known; anime also shows the absolute episode number and how it was converted when a mapping was used. Movie: title (year). A selected series or season folder shows the block for its series, with "N of M episodes here" when known. Not identified: "Not identified yet" with the reason, as today, and no links.
- **Links.** A link to the page at the source that matched it ("View on TMDB", "View on TVmaze", "View on AniList", …): the episode's page where the source has one, else the series or movie page. Below it, the other IDs we know (external_ids) as links: IMDb, TVDB, TMDB, AniDB, MyAnimeList, Kitsu, AniList. They open in a new tab (`target="_blank" rel="noopener noreferrer"`) and their text says where they go.
- **URLs are built on the server**, one function per source in its provider module, and returned by `GET /files/{id}` as `links: [{label, url, kind: "episode" | "series" | "movie"}]`. Only http(s) URLs built from stored IDs; never pass a URL from a response or a file through unchecked. Starting templates, to be confirmed against each site and recorded in `docs/providers.md` (sites the build shells cannot reach are marked "not live-verified"):
  - TMDB: movie `https://www.themoviedb.org/movie/{id}`, series `https://www.themoviedb.org/tv/{id}`, episode `https://www.themoviedb.org/tv/{id}/season/{s}/episode/{e}`
  - TVmaze: series `https://www.tvmaze.com/shows/{id}`, episode `https://www.tvmaze.com/episodes/{episode_id}` when the episode id is stored
  - TVDB `https://thetvdb.com/dereferrer/series/{id}`; IMDb `https://www.imdb.com/title/{tt id}/`; OMDb: the IMDb link
  - AniList `https://anilist.co/anime/{id}`, AniDB `https://anidb.net/anime/{id}`, MyAnimeList (Jikan) `https://myanimelist.net/anime/{id}`, Kitsu `https://kitsu.app/anime/{id}`
  - The local anime dataset: the entry's own source URLs, kept only when they are https URLs on the hosts above.

### 8.4 Sorted rows look different

File rows whose status is Sorted get background `#F3F9F5`; unsorted rows stay surface `#FFFFFF`. A folder row whose files are all sorted gets it too. Selection and hover colours win over the tint. The status chip word stays, so colour is never the only signal. Contrast on `#F3F9F5`: text 16.4:1, muted text 5.78:1, accent 5.44:1. Add the token to UI_SPEC §6.

### 8.5 The right-click menu

- **Opening it.** Right-click on a row; Shift+F10 or the Menu key; a "More actions" (⋯) button at the end of each row (on hover and focus, always on touch); a long press on touch. Explorer's rule: right-clicking a row outside the selection selects that row alone first; right-clicking inside the selection keeps it, and the menu acts on every selected item. The browser's own menu is suppressed only on rows.
- **Items**, grouped, each with its shortcut on the right. The first group is the file-browser basics, in this order: Watch (files); Rename (F2), one item only; Lock or Unlock (Lock when any selected item is unlocked, otherwise Unlock); Download, one file only; Delete (Del). The second group is what mediaMaster does, showing only what can apply to this kind of selection: Sort, Change match, Undo; Check what can be made smaller, Test compression, Compress, Optimize, Restore original; Look for duplicates. The plan fixes the order and keeps the menu short enough to read at a glance (a submenu for the second group is acceptable if it has to be).
- Items that apply to this kind of selection but not right now stay visible and disabled, with the reason on hover and for screen readers: "Rename one item at a time", "Download one file at a time", "Folders can't be downloaded; open the folder and pick a file", "Locked: unlock it first", "This is one of your library folders; change it in Settings", and the server's own words for Compress.
- **Behaviour.** `role="menu"`, arrow keys, Home and End, Enter, first-letter jump; Escape closes and returns focus to the row. It stays inside the window (flips up or left near the edges) and closes on an outside click, scroll, resize or view change. Items are at least 44 px tall on touch.
- **Watch.** A large player dialog (most of the window; Escape closes) using the existing stream endpoint (HTTP Range, no transcoding), with the file name, previous and next file in the current view, and "Open in the side pane". A format the browser can't play shows the four stills and "This format cannot play in the browser" (UI_SPEC §3).
- **Rename.**
  - Inline in the row, as in Explorer: the name becomes an input with the name selected without the extension. Enter saves, Escape cancels, clicking away saves.
  - The new name must be one path component. Refuse `/ \ : * ? " < > |`, control characters, an empty name, `.` or `..`, a name ending in a space or dot, and names over 255 bytes. Apply Unicode NFC (SPEC §6.4). Changing the extension asks first: "Change the extension from .mkv to .mp4? The file may stop playing."
  - Never overwrite. A name that already exists in the folder, compared case-insensitively, is refused: "There is already a file called …".
  - A video's sidecars that share its stem (subtitles with their language and forced / sdh suffixes, .nfo, artwork) are renamed with it, and the preview lists them.
  - Folders: the folder is renamed and every file below it keeps its DB row, with paths updated in one transaction. A library folder itself can't be renamed here.
  - Tidy in place would rename a renamed file back to the naming pattern, so the rename box has a checkbox "Lock it, so mediaMaster keeps this name", on by default. Unchecked, it says "The next tidy may rename it back to the naming pattern."
  - Journaled (`move`) before it runs, recorded as one History change of kind `rename` ("Renamed 'a.mkv' to 'b.mkv'"), revertible like a sort. Honors preview mode.
- **Lock and Unlock.**
  - A lock means mediaMaster changes nothing at that path: no sort, tidy, rename to the naming pattern, move, routing move, duplicate removal (a locked file can be the keeper, never the copy removed), compress or image optimizing, NFO or sidecar writing, quarantine cleanup, and no History revert or Undo that would move it. Reading is fine: scanning, ffprobe, thumbnails, stills, playback, hashing, and identifying it for the pane.
  - Locking a folder locks everything inside it, including files that arrive later. An item inside a locked folder shows "Locked by folder <name>" and is unlocked only by unlocking that folder.
  - The user's own Rename and Delete are disabled on locked items ("Locked: unlock it first").
  - Shown as a lock icon and the word "Locked" beside the name. It is not a new status. A "Locked" view in the sidebar with a live count. Every batch action skips locked items and says "N locked items skipped".
  - Every planner and executor checks locks when it plans and again when it runs: a file locked between the preview and Apply, or while its job waits in the queue, is refused with "Locked since the preview".
  - Data: a `lock` table (id, path, kind `file | folder`, dev and inode for files, created_at). A file's lock follows it through the user's own rename. One function `is_locked(path)` is used by every planner, indexed so it stays cheap at 50,000 files.
  - Lock and Unlock change no files, so preview mode does not apply and they are not History changes. `POST /items/lock {selection, locked: true | false}`.
- **Download.** `GET /files/{id}/download`: `Content-Disposition: attachment` with the file name (RFC 6266, with RFC 5987 `filename*` for non-ASCII names), HTTP Range so big downloads can resume, the same auth as every endpoint, and only files known to the DB whose real path is inside the configured folders. No zips: folders and multi-selections can't be downloaded.
- **Delete.**
  - It always asks first: "Move 3 items to quarantine?", the names (then "and N more"), the number of files including those inside folders, the total size, and "You can restore them from Quarantine until <date>." Buttons "Move to quarantine" and "Cancel"; Cancel has the focus, and Escape cancels. In preview mode this dialog is the preview dialog with the same wording at the top: one dialog, never two in a row.
  - Delete never removes anything permanently. Each file moves into the quarantine on its own filesystem (`<data>/.mediamaster-trash/<date>/<relative path>`, the same rename as for duplicates). This works even when the Quarantine setting for duplicates is off and in folders where "Deletions allowed" is off, because moving to quarantine is not a deletion. Files are removed for good only by the existing retention purge through the single deleter (SPEC §8.5, §13 rule 2).
  - Each file is journaled (`quarantine`, with size, mtime and fingerprint) before it moves. A deleted video's sidecars go with it. Folders left empty are removed (journaled `rmdir`). The whole action is one History change of kind `remove` ("Moved 3 files to quarantine") and is revertible.
  - Refused per file, touching nothing, when the file is locked, outside the configured folders, changed since the dialog opened, in use by a running job, or the quarantine would be on another filesystem. The result lists each refusal in plain words.
  - Deleted files leave the list. Their DB rows keep identity and match (use the state or `gone_at` Phase 8 uses for quarantined duplicates), so a restore brings them back as they were.
  - `POST /items/delete {selection, preview, preview_token}`.

### 8.6 Every one of these is a job

Rename of a folder, Delete, Restore and Lock on a large selection can take time. They run through the activity model of §6.1 from the start, with the same Pause and Stop rules, and they keep the folder totals of §6.3 right.

### 8.7 The Quarantine view

- **Where:** per §2, with a live count. Its header line says how many files and how much data are in quarantine, where each quarantine folder is, and when files leave it (the retention rule in plain words), with a link to Settings › Quarantine, where the retention and the clearing are.
- **List**, newest first, paginated on the server, virtualized, with the selection of §8.2. Each row: name, original location (long paths cut in the middle, full path on hover), size, when it was removed, why ("Removed duplicate", "Deleted by you", "Original kept after compressing"), and "Leaves quarantine on <date>" or "Kept while it's among your last N changes". Filters: why, and search by name or path. Empty state: "Quarantine is empty. Files you delete and removed duplicates wait here before they're gone for good."
- **Restore** (a button, the menu, and the multi-selection pane) puts each file back at its original path with its sidecars, through the Phase 8 restore code (`plan_revert` / `revert_ops`, extended, not forked) and, for a compressed file's original, Phase 9's restore, as one History change of kind `restore`. It works for any recorded file still in quarantine, whether or not its change is still inside History's revert window. The confirmation says how many files and where they go; in preview mode it is the preview dialog.
- Refused per file, touching nothing, with a fix offered where there is one:
  - Something already sits at the original path: offer "Restore as '<name> (restored).<ext>'" (still never overwrites; if that is taken too, add a number). For a compressed file's original this is Phase 9's Restore instead, with its own question.
  - The original folder is no longer one of your folders: offer "Restore to…" with the folder browser, limited to the configured folders.
  - The quarantined copy changed or is gone: refused, no fix.
- A restored file comes back in Files with its previous identity and match. A restored duplicate re-opens its group (SPEC §17.4).
- Files inside a `.mediamaster-trash` folder with no journal row are listed read-only as "No record of where this came from", with their path, and can't be restored from the view.
- Menu on quarantine rows: Restore, Restore to…, Watch, Download. No Rename, Lock or Delete there, and no permanent delete.
- **API.** `GET /quarantine?why=&q=&limit=&offset=` (each item: journal op id, name, original path, quarantine path, size, removed_at, why, purge_after), `POST /quarantine/restore {selection | op_ids, mode: "original" | "renamed" | "to_folder", folder?, preview, preview_token}`, plus the existing summary and cleanup.

## 9. Part 5: checks, earlier checklists, docs

**Tests** (written failing first, in the part that builds what they test). At least:

- Activity model: the accuracy sequence test per kind of job (§6.1); Pause and Stop per kind, with the fixture tree and the journal compared before and after (no partial file, nothing outside the plan touched, done work revertible); Pause takes effect within the plan's stated time; a reload and a restart at each state give back the same picture; a killed step is settled; the queue order and "no two jobs change one folder"; locked files skipped; preview mode and tokens unchanged; idle footprint unchanged.
- Event stream: a dropped event or a reconnect is noticed and repaired.
- Sizes: §6.3's three tests.
- Folders: two Movies and two TV folders saved and read back; nested, duplicate and cross-category folders refused with messages naming both; a new title goes to the "New titles" folder; a new episode of a series already in the second TV folder goes there; tidy never moves files between two TV folders; the migration's backfill and downgrade on a DB with routing folders.
- Lock: a locked file, and a file inside a locked folder, are untouched by Sort, Sort all, tidy, the watcher, duplicate removal (as the copy removed), NFO writing, revert, Undo and compress (snapshot the fixture tree before and after); a lock added between preview and Apply refuses that file; after Unlock they are handled again.
- Rename: a file and a folder; sidecars follow; every forbidden name refused; a case-insensitive clash refused; nothing overwritten; the journal row exists before the rename; History revert puts it back; preview mode changes nothing; the lock checkbox locks.
- Delete: files, a folder, a mixed selection and a whole-view selection with exceptions go to quarantine on the same filesystem with bytes unchanged; journaled first; works with "Deletions allowed" off; locked items refused; preview mode changes nothing and the token applies exactly the previewed operations; empty folders removed.
- Quarantine: pagination and filters; restore is byte-identical (sha256) with sidecars; an occupied original path is refused, then "Restore as renamed" works; "Restore to…" another folder; a changed quarantined copy is refused; restore works outside the revert window; unrecorded files are listed read-only; a restored duplicate re-opens its group; a compressed file's original is listed and restored by Phase 9's rules.
- Selection: a view query with filters and exceptions resolves to the same ids as listing that view; Compress, Look for duplicates and Delete on a selection act on exactly those files.
- List API: ordering and each filter, against the scale fixture, paginated.
- Download: headers (attachment, `filename*`), Range gives 206, unknown id gives 404, a path outside the folders is refused. Source links: each source's URL builder; a non-http value is never returned.
- `tests/test_single_deleter.py` and Phase 9's verification-gate tests still pass, unchanged.

**The browser checklist** (`tools/ui_files.cjs`, run by `tools/check_phase10.sh 5` when Chromium and Playwright are available, otherwise SKIP, as `check_phase6.sh` does), at 1280 px and 390 px on the scale fixture:

- The header has exactly two links, Files and Settings; `/compress`, `/history` and `/quarantine` land in Files (or per §2) with the right view.
- Starting from a selection and never leaving Files: order by size; filter to what can be made smaller; compress one video; look for duplicates and remove an approved one; rename a file; delete a file and restore it from the Quarantine view; revert a change from the History view.
- The activity bar during a real job on fixtures: "Counting…" with no percentage first; then the percentage never decreases across samples and ends at 100 % with state done; files left and bytes left reach 0; Pause changes the state within the stated time and the numbers stop; Resume continues; Stop asks where it should, then leaves the stated result and a fixture tree with no partial file. After a page reload mid-job the bar shows the same job and numbers.
- A folder's size in the sidebar changes without a reload when a file is deleted, restored and compressed, and equals the size of the fixture folder on disk.
- Counts, row states and the History view change without a reload when another client makes a change through the API.
- Settings has the Compress, History and Quarantine cards with every control of §7.5, and Files has none of them.
- The polish rule, measured on every button and bordered control in every state the checklist visits: the label is one line box; the label and icon centres are within 1 px of the button's centre line; buttons in one row have equal heights; all four border widths are equal and non-zero where a border is drawn; no control's box is cut by a clipping ancestor.
- The file-manager items: a mouse drag from one row to a row 30 rows further down, with auto-scroll, selects exactly those rows; Ctrl+drag adds; Shift+click selects a range; after Ctrl+A the pane's count equals the view's count; the box is visible during the drag with the accent border; a sorted row's computed background differs from an unsorted row's; the menu shows the right items, with the right ones disabled for a folder, a locked file and a two-item selection; Escape returns focus to the row; Delete shows the dialog and nothing moves until it is confirmed; the Matched-to block shows series, season and episode and a link with the expected href.
- No sideways scroll at 390 px; touch targets at least 44 px.

**Earlier checks keep passing.** Run every `tools/check_phase*.sh`. The browser checklists of phases 6, 8 and 9 (`tools/ui_acceptance.cjs`, `ui_history.cjs`, `ui_compress.cjs`) are updated for the new navigation, not deleted: each item keeps what it proves and finds it at its new place. An item about something this phase removes on Jalon's instruction (the four header links, the Compress tabs, the banner's clearing button) is rewritten to the new rule, and each such item is listed in `session-notes.md` with its old and new wording. The number of items per checklist does not go down without a line saying why. Checks 8 and 9 already take about 175 s and 195 s in the cloud with a browser; if a check passes 180 s, give it a part argument rather than dropping items.

**Docs.**

- SPEC.md, next version: §3.1 (the activity model's place in the process and footprint rules); §4.9 (several folders per category, where new titles go); §8.5 (user Delete is a move to quarantine; retention unchanged); §9 (`lock`, the new `library_root` columns, the job and size tables); §10 (new and changed endpoints, which requests are jobs); §13 (locks; Pause and Stop never leave a partial file); §14; §17 and §18 where History and Compress are reached from Files; a Phase 10 row in §15; a new "Files" section (rename, lock, download, delete, the Quarantine view) and a new "Activity" section (the model, the per-job table, sizes).
- UI_SPEC.md v4: §1 (two screens, the redirects); §2 rewritten as the Files screen (activity bar, sidebar with sizes, ordering, filters, selection, row colours, menu, actions, Matched-to block, player dialog, the History and Quarantine views); §4 (Folders card lists; Compress, History and Quarantine cards); §5 (the polish rule; nothing polls; the selection box has keyboard equivalents); §6 tokens; §8 and §10 reduced to what still holds and pointing to §2, with nothing a build could mistake for a separate screen.
- `session-notes.md`: files, decisions, deviations, the checklist items rewritten, what is unverified (§11). Leave the Phase log rows alone.

## 10. Rules (SPEC §13 still applies)

- Never overwrite: `rename_noreplace` for every rename, quarantine move and restore.
- The single deleter stays the only code that removes a file. Menu Delete is a move into quarantine. Discarding a partial file after Stop goes through the executor's existing entry points.
- Resolve real paths and check they are inside the configured folders before every write. A new name is one path component.
- Journal before every write.
- Preview mode is on by default and is not weakened: every file-changing action has a plan step and a run step built by the same code and honors the token (SPEC §17.1). Pause, Resume and Stop change no media file beyond discarding the app's own partial output, so they need no preview.
- Every planner checks locks when it plans and when it runs.
- Phase 9's verification gate (no lost frames, picture measured against the original before the swap) is not relaxed, bypassed or made optional by anything here, including Pause, Stop and restart recovery.
- Generated fixtures only, in pytest `tmp_path` on a Linux filesystem. Never real media, never the mapped media drives (J: is the real library).
- No new dependencies unless unavoidable (one line each in `docs/dependencies.md`); stay inside the footprint budget (SPEC §3.1). Lists stay virtualized and paginated on the server.
- Do not push. Commit locally in logical steps, by part.

## 11. Record as not verified

In `session-notes.md`, say plainly what was not proven. Expect at least: browsers other than headless Chromium, a real phone, a dark theme; a 50,000-file library (sizes and the bar were proven on the scale fixture only, unless `measure.sh --50k` was run); Pause by suspending the encoder with a hardware encoder (Quick Sync, NVIDIA), and on Unraid's shares; a real kill or power loss mid-job (forced in tests, not real); folder sizes against changes made by other programs between scans; time-left figures on real media; the source link templates for sites the build could not reach; Docker; and anything the plan's per-job table marks as decided without a test.

## 12. Done when

- Every part's tests pass on Linux and the full suite is green (report the counts).
- `tools/check_phase10.sh` has no FAIL and no "not built yet" line, and every earlier check passes (report their SUMMARY lines).
- Frontend typecheck and build are clean, and first-load JavaScript is within 300 KB gzipped.
- SPEC.md and UI_SPEC.md are updated, and `session-notes.md` records the §2 choice that was built.
- The final message (under 200 words) lists the changed files, the test and check result lines, anything unverified, and what users will notice: two tabs; everything done in Files; the activity bar with Pause, Resume and Stop; live folder sizes; several folders per library; drag-to-select and the right-click menu; Delete always going to quarantine; History and Quarantine as views.

## 13. Conflicts with the first version of this prompt, and how each was resolved

Jalon's 17:56Z words win in each case. Do not build the left-hand side.

| The first version said | Now |
| --- | --- |
| A Quarantine page at `/quarantine`, a new screen in UI_SPEC §1, with a link in the History banner | A view inside Files (§2, §8.7); `/quarantine` redirects; no banner link |
| Four screens stay (Browse, Compress, History, Settings); the phase only adds to Browse | Two screens. Compress and History are folded into Files (§7) |
| The Quarantine banner carries "Clear old files from quarantine" | Clearing and retention are in Settings › Quarantine; the view links there (§7.5) |
| The right-click menu has exactly five items | The five stay first; the app's actions (Sort, Compress, Optimize, Test, Look for duplicates, Restore original) follow as a second group (§8.5) |
| "Where Phase 9 was not built or differs, skip or adapt the Compress items" | Phase 9 is built. Compress in Files is required (§7.3) |
| The multi-selection pane offers Sort, Lock, Unlock, Delete | It offers every action that applies, including Compress and Look for duplicates |
| Rename, Delete and Restore run inside their request | They are jobs of the activity model (§8.6) |
| The sidebar shows a live count per folder | A live count and a live size per folder, per library and in total (§6.3) |
| Removing a folder is refused while a job is running in it | Also while one is queued for it |
| One order of work: tests, backend, frontend, docs | Five parts, each with its own commits and check lines (§4) |
| One `check_phase10.sh` run | Runnable per part, each under 180 s |
| UI_SPEC "next version: §1 screens … a Quarantine screen section" | UI_SPEC v4 rewrites §2 as the Files screen and reduces §8 and §10 (§9) |
| Quarantine row menu and Restore know duplicates and deleted files | Also the originals of compressed files, restored by Phase 9's rules (§8.7) |

Three readings of Jalon's words were made here and are his to change: "sort" covers both the Sort action and ordering the list by a column (§7.2); "clearing" quarantine and Purge now are treated as settings-side actions and live in Settings (§7.5); Pause is expected to act within seconds, also on a video encode (§6.1).
