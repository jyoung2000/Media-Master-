# Claude Code prompt: Phase 10, three tabs (Files, History, Settings): all work from the right-click menu in Files, a sub-header with live sizes, an activity bar for progress with Pause / Resume / Stop, History that can restore a file wherever it has gone, export and import of a backup of how the content is organized, file manager

You are working in the mediaMaster repo: FastAPI + SQLAlchemy/Alembic backend in `backend/mediamaster`, React 19 + Vite + TanStack Query frontend in `frontend/src`. SPEC.md and UI_SPEC.md are the source of truth; this prompt amends them. The phase records its result as SPEC 0.8 and UI_SPEC v4 (or the next free versions, if Phase 9 took those).

Read in this order before changing anything: `session-notes.md` (its Build environment section overrides this prompt, including where things run and which model builds what; its newest Decisions lines override this prompt where they are later than 2026-11-29T18:24Z), then this whole prompt, then the files named in §3.

Written 2026-11-29 from Jalon's 08:30Z request; revised the same day for his 17:56Z request, and again for his 18:13Z message, which answers the open question of the first revision and adds requirements, and again for his 18:24Z message, which says what "import and export data" means. Phase 10 has not started. It builds on Phase 8 (History, quarantine, preview mode) and Phase 9 (Compress, including the "no lost frames or picture quality" gate and the polish pass over existing screens, both still being built when this was written).

## 1. Goal, in Jalon's words

Jalon owns the project. At 2026-11-29T17:56Z he wrote:

> "Compress shouldnt be a separate tab than files, you should be able to sort, filter, compress, de-duplicate, and rename media all in the files tab, adding more tabs make the software take longer to use, like the filebrowser, everything should be able to be done in the file tab. Move compression and history / quarntine settings to the settings tab Also ensure buttons and text in buttons are inline and borders are fully completed, the ui on some elements still looks a bit weird. Also let users see live the amount of data in the media parent folder, data updates should update on the UI live and we should have a live and accurate progress bar with a resume and pause button so we can see whats going on whenever media master is doing something and exactly how much more is left and the choice to pause, resume, or stop the current job"

At 18:13Z, after being asked where the History and Quarantine lists should live, he wrote:

> "rename scan, sort, de-duplicates, filter and compress can all be in the context menu when right clicking folders or multiple file not in the activity bar, the activity bar should be for the progress bar. Also in a sub header give amount of data in each mediaFolder media master looks at like TV, Movies, Anime, and quartine all have numbers that indicate how much data is in them. Also history should be its own seperate tab where users can see history changes to files and folders and import and export data. Ensure media master can still restore file changes and location changes even after a file has been moved and even renamed or resorted into different folders."

At 18:24Z, asked what "import and export data" covers, he wrote:

> "users should be able to import and export backups of how their content was organized then re upload back to mediaMaster to rename, resort, and refilter their content from how they had it in the backup"

So an export is a backup of how the library is organized, and importing that backup lets mediaMaster put the content back the way it was in it (§9.2). This settles what the second revision listed as choice C1.

**Where the 17:56Z and 18:13Z messages differ, the 18:13Z message wins.** The one place they differ: at 17:56Z everything was to be in the Files tab; at 18:13Z History is its own tab. Everything else in the 17:56Z message stands (Compress is not a tab; compression, History and Quarantine settings are in Settings; the polish rule; live data; the progress bar with Pause, Resume and Stop).

At 17:35Z he also wrote: "Ensure compression doesnt lose fps or video quality". Phase 9 builds that (a verification gate in the backend). Phase 10 keeps it intact and shows its results.

What he is asking for, and why. Use this to decide wherever the prompt is silent:

- **Few places to go.** A file browser has one window: you find the files, select them, right-click and act. So work happens in Files, and the way to act on a folder or a selection is its right-click menu, as in a file browser. The record of what was done, and the way back, is one tab over, in History. Every setting is in Settings. Nothing else is a destination.
- **Always see what the app is doing, and be able to stop it.** mediaMaster moves, deletes and re-encodes a media library. The user should never wonder whether it is busy, on what, or for how long, and should be able to pause, resume or stop it at any moment without harming a file. The activity bar is for that and for nothing else: it starts no work.
- **Numbers that can be trusted.** Sizes, counts and progress change on screen as things happen, and they are right. A bar that guesses is worse than no bar.
- **A change can always be taken back.** If mediaMaster recorded where a file was and what it was called, it can put it back there, whatever has happened to the file since, as long as the file still exists. It never overwrites anything to do so, and when it cannot find the file it says so plainly.
- **The organization itself can be kept and brought back.** A user who has their library the way they want it can save that arrangement as a backup, and later hand the backup back to mediaMaster to get the same names, folders and matches again, even after files were renamed or moved in between. The backup is a record, not a copy of the media, and bringing it back is as careful as every other change: shown first, never overwriting, revertible.
- **A finished look.** Every button reads on one line and every border closes.

The eleven requirements this phase delivers:

1. **Three tabs: Files, History, Settings.** The Compress screen stops being a tab and its route redirects into Files. History stays a tab.
2. **All work is done in Files, from the right-click menu.** Rename, scan, sort, de-duplicate, filter and compress are offered when right-clicking a folder or a selection of several files, and a single file where they apply (§8.5). The same menu opens from the keyboard and by touch. There is no row of action buttons anywhere else.
3. **The activity bar shows progress and nothing else**: what mediaMaster is doing, exactly how much is left, and Pause, Resume and Stop for the current job. It has no buttons that start work. Behind it is new backend architecture: one activity model that every worker reports to.
4. **A sub-header with live sizes.** Under the header, one line shows how much data is in each media folder mediaMaster looks at (TV, Movies, Anime) and in Quarantine, live (§7.2).
5. **The History tab** shows the changes made to files and folders, reverts and restores them, and exports and imports a backup of how the content is organized: an import renames, re-sorts and re-filters the files to how they were in the backup (§9.2).
6. **Restore follows the file.** mediaMaster can restore a file's earlier name and location even after the file has since been moved, renamed or re-sorted into another folder, by the app or outside it (§9.1). This is new backend architecture too.
7. **Quarantine is a view in Files** (and a figure in the sub-header), where a removed file can be restored (§8.7).
8. **Settings holds every setting**: compression, History (how many changes can be reverted) and Quarantine (how long files are kept, clearing), as cards in the Settings page's style.
9. **Live folder sizes**: for each media parent folder and each library, how much data it holds (size and number of files), following changes as they happen, accurate and cheap.
10. **The UI updates live**: lists, counts, statuses, sizes and progress, with no reload, over the existing server-sent events.
11. **The polish rule** on every control this phase builds or rebuilds: a button's label is on one line, centred, inline with its icon and with the controls beside it; every border is closed on all sides at every corner.

## 2. What is settled, and the choices waiting for Jalon

**Settled by the 18:13Z message. Do not reopen these:** History is its own tab. The six actions live in the right-click menu. The activity bar carries progress and its three controls only. The sub-header shows the sizes. Quarantine is listed beside the media folders in his own sentence, so it is a view in the Files sidebar, below the folders, the way Trash sits in a file browser's sidebar, and its figure in the sub-header opens it.

**Settled by the 18:24Z message. Do not reopen this:** "import and export data" is the export and import of a backup of how the content is organized, and an import puts the content back the way the backup has it (§9.2). This was choice C1 of the second revision. It is no longer a choice, and its old default (an export of the History record, whose import only added records and moved nothing) is not built. The other choices keep their numbers, so C1 is not reused.

**Choices made here that are his to change.** Each has the safer reading built by default. Before the plan (Part 1) and again before the part that builds each one, look in `session-notes.md` (Decisions and Open questions, lines after 18:24Z) for his answer and follow it. If there is none, build the default and record under Open questions that it is waiting for him. Each is written in one place in this prompt, so that flipping it is an edit of that place only.

| # | Choice | Built by default | The other reading |
| --- | --- | --- | --- |
| C2 | Whether "restore even after…" also lifts the limit on how old a change may be (§9.1) | No. The "How many recent changes you can undo" setting still decides which changes can be reverted. What changes is that a later move, rename or re-sort no longer blocks one that is inside the limit. Files in quarantine stay restorable for as long as they are there, as now | Any recorded change can be restored for as long as its record is kept (180 days) |
| C3 | Restoring an older change of a file without touching the newer ones (§9.1) | Allowed: the file goes straight from where it is now to the earlier place, as one new change. The newer changes of that file are marked "superseded by a restore", not silently reverted, and other files in those changes are not touched | Keep today's "Revert it first, or revert both, newest first" |
| C4 | "Rename" on several files or a folder (§8.5) | Two items. "Rename" (F2) types a new name for one item. "Rename to the naming pattern" renames every selected file, or every file in the folder, to mediaMaster's naming pattern where it is (the existing tidy in place), with a preview | Only the one-item rename |
| C5 | Where else the six actions may appear | Only in the menu. The pane and the list header have one "Actions" button that opens the same menu for the selection, and each row has "More actions" (⋯). No action buttons in the list header, the pane or the activity bar | Keep the main action as a visible button in the pane as well |
| C6 | What the activity bar shows besides the current job (§7.6) | Opened, it lists the jobs waiting and the jobs just finished, as progress information. Each waiting or running job has only Pause, Resume and Stop (Stop on a waiting job takes it out of the queue). Nothing there starts work | The bar shows the current job only, with no list |
| C7 | Which figures the sub-header shows (§7.2) | TV, Movies, Anime, then New files when a New files folder is set, then Quarantine | Only the four he named |
| C8 | Whether an import also puts back the rules in the backup (naming, routing, filters, locks), or only the files (§9.2) | Both. The preview shows every rule that differs as its own section, ticked, and the user can untick it. Left unticked while the naming pattern differs, the preview says that the next tidy may rename the files again | An import moves and renames files only and never changes a setting |
| C9 | What "refilter" covers (§9.2) | The backup keeps, and an import puts back, the rules that decide which files go where or are left alone (routing-rule conditions, what each watched folder takes in, locks), and the Files filters and column order in use when the backup was made | Only one of the two |

