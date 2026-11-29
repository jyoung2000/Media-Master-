# Phase 10, Part 3: the file manager back end (folders, locks, selection, rename, rename to the pattern, delete, quarantine list and restore, download, source links, list API, compress facts)

Run on: Haiku 5.5 (the 18:30Z model rule in `session-notes.md`; the file name keeps the phase table's name). Commit messages start `phase 10 part 3:` and end with the attribution lines the run's own system reminder gives. Never push. Do not start Part 4 or Part 5.

This prompt is standalone. The decisions are in `docs/plans/phase10-plan.md`: §5.1 and §5.2 (identity and what each journal row records), §7 (folders), §8 (the file manager), §10.1 (migration `0013`). Part 2 is already built: it added the activity runner (`backend/mediamaster/activity/`), `job` and `job_item`, `size_total` and `sizes.py`. Read them first and use them; do not build a second job system. Do not re-decide the plan. If something looks wrong, take the plan's choice and record the doubt in Open questions in `session-notes.md`.

## Goal and done means

The file manager's back end is complete and tested: several folders per library with validation; locks that every planner respects; rename (one item and to the naming pattern); delete to quarantine; the quarantine list and its restore; the one selection resolver; the list API with ordering, filters and compress facts; download with Range; source links. Every journal row this part writes carries the file identity. Done means the test files of §Tests pass, the check lines of §Check pass, every earlier check still passes, migration `0013` upgrades and downgrades, and `tests/test_single_deleter.py` still passes.

## Read first

1. `session-notes.md`: the first three bullets under "## State"; the whole "## Build environment"; Decisions dated 2026-11-29T17:35Z and later.
2. `docs/plans/phase10-plan.md` §0, §1, §5.1, §5.2, §7, §8, §10.1, §10.2.
3. `FILE_MANAGER_PROMPT.md` §8 (the source of plan §7 and §8) and §11.
4. Part 2's code: `backend/mediamaster/activity/` (runner, kinds, items, recovery), `backend/mediamaster/sizes.py`, `api/activity_routes.py`, migration `0012_activity`.
5. The existing code this part changes or calls: `backend/mediamaster/models.py` (`LibraryRoot`, `MediaFile`, `JournalOp`, `ChangeSet`); `backend/mediamaster/organize/libraries.py` (`root_for`, `sync_library_rule`); `organize/routing.py` (`is_main`, `pick_root`, routing rules); `organize/views.py` (`folder_counts`, and the browse functions behind `GET /browse/files`, `/browse/folder`, `/browse/groups`); `api/organize_routes.py` (`/libraries`, `/browse/*`, `/files/{id}`, `/files/{id}/undo`, `/plans/apply`, `/journal`); `api/history_routes.py` and `history.py` (`plan_revert`, `revert_ops`, `quarantine_summary`, `purge_quarantine`); `organize/apply.py` (`rename_noreplace`, the tidy planner and its naming pattern, `_do`, `undo_file`); `organize/plan.py`; `duplicates/executor.py` (`_dispose`, the single deleter); `pipeline/scan.py` (matching by path, gone rows); `compress/service.py` and `compress/swap.py` (`compress_candidates` by `path`); `sources/` provider modules (`tmdb.py`, `omdb.py`, `anilist.py`, `anidb.py`, `jikan.py`, `kitsu.py`, `anime/datasets.py`) for the link builders; `docs/providers.md`.
6. The Phase 6 folder tests and the Phase 8 quarantine and revert tests, so you keep their behaviour where the plan keeps it.

## What to build

### A. Migration `0013_identity_folders_locks`

- `media_file.uid` String(32): unique index. Assigned for new rows (uuid4 hex) and backfilled for every existing row in the migration.
- `journal_op`: `uid` String(32) indexed; `dev` Integer; `inode` Integer; `fingerprint` String(64). Index `(uid, id)`.
- `lock`: `id`, `path` Text unique, `kind` String(6) (`file` | `folder`), `dev`, `inode` (nullable), `uid` String(32) nullable, `created_at`. Index on `(dev, inode)`.
- `library_root`: `origin` String(10) (`folders` | `routing`), `new_titles` Boolean. Backfill per plan §7: the lowest id per category is `folders` with `new_titles` true; routing destinations are `routing` with `new_titles` false. Replace `routing.is_main` and the "lowest id is main" rule in `views.folder_counts` with these columns; every caller changes.
- Downgrade drops the new columns and tables and restores the old shape. Test both directions on a database with routing folders and history.

### B. Identity in every journal row this part writes

- `filemgr/identity.py`: `fingerprint(path)` (reuse `duplicates/hashing.py`, at most 2 MiB read), `identity_for(path)` returning `{uid, dev, inode, size, mtime, fingerprint}`.
- Every journal row written by this part (rename, pattern rename, delete to quarantine, folder rename as `movedir`, lock-related rows, the restore of a quarantined file) records `uid`, `dev`, `inode`, `size`, `mtime`, `fingerprint` at the time it is journaled. Also record them on the existing sort and undo rows where this part touches those functions (`organize/apply.py`). Legacy rows stay as they are.
- A scan that finds a new path whose identity matches a missing row carries the uid over (plan §5.1). Implement the rebind in `pipeline/scan.py` after the walk and before identification: rule 1 (same dev and inode, same size, old path gone) and rule 2 (same size and fingerprint, exactly one candidate on each side; more than one is no carry). The rebind moves the row's `path`, `dev`, `inode`, `mtime`, clears `gone_at`, and moves the lock's `path`. Test it.
- `movedir` rows: a folder rename writes one `movedir` row with `src` and `dst` and `uid` = `dir:<hash of the folder path>`; `size` null.

### C. Folders (plan §7)

- `GET /libraries` returns `{movie: [{id, path, new_titles, organize_in_place, deletions_allowed}], tv: [...], anime: [...], new: [...], warnings}`. `PUT /libraries` takes the same shape. The existing `PATCH /libraries/{id}`, `DELETE /libraries/{id}` and `POST /libraries/{id}/scan` keep their paths. Each folder keeps its own library scan rule (`sync_library_rule`).
- Validation on save across all folders of every category: exists, writable, not inside or containing another chosen folder, routing-rule folder or watched folder, one folder per category, no folder twice. Messages in plain words that name both folders. Keep the different-filesystem warning.
- Routing: a new title goes to the folder marked `new_titles` of its category, unless a routing rule matches first. A movie or series with a folder already in one of its category's folders goes there (looked up by identity, then by planned folder name on disk). Tidy in place never moves files between two folders of the same category.
- Removing a folder: refused with 409 while a job is running or queued in it (the runner's lock on its root); the words name the job.

### D. Locks (plan §8.1)

- `filemgr/locks.py`: `is_locked(path) -> LockInfo | None` (file lock, or a folder lock that is a prefix; returns the locking folder's name for "Locked by folder <name>"). Indexed, cheap. Every planner that moves, renames, deletes, compresses, optimizes, writes NFO or sidecars, removes a duplicate, cleans quarantine, or reverts/restores/undoes calls it at plan time and again at run time, and a lock added between preview and Apply refuses that file with "Locked since the preview". Add the call to every existing planner and executor listed in plan §8.1.
- `POST /items/lock {selection, locked: true|false}`: no files changed; not a History change; no preview. Lock on a folder locks everything under it, including files that arrive later.
- A lock follows its file: the scan rebind of §B moves it.

### E. Selection resolver (plan §8.5)

- `filemgr/selection.py`: `resolve(selection) -> ids` where `selection = {view?, folder?, q?, filters?, ids?, except?}`. `ids` (up to 500) for small explicit selections; `view` with `q`, `filters` and `except` for a whole view. It returns media ids in list order. A test asserts that a view query with filters and exceptions resolves to the same ids as listing that view through `GET /browse/files` with the same filters.
- Every batch action uses it: scan, sort, rename to the pattern, compress, optimize, test, look for duplicates, lock, delete, restore.

### F. Rename (plan §8.2)

- `POST /items/rename {selection | id, name, lock: bool, preview, preview_token}` (one item) and `POST /items/rename_pattern {selection | folder, preview, preview_token}` (several files or a folder, through the existing tidy planner, not a second implementation).
- Name rules: refuse `/ \ : * ? " < > |`, control characters, empty, `.` or `..`, names ending in a space or dot, names over 255 bytes. NFC. Extension change: the answer needs `confirm_extension: true`, else 409 with "Change the extension from .mkv to .mp4? The file may stop playing."
- Never overwrite: case-insensitive clash refused: "There is already a file called …".
- Sidecars that share the video's stem are renamed with it and listed in the preview.
- Folders: rename the folder, update every row below it in one transaction, one `movedir` journal row. A library folder itself cannot be renamed here.
- `lock: true` sets a file lock on the renamed path (default on in the UI; the API default is `false`).
- Journal before the rename; one change of kind `rename` with title "Renamed 'a.mkv' to 'b.mkv'"; run as a job (`rename`, `rename_pattern` kinds in the registry); honours preview mode and tokens.
- Rename to the pattern: each identified, unlocked file is planned through the tidy planner; not identified, locked or already right files are "skipped" with the reason; preview lists old and new names; the preview equals what runs.

### G. Delete to quarantine (plan §8.3)

- `POST /items/delete {selection, preview, preview_token}`. Moves each file into quarantine on its own filesystem at `<data>/.mediamaster-trash/<date>/<relative path>` through `rename_noreplace`, works with "Deletions allowed" off, journaled first (`quarantine`, size, mtime, fingerprint), sidecars go with the video, empty folders removed (`rmdir`), one change of kind `remove` ("Moved 3 files to quarantine"). Permanent removal stays with the single deleter and the retention purge.
- Refused per file, touching nothing: locked; outside the configured roots; changed since the dialog opened (the token covers this); in use by a running job (the runner's root lock); quarantine on another filesystem. Each refusal listed in plain words.
- Deleted rows keep identity and match (`gone_at`, as Phase 8 does for quarantined duplicates).
- Runs as a job (`delete`).

### H. Quarantine list and restore (plan §8.4)

- `GET /quarantine?why=&q=&limit=&offset=`: each item has the journal op id, name, original path, quarantine path, size, `removed_at`, `why`, `purge_after`, and `kept` ("Leaves quarantine on <date>" or "Kept while it's among your last N changes").
- `POST /quarantine/restore {selection | op_ids, mode: "original" | "renamed" | "to_folder", folder?, preview, preview_token}`: uses the Phase 8 restore code (`plan_revert`, `revert_ops`), extended and not forked. Mode `renamed` gives "<name> (restored).<ext>" (a number is added when that is taken too). Mode `to_folder` limits the folder to the configured roots. The compressed file's original is restored by Phase 9's rules (existing code). One change of kind `restore`. Works for any recorded file still in quarantine, whether or not its change is inside the window.
- Refusals with the fixes of plan §8.4 and prompt §8.7: something at the original place (offer `renamed`); original folder no longer a folder (offer `to_folder`); the quarantined copy changed or gone (refused, no fix). Unrecorded files in `.mediamaster-trash` are listed read-only with "No record of where this came from" and cannot be restored.
- The existing `GET /quarantine/summary` and `POST /quarantine/cleanup` stay.

### I. List API (plan §8.6)

- Extend `GET /browse/files` (and `/browse/folder`, `/browse/groups` where they apply) with `order` (`name`, `size`, `changed`, `status`, `saving`), `dir` (`asc` | `desc`), and filters `status`, `kind`, `library`, `locked`, `compress` (`can_shrink`, `queued`, `compressed`, `skipped`). Ordering and filters are on the server, paginated, and tested against the scale fixture (`tests/p10_fixtures.py`, `scale="large"` in tests).
- Each row carries the compress facts (plan §8.6): one left join on `compress_candidates` by `path` and the latest compress job for that path. Images (candidates with no `media_file` row) appear only in the compress views (`compress=…`).
- `GET` and `PUT /prefs/files` (or a `setting` key `files_prefs`): the last-used filters and column order, as JSON. The backup reads it.

### J. Download and source links (plan §8.8)

- `GET /files/{id}/download`: `Content-Disposition: attachment` with the RFC 6266 `filename` and RFC 5987 `filename*` for non-ASCII; HTTP Range (206); the same auth as every endpoint; only known files whose real path is inside a configured root (403 otherwise); unknown id 404.
- `GET /files/{id}` adds `links: [{label, url, kind}]`. A URL builder per source in its provider module; https only; built from stored IDs only; never pass a URL from a response or a file through. Templates in plan §8.8 (TMDB, TVmaze, TVDB, IMDb via OMDb, AniList, AniDB, MyAnimeList via Jikan, Kitsu, the local dataset's own https URLs on the listed hosts). Record each in `docs/providers.md`; mark "not live-verified" where the build cannot reach the site.

### K. Compress entries from the Files side

- The Compress candidates keep their table and their keying by path (Phase 9). Files reads them; it does not change Phase 9's endpoints. `POST /items/compress`, `POST /items/optimize`, `POST /items/test`, `POST /items/check_compress` (the selection-based actions) call the existing Phase 9 functions through the runner (job kinds `compress_video`, `compress_test`, `optimize_images`, `compress_scan`).

## Tests (write them first; watch them fail)

- `tests/test_p10_folders.py`: two Movies and two TV folders saved and read back; nested, duplicate and cross-category folders refused with messages that name both; a new title goes to the `new_titles` folder; a new episode of a series in the second TV folder goes there; tidy never moves a file between two TV folders; migration backfill and downgrade with routing folders; removing a folder refused while a job runs in it.
- `tests/test_p10_lock.py`: a locked file and a file in a locked folder are untouched by sort, sort all, tidy, rename to pattern, the watcher, duplicate removal (as the copy removed), NFO writing, revert, restore, undo and compress (tree snapshot before and after each); a lock added between preview and Apply refuses that file; after unlock the file is handled again; a lock follows a file through a scan rebind.
- `tests/test_p10_rename.py`: file and folder; sidecars follow; every forbidden name refused; case-insensitive clash refused; nothing overwritten; the journal row exists before the rename (check the order); History revert puts it back; preview mode changes nothing; the lock option locks; rename to the pattern on a selection and on a folder touches only identified unlocked files, and the preview equals what runs.
- `tests/test_p10_delete.py`: files, a folder, a mixed selection and a whole-view selection with exceptions go to quarantine on the same filesystem with bytes unchanged (sha256); journaled first; works with "Deletions allowed" off; locked items refused; preview mode changes nothing and the token applies exactly the previewed operations; empty folders removed.
- `tests/test_p10_quarantine.py`: pagination and filters; restore is byte-identical (sha256) with sidecars; an occupied original is refused, then `renamed` works; `to_folder` works; a changed quarantine copy is refused; restore works outside the revert window; unrecorded files listed read-only; a restored duplicate re-opens its group (Phase 5 rule); a compressed file's original listed and restored by Phase 9's rules.
- `tests/test_p10_selection.py`: a view query with filters and exceptions resolves to the same ids as the listing; Compress, look for duplicates and delete on a selection act on exactly those files.
- `tests/test_p10_listapi.py`: ordering and each filter on the scale fixture, paginated; compress facts join by path; images only in compress views.
- `tests/test_p10_download_links.py`: headers (attachment, `filename*`); Range gives 206; unknown id 404; a path outside the roots refused; each source's URL builder; a non-http value is never returned.
- Identity: `tests/test_p10_identity.py`: a sort, a rename and a folder rename each write the identity columns; a scan with a moved file keeps its row, uid and lock; two byte-identical files where one went missing are not carried over (no proof).
- Migration `0013` upgrade and downgrade on a database with routing folders, history and locks.

## Check lines (`tools/check_phase10.sh`)

Replace the `part 3` SKIP line with a function `part3` printing one line per item (`PASS`, `FAIL` with its log's first lines, or `SKIP` with a reason):

1. folders (`tests/test_p10_folders.py`)
2. locks (`tests/test_p10_lock.py`)
3. rename (`tests/test_p10_rename.py`)
4. delete (`tests/test_p10_delete.py`)
5. quarantine (`tests/test_p10_quarantine.py`)
6. selection (`tests/test_p10_selection.py`)
7. list API (`tests/test_p10_listapi.py`)
8. download and links (`tests/test_p10_download_links.py`)
9. identity (`tests/test_p10_identity.py`)
10. migration 0013 upgrade and downgrade
11. part 2's items still pass (run `tests/test_p10_activity.py -q` and `tests/test_p10_sizes.py -q`, one item)
12. `tests/test_single_deleter.py` still passes

Each part finishes under 180 s on 2 CPUs. Split long pytest calls by `-k`.

## Rules that apply (`FILE_MANAGER_PROMPT.md` §11, SPEC §13)

- Never overwrite: `rename_noreplace` for every rename, quarantine move and restore, wherever the file is restored from.
- The single deleter stays the only code that removes a media file. A menu Delete is a move into quarantine.
- Resolve real paths and check they are inside the configured folders before every write. A new name is one path component.
- Journal before every write, with the file's identity (§B).
- A file is restored only when proven to be the file the record is about. A guess is never acted on.
- Preview mode is on by default and is not weakened: every file-changing action has a plan step and a run step built by the same code and honours the token (SPEC §17.1). Lock and Unlock change no file and need no preview.
- Every planner checks locks when it plans and when it runs.
- Phase 9's verification gate is not relaxed or bypassed.
- Generated fixtures only, in `tmp_path` on Linux. Never real media, never the mapped media drives.
- No new dependencies unless unavoidable (one line each in `docs/dependencies.md`). Lists stay virtualized and paginated. No library is walked to answer a request or to find a file.
- Do not push. Commit locally in logical steps: migration and models; identity; folders; locks; selection; rename; delete; quarantine; list API; download and links; check lines and docs notes.

## Record in `session-notes.md`

- Decisions: the commit list; each place where you chose differently from the plan, with why.
- Deviations from SPEC: anything that departs from SPEC §8.5, §9, §13 or §17.
- Open questions: anything the plan left open.
- Phase 8 tests that you had to rewrite to the new rule: list each one with its old and new wording (plan §10.2).
- Do not edit the Phase log rows.

## Report (under 200 words)

Commit hashes; pytest counts per file; check lines and results; what is unverified; what Part 4 needs (identity columns; `filemgr/identity.py`; the restore path in `api/history_routes.py`; where `is_locked` is called).
