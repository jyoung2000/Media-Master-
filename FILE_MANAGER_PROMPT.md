# Claude Code prompt: Phase 10, file manager (several folders, Explorer-style selection, right-click menu, lock, Quarantine page)

You are working in the mediaMaster repo: FastAPI + SQLAlchemy/Alembic backend in `backend/mediamaster`, React 19 + Vite + TanStack Query frontend in `frontend/src`. SPEC.md and UI_SPEC.md are the source of truth; this prompt amends them. Record the result as the next SPEC version and the next UI_SPEC version after whatever phases 8 and 9 set. Read `session-notes.md` first (its Build environment section overrides this prompt, including where to run things), then this whole prompt, then the files named below, before changing anything.

Written 2026-11-29 from Jalon's request. Phase 10 builds on Phase 8 (History, preview mode, quarantine) and Phase 9 (Compress). Where Phase 9 was not built or differs, skip or adapt the Compress items and say so in session-notes.md.

## What exists today

Seen on 2026-11-29 in the Phase 8 build copy (commit `ba2856c`, before Phase 8's PC check and before Phase 9). Re-check each point in the code before relying on it.

- **Folders.** `LibraryRoot` (category, path unique, organize_in_place, deletions_allowed). The Folders card (`components/FoldersCard.tsx`) and `GET/PUT /libraries` hold one path per category plus one New files path. Extra folders exist only as routing-rule destinations (`organize/routing.py` `save`, organize in place off), and `routing.is_main` treats the lowest id per category as the Folders card's folder. The destination is chosen in `organize/plan.py` (around line 200) through `libraries.root_for(db, category, near=…, target_id=…)`, else `routing.pick_root`.
- **Browse list** (`pages/Browse.tsx`, `components/VirtualList.tsx`): one selected row (`selected: number | null`), arrow keys, Enter runs the primary action, rows 56 px, virtualized, paginated on the server. Folder views list folders, then files; status views group files by series.
- **Preview pane** (`components/PreviewPane.tsx`): a "Season · Episode · Title" line and "Matched by" as `source · N% sure`. There is no link to the source. `Identity` has source, ext_id, title, year and external_ids (JSON); the episode comes from the match.
- **Quarantine** (Phase 8). `duplicates/executor.py` `_dispose` renames a removed copy to `<data>/.mediamaster-trash/<date>/<relative path>` with `rename_noreplace`, journaled as `quarantine`. `history.py` has `quarantine_summary` and `purge_quarantine` (per-file retention: outside the revert window and older than `duplicate_trash_days`). Restore runs through `organize/apply.py` `plan_revert` / `revert_ops`. The History banner shows the count, size and folder. No page lists the files in quarantine.
- **Preview mode** (Phase 8, SPEC §17.1): every file-changing action has a plan step and a run step built by the same code, plus the shared preview dialog (UI_SPEC §9) and its token.
- **Column widths:** `journal_op.op` is String(10); `change_set.kind` is String(12).
- Nothing yet renames, locks, downloads or deletes a file at the user's request.

## Goal

Make Browse feel like Windows File Explorer, and let the user work on files directly:

1. Several folders each for Movies, TV and Anime (and New files).
2. Select many files or folders at once: click, Ctrl and Shift clicks, and dragging a blue selection box.
3. In the info pane: series, season and episode when the file is identified, with a link to the source.
4. Sorted rows get a slightly different background from unsorted rows.
5. A right-click menu: Watch, Rename, Lock / Unlock, Download, Delete.
6. Delete asks first and moves the files to quarantine. A Quarantine page lists what is there and restores it.

## Part A: Several folders per library

- **A1. Folders card.** Movies, TV, Anime and New files are each a list. Each row: path box, Browse (the folder browser of SPEC §4.9), Remove. Under each list: "Add another Movies folder" (TV, Anime, New files likewise). Movies, TV and Anime need at least one folder; New files zero or more.
  - One folder per category is marked "New titles go here" (a radio; the first by default). Help line: "New movies go to this folder. Movies already in another of your Movies folders stay where they are." (TV and Anime likewise.)
- **A2. Validation on save**, across all folders of every category: exists, writable, not inside or containing any other chosen folder, routing-rule folder or watched folder, one folder belongs to one category, no folder twice. Keep the warning about different filesystems. Messages are in plain words and name both folders.
- **A3. Where files go.**
  - A movie or series that already has a folder in one of that category's folders goes there, so a series is never split. Look it up by identity first (an existing sorted file of the same identity), then by the planned folder name on disk.
  - Otherwise it goes to the "New titles go here" folder.
  - A matching routing rule (SPEC §6.3) still wins and uses its own folder.
  - Tidy in place works inside each folder on its own and never moves files between two folders of the same category. A title found in more than one of them gets a note in the preview pane ("This show is in two of your TV folders: …") and is not merged automatically.
- **A4. Data and API.**
  - Add `library_root.origin` (`folders | routing`) and `library_root.new_titles` (bool) in a migration with the next free Alembic number. Backfill: the lowest id per category becomes origin `folders` with new_titles true; routing destinations become origin `routing`. Replace `routing.is_main` with these columns.
  - Each folder keeps its own library scan rule (`sync_library_rule`).
  - `GET /libraries` returns lists: `{movie: [{id, path, new_titles, organize_in_place, deletions_allowed}], tv: […], anime: […], new: […], warnings}`. `PUT /libraries` takes the same shape. The first-run wizard uses the new card.
- **A5. Removing a folder** asks first: "Stop using this folder? Files in it stay where they are. mediaMaster stops watching and sorting it." Its files leave Browse; History rows stay. It is refused while a job is running in that folder.
- **A6. Sidebar.** Under Folders, a heading per category and each of its folders beneath it, shown as the last two parts of its path (full path on hover), each with a live count.

## Part B: Explorer-style selection

Model the Browse list on Windows File Explorer in Details view.

- **B1. Mouse.**
  - Click selects one row, clears the rest and sets the anchor. Ctrl+click (Cmd+click on macOS) toggles a row. Shift+click selects from the anchor to the row; Ctrl+Shift+click adds that range.
  - **Selection box.** Pressing the primary button on a row's non-interactive area, or on the empty space below the rows, and moving more than 4 px draws a box: 1 px solid accent `#1F5FD1` border, fill `rgba(31, 95, 209, 0.15)`. Every row the box touches is selected live as the box grows or shrinks. Without Ctrl the box replaces the selection; with Ctrl it toggles the touched rows against the selection as it was when the drag began. Releasing ends it. A press and release without moving is a normal click. Pressing on a button, link, input or a row's "More actions" button never starts a box.
  - **Auto-scroll.** Dragging within 40 px of the list's top or bottom edge scrolls the list, faster nearer the edge, and the box keeps growing, so rows that were off screen are selected too.
  - The list is virtualized, so work out which rows the box touches from its position in list coordinates (row offsets and heights, including folder and group rows), never from rendered DOM nodes.
  - Double-click: a folder opens; a file opens the player (E4).
  - Clicking the empty space below the rows clears the selection.
- **B2. Keyboard.** Arrows move and select; Shift+arrows extend; Ctrl+arrows move focus without selecting and Ctrl+Space toggles; Home and End; Ctrl+A selects everything in the current view, including rows not loaded yet; Escape clears; Enter opens a folder or runs a single file's primary action (as today); F2 renames; the Delete key deletes (with the dialog); Shift+F10 or the Menu key opens the right-click menu; `/` still focuses search.
- **B3. What can be selected.** Files and folders in folder views; files and series group rows in status views (a group row stands for all its files). Mixed selections are allowed; the menu offers only the actions that apply to every selected item.
- **B4. Large selections.** "Everything in this view" goes to the server as the view query plus the ids left out (`{view, folder, q, except: […]}`), never as a list of tens of thousands of ids. One server function resolves a selection, and every batch action uses it.
- **B5. Touch and phone width.** A long press on a row starts selection mode: a checkbox on every row, tap to toggle, and a bar with "N selected" and the actions. The selection box is for mouse and pen only.
- **B6.** The selection survives scrolling, SSE updates and page loads, and clears when the view or folder changes. Rows that disappear (moved, deleted) leave the selection.
- **B7. Several items selected.** The preview pane shows "N items selected": total size, counts by status, how many are locked, and the batch actions that apply (Sort the N ready files, Lock, Unlock, Delete). With one item it is the single-file pane, as today.
- **B8. Look.** Selected row `#DCE7FA` (text 14:1, muted text 4.95:1), hover `#F0F4FA`, keyboard focus a 2 px accent outline. The list is `role="grid"` (or `listbox`) with `aria-multiselectable="true"` and `aria-selected` on rows, so selection is never shown by color alone.

## Part C: Info pane, what the file was identified as

- **C1. A "Matched to" block** when the file is identified:
  - TV and anime: series title (year), "Season N" (or "Specials"), "Episode N" (or the range for a multi-episode file), episode title, and air date when known. Anime also shows the absolute episode number and how it was converted when a mapping was used.
  - Movie: title (year).
  - A link to the page at the source that matched it ("View on TMDB", "View on TVmaze", "View on AniList", …): the episode's page where the source has one, else the series or movie page. Below it, the other IDs we know (external_ids) as links too: IMDb, TVDB, TMDB, AniDB, MyAnimeList, Kitsu, AniList.
  - Links open in a new tab (`target="_blank" rel="noopener noreferrer"`), and their text says where they go.
  - Not identified: "Not identified yet" with the reason, as today, and no links.
  - A selected series or season folder shows the same block for its series, with "N of M episodes here" when known.
- **C2. URLs are built on the server**, one function per source in its provider module, and returned by `GET /files/{id}` as `links: [{label, url, kind: "episode" | "series" | "movie"}]`. Starting templates, to be confirmed against each site and recorded in `docs/providers.md` (sites the build shells cannot reach are marked "not live-verified"):
  - TMDB: movie `https://www.themoviedb.org/movie/{id}`, series `https://www.themoviedb.org/tv/{id}`, episode `https://www.themoviedb.org/tv/{id}/season/{s}/episode/{e}`
  - TVmaze: series `https://www.tvmaze.com/shows/{id}`, episode `https://www.tvmaze.com/episodes/{episode_id}` when the episode id is stored
  - TVDB: `https://thetvdb.com/dereferrer/series/{id}`
  - IMDb: `https://www.imdb.com/title/{tt id}/`
  - AniList `https://anilist.co/anime/{id}`, AniDB `https://anidb.net/anime/{id}`, MyAnimeList (Jikan) `https://myanimelist.net/anime/{id}`, Kitsu `https://kitsu.app/anime/{id}`
  - The local anime dataset: the entry's own source URLs from the dataset, kept only when they are https URLs on the hosts above.
  - OMDb: the IMDb link.
  - Only http(s) URLs built from stored IDs. Never pass a URL from a response or a file through unchecked.

## Part D: Sorted rows look different

- File rows whose status is Sorted get background `#F3F9F5`; unsorted rows stay surface `#FFFFFF`. A folder row whose files are all sorted (sorted equals total) gets it too.
- Selection and hover colors win over the tint. The status chip word stays, so color is never the only signal.
- Contrast on `#F3F9F5`: text 16.4:1, muted text 5.78:1, accent 5.44:1.
- Add the token to UI_SPEC §6.

## Part E: Right-click menu

- **E1. Opening it.** Right-click on a row; Shift+F10 or the Menu key; a "More actions" (⋯) button at the end of each row (shown on hover and focus, always shown on touch); a long press on touch. Explorer's rule: right-clicking a row outside the selection selects that row alone first; right-clicking inside the selection keeps it, and the menu acts on every selected item. The browser's own menu is suppressed only on rows.
- **E2. Items**, in this order, each with its shortcut shown on the right:
  1. Watch (files)
  2. Rename (F2), one item only
  3. Lock or Unlock: Lock when any selected item is unlocked, otherwise Unlock
  4. Download, one file only
  5. Delete (Del), files and folders
  - Disabled items stay visible, with the reason on hover and for screen readers: "Rename one item at a time", "Download one file at a time", "Folders can't be downloaded; open the folder and pick a file", "Locked: unlock it first", "This is one of your library folders; change it in Settings".
- **E3. Menu behavior.** `role="menu"`, arrow keys, Home and End, Enter, first-letter jump; Escape closes and returns focus to the row. It stays inside the window (flips up or left near the edges) and closes on an outside click, scroll, resize or view change. Items are at least 44 px tall on touch.
- **E4. Watch.** A large player dialog (most of the window; Escape closes) using the existing stream endpoint (HTTP Range, no transcoding), with the file name, previous and next file in the current view, and "Open in the side pane". A format the browser can't play shows the four stills and "This format cannot play in the browser" (UI_SPEC §3).
- **E5. Rename.**
  - Inline in the row, as in Explorer: F2 or the menu turns the name into an input with the name selected without the extension. Enter saves, Escape cancels, clicking away saves.
  - The new name must be one path component. Refuse `/ \ : * ? " < > |`, control characters, an empty name, `.` or `..`, a name ending in a space or dot, and names over 255 bytes. Apply Unicode NFC (SPEC §6.4). Changing the extension asks first: "Change the extension from .mkv to .mp4? The file may stop playing."
  - Never overwrite. A name that already exists in the folder, compared case-insensitively, is refused: "There is already a file called …".
  - A video's sidecars that share its stem (subtitles with their language and forced / sdh suffixes, .nfo, artwork) are renamed with it, and the preview lists them.
  - Folders: the folder is renamed and every file below it keeps its DB row, with paths updated in one transaction. A library folder itself can't be renamed here.
  - Tidy in place would rename a renamed file back to the naming pattern, so the rename box has a checkbox "Lock it, so mediaMaster keeps this name", on by default. When it is unchecked the box says "The next tidy may rename it back to the naming pattern."
  - Journaled (`move`) before it runs, and recorded as one History change of kind `rename` ("Renamed 'a.mkv' to 'b.mkv'"), revertible like a sort.
  - Honors preview mode: Save shows the preview dialog (UI_SPEC §9), and nothing changes until Apply.
- **E6. Lock and Unlock.**
  - A lock means mediaMaster changes nothing at that path: no sort, tidy, rename to the naming pattern, move, routing move, duplicate removal (a locked file can be the keeper, never the copy removed), compress or image optimizing (Phase 9), NFO or sidecar writing, quarantine cleanup, and no History revert or Undo that would move it. Reading is fine: scanning, ffprobe, thumbnails, stills, playback, hashing, and identifying it for the info pane.
  - Locking a folder locks everything inside it, including files that arrive later. An item inside a locked folder shows "Locked by folder <name>" and is unlocked only by unlocking that folder.
  - The user's own Rename and Delete are disabled on locked items ("Locked: unlock it first").
  - Shown as a lock icon and the word "Locked" beside the name. It is not a new status; the status chip stays. A "Locked" view in the sidebar with a live count. Sort all and every batch action skip locked items and say "N locked items skipped".
  - Every planner and executor checks locks when it plans and again when it runs: a file locked between the preview and Apply is refused with "Locked since the preview".
  - Data: a `lock` table (id, path, kind `file | folder`, dev and inode for files, created_at). A file's lock follows it through the user's own rename. One function `is_locked(path)` is used by every planner, indexed so it stays cheap at 50,000 files.
  - Lock and Unlock change no files, so preview mode does not apply and they are not History changes. `POST /items/lock {selection, locked: true | false}`.
- **E7. Download.** `GET /files/{id}/download`: `Content-Disposition: attachment` with the file name (RFC 6266, with RFC 5987 `filename*` for non-ASCII names), HTTP Range so big downloads can resume, the same auth as every endpoint, and only files known to the DB whose real path is inside the configured folders. No zips: folders and multi-selections can't be downloaded.
- **E8. Delete.**
  - It always asks first, in a dialog: "Move 3 items to quarantine?", the names (then "and N more"), the number of files including those inside folders, the total size, and "You can restore them from Quarantine until <date>." Buttons "Move to quarantine" and "Cancel"; Cancel has the focus, and Escape cancels. In preview mode this dialog is the preview dialog with the same wording at the top: one dialog, never two in a row.
  - Delete never removes anything permanently. Each file moves into the quarantine on its own filesystem (`<data>/.mediamaster-trash/<date>/<relative path>`, the same rename as for duplicates). This works even when the Quarantine setting for duplicates is off and in folders where "Deletions allowed" is off, because moving to quarantine is not a deletion. Files are removed for good only by the existing retention purge through the single deleter (SPEC §8.5, §13 rule 2).
  - Each file is journaled (`quarantine`, with size, mtime and fingerprint) before it moves. A deleted video's sidecars go with it. Folders left empty are removed (journaled `rmdir`). The whole action is one History change of kind `remove` ("Moved 3 files to quarantine") and is revertible (its files are restored).
  - Refused per file, touching nothing, when the file is locked, outside the configured folders, changed since the dialog opened, or the quarantine would be on another filesystem. The result lists each refusal in plain words.
  - Deleted files leave Browse. Their DB rows keep identity and match (use the state or `gone_at` Phase 8 uses for quarantined duplicates), so a restore brings them back as they were.
  - `POST /items/delete {selection, preview, preview_token}`.

## Part F: Quarantine page

- **F1.** A screen `/quarantine`, with a "Quarantine" entry and live count in the sidebar and a link in the History banner. Add it to UI_SPEC §1.
- **F2. Banner:** total files and size in quarantine, the location of each quarantine folder, when files leave quarantine (the Phase 8 retention rule in plain words), and the existing "Clear old files from quarantine".
- **F3. List**, newest first, paginated on the server, virtualized, with the same selection as Browse (Part B). Each row: name, original location (long paths cut in the middle, full path on hover), size, when it was removed, why ("Removed duplicate", "Deleted by you", "Original kept after compressing" when Phase 9 exists), and "Leaves quarantine on <date>" or "Kept while it's among your last N changes". Filters: why, and search by name or path. Empty state: "Quarantine is empty. Files you delete and removed duplicates wait here before they're gone for good."
- **F4. Restore** (a button, the right-click menu, and the multi-selection pane) puts each file back at its original path with its sidecars, through the Phase 8 restore code (`plan_revert` / `revert_ops`, extended, not forked), as one History change of kind `restore`. It works for any recorded file still in quarantine, whether or not its change is still inside History's revert window. The confirmation says how many files and where they go; in preview mode it is the preview dialog.
  - Refused per file, touching nothing, with a fix offered where there is one:
    - Something already sits at the original path: offer "Restore as '<name> (restored).<ext>'" (still never overwrites; if that is taken too, add a number).
    - The original folder is no longer one of your folders: offer "Restore to…" with the folder browser, limited to the configured folders.
    - The quarantined copy changed or is gone: refused, no fix.
  - A restored file comes back in Browse with its previous identity and match. A restored duplicate re-opens its group (SPEC §17.4).
- **F5.** Files inside a `.mediamaster-trash` folder with no journal row are listed read-only as "No record of where this came from", with their path, and can't be restored from the page.
- **F6.** Right-click menu on quarantine rows: Restore, Restore to…, Watch, Download. No Rename, Lock or Delete there.
- **F7. API.** `GET /quarantine?why=&q=&limit=&offset=` (each item: journal op id, name, original path, quarantine path, size, removed_at, why, purge_after), `POST /quarantine/restore {selection | op_ids, mode: "original" | "renamed" | "to_folder", folder?, preview, preview_token}`, plus the existing `GET /quarantine/summary` and cleanup.

## Rules (SPEC §13 still applies)

- Never overwrite: `rename_noreplace` for every rename, quarantine move and restore.
- The single deleter stays the only code that removes a file. Menu Delete is a move into quarantine. `tests/test_single_deleter.py` stays green.
- Resolve real paths and check they are inside the configured folders before every write. A new name is one path component.
- Journal before every write.
- Rename, Delete and Restore each have a plan step and a run step built by the same code, and honor preview mode with the token (SPEC §17.1).
- Every planner checks locks when it plans and when it runs.
- Generated fixtures only, in pytest `tmp_path` on a Linux filesystem. Never real media, never the mapped media drives (J: is the real library).
- No new dependencies unless unavoidable; stay inside the footprint budget (SPEC §3.1). Lists stay virtualized and paginated on the server (UI_SPEC §5).
- Do not push. Commit locally in logical steps.

## Order of work

1. **Write failing tests first:** `tests/test_folders_multi.py`, `tests/test_lock.py`, `tests/test_rename.py`, `tests/test_user_delete.py`, `tests/test_quarantine_page.py`, `tests/test_download.py`, `tests/test_source_links.py`, `tests/test_selection.py`. Cover at least:
   - Folders: two Movies and two TV folders saved and read back; nested, duplicate and cross-category folders refused with messages naming both; a new title goes to the "New titles" folder; a new episode of a series already in the second TV folder goes there; tidy never moves files between two TV folders; the migration's backfill and downgrade on a DB with routing folders.
   - Lock: a locked file, and a file inside a locked folder, are untouched by Sort, Sort all, tidy, the watcher, duplicate removal (as the copy removed), NFO writing, revert and Undo, and Phase 9 compress when present (snapshot the fixture tree before and after); a lock added between preview and Apply refuses that file; after Unlock they are handled again.
   - Rename: a file and a folder; sidecars follow; every forbidden name refused; a case-insensitive clash refused; nothing overwritten; the journal row exists before the rename; History revert puts it back; preview mode changes nothing; the lock checkbox locks.
   - Delete: files, a folder, a mixed selection and a whole-view selection with exceptions go to quarantine on the same filesystem with bytes unchanged; journaled first; works with "Deletions allowed" off; locked items refused; preview mode changes nothing and the token applies exactly the previewed operations; empty folders removed.
   - Quarantine page: pagination and filters; restore is byte-identical (sha256) with sidecars; an occupied original path is refused, then "Restore as renamed" works; "Restore to…" another folder; a changed quarantined copy is refused; restore works outside the revert window; unrecorded files are listed read-only; a restored duplicate re-opens its group.
   - Download: headers (attachment, `filename*`), Range gives 206, unknown id gives 404, a path outside the folders is refused.
   - Source links: each source's URL builder from stored IDs; a non-http value is never returned.
   - Selection: a view query with exceptions resolves to the same ids as listing that view.
   - `tests/test_single_deleter.py` still passes.
2. **Backend:** migration, models, locks, the selection resolver, rename / delete / restore planners and executors, routes, URL builders.
3. **Frontend:** Folders card lists, sidebar, selection model and box, row colors, right-click menu, inline rename, delete dialog, player dialog, the Matched-to block, the Quarantine page. `npm --prefix frontend run typecheck` and `npm --prefix frontend run build` must be clean.
4. **Docs and check script.**
   - SPEC.md, next version: §4.9 (several folders per category, where new titles go), §8.5 (user Delete is a move to quarantine; retention unchanged), §9 (`lock`, the new `library_root` columns), §10 (new endpoints), §13 (locks), §14, a Phase 10 row in §15, and a new "Files" section for rename, lock, download, delete and the Quarantine page.
   - UI_SPEC.md, next version: §1 screens; §2 Browse (selection, row colors, right-click menu, Matched-to block, player dialog); §4 Folders card; §5 (the selection box has keyboard equivalents); §6 tokens; a Quarantine screen section.
   - `tools/check_phase10.sh` in the style of the phase checks, ending with a `SUMMARY:` line. It runs the new tests, a fixture run through the API (two TV folders, lock, rename, delete, restore, download), and a browser checklist when Chromium and Playwright are available (otherwise SKIP, as `check_phase6.sh` does). The browser checklist, at 1280 px and 390 px on the scale fixture:
     - a mouse drag from one row to a row 30 rows further down, with auto-scroll, selects exactly those rows; Ctrl+drag adds; Shift+click selects a range; after Ctrl+A the multi-selection pane's count equals the view's count;
     - the box is visible during the drag with the accent border;
     - a sorted row's computed background differs from an unsorted row's;
     - right-click shows the five items, with the right ones disabled for a folder, a locked file and a two-item selection; Escape returns focus to the row;
     - Delete shows the dialog and nothing moves until it is confirmed; the file then appears on the Quarantine page, and Restore brings it back;
     - the Matched-to block shows series, season and episode and a link with the expected href;
     - no sideways scroll at 390 px; touch targets at least 44 px.
5. **Run the checks:** the new tests, the full suite, then every earlier `tools/check_phase*.sh`.
6. **Finish.** Update `session-notes.md` (files, decisions, deviations, what is unverified) and commit.

## Done when

- The tests above pass on Linux and the full suite is green (report the counts).
- `tools/check_phase10.sh` and every earlier check pass (report their SUMMARY lines).
- Frontend typecheck and build are clean.
- The final message (under 200 words) lists the changed files, the test and check result lines, anything unverified, and what users will notice: several folders per library, drag-to-select, the right-click menu, Delete always going to quarantine, and the Quarantine page.