Three readings carried over from the 17:56Z revision, also his to change: "sort" covers both the Sort action and putting the list in order by a column (§7.2); clearing quarantine and Purge now are settings-side actions and live in Settings (§7.5); Pause is expected to act within seconds, also on a video encode (§6.1).

## 3. What exists today

Seen on 2026-11-29 at commit `1b1d467` (Phase 9 after its second fix pass; the quality gate and the polish pass were not in yet). Re-check each point in the code before relying on it, and read what the quality pass and the polish pass added.

**Navigation.** Four lazy routes in `frontend/src/App.tsx`: `/` (Browse), `/compress`, `/history`, `/settings`. `HeaderLinks` (`components/PreviewSwitch.tsx`) shows Files · Compress · History · Settings. `/sorted`, `/duplicates` and `/activity` already redirect. There is no sub-header.

**Files** (`pages/Browse.tsx`, `components/VirtualList.tsx`, `components/PreviewPane.tsx`, `organize/views.py`).
- One selected row (`selected: number | null`), arrow keys, Enter runs the primary action, rows 56 px, virtualized, paginated on the server. Folder views list folders, then files; status views group files by series.
- The list shows video rows only (`MediaFile.role == "video"`). There is no column ordering in the UI and no filter beyond the sidebar views and search.
- "Sort all N ready files" and the per-file actions are buttons in the list header and the preview pane. Duplicates are a sidebar view with `DuplicatesBar` and a compare view in the pane. There is no right-click menu.
- The pane has a "Season · Episode · Title" line and "Matched by" as `source · N% sure`, with no link to the source. `Identity` has source, ext_id, title, year and external_ids (JSON).
- Nothing renames, locks, downloads or deletes a file at the user's request.

**Folders.** `LibraryRoot` (category, path unique, organize_in_place, deletions_allowed). The Folders card and `GET/PUT /libraries` hold one path per category plus one New files path. Extra folders exist only as routing-rule destinations (`organize/routing.py`); `routing.is_main` and `views.folder_counts` treat the lowest id per category as the main folder. The destination is chosen in `organize/plan.py` through `libraries.root_for`, else `routing.pick_root`. `folder_counts` returns file counts (total, sorted) per folder and no sizes. No endpoint returns how much data a folder holds.

**Compress** (`pages/Compress.tsx`, 1,110 lines; `compress/service.py`, `scan.py`, `swap.py`, `verify.py`; UI_SPEC §10; `docs/plans/phase9-plan.md` §5 and §7).
- Its own screen with an encoder strip, Videos and Images tabs, a candidates table (filter chips, search, order list, quality cards, Test, Compress / Optimize), a Queue card (progress, Pause / Resume, Cancel) and a Totals card (Saved so far, Reclaimable with Purge now, Reclaimed).
- Candidates are their own table, `CompressCandidate`, keyed by path, filled by a manual scan. They are not joined to `media_file`, and image candidates are not rows of the Files list at all. Folding Compress into Files has to bridge this.
- Its settings are already a Settings card (`components/CompressCard.tsx`). The quality and video format on the screen are per-run choices that start from the Settings values.

**History and quarantine** (`pages/History.tsx`, `history.py`, `api/history_routes.py`, `organize/apply.py` `plan_revert` / `revert_ops`, `duplicates/executor.py` `_dispose`; SPEC §17).
- `/history` lists changes with filters and a pane per change. Its banner shows the quarantine's count, size and folder and has "Clear old files from quarantine". Nothing exports or imports history.
- A removed copy is renamed to `<data>/.mediamaster-trash/<date>/<relative path>` with `rename_noreplace`, journaled as `quarantine`. `history.quarantine_summary` and `purge_quarantine` exist. No page lists the files in quarantine.
- Their settings are inside the Advanced card (`components/SettingsCards.tsx`): quarantine on / off, `duplicate_trash_days`, `history_keep`. An "Activity" card only links to the History page.

**What a revert or restore does today, and where it gives up.** §9.1 replaces the parts marked "gives up".
- Every batch is one `change_set` row and its steps are `journal_op` rows (op, src, dst, size, mtime, status, `undoes`, `unit`; `hash` holds the file's fingerprint only on quarantine, delete, restore and compress swap rows; a sort's `move` row has size and mtime and no fingerprint).
- A change can be reverted while it is among the latest `history_keep` (default 10) changes of kind sort, sort_auto, duplicates or undo, is done or partial, and is not reverted, backfilled or a permanent delete (`history.why_not`, SPEC §17.3). A compress change takes no place in that window and can be restored while its original is in quarantine.
- **Gives up, the overlap rule** (`history.guard`, `blockers`, `touched`; SPEC §17.3): a change is refused with 409 while a newer, un-reverted change has a done file step whose `src` or `dst` is the same path string as one of its own. The only way through is `with_newer=true`, which reverts the whole chain, newest first ("Revert both", `chain_of`). The comparison is by path text; nothing knows that two rows are about the same file.
- **Gives up, the file is not where the journal left it** (`apply._inverse`): a `move` is reversed only as "from the row's `dst` back to its `src`". If nothing with the recorded size and mtime is at `dst` (because it was edited, or renamed, or moved away, in the app or outside it), the file is refused with "The file changed after it was sorted, so it cannot be put back." The code does not look for it anywhere else.
- Also refused, and these stay: something already sits at the original path (never overwritten), the original path is outside the configured folders, the quarantine copy is gone or changed (size, mtime and fingerprint are checked), a permanent delete.
- A revert runs as a new `revert` or `restore` change, newest step first, file by file, through `rename_noreplace`; one refused file never stops the others (SPEC §17.4). Rows are grouped per file by `(batch, media_file_id)`, or by `unit` for a compress job.
- A scan matches files to `media_file` rows by path (`pipeline/scan.py`). A file moved or renamed outside the app therefore becomes a new row with no identity or history, and its old row is marked `gone_at`. `media_file` has `dev`, `inode`, `size`, `mtime` and a nullable `fingerprint` (`duplicates/hashing.py`: sha256 of the size and the first and last 1 MiB), but nothing uses them to recognise a moved file.
- Nightly maintenance deletes journal and change rows older than 180 days (`maintenance.py`, `JOURNAL_DAYS`).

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

Phase 10 is large, so it is built in six ordered parts. Each part ends in commits whose messages start with `phase 10 part N:` and in its own lines in `tools/check_phase10.sh`. A run that takes the phase over from another reads `git log`, runs the check, and continues at the first part that is not done; it does not start again.

| Part | What | Built by (session-notes "Which model does what") | Done means |
| --- | --- | --- | --- |
| 1 | Plan, UI_SPEC v4 draft, implementation prompts | Fable 5.2 | §5's files are committed; no code changed; the plan records Jalon's answers to §2's choices, or that each default stands |
| 2 | Backend: the activity model, Pause / Resume / Stop, live sizes, the event stream | Opus 5.5 from the plan's prompt | §6's tests pass; part 2 check lines pass; every earlier check still passes |
| 3 | Backend: file manager (several folders, locks, selection, rename, rename to the pattern, delete, quarantine list and restore, download, source links, the list API for ordering, filters and compress facts). Every journal row it writes carries the file identity of §9.1 | Opus 5.5 from the plan's prompt | §8's backend tests pass; part 3 check lines pass |
| 4 | Backend: History that follows files (§9.1), and export and import of a backup of how the content is organized (§9.2) | Opus 5.5 from the plan's prompt | §9's tests pass, including the move-and-rename-several-times tests and the backup round trip (export, rename and move everything, import, the tree is as it was); Phase 8's and Phase 9's revert and restore tests still pass; part 4 check lines pass |
| 5 | The three screens: Files (sub-header, activity bar, menu), the History tab, the Settings cards | Fable 5.2 | §7 and the UI of §8 and §9 are built; typecheck and build clean; first-load JS within budget |
| 6 | Browser checklist, earlier checklists updated, SPEC and UI_SPEC, session notes | Fable 5.2 for the checklist and UI_SPEC; Opus 5.5 for the rest | §10 and §13 hold |

Speed: Jalon said "use fable 5.2 fast mode to speed things up if needed". The orchestrator tried it at 18:15Z and the CLI reported fast mode off (`fast_mode_disabled_reason: extra_usage_disabled`), so runs use standard speed unless `session-notes.md` says it has been enabled.

Order matters for safety. Part 2 comes before any UI, because the bar must report what the workers really do, and before Part 3, because rename, delete and restore are born as jobs of the activity model instead of being converted afterwards. Part 1 fixes what identity a journal row records (§9.1) before Part 3 writes the first new kind of row, so Part 4 has nothing to backfill for rows this phase wrote.

`tools/check_phase10.sh` follows the earlier checks: self-contained, one `PASS` / `FAIL` / `SKIP` line per item, a final `SUMMARY:` line. It takes a part as its argument (`tools/check_phase10.sh 2`); without one it runs every part. Each part alone runs in under 180 seconds on a 2-CPU machine, because a shell call there is capped at 180 seconds. A part that is not built yet prints one line, `SKIP part N: not built yet`; the phase is done only when no such line is left.

## 5. Part 1: the plan

Write `docs/plans/phase10-plan.md` and one implementation prompt per backend part (`docs/plans/phase10-opus-part2.md`, `phase10-opus-part3.md`, `phase10-opus-part4.md`), update UI_SPEC.md to v4 as the design the later parts build to, and commit. No code changes.

