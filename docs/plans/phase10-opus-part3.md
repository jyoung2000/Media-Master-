# Phase 10, Part 3: the file manager back end (folders, locks, identity, selection, rename, rename to the pattern, delete, quarantine list, list API, download, source links, compress actions)

Run on: Haiku 5.5 (the 18:30Z model rule in `session-notes.md`; the file name keeps the phase table's name). Commit messages start `phase 10 part 3:` and end with the attribution lines the run's own system reminder gives. Never push. Do not start Part 4 or Part 5.

This prompt is standalone. The decisions are in `docs/plans/phase10-plan.md`: §5.1 to §5.3 (identity, what each journal row records, finding the file), §7 (folders), §8 (the file manager), §10.1 (migration `0013`), §11.1 (which part builds which route). Do not re-decide the plan. If something looks wrong, take the plan's choice and record the doubt in Open questions in `session-notes.md`.

Part 2 is built. It added the activity runner (`backend/mediamaster/activity/`: `runner.py` with `start`, `checkpoint` and `claimed_by`; `kinds.py`; `items.py`; `recovery.py`), `job` and `job_item`, `size_total` and `sizes.py`, the `/activity` and `/jobs` routes, and the stub `backend/mediamaster/filemgr/locks.py` with `is_locked(path) -> LockInfo | None` returning `None`. Use them; do not build a second job system. Every action in this part that changes files is a job started through `runner.start`, with its writer locks as `lock_keys` (`lr:<id>` or `wr:<id>`); `runner.writer_lock(keys)` is the context manager that the compress swap uses (Part 2, section C).

## Goal and done means

The file manager's back end is complete and tested: several folders per library with validation; locks that every planner respects; the identity that Part 4 needs in every journal row this part writes; rename (one item and to the naming pattern); delete to quarantine; the quarantine list; the one selection resolver; the list API with ordering, filters and compress facts; download with Range; source links; the compress actions on a selection. Done means: the test files of "Tests" pass, in the groups of "Check lines"; the check items of "Check lines" print PASS; every earlier check still passes; migration `0013` upgrades and downgrades; `tests/test_single_deleter.py` still passes.

## Read first

1. `session-notes.md`: the first three bullets under "## State"; the whole "## Build environment"; Decisions dated 2026-11-29T17:35Z and later.
2. `docs/plans/phase10-plan.md` §0, §1, §3.4 (path claims), §4, §5.1 to §5.3, §5.8, §7, §8, §10.1, §10.2, §11.1.
3. `FILE_MANAGER_PROMPT.md` §8 and §11 (the plan's §7 and §8 are its digest; the plan wins where they differ, as §8 of the plan says).
4. Part 2's code (see above) and `api/activity_routes.py`.
5. Existing code this part changes or calls: `models.py` (`LibraryRoot`, `MediaFile`, `JournalOp`, `ChangeSet`, `WatchRule`); `organize/libraries.py` (`root_for`, `sync_library_rule`); `organize/routing.py` (`is_main` at the lowest id per category, `pick_root`, the `routing_rules` setting at `:34,44`, `save` at `:135-143` which creates `library_root` rows for destinations); `organize/views.py` (`folder_counts`, the browse functions behind `GET /browse/files`, `/browse/folder`, `/browse/groups`); `api/organize_routes.py` (`/libraries`, `/browse/*`, `/files/{id}`, `/files/{id}/undo`, `/plans/apply`, `/journal`, the watch rule at `:100`); `api/history_routes.py` and `history.py` (`quarantine_summary`, `purge_quarantine`); `organize/apply.py` (`rename_noreplace`, `_do`, `_inverse`, `undo_file`, the copy at `:157-166`, sidecar journaling at `:379`); `organize/plan.py` (the tidy planner and the naming pattern); `duplicates/executor.py` (`_dispose`, `discard_partial` at `:84-92`, the single deleter, `quarantine_copy_problem` at `:501-523`); `pipeline/scan.py` (matching by path, the rows created at `:118,135`, gone marks at `:232`); `models.py:92` (`media_file.path` unique); `compress/service.py` and `compress/swap.py` (the swap's journal rows: `quarantine` at `swap.py:231`, `swap_in` at `:247`; `compress_candidates` keyed by `path`); `duplicates/hashing.py` (`fingerprint`); `sources/` (`tmdb.py`, `omdb.py`, `anilist.py`, `anidb.py`, `jikan.py`, `kitsu.py`) and `anime/datasets.py` for the link builders; `docs/providers.md`.
6. The Phase 6 folder tests and the Phase 8 quarantine tests, so you keep their behaviour where the plan keeps it.

## What to build

### A. Migration `0013_identity_folders_locks`

- `media_file.uid` String(32): unique index. New rows get a uuid4 hex. Every existing row is backfilled in the migration, row by row (no folder is walked).
- `media_file.parent_uid` String(32), nullable: for a sidecar, its video's uid.
- `journal_op`: `uid` String(40) nullable (it holds `orig-` plus 32 hex, 37 characters, so String(32) is too short; SQLite would not refuse it, but the model and migration must say 40); `dev` Integer; `inode` Integer; `fingerprint` String(64). Indexes `(uid, id)` and `(op, id)`.
- `lock`: `id`; `path` Text, unique; `kind` String(6) (`file` or `folder`); `dev`, `inode` Integer nullable; `uid` String(32) nullable; `created_at`. Index `(dev, inode)`.
- `library_root`: `origin` String(10) (`folders` or `routing`); `new_titles` Boolean. Backfill: the lowest id per category is `folders` with `new_titles` true; every routing destination is `routing` with `new_titles` false. Replace `routing.is_main` and the "lowest id per category is main" rule in `views.folder_counts` with these columns. Every caller moves to `new_titles`.
- Downgrade drops the new columns and tables and restores the old shape. Test both directions on a database with routing folders, history and locks.
- Models in `models.py` match.

### B. Identity (plan §5.1, §5.2, §5.3)

- `filemgr/identity.py`: `fingerprint(path)` (reuse `duplicates/hashing.py`; at most 2 MiB read) and `identity_for(path)` returning `{uid, dev, inode, size, mtime, fingerprint}`.
- **Proof** (B3). A file is the same file when its size is equal and either its mtime is equal or its fingerprint is equal. Dev and inode only rank candidates. Dev and inode alone never prove anything: the same inode number is reused after a delete.
- **The scan merge** (I7, §5.1). The merge is in `pipeline/scan.py`. The walk inserts rows as today and sets `first_seen_at` of each inserted row to the scan's start time, recorded before the walk; "created in this scan" means `first_seen_at` equal to that time. After the walk, across all watch rules, the rows created in this scan (`N`) are compared with rows marked `gone_at` (`G`). `G` leaves out every row whose latest step row for its uid is a done `quarantine` or `delete` (the file is in quarantine or deleted for good; a removed duplicate has the keeper's size and fingerprint, so it must never take another file's identity). `N` and `G` are the same file when the proof holds and the key is unique: exactly one `G` and exactly one `N` carry it. Then `N`'s child rows (`parent_id` = `N.id`) move to `G.id`, `N`'s database row is deleted (it has no journal rows and no file is touched), and `G` takes `N`'s path, dev, inode and mtime, with `gone_at` null. `G` keeps its uid, match, lock and history, and its lock's path moves with it. `media_file.path` is unique, so the order matters. More than one candidate: no merge. The merge runs before identification.
- **Every journal row this part writes** records `uid`, `dev`, `inode`, `size`, `mtime`, `fingerprint` at the time it is journaled (computing the fingerprint if unknown). This covers rename, pattern rename, delete to quarantine, folder rename (`movedir`), the restore of a quarantined file (in Part 4; the row layout is fixed here), and lock rows.
- **Every existing writer records identity too** (B1, P3 scope): the sort and auto sort and the undo rows in `organize/apply.py`; the copy, hard link and symlink sorts (`organize/apply.py`); the duplicate quarantine (`duplicates/executor.py` `_dispose`); the compress swap (`compress/swap.py`). For the swap, the batch's `quarantine` row of the original carries the uid `orig-<uid>` (the original's own identity, which begins `orig-`, so the file's chain never reads it), and the `swap_in` row carries the file's uid with the new size, mtime and fingerprint. The `swap_in` row's `src` stays the `.mm-compress.part` path, as Phase 9 writes it (`swap.py:247`); the original's path is the `src` of the `orig-<uid>` row. The swap's `rollback` rows (`swap.py:253, 322`) move the original back, so they carry `orig-<uid>`, not the file's uid. Phase 9's writing order and Phase 9's rows are otherwise unchanged. Legacy rows stay as they are.
- **A reversal row carries the uid of the row it reverses**, with one exception: the reversal of an `orig-<uid>` `quarantine` row (`_run_steps`, `organize/apply.py:939-941`, which writes `ch.journal(g.fid, "restore", j.dst, j.src, …, undoes=j.id)` today) brings the original back, so it carries the file's own uid `<uid>` with the original's size, mtime and fingerprint. Otherwise the file's chain would end at `aside` for good after any Restore original.
- **New rows write the fingerprint into both `fingerprint` and `hash`**, so Phase 8 and Phase 9 readers keep working. The legacy `hash` column is read as the fingerprint when `fingerprint` is null (plan §5.2).
- `movedir` rows: `uid` = `dir:<dev>-<inode>` of the folder at journal time; `size` null; `src` and `dst` the folder paths.
- Sidecars are `media_file` rows with their own uid and a `parent_uid`. Their journal rows carry their own uid.
- **The uid of a row is never taken from the `fid` argument.** A sidecar's row (`organize/apply.py:379`, `duplicates/executor.py:769` and `:839`) is written with another file's `media_file_id`. Its `move` or `quarantine` row carries the sidecar's own uid, from its `media_file` row (`role` sidecar, found by its `src` path; null when it has none, plan §5.7). Its `copy`, `hardlink` or `symlink` row carries a new uid of its own, like every copy row (next bullet). The scan that adopts it sets its `parent_uid` to the video copy's new uid from the same change and unit. The `delete` rows the purge writes (`history.py:630` refused, `:641` purged) carry the uid of the `quarantine` row `j` they act on: the file's uid for a deleted or removed copy, `orig-<uid>` for a compressed original. They are not written with `j.media_file_id` of another file. Without this, a video's chain reads its sidecar's move and stops, and a compressed file's chain reads the original's purge. Tests `test_sidecar_and_purge_rows_carry_their_own_uid` and `test_sidecar_uid_not_video_uid_in_chain`.
- **A copy's uid.** Copy, hard link and symlink rows carry a new uid `N`, made when the row is journaled. The sort writes no `media_file` row for the new file. The scan that first lists the new path creates its row with uid `N` when a done copy, hard link or symlink row has that `dst`, and no row has that path, and either no row has `N` or the only row with `N` is `gone_at` set, which is then revived at that path (plan §5.1, §5.2). A redo row (a `copy`, `hardlink` or `symlink` with `undoes`) carries `N` and starts the chain again (plan §5.3). Tests `test_copy_row_uid_adopted_by_scan` and `test_walk_hardlink_undo_revert_then_restore`.

### C. Folders (plan §7)

- `GET /libraries` → `{movie: [{key, id, path, new_titles, organize_in_place, deletions_allowed}], tv: [...], anime: [...], new: [{key, id, path}], warnings}`, plus the old fields (`folders` as today) until Part 6 updates the callers (I10). `key` is `lr:<id>` for a library folder and `wr:<id>` for a New files folder: New files folders are `WatchRule`s (`api/organize_routes.py:100`), not `library_root` rows (I9). `PUT /libraries` takes the same shape; New files entries change watch rules, library entries change `library_root` rows.
- The existing `PATCH /libraries/{id}`, `DELETE /libraries/{id}` and `POST /libraries/{id}/scan` keep their paths. Each folder keeps its own library scan rule (`sync_library_rule`).
- **Validation on save**, across all folders of every category: exists, writable, not inside or containing another chosen folder, routing-rule folder or watched folder; one folder belongs to one category; no folder twice. Messages in plain words that name both folders, for example "The Movies folder /a is inside the TV folder /a/tv". Keep the warning about different filesystems.
- **Routing.** A new title goes to the folder with `new_titles` of its category, unless a routing rule matches first (the `routing_rules` setting). A movie or series that already has a folder in one of its category's folders goes there: looked up by identity (an existing sorted file of the same identity), then by the planned folder name on disk. A series is never split. Tidy in place never moves a file between two folders of the same category; a title found in two of them gets a note in the pane and is not merged.
- **Removing a folder** asks first in the UI (Part 5). The API refuses with 409 while a job is running or queued in that folder (use the runner's state for the folder's lock key (`lr:<id>` or `wr:<id>`); the words name the job: "In use by a running job: <title>."). Its files leave the Files views; History rows stay.
- `new_titles` and `origin` are written by `PUT /libraries` only, never by an import.

### D. Locks (plan §8.1)

- `filemgr/locks.py`: fill in the stub from Part 2. `is_locked(path) -> LockInfo | None`: true when the path has a file lock, or any folder lock is a prefix of it. `LockInfo.by_folder` is the locking folder's name for "Locked by folder <name>". Indexed, so cheap at 50,000 files.
- Every planner and executor that moves, renames, deletes, compresses, optimizes, writes NFO or sidecars, removes a duplicate (a locked file may be the keeper, never the copy removed), cleans quarantine, or reverts, restores or undoes, calls `is_locked` when it plans and again when it runs. A lock added between preview and Apply refuses that file with "Locked since the preview". Add the calls to the existing planners and executors (`organize/apply.py`, `organize/plan.py`, `duplicates/executor.py`, `compress/service.py`, `compress/swap.py`, `organize/nfo.py`, `history.py`, the watcher's sort).
- Reading is fine: scanning, ffprobe, thumbnails, stills, playback, hashing, identifying for the pane.
- **Path claims** (Part 2's runner): a writer also refuses a path that another running or queued job claims, and a folder that contains a claimed path (`runner.claimed_by(path, asking_job_id)`), with "In use by a running job: <title>. Wait or stop it."
- `POST /items/lock {selection, locked: true | false}`: no file changes; not a History change; no preview. A folder lock covers everything under it, including files that arrive later. Unlock of a folder unlocks the files inside that are not locked by their own lock.
- A file's lock follows its file: the scan merge (§B) moves the lock's path.
- Locked items show a lock and the word "Locked" in the API (`locked: true`, `locked_by`).

### E. Selection resolver and summary (plan §8.5)

- `filemgr/selection.py`: `resolve(selection) -> media ids in list order`, where `selection = {view?, folder?, q?, filters?, ids?, except?}`. `ids` (up to 500) for an explicit selection; `view` with `q`, `filters` and `except` for a whole view.
- `POST /selection/summary {selection}` → `{files, bytes, by_status: {...}, locked, folders}`, from the same resolver.
- Every batch action uses the resolver: scan, sort, rename to the pattern, compress, optimize, test, look for duplicates, lock, delete. (Restore uses it in Part 4.)

### F. Rename (plan §8.2)

- **Before any rename or delete, teach `history.py` the kinds (B3).** Add `rename` and `remove` to `KINDS`, `WINDOW_KINDS`, `REVERTIBLE_KINDS` and `WORKING` (`history.py:35-39`, `:131`; "Renaming files", "Moving files to quarantine"). Without `WINDOW_KINDS`, `window_ids` (`:287-289`) does not count the change and `why_not` refuses it as too old at once. Add `movedir` to `REVERSIBLE_OPS` (`:46`). Teach `counts_of` (`history.py:136-172`) the `movedir` op (counted as `folders_renamed`). Teach `_inverse` (`organize/apply.py:548-617`) and `_run_steps` (`:913`) the `movedir` op: the inverse is `rename_noreplace(dst, src)`, journaled first as a `movedir` row with `undoes`. In the same transaction it rewrites `media_file.path`, `unit_path` and every `lock.path` from `dst` back to `src` by prefix (the same `LIKE … ESCAPE` test), so that the rows and locks below the folder are where the folder is again. It is refused with OCCUPIED when `src` exists, and with "Something inside is locked: <name>. Unlock it first." when a lock lies under `dst`. Without this, a folder rename is refused as "This step can't be reverted." (`NOT_BACK`, `:617`).
- `POST /items/rename {id | selection of one, name, lock: bool (the API default is false; the UI sends `lock: true` by default, Part 5), confirm_extension: bool, preview, preview_token}` for one item. `POST /items/rename_pattern {selection | folder, preview, preview_token}` for several files or a folder, through the existing tidy planner (`organize/plan.py`), not a second implementation.
- **Name rules.** Refuse `/ \ : * ? " < > |`, control characters, an empty name, `.` or `..`, a name ending in a space or a dot, and names over 255 bytes. Apply Unicode NFC. Extension change: without `confirm_extension: true`, 409 with "Change the extension from .mkv to .mp4? The file may stop playing."
- **Never overwrite.** A name that exists in the folder, compared case-insensitively, is refused with "There is already a file called …". The clash check leaves out the item itself, so `a.mkv` to `A.mkv` is allowed. A case-only rename runs as two journaled `rename_noreplace` steps (`move` rows with the file's uid) through a hidden name in the same folder, `.<name>.mm-rename`. That hidden name is the user's file, not a partial copy: no discard function accepts it (`discard_partial` at `duplicates/executor.py:84-92` accepts only `.mm-partial`), and nothing removes it. If the second step fails, the first is reversed (`rename_noreplace(tmp, original)`, journaled as `rollback`); if that fails too, the file stays at the hidden name and the row's error says where. Both `move` rows of the pair are journaled `pending` before the first rename runs. `recover_interrupted` settles a pair as one unit, before it settles single pending rows: when the first row is `done`, or `pending` with its `dst` present, and the second row is not `done`, the hidden file moves to the second row's `dst` when that is free (the second row then `done`), otherwise back to the original name (both rows `failed`, with the words). Test `test_case_only_rename_killed_between_steps_is_finished` (a kill after step 1 commits). `rename_noreplace` is never called with equal source and target.
- **Sidecars** that share the video's stem are renamed with it and listed in the preview.
- **Folders.** The folder is renamed (`rename_noreplace`) and every row below it is updated in one transaction; one `movedir` row. A library folder cannot be renamed here: "This is one of your library folders; change it in Settings." A folder rename needs `renameat2`; without it the rename is refused with "This system can't rename a folder safely here, so the folder was not renamed." (the `os.link` fallback cannot link a directory).
  - Refused, touching nothing, when the folder or anything below it is locked ("Something inside this folder is locked: <name>. Unlock it first.") or claimed by a running job (§D's words).
  - Journal the `movedir` row first, then rename, then rewrite `media_file.path`, `unit_path` and every `lock.path` under `src` to `dst` by prefix (`expected == src or expected.startswith(src + "/")`; SQL with `LIKE … ESCAPE`, escaping `%` and `_`), in one transaction. A file's lock moves with the file.
  - `history._settle_pending` (`history.py:718`) treats `movedir` like `move` (a folder at `dst` and none at `src` means done), and `_follow` (`:760`) does the same prefix rewrite. Test: a kill between the rename and the database update recovers with every row and lock under the new name.
- **Lock on rename.** `lock: true` sets a file lock on the new path (carried in `lock` with the uid).
- **Journal first.** The `move` row (with identity) is written before the rename. One change of kind `rename`, title "Renamed 'a.mkv' to 'b.mkv'". Runs as a job (kind `rename`, or `rename_pattern` for the pattern). Honours preview mode and its token: the token is the hash of the plan (§6.8's rule).
- **Rename to the pattern:** each identified, unlocked file is planned by the tidy planner. Files that are not identified, are locked, or already have the right name are "skipped" with the reason. The preview lists old and new names; the preview equals what runs. One change of kind `rename`.

### G. Delete to quarantine (plan §8.3)

- `POST /items/delete {selection, preview, preview_token}`. Each file moves through `executor._trash_target(path, root, today)` and `rename_noreplace`, exactly as `_dispose(trash=True)` does: `<parent of its library folder>/.mediamaster-trash/<date>/<path relative to that parent>`, on the file's own filesystem. It is not under `<data>` (that would be another filesystem, and a folder the purge and the quarantine list never see). For a file in a New files folder, `root` is that watch rule's folder, passed as a `LibraryRoot`-like object with `.path`. Extend `history.trash_bases` (`history.py:526-527`) to the parents of the watch rule folders, so that the purge, the quarantine list and the summary see those files. This works when "Deletions allowed" is off, because moving to quarantine is not a deletion. Only the retention purge, through the single deleter, removes files for good.
- Each file is journaled first (`quarantine` with identity), then moved. A video's sidecars go with it. Folders left empty are removed (`rmdir`, journaled). One change of kind `remove`: "Moved 3 files to quarantine", revertible.
- Refused per file, touching nothing, with a plain-words reason: locked; outside the configured roots; changed since the dialog opened (the token does not cover mtime, so the run also re-checks size and mtime before each move); in use by a running job (the claims, §D); quarantine on another filesystem.
- Deleted rows keep identity and match: `gone_at` is set, as Phase 8 does for quarantined duplicates. `_follow` (`history.py:760`) sets `gone_at` for a `quarantine` row of a `remove` change, as it does for `duplicates`.
- Runs as a job (kind `delete`).

### H. Quarantine list (plan §8.4)

- `GET /quarantine?why=&q=&limit=&offset=` → `{items, total}`. Each item has the journal op id, name, original path, quarantine path, size, `removed_at`, `why` (`duplicate`, `deleted`, `compressed_original`), `purge_after`, and `kept`: "Leaves quarantine on <date>", or "Kept while it's among your last N changes". Filters: `why`; search by name or path. Paginated on the server.
- Files inside `.mediamaster-trash` with no journal row are listed read-only with "No record of where this came from". They are found by a directory listing of each `trash_bases` folder, paged. That lists the quarantine folders only, never a library; say so in a code comment, so that no one takes it for a library walk.
- `GET /quarantine/summary` and `POST /quarantine/cleanup` stay.
- **The restore is not in this part.** `POST /quarantine/restore` is built in Part 4 with the restore that follows the file (plan §11.1).

### I. List API (plan §8.6)

- `GET /browse/files` (and `/browse/folder`, `/browse/groups` where they apply) take `order` (`name`, `size`, `changed`, `status`, `saving`), `dir` (`asc` or `desc`), and filters: `status`, `kind` (`video` or `image`), `library`, `locked`, and `compress` (the state: `can_shrink`, `queued`, `compressed`, `skipped`; with `skipped_reason`). Ordering and filters are on the server and paginated. Test on the scale fixture.
- The view `view=compress` with `kind=image|video` (plan §9.1) is the compress view. `compress=` is only the state filter.
- **Compress facts** on each row, from one left join on `compress_candidates` by `path` and the latest `compress_jobs` row for that path: codec, resolution, bitrate, estimated saving or test result, and the compress state with its reason.
- Images (candidates with no `media_file` row) appear only in the compress views. Ordinary folder views show videos only.
- `GET /prefs/files` and `PUT /prefs/files`: the last-used filters and column order, stored as JSON in the `setting` table under `files_prefs`. The backup reads it.

### J. Download and source links (plan §8.8)

- `GET /files/{id}/download`: `Content-Disposition: attachment`, with `filename="<ascii>"` and `filename*=UTF-8''<percent-encoded>` (RFC 6266 and RFC 5987) for non-ASCII names; HTTP Range (206); the same auth as every endpoint; only files known to the database whose real path is inside a configured root (403 otherwise); unknown id 404. No zips.
- `GET /files/{id}` adds `links: [{label, url, kind}]` where `kind` is `episode`, `series` or `movie`. One builder per source in its provider module, https only, built from stored IDs only. Never pass a URL from a response or a file through. Templates (from the prompt's §8.3, recorded in `docs/providers.md`; mark "not live-verified" where the build cannot reach the site):
  - TMDB: movie `https://www.themoviedb.org/movie/{id}`; series `https://www.themoviedb.org/tv/{id}`; episode `https://www.themoviedb.org/tv/{id}/season/{s}/episode/{e}`.
  - TVmaze: series `https://www.tvmaze.com/shows/{id}`; episode `https://www.tvmaze.com/episodes/{episode_id}` when the episode id is stored.
  - TVDB `https://thetvdb.com/dereferrer/series/{id}`; IMDb `https://www.imdb.com/title/{tt id}/`; OMDb: the IMDb link.
  - AniList `https://anilist.co/anime/{id}`; AniDB `https://anidb.net/anime/{id}`; MyAnimeList (Jikan) `https://myanimelist.net/anime/{id}`; Kitsu `https://kitsu.app/anime/{id}`.
  - The local anime dataset: the entry's own source URLs, kept only when they are https URLs on the hosts above.
  - TVmaze and TVDB builders live in their own modules under `sources/`.
- The other known IDs (`external_ids`) are returned as links in the same list.

### K. Compress actions on a selection (plan §8.5, §8.7)

- `POST /items/check_compress`, `POST /items/test` (up to 20 videos), `POST /items/compress`, `POST /items/optimize`: each takes a selection through the resolver and calls the existing Phase 9 functions through the runner (kinds `compress_scan`, `compress_test`, `compress_video`, `optimize_images`). Quality and video format come from the request, starting from the Settings values. Phase 9's endpoints and their behaviour are unchanged.
- Candidates keep their table and keying by path. Files reads them; it does not change Phase 9's endpoints.
- A candidate is never shown as restorable here. Restore of a compressed original is Part 4.

### L. The other selection-based actions

- `POST /items/scan` (a folder, a library heading, or a selection of files: re-read those files; a folder: the scan job of that folder), `POST /items/sort` (the existing plan path for the selection, as a `sort` job), `POST /items/duplicates` (look for duplicates in the selection, a `duplicates_scan` job).
- Each with `{selection, preview, preview_token}` where it changes files. Scan and duplicates change no file and take no preview.

## Tests (write them first; watch them fail)

The files are run in the groups that the Check lines below name, one pytest call per group. Each test name is required; the check script finds it by its id in the junit file.

- `tests/test_p10_folders.py`:
  - `test_two_movies_and_two_tv_folders_round_trip`
  - `test_nested_duplicate_and_cross_category_refused_with_names`
  - `test_new_title_goes_to_new_titles_folder`
  - `test_new_episode_goes_to_second_tv_folder`
  - `test_tidy_never_moves_between_tv_folders`
  - `test_migration_backfill_and_downgrade_with_routing_folders`
  - `test_remove_folder_refused_while_job_runs`
- `tests/test_p10_lock.py`:
  - `test_locked_file_and_locked_folder_untouched`: sort, sort all, tidy, rename to pattern, the watcher, duplicate removal (as the copy), NFO writing, revert, restore, undo and compress each leave a locked file untouched (a tree snapshot before and after). "Revert" is the existing revert of a sort; "restore" is the Phase 8 restore of a quarantined file that `revert_ops` already runs (the Part 4 restore route is not in this part).
  - `test_lock_added_between_preview_and_apply_refuses`
  - `test_unlock_then_handled_again`
  - `test_lock_follows_file_through_scan_merge`
- `tests/test_p10_identity.py`:
  - `test_sort_rename_and_folder_rename_write_identity`
  - `test_compress_swap_writes_orig_identity_and_swap_in_identity` (the `orig-` prefix and the file's uid on `swap_in`)
  - `test_scan_moved_file_keeps_row_uid_and_lock`: a file moved between two watched folders keeps its row, uid and lock.
  - `test_moved_outside_app_is_merged_after_scan`
  - `test_same_inode_reuse_is_not_a_merge`: delete file A; create a file of the same size that reuses A's inode, with DIFFERENT bytes (same bytes give an equal fingerprint, which is proof, so the test would then prove nothing about inodes); scan; no merge. Assert that the inode was really reused (ext4 reused it 5 of 5 times at review 3, but other filesystems may not); if it was not reused, `pytest.skip` with that reason.
  - `test_two_identical_files_one_missing_not_carried`: no proof, no merge.
  - `test_quarantined_or_deleted_identity_never_merged`: a file is removed as a duplicate (its row `gone_at`, its keeper's size and fingerprint), then a copy of the keeper appears; the scan does not merge the copy into the quarantined row, which keeps its uid, lock and history; the child rows of a merged new row move to the kept row.
  - `test_sidecar_has_own_uid_and_parent_uid`
  - `test_sidecar_and_purge_rows_carry_their_own_uid`: a sort with a sidecar writes the sidecar's move with the sidecar's uid; a purge writes its `delete` row with the uid of the `quarantine` row it acts on (`orig-<uid>` for a compressed original). Neither takes `media_file_id` of another file. A hard-link sort with a sidecar gives the sidecar's link a new uid; a duplicate removal that moves a sidecar to the keeper writes that move with the sidecar's uid.
  - `test_sidecar_uid_not_video_uid_in_chain`: after such a sort, the video's chain (plan §5.3) passes the sidecar's move without stopping.
  - `test_copy_row_uid_adopted_by_scan`: a copy sort's new path gets its `media_file` row, with the uid of its copy row, from the scan that first lists it; a second scan adopts nothing new.
- `tests/test_p10_rename.py`:
  - `test_file_and_folder_rename`
  - `test_sidecars_follow`
  - `test_forbidden_names_refused`
  - `test_case_insensitive_clash_refused_but_self_allowed`
  - `test_case_only_rename_two_steps`
  - `test_case_only_rename_killed_between_steps_is_finished`: a kill after step 1 commits leaves the file under its hidden `.<name>.mm-rename` name; no discard or cleanup removes it; recovery finishes the rename as the pair rule above says, and the second row is never left pending.
  - `test_nothing_overwritten`
  - `test_journal_row_before_rename`
  - `test_history_revert_puts_it_back`
  - `test_folder_rename_revert_puts_it_back`: a folder rename is reverted as one `movedir` step, with the rows and locks below it rewritten back.
  - `test_folder_rename_locked_inside_refused`: a locked file below the folder refuses the rename, touching nothing; the words of §F.
  - `test_folder_rename_kill_recovers_rows_and_locks`: a kill between the rename and the database transaction; recovery leaves every row and lock under the new name.
  - `test_preview_mode_changes_nothing`
  - `test_lock_option_locks`
  - `test_pattern_rename_on_selection_and_folder_only_identified_unlocked`: only identified, unlocked files change, and the preview equals what runs (the same file list and names).
  - `test_folder_rename_without_renameat2_refused`
- `tests/test_p10_delete.py`:
  - `test_files_folder_mixed_and_whole_view_go_to_quarantine` (sha256 unchanged)
  - `test_journaled_before_move`
  - `test_works_with_deletions_allowed_off`
  - `test_locked_items_refused`
  - `test_preview_token_applies_exactly_previewed_operations`
  - `test_empty_folders_removed`
  - `test_preview_mode_changes_nothing`: the preview of a delete changes no file, row or journal row; its token applies exactly the previewed operations (the `test_preview_token_applies_exactly_previewed_operations` case).
- `tests/test_p10_quarantine.py`:
  - `test_list_pagination_and_filters`
  - `test_unrecorded_files_listed_read_only`
  - `test_kept_words`
- `tests/test_p10_selection.py`:
  - `test_view_query_with_filters_and_exceptions_equals_listing`
  - `test_compress_duplicates_delete_act_on_exactly_selection`
- `tests/test_p10_listapi.py`:
  - `test_ordering_and_each_filter_on_scale_fixture`
  - `test_compress_facts_join_by_path`
  - `test_images_only_in_compress_views`
  - `test_prefs_round_trip`
- `tests/test_p10_download_links.py`:
  - `test_download_headers_attachment_and_filename_star`
  - `test_range_gives_206`
  - `test_unknown_id_404`
  - `test_path_outside_roots_refused`
  - `test_source_url_builders`
  - `test_non_http_value_never_returned`
- `tests/test_p10_migration.py`:
  - `test_0013_upgrade_and_downgrade` (on a database with routing folders, history and locks)

## Check lines (`tools/check_phase10.sh 3`)

The script runs one pytest call per group, each with `--junitxml`, and prints one line per required test id: `PASS  part 3: <id>`, `FAIL  part 3: <id>` (with the first lines of its failure, or "not run" when the id is missing), or `SKIP  part 3: <reason>`. The groups, each under 180 s on 2 CPUs:
1. the Part 3 files: `tests/test_p10_folders.py`, `tests/test_p10_lock.py`, `tests/test_p10_identity.py`, `tests/test_p10_rename.py`, `tests/test_p10_delete.py`, `tests/test_p10_quarantine.py`, `tests/test_p10_selection.py`, `tests/test_p10_listapi.py`, `tests/test_p10_download_links.py`, `tests/test_p10_migration.py`;
2. the Part 2 files still pass: `tests/test_p10_activity.py`, one call; and `tests/test_p10_sizes.py`, one call;
3. `tests/test_single_deleter.py`, as one item.

If one group would pass 180 s, split it into calls that name the tests as pytest node ids (`tests/test_p10_lock.py::test_lock_added_between_preview_and_apply_refuses`), never by `-k` substring; a node id that matches nothing is a FAIL. Required ids: every test name above, and the ids of groups 2 and 3. The scale fixture is 5,000 files in tests.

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
- Do not push. Commit locally in logical steps: migration and models; identity; folders; locks; selection; rename; delete; quarantine list; list API; download and links; compress and selection actions; check lines and notes.

## Record in `session-notes.md`

- Decisions: the commit list; each place where you chose differently from the plan, with why.
- Deviations from SPEC: anything that departs from SPEC §8.5, §9, §13 or §17.
- Open questions: anything the plan left open.
- Phase 8 tests that you had to rewrite to the new rule: list each one with its old and new wording (plan §10.2).
- Do not edit the Phase log rows.

## Report (under 200 words)

Commit hashes; pytest counts per file; check lines and results; what is unverified; what Part 4 needs (identity columns and the `identity_for` function; the `movedir` and `orig-` rows; the restore path in `api/history_routes.py`, which Part 4 builds; where `is_locked` is called).