The plan is where the hard decisions are made. It must contain:

- **The activity model** (§6.1): states, fields, persistence, the API, the events, and how each row of the §3 table is brought under it.
- **A table with one row per kind of job** that answers, in plain words the UI can show: what Pause does and how fast; what Stop does; what is left on disk and in the database after each; what happens to it at a restart; where its totals come from; whether it may run beside other jobs.
- **Live sizes** (§6.3): what is counted, where the totals are kept, which code paths change them, how they are reconciled, and how the Quarantine figure is kept the same way.
- **Restore that follows the file** (§9.1): how a file is identified across changes; what each journal row records; how the file's current place is found, first from the journal and then by identity; what happens to the newer changes of a file that is restored past them; what replaces the overlap rule and what stays of it; how Phase 9's compress restore fits; what is done for rows written before this phase; every case that ends in "cannot be found" or "cannot be told apart", with its words.
- **The organization backup** (§9.2): the file format and its version; exactly what is recorded for a file and which rules are included; what an import checks before it trusts the file; how each file in the backup is recognised among the files on disk, and when that counts as proven; how the import plan is built, previewed and applied through §9.1's code; how the backup's folders are mapped to this install's folders; how the rules are put back and how that is reverted; every outcome a file can have in the preview, with its words.
- **The three screens** (§7): layout at 1280 px and 390 px; the sub-header; where the activity bar sits; the sidebar; the menu with its items for a folder, several files, one file, a sidebar entry and a quarantine row; the filters and columns; where each piece of today's Compress screen goes (start from §7.3); the History tab.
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
- **Several jobs.** The plan says which may run side by side (for example a read-only scan beside an encode) and which wait. Jobs that change files in the same folder never overlap. Waiting jobs are listed in order, and Stop on a waiting job takes it out of the queue before it starts. Pause, Resume and Stop act on one job; the bar's main controls act on the current one.

**Bringing the existing work under it.** All rows of the §3 table, and whatever else the plan finds. In particular:

- Work that today runs inside an HTTP request (Sort, Undo, Revert, Restore, duplicate scan and removal, quarantine cleanup, Purge now, NFO writing) becomes a job: the request answers at once with the job, and the result arrives through the activity model. The preview step stays a plain request that changes nothing. Earlier tests and checks read results from these responses, so keep a way to wait for the result (as `POST /watch-rules/{id}/scan?wait=true` does) and keep them passing unchanged where possible.
- Scans, the processor (identify, plan, automatic sort), duplicate scans and removals, and the speech worker gain real progress and safe points between files or groups.
- The compress queues keep their behaviour and their self-pauses (disk nearly full, preview mode, restart, the run window) and report through the model. The `compress` event and `GET /compress/status` may stay for compatibility, but the UI reads one model.
- Automatic and nightly work appears in the bar too. It must not look like something the user started.
- Exporting a backup, planning an import and applying an import (§9.2) are jobs as well. Applying an import changes files, so it follows every rule above for such jobs: Stop leaves the files already put back where they are, in History, and the rest untouched.

**Footprint (SPEC §3.1).** No polling and no timers while idle. Progress events at most once per second per job. No thread per job beyond what exists. A test asserts idle RAM and idle CPU are where they were.

### 6.2 The event stream

Live updates must not go stale silently. Today a slow tab drops events and a reconnect replays nothing, and nothing tells the client. Give the stream a way for the client to know it missed something (a sequence number, or a version in the snapshots), and have the client refetch the snapshots when it connects, reconnects or sees a gap. Keep one `EventSource` per tab. Nothing in the UI polls.

Where an event can carry the changed values (a job's progress, a folder's new size, a count), carry them, so the UI updates without a request. Lists refetch only the pages on screen, and a live update never moves the scroll position, drops the selection or closes a dialog or an open menu.

### 6.3 Live folder sizes

**Outcome.** For each media parent folder (every folder of §8.1's lists, New files included), for each library (all Movies folders together, and so on), for Quarantine and for everything together, the API and the events give the size in bytes and the number of files, and the figure changes the moment mediaMaster changes something: a sort, a rename, a delete to quarantine, a restore, a compressed file taking an original's place, a removed duplicate, a quarantine cleanup, a scan that finds new or missing files. The sub-header (§7.2) is where these figures are shown; the sidebar repeats them per folder.

**Accurate and cheap, both.**

- Never re-walk a library on a timer, and never walk to answer a request. A 50,000-file library must cost nothing while idle. Keep running totals and change them in the same transaction as the change that causes them.
- Reconcile with the disk so the totals cannot drift: every scan already stats each file, so it corrects the totals for what it saw and records any difference it found. The UI shows when each folder was last checked against the disk ("Checked 3 hours ago") and offers "Scan" in the folder's menu, which is a scan job in the activity bar. Library folders are rescanned on their schedule or on demand only, so that library disks stay asleep (SPEC §3.1); changes made there by other programs appear at the next check, and the UI words must not promise more than that.
- Say what is counted. A file browser's figure is everything in the folder. If the totals cover only the files mediaMaster tracks, the scan also records what else is there, and the UI shows it ("and 214 other files, 1.2 GB"). The quarantine folders are not part of a media folder's figure. Quarantine has its own figure (count and size of every file the journal says is in quarantine: removed duplicates, files deleted by the user, originals kept after compressing), kept as a running total like the others.
- Tests: after a scripted series of every kind of change on fixtures, each folder's total and the Quarantine total equal what a fresh walk of the fixture tree measures, to the byte; a change made behind the app's back is wrong until the next scan and right after it; reading sizes lists no directory.

## 7. Part 5: the three screens

### 7.1 Navigation

- The header links are Files · History · Settings and nothing else. No button anywhere leads to a Compress screen.
- `/history` is the History tab (it keeps `?kind=` and gains a filter for one file or folder, §7.4). `/compress` redirects to Files with the compress filter on; `/quarantine` to the Quarantine view in Files; `/activity` follows `/history`. The view, folder, filters, order and search are in the URL, so a reload or a shared link shows the same thing.
- The History tab, the Quarantine view, the player dialog and anything else heavy are lazy chunks. First-load JavaScript stays at or under 300 KB gzipped.

### 7.2 Layout, and the sub-header

On every tab, from the top: the header; the sub-header; the activity bar. Below them in Files: the three columns of today (sidebar, list, pane), stacking at phone width.

- **Sub-header.** One line directly under the header, on all three tabs: for each library the name and how much data it holds, then Quarantine, for example "TV 1.84 TB · Movies 3.20 TB · Anime 612 GB · New files 48.1 GB · Quarantine 12.4 GB" (the figures of choice C7).
  - Each figure is the library's total over all its folders (§8.1), from §6.3, and changes live with no reload. It is never a guess: until a library has been checked once it says "not checked yet", not 0.
  - Each figure is a link (a real, focusable control) that opens that library, or the Quarantine view, in Files. Its hover and screen-reader text add the number of files, the folders it is made of with each one's size, and when it was last checked against the disk.
  - This line is where the live sizes are read. The sidebar repeats them per folder; they are the same numbers from the same source and never disagree.
  - At 390 px the line wraps or scrolls inside itself; the page never scrolls sideways and no figure is cut in half. Sizes use one unit rule everywhere (three significant digits, binary units as the rest of the app uses).
- **Sidebar** (Files): the status views with live counts (All files, Left to sort, Needs you, Sorted, Duplicates, Problems, Locked); Folders (§8.1) with each folder's live file count and size, a heading per library with the library's total, and the grand total; then Quarantine with its live count and size. Sidebar folders, library headings and Quarantine have the right-click menu too (§8.5).
- **List header**: the view title and count; search; the chips of the active filters; and, when something is selected, "N selected" with one "Actions" button that opens the menu for the selection. No other action buttons (C5).
- **Ordering.** "Sort" means two things here and Files does both. The action Sort (put files into the library, the app's main job) keeps that name and is in the menu. Putting the list in an order is done by clicking a column header: name, size, date changed, status, and estimated saving where known; ordered on the server, shown with an arrow and `aria-sort`.
- **Filters** are set from the menu's Filter item (§8.5) and combine with the view and the search, on the server: status, kind of file, library, locked, and what compression can do (can be made smaller, in the queue, compressed, skipped with the reason). Filtering from a folder's menu shows that folder with the filter on. Each active filter is a chip in the list header that can be removed there. A filter with no match says so and offers to clear it.

### 7.3 The actions, all on the selection, all in the menu

One rule: select, then right-click (or open the menu another way, §8.5), then act. Every action below is an item of that menu, shown only when it applies to the kind of thing selected, and disabled with the reason when it applies but cannot run now. A whole-view selection goes to the server as the view plus exceptions (§8.2), never as a list of ids. Every action that changes files keeps its confirmation, then the preview dialog while preview mode is on, then runs as a job in the activity bar. Jalon's six words map to items like this:

- **Scan**: "Scan" on a folder, a library heading or a sidebar folder looks for new, changed and missing files there now (today's scan, as a job; it also brings that folder's size up to date). On a selection of files it re-reads those files.
- **Sort**: Sort this file, Sort the N ready files (in the selection or the folder), Change match, Undo, as today. "Sort all" is Sort on a library heading or on "Left to sort".
- **Rename**: "Rename" for one item and "Rename to the naming pattern" for several files or a folder (C4, §8.5).
- **De-duplicate**: "Look for duplicates" on a selection, a folder or a library (a job; `duplicates.scan` already takes file ids); the compare view and the keeper choice stay in the pane, where the choice is made by picking a copy, as today; "Remove the approved duplicates" is the menu item that runs it, as a job. The rules of SPEC §8.4 and §8.5 are unchanged.
- **Filter**: a submenu with the filters of §7.2.
- **Compress** and **Optimize** (Phase 9's two fixed labels stay: "Compress video (audio and subtitles untouched)" and "Optimize images (lossless)"; video compression is never called lossless):
  - "Check what can be made smaller" on a selection, a folder or a library replaces the Compress screen's Scan button. It is a job.
  - Compress, Optimize and Test (up to 20 videos, sample encodes) act on the selected files. Selecting a folder means the files in it.
  - Quality and video format are chosen in the Compress confirmation, starting from the Settings values. The request the question was made from is the one Apply sends, as in UI_SPEC §10.
  - The candidates table's columns become a Files row's facts: codec and resolution, bitrate, estimated saving or the test result, and the compress state as a chip with the reason. They show in the list while a compress filter is on, and always in the pane.
  - The Queue card becomes the activity bar: the same states and words, including the server's words when the queue paused itself.
  - The Totals card's figures move without loss: saved so far (in the pane of a library and in Settings › Compress), the originals waiting in quarantine and what a purge can clear now (the Quarantine view), and Purge now (Settings, §7.5).
  - "Restore original" on a compressed file, and the "not finished, the original is safe in quarantine" state with its Restore, are a row state and a menu item in Files.
  - The encoder line and Re-detect live in Settings › Compress only. Files mentions the encoder only when it matters: no working encoder disables Compress with that sentence; CPU mode is said in the confirmation.
  - **Show the 17:35Z gate's results.** For a compressed file the pane says what was checked and measured, in plain words, from what Phase 9's quality pass stored. A file whose result was discarded says why and that the original was not touched.
- **The file-browser basics**: Watch, Lock / Unlock, Download, Delete, and "Show history" (§8.5).

The pane shows facts about what is selected (one item, or "N items selected"), the Matched-to block, the compare view, and one "Actions" button that opens the same menu. It has no other action buttons (C5).

### 7.4 The History tab

- Everything UI_SPEC §8 specifies stays: one row per change (to files and to folders: sorts, renames, deletes, removed duplicates, compress runs, restores, reverts, cleanups), filters, search, the pane per change with its steps, Revert / Restore with their confirmations, preview dialog and result summaries, the compress entries. It uses the same list, selection, menu and keyboard behaviour as the Files list, and the sub-header and activity bar sit above it as everywhere.
- **Restore that follows the file** (§9.1) is shown honestly. For each file in a change the pane says where the file is now when that differs from where the change left it ("Now at …/Season 02/Show - S02E03.mkv, renamed by you on 29 Nov"), and the preview lists each step as from where it is now, to where it goes back. A file that cannot be found says so with the reason and what would help ("Scan Movies, then try again"). A file that cannot be told apart from another says that and lists the candidates. Nothing is ever shown as restorable when the plan step would refuse it.
- **One file's or one folder's history.** A filter by file or folder shows every change that touched it, oldest to newest, following it through its renames and moves, with "Restore this name and place" on each earlier state. "Show history" in the Files menu opens the tab with this filter.
- **Export backup and Import backup** (§9.2): two buttons in the tab's header. They are this tab's own controls, not Files actions.
  - Export asks nothing but a confirmation that says what the backup holds ("How your content is organized: names, folders, matches and rules. No media."), runs as a job, and ends in a download.
  - Import takes a backup file, then shows the plan in the preview dialog before anything changes: how many files will be renamed, moved, or both ("From (where it is now) → To (where the backup has it)"); how many are already as in the backup; the files in the backup that were not found; the files on disk the backup does not know; the files that cannot be told apart; the rules that differ (C8). The lists are paged; the counts are exact. Apply runs it as a job in the activity bar, and the result links to its change in History.
  - An import is a row in the History list like any other change ("Imported a backup from 12 Nov: 1,204 files renamed or moved"), with Revert.
- Its banner keeps the sentence about how many changes can be reverted and has no setting controls: the number and the quarantine clearing are in Settings, one link away.

### 7.5 Settings holds every setting

- **Compress** card: everything in UI_SPEC §4's Compress list, the encoder line with Re-detect, saved so far, and Purge now with what it would free.
- **History** card: "How many recent changes you can undo", with a help line that says what the number limits and that a later move or rename of a file does not stop an earlier change from being restored.
- **Quarantine** card: quarantine on / off with its question, how long files are kept (duplicates and deleted files; originals of compressed files), what is there now (count and size), and "Clear old files from quarantine".
- These replace the same controls in the Advanced card, the History banner and the Compress screen; the "Activity" card goes. The clearing actions keep their confirmations and preview dialog, and they run as jobs, which the activity bar above the page shows.
- Card style, help lines and the page's one Save as in UI_SPEC §4. No setting is left on a screen where a list is.

### 7.6 The activity bar

- It shows progress and holds three controls: Pause, Resume and Stop. It has no button that starts work, no filters and no selection actions. Work is started from the menu (§8.5), from Settings, or by the app itself.
- In the same place on every tab, under the sub-header, visible without scrolling at 1280 px and at 390 px. While nothing runs it is one quiet line ("Nothing is running") so that its silence means something. Design it; it is the most-looked-at part of the screen after the list.
- For the current job: what it is doing, the file it is on, the bar, "40 of 120 files · 31.2 of 96.0 GB · 80 files and 64.8 GB left · about 12 min left", and Pause or Resume, and Stop. For "counting": the words and the count so far, no percentage. For paused: why, in the server's words, and what Resume will do.
- It opens to show more progress (C6): the jobs waiting, in order; other jobs running beside the current one; and what finished recently with its result and a link to its change in the History tab. Each waiting or running job has its own Pause, Resume and Stop and nothing more.
- Every job of §6.1 appears here and nowhere else. No screen keeps a second progress display, except a row's own state chip.
- `role="progressbar"` with its values; a live region that repeats progress at most every 10 seconds; Pause, Resume and Stop are real buttons, at least 44 px on touch, reachable by keyboard from anywhere with one documented shortcut.

### 7.7 The polish rule

On everything this phase builds or rebuilds: a button's label is on one line, centred, on the same line as its icon, and the button lines up with the controls beside it (same height, same centre line); every border is closed on all four sides and at every corner, and nothing is clipped by its container. This includes the sub-header's figures, the menu and its submenus, and the bar's three buttons. Fix it in the shared styles (`frontend/src/styles.css`), where Phase 9's polish pass put its rules, not control by control. §10's checklist measures it.

## 8. Parts 3 and 5: the file manager (the 08:30Z request)

Kept from the first version of this prompt, with the choices recorded in the 08:30Z decision line. Part 3 builds the backend of this section, Part 5 the UI.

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
- **Large selections.** "Everything in this view" goes to the server as the view query, with its filters, plus the ids left out (`{view, folder, q, filters, except: […]}`), never as tens of thousands of ids. One server function resolves a selection, and every batch action uses it: Scan, Sort, Rename to the naming pattern, Compress, Optimize, Test, Look for duplicates, Lock, Delete, Restore.
- **Touch and phone width.** A long press on a row starts selection mode: a checkbox on every row, tap to toggle, and a bar that sticks to the bottom with "N selected" and one "More" button that opens the menu of §8.5 as a sheet. The selection box is for mouse and pen only.
- The selection survives scrolling, live updates and page loads, and clears when the view or folder changes. Rows that disappear (moved, deleted) leave the selection.
- **Several items selected.** The pane shows "N items selected": total size, counts by status, how many are locked, and the "Actions" button. With one item it is the single-file pane.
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

This menu is the one place work is started from in Files (§7.3).

- **Where it opens.** On a folder row, on a file row, on a selection of several files or folders, on a sidebar folder, on a library heading, and on a row of the Quarantine view and the History tab (each with its own items).
- **How it opens, with and without a mouse** (UI_SPEC §5: every control is reachable without one).
  - Mouse: right-click.
  - Keyboard: Shift+F10 or the Menu key on the focused row or sidebar entry; the "Actions" button in the list header and the pane; the items that have shortcuts (F2, Delete) work without opening it.
  - Every row has a "More actions" (⋯) button at its end (on hover and focus, always on touch).
  - Touch and phone width: a long press on a row, or the "More" button of the selection bar (§8.2); the menu opens as a sheet from the bottom with the same items.
  - Explorer's rule: right-clicking a row outside the selection selects that row alone first; right-clicking inside the selection keeps it, and the menu acts on every selected item. The browser's own menu is suppressed only where this menu opens.
- **Items**, grouped, each with its shortcut on the right. Only items that can apply to this kind of selection are shown. The plan fixes the order and keeps the top level short enough to read at a glance; Filter and Compress are submenus, and more may be if it has to be.
  - What mediaMaster does: Scan; Sort (Sort this file / Sort the N ready files, Change match, Undo); Rename (F2, one item) and Rename to the naming pattern (several files or a folder, C4); Look for duplicates, Remove the approved duplicates; Filter ▸; Compress ▸ (Check what can be made smaller, Test compression, Compress, Optimize, Restore original).
  - The file-browser basics: Watch (files); Lock or Unlock (Lock when any selected item is unlocked, otherwise Unlock); Download, one file only; Show history; Delete (Del).
- Items that apply to this kind of selection but not right now stay visible and disabled, with the reason on hover and for screen readers: "Rename one item at a time, or use Rename to the naming pattern", "Download one file at a time", "Folders can't be downloaded; open the folder and pick a file", "Locked: unlock it first", "This is one of your library folders; change it in Settings", and the server's own words for Compress.
- **Behaviour.** `role="menu"` with `menuitem`s and proper submenus, arrow keys (Right opens a submenu, Left closes it), Home and End, Enter, first-letter jump; Escape closes and returns focus to where it was opened from. It stays inside the window (flips up or left near the edges) and closes on an outside click, scroll, resize or view change, but not on a live update. Items are at least 44 px tall on touch.
- **Watch.** A large player dialog (most of the window; Escape closes) using the existing stream endpoint (HTTP Range, no transcoding), with the file name, previous and next file in the current view, and "Open in the side pane". A format the browser can't play shows the four stills and "This format cannot play in the browser" (UI_SPEC §3).
- **Rename.**
  - Inline in the row, as in Explorer: the name becomes an input with the name selected without the extension. Enter saves, Escape cancels, clicking away saves.
  - The new name must be one path component. Refuse `/ \ : * ? " < > |`, control characters, an empty name, `.` or `..`, a name ending in a space or dot, and names over 255 bytes. Apply Unicode NFC (SPEC §6.4). Changing the extension asks first: "Change the extension from .mkv to .mp4? The file may stop playing."
  - Never overwrite. A name that already exists in the folder, compared case-insensitively, is refused: "There is already a file called …".
  - A video's sidecars that share its stem (subtitles with their language and forced / sdh suffixes, .nfo, artwork) are renamed with it, and the preview lists them.
  - Folders: the folder is renamed and every file below it keeps its DB row, with paths updated in one transaction. A library folder itself can't be renamed here. The journal must record a folder rename so that §9.1 can follow every file below it.
  - Tidy in place would rename a renamed file back to the naming pattern, so the rename box has a checkbox "Lock it, so mediaMaster keeps this name", on by default. Unchecked, it says "The next tidy may rename it back to the naming pattern."
  - Journaled (`move`) before it runs, recorded as one History change of kind `rename` ("Renamed 'a.mkv' to 'b.mkv'"), revertible like a sort. Honors preview mode.
- **Rename to the naming pattern** (C4). For several files or a folder: each identified, unlocked file is renamed, where it is, to what the naming pattern gives it, through the existing tidy-in-place planner (not a second implementation). The preview lists old and new names; files that are not identified, locked or already right are listed as skipped with the reason. One History change of kind `rename`.
- **Lock and Unlock.**
  - A lock means mediaMaster changes nothing at that path: no sort, tidy, rename to the naming pattern, move, routing move, duplicate removal (a locked file can be the keeper, never the copy removed), compress or image optimizing, NFO or sidecar writing, quarantine cleanup, and no History revert, restore or Undo that would move it. Reading is fine: scanning, ffprobe, thumbnails, stills, playback, hashing, and identifying it for the pane.
  - Locking a folder locks everything inside it, including files that arrive later. An item inside a locked folder shows "Locked by folder <name>" and is unlocked only by unlocking that folder.
  - The user's own Rename and Delete are disabled on locked items ("Locked: unlock it first").
  - Shown as a lock icon and the word "Locked" beside the name. It is not a new status. A "Locked" view in the sidebar with a live count. Every batch action skips locked items and says "N locked items skipped".
  - Every planner and executor checks locks when it plans and again when it runs: a file locked between the preview and Apply, or while its job waits in the queue, is refused with "Locked since the preview".
  - Data: a `lock` table (id, path, kind `file | folder`, dev and inode for files, created_at). A file's lock follows it through the user's own rename. One function `is_locked(path)` is used by every planner, indexed so it stays cheap at 50,000 files.
  - Lock and Unlock change no files, so preview mode does not apply and they are not History changes. `POST /items/lock {selection, locked: true | false}`.
- **Download.** `GET /files/{id}/download`: `Content-Disposition: attachment` with the file name (RFC 6266, with RFC 5987 `filename*` for non-ASCII names), HTTP Range so big downloads can resume, the same auth as every endpoint, and only files known to the DB whose real path is inside the configured folders. No zips: folders and multi-selections can't be downloaded.
- **Show history.** Opens the History tab filtered to this file or folder (§7.4).
- **Delete.**
  - It always asks first: "Move 3 items to quarantine?", the names (then "and N more"), the number of files including those inside folders, the total size, and "You can restore them from Quarantine until <date>." Buttons "Move to quarantine" and "Cancel"; Cancel has the focus, and Escape cancels. In preview mode this dialog is the preview dialog with the same wording at the top: one dialog, never two in a row.
  - Delete never removes anything permanently. Each file moves into the quarantine on its own filesystem (`<data>/.mediamaster-trash/<date>/<relative path>`, the same rename as for duplicates). This works even when the Quarantine setting for duplicates is off and in folders where "Deletions allowed" is off, because moving to quarantine is not a deletion. Files are removed for good only by the existing retention purge through the single deleter (SPEC §8.5, §13 rule 2).
  - Each file is journaled (`quarantine`, with size, mtime and fingerprint) before it moves. A deleted video's sidecars go with it. Folders left empty are removed (journaled `rmdir`). The whole action is one History change of kind `remove` ("Moved 3 files to quarantine") and is revertible.
  - Refused per file, touching nothing, when the file is locked, outside the configured folders, changed since the dialog opened, in use by a running job, or the quarantine would be on another filesystem. The result lists each refusal in plain words.
  - Deleted files leave the list. Their DB rows keep identity and match (use the state or `gone_at` Phase 8 uses for quarantined duplicates), so a restore brings them back as they were.
  - `POST /items/delete {selection, preview, preview_token}`.

### 8.6 Every one of these is a job

Rename of a folder, Rename to the naming pattern, Delete, Restore and Lock on a large selection can take time. They run through the activity model of §6.1 from the start, with the same Pause and Stop rules, and they keep the folder totals of §6.3 right.

### 8.7 The Quarantine view

- **Where:** in the Files sidebar below the folders, with a live count and size; the sub-header's Quarantine figure opens it (§2). Its header line says how many files and how much data are in quarantine, where each quarantine folder is, and when files leave it (the retention rule in plain words), with a link to Settings › Quarantine, where the retention and the clearing are.
- **List**, newest first, paginated on the server, virtualized, with the selection of §8.2. Each row: name, original location (long paths cut in the middle, full path on hover), size, when it was removed, why ("Removed duplicate", "Deleted by you", "Original kept after compressing"), and "Leaves quarantine on <date>" or "Kept while it's among your last N changes". Filters: why, and search by name or path. Empty state: "Quarantine is empty. Files you delete and removed duplicates wait here before they're gone for good."
- **Restore** (the menu, and the keyboard) puts each file back at its original path with its sidecars, through the Phase 8 restore code (`plan_revert` / `revert_ops`, extended, not forked) and, for a compressed file's original, Phase 9's restore, as one History change of kind `restore`. It works for any recorded file still in quarantine, whether or not its change is still inside History's revert window. The confirmation says how many files and where they go; in preview mode it is the preview dialog.
- Refused per file, touching nothing, with a fix offered where there is one:
  - Something already sits at the original path: offer "Restore as '<name> (restored).<ext>'" (still never overwrites; if that is taken too, add a number). For a compressed file's original this is Phase 9's Restore instead, with its own question.
  - The original folder is no longer one of your folders, or was renamed since: offer the folder it became when the journal shows the rename (§9.1), else "Restore to…" with the folder browser, limited to the configured folders.
  - The quarantined copy changed or is gone: refused, no fix.
- A restored file comes back in Files with its previous identity and match. A restored duplicate re-opens its group (SPEC §17.4).
- Files inside a `.mediamaster-trash` folder with no journal row are listed read-only as "No record of where this came from", with their path, and can't be restored from the view.
- Menu on quarantine rows: Restore, Restore to…, Watch, Download, Show history. No Rename, Lock or Delete there, and no permanent delete.
- **API.** `GET /quarantine?why=&q=&limit=&offset=` (each item: journal op id, name, original path, quarantine path, size, removed_at, why, purge_after), `POST /quarantine/restore {selection | op_ids, mode: "original" | "renamed" | "to_folder", folder?, preview, preview_token}`, plus the existing summary and cleanup.

## 9. Parts 4 and 5: History that follows the file, and the backup of how the content is organized

Part 4 builds the backend of this section, Part 5 its UI (§7.4). This is the 18:13Z requirement "Ensure media master can still restore file changes and location changes even after a file has been moved and even renamed or resorted into different folders", and "import and export data" as the 18:24Z message defines it.

### 9.1 Restore follows the file

**Outcome.** For any recorded change that the History setting still allows to be reverted (C2), and for any file in quarantine, mediaMaster can put a file back under the name and in the place it had before that change, from wherever the file is now. "Wherever it is now" covers: sorted again into another folder, renamed by the user (§8.5) or by Rename to the naming pattern or tidy, moved by a routing rule, inside a folder that was renamed, compressed in place, restored from quarantine once already, and moved or renamed outside mediaMaster with a file manager. It never overwrites anything, and when the file truly cannot be found, or cannot be told apart from another, it says so plainly and changes nothing.

Today it cannot do this, for the two reasons marked "gives up" in §3: the overlap rule refuses on the first later change, and a reversal only ever looks at the path the journal row left the file at. Both are replaced. This is architecture work for the plan (§5); the rules it must meet:

- **A file has an identity that outlives its path.** Today the only links between journal rows of one file are `media_file_id` and equal path strings. The plan defines the identity and records it on every journal row that moves, renames, quarantines or swaps a file, at the time it is journaled: at least size and fingerprint (`duplicates/hashing.fingerprint`, at most 2 MiB read per file), with device and inode as a fast first check. A sort's `move` row records none of this today; Part 3's new rows record it from their first commit. For rows written before this phase the plan says what is done (computed lazily from the file when it is still where the row left it, never guessed).
- **Find the file, in this order, stopping at the first that proves it.**
  1. **The journal's chain.** Starting from the change being restored, follow that file through every later done step of the app (move, rename, folder rename, re-sort, routing move, restore, compress swap) to the path the app last left it at. Follow by identity and `media_file_id`, not by comparing path text, and handle a folder rename as a move of everything below it.
  2. **Proof at that path.** The file there must be the one the chain ends with (size and mtime as now; fingerprint when either differs or is missing). A compress swap is a known change of content: the chain continues with the compressed file's identity.
  3. **Moved outside the app.** If it is not there, look it up by identity among the files mediaMaster already knows from its scans (the `media_file` rows; device and inode first, then size plus fingerprint), inside the configured folders only. Never walk a library to search (SPEC §3.1): when the folder has not been checked since the file went missing, say so and offer "Scan", which is a job. So that this works, a scan must stop treating a moved file as a stranger: when a new path has the identity of a row that went missing, it is the same file, and its identity, match, lock and history carry over (the plan says exactly when that is proven; one size-and-fingerprint match among several equal files is not proof).
  4. **Not found, or not unique.** No candidate: "mediaMaster can't find this file. It is not where it was left and no scanned file matches it." More than one candidate with the same identity (true duplicates): list them and let the user pick; never pick for them. Found but its content changed since: say that it was changed and restore its name and place only after the user confirms that this is the file.
- **Restore from where it is now, in one step.** The plan step builds, per file, one move from the current path to the earlier path, with missing parent folders made again inside the configured folders, sidecars and subtitles following by the same rules as today, and folders left empty removed. The preview dialog shows exactly that: "From (where it is now) → To (where it was)". It is one new History change, itself recorded with identity, so a restore can be followed and restored like anything else.
- **The newer changes of that file** (C3). Restoring past them does not revert them for other files. For this file their steps are marked as superseded by the restore, History says so on each ("Superseded: this file was restored to an earlier place on …"), and they stop being offered as a way back for it, unless the restore itself is reverted, which brings them back into effect (as reverting an Undo does today, `_REVIVED`). The plan states what replaces `guard` / `blockers` / `chain_of` and the `with_newer` parameter, and keeps "Revert both" working or says what its buttons become.
- **What still refuses, touching nothing.** Something else sits at the earlier path (offer "Restore as '<name> (restored).<ext>'", §8.7's rule; never overwrite); the earlier path is outside the configured folders (offer "Restore to…"); the file or the earlier path is locked; the file is in use by a running job; a permanent delete; a quarantine copy that is gone or changed. Copies and links the app made (copy, hardlink, symlink sorts) are still removed only while the original is in place, now found by the same following.
- **Phase 9's compress restore is not weakened.** "Restore original" must also work after the compressed file was renamed or moved: the original comes back and the compressed file, found by following it, is set aside and removed by Phase 9's steps, at its current place. Today a compressed file that is no longer at the swap's path is treated as already gone, which would leave both files on disk. The quarantine lock, the "compressed file was changed" refusal and the verification gate stay as they are.
- **Folders.** "History changes to files and folders" includes renaming a folder back, and restoring a file into a folder that has since been renamed: the journal's chain gives the folder's present name, and the preview says which path will be used.
- **Safety, unchanged:** journal before each step; `rename_noreplace` for every move; real paths resolved and inside the configured folders before every write; preview mode and its token (the token covers the current paths, so a file that moves between preview and Apply makes the token stale); locks checked at plan and at run; one refused file never stops the others; the crash recovery of `history.recover_interrupted` understands every new row and status. Restore jobs follow §6.1.
- **Cost.** Following a file costs journal lookups and at most one fingerprint per file, when a restore is planned. Nothing is fingerprinted or walked while idle, and listing History reads no media file. The plan gives the indexes needed so that a restore of a 5,000-file change plans in seconds.
- **Data.** New columns and tables by migration with the next free Alembic numbers, with a tested downgrade. `journal_op.op` is String(10) and `change_set.kind` String(12): check every new word fits or widen the column.

### 9.2 Export and import a backup of how the content is organized

Jalon, 18:24Z: "users should be able to import and export backups of how their content was organized then re upload back to mediaMaster to rename, resort, and refilter their content from how they had it in the backup".

**Outcome.** Export produces one file that records how the library is organized now. Importing such a file, later or after everything has been renamed and moved, lets mediaMaster put the content back the way the backup has it: each file gets the name, the folder and library, and the match it had, and the rules that shaped the library are put back with it. Files are recognised by what they are, not by where they are, so it works after files were moved or renamed, in the app or outside it.

- **What a backup holds.** The record only. No media, no thumbnails, no passwords, keys, source credentials or session data, and not the History list.
  - **For every file** mediaMaster tracks in the configured folders (videos, and the sidecars that travel with them): its name; its place, as the library (Movies, TV, Anime, New files), the library folder and the path below that folder; its match (source, IDs, title, year, season and episode, the other known IDs); its status; and what is needed to recognise the same file later: size, modified time and fingerprint (§9.1's identity), with device and inode as a hint that is trusted only on the install that wrote it. Files in quarantine are not part of a backup.
  - **The rules that shaped it:** the naming pattern and preset; the folder lists per library with their "New titles go here" marks (§8.1); the routing rules; the filters (C9); the locks on files and folders (§8.5).
  - **Format.** One documented, versioned, plain file (the plan chooses; compressed JSON lines is the obvious one), with a header that says the version, when and by which mediaMaster version it was made, and the counts, so an import can say what it was given before reading it all.
- **Export.**
  - It is a job with real progress (§6.1). A file that has no fingerprint yet gets one during the export (at most 2 MiB read per file); the job's total is known from the database before it starts, and nothing is walked.
  - It records what the database knows. The confirmation says when each library was last checked against the disk and offers "Scan" first, because a file moved by another program since then is recorded where mediaMaster last saw it.
  - It changes no file and no setting, so preview mode does not apply and it is not a History change. The result is a download named with the date.
- **Import is a plan the user sees first, then applies.** Nothing on disk and no setting changes until Apply.
  - **The file is untrusted input.** Its version and every field are validated and sizes are bounded; nothing in it is executed. A path in it is never written to as given: every target is rebuilt from a configured folder of this install plus a relative path whose every part passes §8.5's name rules, and must resolve inside the configured folders. A truncated file, an unknown version, an oversized field or a path that climbs out (`..`) refuses the whole file with the reason, and changes nothing.
  - **Recognising files.** Each file in the backup is looked for among the files mediaMaster knows from its scans, by identity as in §9.1: device and inode first on the same install, then size plus fingerprint; and for a file the app itself changed since the backup (compressed in place), by following the journal's chain to what it became. It never walks a library to search. When a folder has not been checked since the backup was made, the preview says so and offers "Scan" first. A guess is never acted on.
  - **Each file in the backup gets one of these outcomes**, each counted and listed in the preview:
    - Already as in the backup: nothing to do.
    - Will be renamed, moved, or both: one move from where it is now to where the backup has it, built by §9.1's restore step (parent folders made again inside the configured folders, sidecars following, folders left empty removed).
    - Match will be put back: the file's match differs from the backup's. This changes the database only and is part of the same change.
    - Not found: "This file is in the backup but mediaMaster can't find it." Listed, nothing done.
    - In Quarantine now: listed with a link to the Quarantine view, where it can be restored (§8.7); the import does not take files out of quarantine.
    - Cannot be told apart: several files have the same identity. When the backup has as many places for them as there are copies, any pairing gives the same result and the plan takes the one with the fewest moves. Otherwise the candidates are listed and the user picks; nothing is picked for them.
    - Refused, touching nothing: something else sits at the target (never overwritten; listed with what is there); the file or the target is locked now; the file is in use by a running job; the target would be on another filesystem than a move allows.
  - **Files on disk the backup does not know** (added since it was made) are counted and listed, and are left exactly as they are.
  - **Folders that are not the same here.** The backup's library folders are matched to this install's by path. One that is not configured here is asked about in the preview ("The backup's TV folder /mnt/media/TV is not one of your folders. Use which folder?"), with only the configured folders of that library to choose from, or "Leave these files out". The import never adds, removes or changes a library folder.
  - **The rules** (C8). Every rule in the backup that differs from the one in force is shown as "Now → In the backup" and put back with Apply unless unticked. Locks in the backup are put back on the files and folders they belonged to, found by identity. Rules are written before any file moves, so that tidy and routing agree with the result and do not undo it.
  - **Apply** runs as a job in the activity bar with Pause, Resume and Stop (§6.1), through the same executor as a restore, not a second implementation: journal before each step with the file's identity, `rename_noreplace` for every move, locks checked again at run time, one refused file never stops the others. The preview token covers the current paths and the rules, so anything that changed between preview and Apply makes it stale for that file.
  - **It is one change in History**, of its own kind (check the word fits `change_set.kind`), listing every file step and the rules it changed. It can be reverted like a sort, through §9.1: the files go back to where they were before the import, and the rules and matches go back with them. It takes its place in the revert limit like any other change of the user's (C2).
  - **Importing the same backup twice** finds everything already as in the backup and offers nothing to apply.
- **Cost.** Planning an import costs database lookups and at most one fingerprint per file that has none. A 50,000-file backup plans without walking any folder, as a job with an exact total, and the preview pages its lists from the server.
- **API.** `POST /backup/export` (a job; the result is a download), `POST /backup/import` (upload; returns the plan as a job result with its `preview_token`), `POST /backup/import/apply {preview_token, rules, folder_map, choices}` (a job).

## 10. Part 6: checks, earlier checklists, docs

**Tests** (written failing first, in the part that builds what they test). At least:

- Activity model: the accuracy sequence test per kind of job (§6.1); Pause and Stop per kind, with the fixture tree and the journal compared before and after (no partial file, nothing outside the plan touched, done work revertible); Pause takes effect within the plan's stated time; a reload and a restart at each state give back the same picture; a killed step is settled; the queue order and "no two jobs change one folder"; locked files skipped; preview mode and tokens unchanged; idle footprint unchanged.
- Event stream: a dropped event or a reconnect is noticed and repaired.
- Sizes: §6.3's three tests, including the Quarantine total.
- Folders: two Movies and two TV folders saved and read back; nested, duplicate and cross-category folders refused with messages naming both; a new title goes to the "New titles" folder; a new episode of a series already in the second TV folder goes there; tidy never moves files between two TV folders; the migration's backfill and downgrade on a DB with routing folders.
- Lock: a locked file, and a file inside a locked folder, are untouched by Sort, Sort all, tidy, Rename to the naming pattern, the watcher, duplicate removal (as the copy removed), NFO writing, revert, restore, Undo and compress (snapshot the fixture tree before and after); a lock added between preview and Apply refuses that file; after Unlock they are handled again.
- Rename: a file and a folder; sidecars follow; every forbidden name refused; a case-insensitive clash refused; nothing overwritten; the journal row exists before the rename; History revert puts it back; preview mode changes nothing; the lock checkbox locks. Rename to the naming pattern on a selection and on a folder: only identified, unlocked files change, and the preview equals what runs.
- Delete: files, a folder, a mixed selection and a whole-view selection with exceptions go to quarantine on the same filesystem with bytes unchanged; journaled first; works with "Deletions allowed" off; locked items refused; preview mode changes nothing and the token applies exactly the previewed operations; empty folders removed.
- Quarantine: pagination and filters; restore is byte-identical (sha256) with sidecars; an occupied original path is refused, then "Restore as renamed" works; "Restore to…" another folder; a changed quarantined copy is refused; restore works outside the revert window; unrecorded files are listed read-only; a restored duplicate re-opens its group; a compressed file's original is listed and restored by Phase 9's rules.
- **Restore follows the file** (§9.1), each on generated fixtures with the tree and the journal compared before and after, and bytes equal by sha256:
  - A file is sorted, then renamed by the user, then moved by a re-sort into another library folder, then renamed to the naming pattern. Restoring the first sort puts it back at its first name and place in one move. Repeat the test restoring each intermediate state.
  - The same with the folder above it renamed in between, and with its sidecars.
  - A sorted file is moved and renamed outside the app (plain `os.rename` in the test). Before a scan the restore says it cannot find it and offers Scan; after the scan it restores it. Moved to another filesystem (new inode): found by size plus fingerprint.
  - Two byte-identical files where one went missing: the restore lists both and moves nothing until one is chosen.
  - The file was deleted outside the app: "can't find this file", nothing changed, the change stays as it was.
  - Something sits at the earlier path: refused, nothing overwritten; "Restore as renamed" works.
  - A change of 3 files where one was later moved: restoring the older change restores all 3; the newer change shows that file as superseded and its other files untouched; reverting the restore brings the newer change back into effect.
  - A compressed file is renamed, then "Restore original": the original is back, the compressed file is gone from its new place, and there is never a moment with neither.
  - A file moved between preview and Apply makes the token stale. A locked file is refused. A restore of a restore works.
  - A scan that finds a file moved outside the app keeps its `media_file` row, match and lock.
  - Kill between journal and move at each step: recovery settles it and a second restore works.
  - Phase 8's and Phase 9's revert, restore and overlap tests still pass, or each one that asserted the old refusal is rewritten to the new rule and listed in `session-notes.md` with its old and new wording.
- **The organization backup** (§9.2), each on generated fixtures with the tree, the settings and the journal compared before and after, and bytes equal by sha256:
  - Round trip: export; then rename files by hand, re-sort some into another library folder, rename a folder, change the naming pattern and tidy, and move and rename one file outside the app (then scan); import the backup. The preview lists exactly the moves that then run, and afterwards every file has the name, folder, library and match the backup recorded, with its sidecars.
  - The export changes no file and no setting, contains no media bytes, no credential, key or session value, and its counts equal the database's. Its progress follows §6.1's accuracy sequence.
  - The preview step changes nothing (tree, settings and journal snapshots), and without Apply nothing ever does. In preview mode and out of it the import is shown first.
  - A file in the backup that was deleted since is reported as not found; a file added since is reported as not in the backup; neither is touched, and the other files are still put back.
  - Something sits at a target path: that file is refused, nothing is overwritten, the others are put back.
  - Two byte-identical files with two places in the backup are both placed; three copies for two places move nothing until the user picks.
  - A file compressed since the backup is recognised through the journal and put back under its name and place. A file in quarantine is reported and stays there.
  - A locked file is refused; a file locked or moved between preview and Apply is refused as stale.
  - The rules: with the section ticked, naming, routing, filters and locks equal the backup's after Apply, and a tidy that follows renames nothing; unticked, no setting changes (C8).
  - A backup whose TV folder is not configured here asks for the folder; with one chosen, files are placed under it; with "Leave these files out", none of them moves.
  - The import is one History change; reverting it puts every file, match and rule back as they were before the import. Stop halfway leaves the files already placed in History and the rest untouched, and a second import finishes the rest.
  - Importing the same backup again reports everything as already there and changes nothing.
  - A truncated file, a wrong version, an oversized field, an absolute path and a path with `..` are each refused whole, changing nothing.
  - Kill between journal and move during Apply: recovery settles it and a second import works.
  - Planning an import of the scale fixture lists no directory.
- Selection: a view query with filters and exceptions resolves to the same ids as listing that view; Compress, Look for duplicates and Delete on a selection act on exactly those files.
- List API: ordering and each filter, against the scale fixture, paginated.
- Download: headers (attachment, `filename*`), Range gives 206, unknown id gives 404, a path outside the folders is refused. Source links: each source's URL builder; a non-http value is never returned.
- `tests/test_single_deleter.py` and Phase 9's verification-gate tests still pass, unchanged.

**The browser checklist** (`tools/ui_files.cjs`, run by `tools/check_phase10.sh 6` when Chromium and Playwright are available, otherwise SKIP, as `check_phase6.sh` does), at 1280 px and 390 px on the scale fixture:

- The header has exactly three links, Files, History and Settings; `/compress` and `/quarantine` land in Files with the right view; `/history` is the History tab.
- The sub-header is present on all three tabs and shows a figure for TV, Movies, Anime and Quarantine (and New files, C7). Each figure equals the size of its fixture folders on disk; it changes without a reload when a file is deleted, restored and compressed; each is reachable by Tab and opens its view.
- The menu: right-clicking a folder, a selection of several files and a single file each shows the items that apply, with Scan, Sort, Rename or Rename to the naming pattern, Look for duplicates, Filter and Compress among them; the same menu opens with Shift+F10, from the row's "More actions" button and from "Actions"; at 390 px from a long press and from "More". Escape returns focus to where it was opened.
- No button that starts work exists in the activity bar, the list header or the pane (count the buttons there: the bar has only Pause or Resume and Stop, and its open / close control).
- Starting from the menu and never leaving Files: scan a folder; filter to what can be made smaller; compress one video; look for duplicates and remove an approved one; rename a file; rename a folder's files to the pattern; delete a file and restore it from the Quarantine view.
- In the History tab: the rename, the sort and the delete just made are listed; after a file is sorted, renamed and re-sorted through the UI, restoring its first change shows a preview "from where it is now, to where it was" and puts it back; "Show history" on a file opens the tab filtered to it; Export backup downloads a file, and Import backup of that file at once reports everything as already there; after a file is renamed and another is re-sorted into a different folder through the UI, Import backup of the same file shows a preview with exactly those two files "from where it is now, to where the backup has it", changes nothing until Apply, then puts both back as a job in the activity bar and appears as one change in the History list, whose Revert undoes it.
- The activity bar during a real job on fixtures: "Counting…" with no percentage first; then the percentage never decreases across samples and ends at 100 % with state done; files left and bytes left reach 0; Pause changes the state within the stated time and the numbers stop; Resume continues; Stop asks where it should, then leaves the stated result and a fixture tree with no partial file. After a page reload mid-job the bar shows the same job and numbers. It is in the same place on all three tabs.
- A folder's size in the sidebar equals its figure's share of the sub-header and the size of the fixture folder on disk.
- Counts, row states and the History list change without a reload when another client makes a change through the API, and an open menu stays open.
- Settings has the Compress, History and Quarantine cards with every control of §7.5, and Files and History have none of them.
- The polish rule, measured on every button and bordered control in every state the checklist visits, the sub-header, the menu and the bar included: the label is one line box; the label and icon centres are within 1 px of the button's centre line; buttons in one row have equal heights; all four border widths are equal and non-zero where a border is drawn; no control's box is cut by a clipping ancestor.
- The file-manager items: a mouse drag from one row to a row 30 rows further down, with auto-scroll, selects exactly those rows; Ctrl+drag adds; Shift+click selects a range; after Ctrl+A the pane's count equals the view's count; the box is visible during the drag with the accent border; a sorted row's computed background differs from an unsorted row's; the right items are disabled for a folder, a locked file and a two-item selection; Delete shows the dialog and nothing moves until it is confirmed; the Matched-to block shows series, season and episode and a link with the expected href.
- No sideways scroll at 390 px; touch targets at least 44 px.

**Earlier checks keep passing.** Run every `tools/check_phase*.sh`. The browser checklists of phases 6, 8 and 9 (`tools/ui_acceptance.cjs`, `ui_history.cjs`, `ui_compress.cjs`) are updated for the new navigation, not deleted: each item keeps what it proves and finds it at its new place. An item about something this phase removes on Jalon's instruction (the four header links, the Compress tabs, the action buttons in the list header and pane, the banner's clearing button, the overlap refusal) is rewritten to the new rule, and each such item is listed in `session-notes.md` with its old and new wording. The number of items per checklist does not go down without a line saying why. Checks 8 and 9 already take about 175 s and 195 s in the cloud with a browser; if a check passes 180 s, give it a part argument rather than dropping items.

**Docs.**

- SPEC.md, next version: §3.1 (the activity model's place in the process and footprint rules); §4.9 (several folders per category, where new titles go); §8.5 (user Delete is a move to quarantine; retention unchanged); §9 (`lock`, the new `library_root` columns, the job and size tables, the identity columns); §10 (new and changed endpoints, the backup endpoints among them, which requests are jobs); §13 (locks; Pause and Stop never leave a partial file); §14; §17 rewritten where it changes (17.2 the new kinds and what a row records; 17.3 the overlap rule replaced; 17.4 restore that follows the file, superseded steps, every refusal and its words; a new 17.5 the organization backup: what it holds, the format and version, the import plan and its outcomes, the rules, its change in History); §18 where Compress is reached from Files and where its restore follows a renamed file; a Phase 10 row in §15; a new "Files" section (rename, lock, download, delete, the Quarantine view) and a new "Activity" section (the model, the per-job table, sizes).
- UI_SPEC.md v4: §1 (three screens, the redirects); §2 rewritten as the Files screen (sub-header, activity bar, sidebar with sizes, ordering, filters, selection, row colours, the menu as the place for actions, Matched-to block, player dialog, the Quarantine view); §4 (Folders card lists; Compress, History and Quarantine cards); §5 (the polish rule; nothing polls; the menu's keyboard and touch access; the selection box has keyboard equivalents); §6 tokens; §8 the History tab (following, superseded, one file's history, Export backup and Import backup with the import preview and every outcome's words); §10 reduced to what still holds and pointing to §2, with nothing a build could mistake for a separate Compress screen.
- `session-notes.md`: files, decisions, deviations, the checklist items and tests rewritten, which of §2's choices were built by default and still wait for Jalon, what is unverified (§12). Leave the Phase log rows alone.

## 11. Rules (SPEC §13 still applies)

- Never overwrite: `rename_noreplace` for every rename, quarantine move and restore, wherever the file is restored from.
- The single deleter stays the only code that removes a file. Menu Delete is a move into quarantine. Discarding a partial file after Stop goes through the executor's existing entry points.
- Resolve real paths and check they are inside the configured folders before every write. A new name is one path component.
- Journal before every write, with the file's identity.
- A file is restored only when it is proven to be the file the record is about. A guess is never acted on: no proof means "cannot be found", and more than one candidate means the user chooses.
- A backup holds the record of how the content is organized and never media. Importing one changes nothing until its preview is applied, never overwrites a file, moves a file only when it is proven to be the file the backup means, leaves alone every file the backup does not know, and is one revertible change in History.
- Preview mode is on by default and is not weakened: every file-changing action has a plan step and a run step built by the same code and honors the token (SPEC §17.1). Pause, Resume and Stop change no media file beyond discarding the app's own partial output, so they need no preview.
- Every planner checks locks when it plans and when it runs.
- Phase 9's verification gate (no lost frames, picture measured against the original before the swap) is not relaxed, bypassed or made optional by anything here, including Pause, Stop, restart recovery and restore.
- Generated fixtures only, in pytest `tmp_path` on a Linux filesystem. Never real media, never the mapped media drives (J: is the real library).
- No new dependencies unless unavoidable (one line each in `docs/dependencies.md`); stay inside the footprint budget (SPEC §3.1). Lists stay virtualized and paginated on the server. No library is walked to answer a request or to find a file.
- Do not push. Commit locally in logical steps, by part.

## 12. Record as not verified

In `session-notes.md`, say plainly what was not proven. Expect at least: browsers other than headless Chromium, a real phone (long press and the menu sheet), a dark theme; a 50,000-file library (sizes, the bar and restore planning were proven on the scale fixture only, unless `measure.sh --50k` was run); Pause by suspending the encoder with a hardware encoder (Quick Sync, NVIDIA), and on Unraid's shares; a real kill or power loss mid-job (forced in tests, not real); folder sizes against changes made by other programs between scans; finding a file moved outside the app on real shares (Unraid's user shares and network mounts can change device and inode numbers; only size plus fingerprint was proven, on a local filesystem); fingerprints of real media that differ only in the middle of the file (the fingerprint reads the first and last 1 MiB); a backup imported on a second real install with different folder paths, and a backup of a 50,000-file library (export time, import planning time, the paged preview); time-left figures on real media; the source link templates for sites the build could not reach; Docker; and anything the plan's per-job table marks as decided without a test.

## 13. Done when

- Every part's tests pass on Linux and the full suite is green (report the counts).
- `tools/check_phase10.sh` has no FAIL and no "not built yet" line, and every earlier check passes (report their SUMMARY lines).
- Frontend typecheck and build are clean, and first-load JavaScript is within 300 KB gzipped.
- SPEC.md and UI_SPEC.md are updated, and `session-notes.md` records, for each choice C2 to C9 of §2, Jalon's answer or that the default was built and waits for him.
- The final message (under 200 words) lists the changed files, the test and check result lines, anything unverified, and what users will notice: three tabs; every action in the right-click menu in Files; the sub-header with live sizes; the activity bar with progress and Pause, Resume and Stop only; several folders per library; drag-to-select; Delete always going to quarantine; Quarantine as a view; History restoring a file even after it was moved or renamed, and Export backup and Import backup there, which save how the content is organized and put it back that way.

## 14. Conflicts with earlier versions of this prompt, and how each was resolved

Jalon's newest words win in each case: the 18:24Z message over the 18:13Z one, that over the 17:56Z one, and all three over the 08:30Z first version. Do not build the left-hand side.

**Changed by the 18:24Z message (against the second revision, commit `f99b848`):**

| The second revision said | Now |
| --- | --- |
| C1 is an open choice: what "import and export data" means | Settled: a backup of how the content is organized (§2, §9.2) |
| Export writes the History record (changes and their steps) | Export writes how the library is organized now: every file's name, place, match and identity, and the rules (naming, routing, filters, locks). The History list is not exported |
| An import only adds records and never moves, renames or restores a file | An import puts the content back the way the backup has it: it renames and moves files, after its preview, as a job, never overwriting |
| Imported changes are listed as "Imported" and take no place in the revert limit | An import is itself one change in History and can be reverted like any other |
| A record that differs from one already present is skipped and reported | Not applicable. What is reported instead: files in the backup that are not found, and files on disk the backup does not know |
| `POST /history/export`, `POST /history/import` | `POST /backup/export`, `POST /backup/import`, `POST /backup/import/apply` |
| Choices C1 to C7 | C2 to C7, and two new ones the 18:24Z words raise: C8 (rules put back with the files) and C9 (what "refilter" covers) |

**Changed by the 18:13Z message (against the 17:56Z revision, commit `7e6e08c`):**

| The 17:56Z revision said | Now |
| --- | --- |
| Two tabs only, Files and Settings; `/history` redirects into Files | Three tabs: Files, History, Settings. `/history` is the History tab (§7.1, §7.4) |
| History is a view in the Files sidebar; an open choice whether History and Quarantine go to Settings instead | History is its own tab, settled. Quarantine is a view in Files and a figure in the sub-header, settled (§2) |
| Actions are offered in the right-click menu, in the pane and in the list header | In the menu only; the pane and list header have one button that opens the same menu (§7.3, §8.5, C5) |
| The menu's first group is the five file-browser items, the app's actions a second group or submenu | The app's actions (Scan, Sort, Rename, Look for duplicates, Filter, Compress) are the menu's main content; it also opens on folders, sidebar folders and library headings (§8.5) |
| Filters are controls in the list header | Filters are set from the menu; the list header shows only the chips of active filters (§7.2) |
| "Check now" beside a folder's size | "Scan" in the folder's menu (§6.3, §7.3) |
| The activity bar opens to a queue where each job is removable, and Settings has a compact bar | The bar holds progress and Pause, Resume, Stop only, the same on every tab; Stop on a waiting job removes it (§7.6, C6) |
| Live sizes are shown in the sidebar | A sub-header on every tab shows them per library and for Quarantine; the sidebar repeats them (§7.2) |
| Rename is for one item at a time | Also "Rename to the naming pattern" for several files or a folder (§8.5, C4) |
| Revert and Restore as Phase 8 built them, moved into a view | Restore follows a file through later moves and renames; the overlap refusal is replaced (§9.1) |
| Nothing about exporting or importing | Export and import in the History tab (what they cover was settled at 18:24Z, below) |
| Five parts | Six parts; Part 4 is History that follows files (§4) |

**Changed by the 17:56Z message (against the first version), and still in force:**

| The first version said | Now |
| --- | --- |
| A Quarantine page at `/quarantine`, a new screen in UI_SPEC §1, with a link in the History banner | A view inside Files (§8.7); `/quarantine` redirects; no banner link |
| Four screens stay (Browse, Compress, History, Settings); the phase only adds to Browse | Three screens. Compress is folded into Files (§7) |
| The Quarantine banner carries "Clear old files from quarantine" | Clearing and retention are in Settings › Quarantine; the view links there (§7.5) |
| "Where Phase 9 was not built or differs, skip or adapt the Compress items" | Phase 9 is built. Compress in Files is required (§7.3) |
| Rename, Delete and Restore run inside their request | They are jobs of the activity model (§8.6) |
| The sidebar shows a live count per folder | A live count and a live size per folder, per library and in total (§6.3) |
| Removing a folder is refused while a job is running in it | Also while one is queued for it |
| One order of work: tests, backend, frontend, docs | Six parts, each with its own commits and check lines (§4) |
| One `check_phase10.sh` run | Runnable per part, each under 180 s |
| Quarantine row menu and Restore know duplicates and deleted files | Also the originals of compressed files, restored by Phase 9's rules (§8.7) |

The readings of Jalon's words that this prompt makes, and that are his to change, are the table of choices C2 to C9 and the three carried-over readings in §2.
