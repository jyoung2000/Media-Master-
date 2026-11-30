Corrected after Phase 10 build: series group rows in status views (FILE_MANAGER_PROMPT selection section)

# mediaMaster UI spec v4

Replaces UI_SPEC.md v3 where they differ. Written 2026-11-29 (Phase 10, Part 1). v4 makes the file manager the whole app: three tabs (Files, History, Settings), every action in a right-click menu in Files, a sub-header with live sizes, an activity bar that shows progress and nothing else, the History tab with export and import of a backup of the organization, and the Quarantine view. It follows Jalon's messages of 2026-11-29 at 17:56Z, 18:13Z and 18:24Z (`FILE_MANAGER_PROMPT.md` §1). Where v3 and v4 differ, v4 wins. Sections of v3 that v4 keeps are copied in unchanged and marked "(v3, kept)".

The design canvas (`design/Main.dc.html`, `design/Settings.dc.html`, when present) is still reference markup for structure, spacing, colour and wording. Its stand-in titles and thumbnails are not data.

Build contract: `docs/plans/phase10-plan.md` decides the behaviour behind every screen here (the activity model §3, sizes §4, restore §5, backup §6, the file manager §8). This file decides what the screens look like and say.

## 1. Screens

Three tabs: **Files** (`/`), **History** (`/history`) and **Settings** (`/settings`). The header links are exactly Files · History · Settings, the current one marked, and nothing else. Login and the first-run wizard stay; the wizard uses the Folders card of §4.

Redirects: `/compress` → Files with the compress view (`/?view=compress&kind=video`; `kind=image` for pictures); `/quarantine` → Files with the Quarantine view (`/?view=quarantine`); `/activity` → `/history`; `/sorted` and `/duplicates` as before. The view, folder, filters, column order and search are in the URL, so a reload or a shared link shows the same thing.

Every tab has, from the top: the header (§9 of the plan has its layout), the **sub-header** (§2.1), the **activity bar** (§2.2). Below them: the tab's content.

## 2. Files screen

Files is the one working screen. Three columns at 1280 px: sidebar (240 px), list (flexible), pane (360 px). At 390 px the columns stack: the sidebar becomes a "Views" sheet opened from the header, the pane a sheet from the bottom.

### 2.1 Sub-header (every tab)

- One line directly under the header: for each library its name and total size, then "New files" when a New files folder is set, then "Quarantine". Example: "TV 1.84 TB · Movies 3.20 TB · Anime 612 GB · New files 48.1 GB · Quarantine 12.4 GB".
- Each library figure is the sum of all its folders (plan §4). Each figure is a real button. It opens the library, or the Quarantine view, in Files. Its hover and screen-reader text add the file count, each folder's size and when it was last checked.
- Until a library has been checked once it says "Not checked yet". Never 0 for an unknown figure.
- At 390 px the line wraps onto a second line or scrolls inside itself. The page never scrolls sideways and no figure is cut in half.
- Unit rule everywhere: three significant digits, binary units as the app already uses.
- Figures update live over the event stream (`sizes`) with no reload.

### 2.2 Activity bar (every tab)

- Under the sub-header, the same place on every tab, visible without scrolling at 1280 px and at 390 px.
- **Quiet:** one line, "Nothing is running", muted. Its silence means something.
- **Active:** the job's title ("Sorting 120 files into TV"), the file it is on (cut in the middle, full path on hover), a bar (`role="progressbar"`, `aria-valuemin="0"`, `aria-valuemax="100"`, `aria-valuenow`), the words "40 of 120 files · 31.2 of 96.0 GB · 80 files and 64.8 GB left · about 12 min left", and the controls **Pause** or **Resume**, and **Stop**. The rate and time left appear only when the server gives them, worded "about".
- **Counting:** "Counting… 12,400 files seen" or "Counting… 40 files so far", with no bar percentage and no value for `aria-valuenow`; the bar is indeterminate.
- **Paused:** the reason in the server's words ("Paused: the app restarted. Resume continues."), what Resume will do, and Resume.
- **Checking a compressed file:** Pause is not offered while the new file is being checked, because the check has a time limit that a pause would not stop. The bar says "Checking the new file. Pause is available after the check (about N min)." Pause is available again after the check; Resume is unaffected.
- **Stopping / pausing:** the words "Stopping after this file…" / "Pausing after this file…" with the controls disabled until the state settles.
- **Opened** (a "Jobs" control at the right of the bar; C6): the waiting jobs in order, the other running jobs, and the recently finished ones with their result ("Stopped. 40 of 120 files sorted; the other 80 were not touched.") and a link to their History change. Each waiting or running job has its own Pause, Resume and Stop and nothing more. A waiting job's Stop removes it from the queue.
- The bar has **no button that starts work**, no filters and no selection actions. Work is started from the menu (§2.6), from Settings, or by the app itself.
- The bar's three controls are real buttons, at least 44 px high on touch, labelled on one line with their icon. Keyboard: **F8** moves focus to the bar; from there Tab reaches Pause or Resume, Stop, and the Jobs control (Alt+letter shortcuts are not used: they open browser menus). The shortcut is listed in the Jobs list's footer.
- A live region (`aria-live="polite"`) repeats progress at most every 10 seconds, and announces state changes at once.

### 2.3 Sidebar

- **Views**, with live counts: All files, Left to sort, Needs you, Sorted, Duplicates, Problems, Locked. Then **Pictures to optimize** when images can be optimized (the compress view for images).
- **Folders:** a heading per library (Movies, TV, Anime, New files) with the library's total size; under it each folder as its last two path parts (full path on hover), with its live file count and size, and "Checked 3 hours ago" or "Not checked yet". A folder's figure and its sub-header share are the same number (plan §4).
- A grand total line under the folders.
- **Quarantine** below the folders, with its live count and size. Its figure in the sub-header opens it.
- Sidebar folders, library headings and Quarantine have the right-click menu (§2.6).
- Under the folders, when the folder has unchecked figures: one line "Some folders have not been checked yet. Scan" with Scan.

### 2.4 List

- **Header:** the view title and count; the search box; the chips of active filters (each with a remove control); when something is selected, "N selected" and one **Actions** button, which opens the menu for the selection. No other action buttons in the list header.
- **Columns:** name (with a lock icon and the word "Locked" beside it when locked; "Locked by folder <name>" for an item inside a locked folder), status chip, size, date changed, and in the compress views the compress state and estimated saving. Column headers are buttons that set the order: name, size, date changed, status, saving. The ordered column shows an arrow and `aria-sort`.
- **Filters** are chosen from the menu's Filter submenu (§2.6): status, kind of file, library, locked, and compress (can be made smaller, in the queue, compressed, skipped with the reason). A filter with no match says "No file matches these filters." with "Clear filters".
- **Row colours:** a sorted file row has background `#F3F9F5`; an unsorted row stays `#FFFFFF`. A folder whose files are all sorted gets the tint. Selection and hover win over it. The status word stays, so colour is never the only signal.
- **Selection** (Explorer model, plan §8.2): click, Ctrl/Cmd-click, Shift-click, Ctrl+Shift-click; the selection box (1 px `#1F5FD1` border, fill `rgba(31, 95, 209, 0.15)`, starts after 4 px of movement, auto-scrolls within 40 px of the top or bottom edge); clicking empty space below the rows clears the selection. Keyboard: arrows move and select; Shift+arrows extend; Ctrl+arrows move focus without selecting; Ctrl+Space toggles; Home and End; Ctrl+A selects everything in the view, including rows not loaded yet; Escape clears; Enter opens a folder or runs a single file's primary action (Watch); F2 renames; Delete deletes (with its dialog); Shift+F10 or the Menu key opens the menu; `/` focuses search.
- **Touch and phone width:** a long press on a row starts selection mode: a checkbox on every row, tap to toggle, and a bar that sticks to the bottom with "N selected" and one **More** button that opens the menu as a sheet. The selection box is for mouse and pen only.
- **Selected row** `#DCE7FA` (text 14:1, muted text 4.95:1); hover `#F0F4FA`; keyboard focus a 2 px accent outline. The list is `role="grid"` (or `listbox`) with `aria-multiselectable="true"` and `aria-selected` on rows.
- **Each row** has **More actions** (⋯) at its end: visible on hover and focus, always on touch. It opens the same menu.
- Selection survives scrolling, live updates and page loads; it clears when the view or folder changes; rows that disappear leave it. Live updates never move the scroll position, drop the selection, or close the menu or a dialog.
- **Series group rows** (status views: Left to sort, Needs you, Sorted, Duplicates, Problems; not All files, folders or Compress). The files of one series are one title row, "Series name · N files · M sorted", with a chevron (a button with `aria-expanded`) that opens and closes it. The row is ROW_H (56 px), as a file row is; the title is one line at desktop width and wraps to at most two lines at phone width (then an ellipsis, with the whole text on hover). A group of one file is that file's row. Open, its files follow the title row, indented. Selection: the group row is selected like a file row and stands for all its files in the menu, the pane and the selection summary; a file inside a selected group is not counted twice. Keyboard: arrows move through it like a file row; Enter, Right and Left open and close it; F2 does not apply. Double-click opens and closes it. The server answers `GET /browse/groups` (with the list's filters) and the files of an open group with `GET /browse/files?group=`.
- Virtualized (rows 56 px) and paginated on the server.

### 2.5 Pane

- **One file:** the player area (16:9, poster and play button; plays only when the browser reports it can play the format, otherwise the four stills and "This format cannot play in the browser"); the status chip; the **Matched to** block (§2.7); "Where it is now" and, when it differs, "Where it was" (for an item in History only); facts (quality, length, size, audio and subtitle languages, matched by source and confidence); for a compressed file "Checked and measured" with the facts Phase 9's result stored (SSIM, PSNR, frames kept, the reason for a refusal); and the compare view for a duplicate.
- **Several items:** "N items selected", total size, counts by status, how many are locked, and the **Actions** button. A selected series group counts its files (§2.4).
- **No other action buttons in the pane** (the one **Actions** button opens the menu for the selection; a file's Watch is a row action and a menu item).
- For a folder: its files count and sizes, "Checked …", the Scan button is in the menu, not the pane.

### 2.6 The menu (the only place to act)

- **Opens:** on a folder row, a file row, a selection of several items, a sidebar folder, a library heading, a quarantine row, a History row. Right-click; Shift+F10 or the Menu key; **Actions** (list header or pane); **More actions** on each row; a long press or **More** on touch. On touch the menu is a bottom sheet with the same items. The browser's own menu is suppressed only where this menu opens.
- **Explorer rule:** right-clicking a row outside the selection selects that row alone first; right-clicking inside the selection keeps it, and the menu acts on every selected item.
- **Groups and items** (shortcut shown at the right; only items that apply to this kind of selection are shown; applies-but-not-now items are shown disabled with the reason):
  - **What mediaMaster does** (this order, as plan §9.4 lists it): Scan; Sort (Sort this file, Sort the N ready files, Change match, Undo); Rename (F2, one item) and Rename to the naming pattern (several files or a folder); Look for duplicates, Remove the approved duplicates; Filter ▸; Compress ▸ (Check what can be made smaller, Test compression, Compress video (audio and subtitles untouched), Optimize images (lossless), Restore original).
  - **Files:** Watch (one file); Lock or Unlock (Lock when any selected item is unlocked, otherwise Unlock); Download (one file); Show history; Delete (Del).
  - **Folders** (a folder row, a sidebar folder): Rename (F2) renames the folder, and Delete moves its files to quarantine after the question. Both are disabled for a library folder with "This is one of your library folders; change it in Settings". Quarantine rows have no Rename, Lock or Delete.
- Disabled items and their words: "Rename one item at a time, or use Rename to the naming pattern", "Download one file at a time", "Folders can't be downloaded; open the folder and pick a file", "Locked: unlock it first", "This is one of your library folders; change it in Settings", and the server's words for Compress.
- **Behaviour:** `role="menu"`, `menuitem`s, real submenus (Right opens, Left closes), Home and End, Enter, first-letter jump. Escape closes and returns focus to where it was opened from. The menu stays inside the window (flips up or left near the edges). It closes on an outside click, a scroll, a resize or a change of view, but not on a live update. Items are 44 px tall on touch.

### 2.7 Matched to

- Shown when the file is identified: TV and anime: series title (year), "Season N" (or "Specials"), "Episode N" (or the range for a multi-episode file), the episode title, the air date when known; anime also the absolute episode number and how it was converted when a mapping was used. Movie: title (year). A selected series or season folder shows its series' block with "N of M episodes here" when known.
- Not identified: "Not identified yet" with the reason, and no links.
- **Links:** "View on TMDB", "View on TVmaze", "View on AniList" and so on, the episode's page where the source has one, else the series or movie page. Below them, the other IDs known (IMDb, TVDB, TMDB, AniDB, MyAnimeList, Kitsu, AniList) as links. All open in a new tab (`target="_blank" rel="noopener noreferrer"`), and their text says where they go. The URLs come from `GET /files/{id}` (`links`), built on the server.

### 2.8 Quarantine view

- In the Files list area, reached from the sidebar or the sub-header figure. Its header line: how many files and how much data are in quarantine, where each quarantine folder is, when files leave it (the retention rule in plain words), and a link to Settings › Quarantine.
- Newest first, paginated, virtualized, with §2.4's selection. Each row: name; original location (long paths cut in the middle, full path on hover); size; when removed; why ("Removed duplicate", "Deleted by you", "Original kept after compressing"); "Leaves quarantine on <date>" or "Kept while it's among your last N changes".
- Filters: why; search by name or path (from the menu, and the search box).
- Empty state: "Quarantine is empty. Files you delete and removed duplicates wait here before they're gone for good."
- Menu on rows: Restore, Restore to…, Watch, Download, Show history. No Rename, Lock or Delete there.
- Files in a `.mediamaster-trash` folder with no record are listed read-only: "No record of where this came from", and cannot be restored from here.
- A restore that is refused shows the reason and the fix offered where there is one (plan §8.4).

### 2.9 Empty and error states

- Never scanned: "Nothing scanned yet. Scan looks through your Movies, TV and Anime folders. It changes nothing." with Scan.
- No folders: "Add your folders in Settings first." with a link.
- Nothing ready: "Nothing to sort here. Everything is already in place, or was skipped; see Problems for the reasons."
- A request that fails shows the server's sentence in an alert line beside the control.

## 3. Thumbnails and preview (v3, kept)


- Every video row shows a real frame from its file. A file that cannot be read shows "No preview".
- Poster: one frame at 10% of the runtime, 320 px wide, made the first time a row is shown by a single low-priority ffmpeg worker, cached under `/config/thumbs`.
- Stills: four frames, made only when the file is opened in the preview pane.
- Cache cap 300 MB, least recently used evicted first. Never pre-generate for a whole library.
- Playback: stream the original file with HTTP Range. No transcoding. Show the play button only when the browser reports it can play the format; otherwise show the stills with "This format cannot play in the browser".
- API: `GET /files/{id}/thumb`, `GET /files/{id}/frames/{n}`, `GET /files/{id}/stream`.


## 4. Settings screen

v4 changes the page's cards as follows (where a v3 card below differs, v4 wins):

- **Folders** (v4): four lists instead of one path each: Movies, TV, Anime, New files. Each row: path box, Browse (the folder browser, SPEC §4.9), Remove (asks first: "Stop using this folder? Files in it stay where they are. mediaMaster stops watching and sorting it."). Under each list: "Add another Movies folder" (TV, Anime, New files likewise). Movies, TV and Anime need at least one; New files zero or more. One folder per category is marked "New titles go here" (a radio, the first by default), with the help line "New movies go to this folder. Movies already in another of your Movies folders stay where they are." (TV and Anime likewise). Validation messages name both folders.
- **Compress** (v4): everything in the v3 Compress card below, plus "Saved so far" (size and number of files) and **Purge now** with what it would free (its confirmation and preview as v3 §10 says). The Totals card of the old screen lives here.
- **History** (v4, new card): "How many recent changes you can undo", a number from 1 to 50 (SPEC.md §Settings `history_keep`, 1 to 50; the server caps it at 50 and so does the card) with the help line "A later move or rename of a file does not stop an earlier change from being restored." (Its former place: the Advanced card.)
- **Quarantine** (v4, new card): "Removed duplicates and deleted files wait here before they're gone for good." Switch: quarantine on or off, with the question when turning it off: "Deletions will be permanent and can't be restored from History." Keep for N days (duplicates and deleted files; originals of compressed files). What is there now: count and size. **Clear old files from quarantine**, with its confirmation and preview; it runs as a job.
- **Advanced** (v4): loses the History number and the Quarantine controls. The **Activity** card goes: its link is the History tab.
- Save: the page's one **Save changes** at the bottom (as before). Cards, help lines and the status sentence as before.

### Settings cards of v3 §4 (kept; where a card above differs, the card above wins)


One scrolling page of cards. "Back to files" in the header. "Save changes" at the bottom, with the status "No changes yet", "You have unsaved changes" or "All changes saved".

- **Folders:** Movies, TV, Anime, and "New files folder (optional)". Each has a help line, a path box and Browse (the folder browser of SPEC 4.9).
- **Sources:** one ordered list each for Movies, TV and Anime. Each row: position, name, a note ("Used first", "Backup" or "Switched off", then "No key needed", "Key entered" or "Needs a key, add it below"), move up, move down, On/Off switch. The first switched-on source is primary (SPEC 5.1).
- **API keys:** only sources that need one: TMDB, TVDB, OMDb, AniDB client name. Each has a "Not set" or "Entered" tag, a help line, a masked box with Show/Hide, and Test (calls `POST /sources/{id}/test` and reports the result in words).
- **Compress** (v3; joins the page's Save):
  - Video format: HEVC; AV1 is offered only when this ffmpeg has an AV1 encoder, with "smaller files, slower, fewer devices play it".
  - Quality: Transparent ("best quality, largest files"), Balanced ("smaller files, same quality check"), Smaller ("smallest files; grainy videos are refused more often"). It is the starting choice on the Compress screen. No choice is described as accepting a visible change: the help line says it only sets how hard the encoder tries to save space, and every result is compared with its original and must pass the same picture check, or it is discarded.
  - "Keep a result only if it is at least this much smaller (%)", 1 to 90, default 10.
  - "When to compress": Any time, or Between [01:00] and [06:00]. Outside the hours the queue waits; a file in progress is finished first.
  - "Check that audio and subtitles are bit-identical" (switch, on): "Slower, and the proof that nothing but the picture changed."
  - "Originals": Keep for [7] days in quarantine, then delete them | Delete right after checking | Keep until I purge them. Choosing "Delete right after checking" asks first: "Originals will be deleted as soon as each new file is checked. You will not be able to restore them." (Delete right after checking / Keep them in quarantine).
  - "Optimize images" (switch, on) and "Keep an image only if it is at least this much smaller (%)", default 3.
  - A fixed line: "HDR and Dolby Vision videos are always left alone in this version."
  - "Video encoder on this machine": what was detected, in words, with "Re-detect".
- **More cards in the same style**, not drawn in the design: Naming, Rules, Advanced (preview mode, bound to the header switch; deletions allowed; anime layout; **Quarantine**: "Removed duplicates go to quarantine first, so you can restore them.", switching it off asks first: "Deletions will be permanent and can't be restored from History."; days to keep quarantined copies; "How many recent changes you can undo", 1 to 50, default 10), Activity (one line: "All changes are on the History page", with a link), About (source credits). The UI never says "trash"; the folder keeps its name `.mediamaster-trash`.


## 5. Rules for every screen (v3 §5, kept, plus v4)

- Lists are virtualized and paginated on the server.
- **Live, no reload:** lists, counts, statuses, sizes, progress and the menu's disabled reasons update over the event stream. The client keeps one `EventSource` per tab; on connect, reconnect, a `resync` event or a changed epoch it fetches the snapshot (`GET /activity`) and the lists it shows. **Nothing polls.** A live update never moves the scroll position, drops the selection, or closes a menu or dialog.
- **Plain words over jargon;** technical terms get a one-line explanation in place.
- **Destructive actions** state what will happen and to how many files, and offer a safe default focus.
- **Empty states** say what to do next. Columns stack at phone width.
- **Accessibility:** every control is a real button, link or input with a label; text contrast at least 4.5:1; touch targets at least 44 px; every control is reachable without a mouse (the menu, the bar, the selection, the sub-header figures).
- **The polish rule** (prompt §7.7): a button's label is on one line, centred, inline with its icon, and the button lines up with the controls beside it (same height, same centre line). Every border is closed on all four sides and at every corner, and nothing is clipped by its container. This covers the sub-header figures, the menu and its submenus, the bar's three buttons, the chips and the selection box. The shared rules live in `frontend/src/styles.css`, not control by control.
- **Buttons and their text are inline:** a label is one line; controls that share a row share its top and height; nothing wraps, clips or overflows from 390 px up. Where a label cannot fit, the row stacks or the label is the shorter one, never two lines.
- **Borders are complete:** every bordered thing (button, input, card, table, row, tab, chip, dialog, selected and focused state) is closed on all four sides, with no side cut by a parent's overflow, no square corner over a rounded one, no doubled or missing line where two meet, and focus rings visible on all four sides.
- Phone width (390 px): a 16 px side gutter, no horizontal page scroll.


## 6. Visual tokens (v3 §6, kept, plus v4)

Added in v4:

- Sorted row tint `#F3F9F5` (text 16.4:1, muted text 5.78:1, accent 5.44:1 on it). Unsorted row `#FFFFFF`.
- Selected row `#DCE7FA` (text 14:1, muted 4.95:1). Hover row `#F0F4FA`. Selection box: border `#1F5FD1` 1 px, fill `rgba(31, 95, 209, 0.15)`.
- Locked chip: a lock icon and the word "Locked", on Waiting colours (`#ECEEF1` / `#434A54`). A lock is not a status.
- Activity bar: background `#F0F4FA`, border `#DDE1E6`, the progress track `#DDE1E6` with fill `#1F5FD1`, the state word in text colour, and the Paused and Stopping states on the Needs-you colours (`#FFEFD0` / `#734600`).
- Sub-header: the ground colour, figures in text colour, the links underlined on hover and focus.

Tokens of v3 §6 (kept):


- Font: Inter with system-ui fallback, 14 px base.
- Ground `#F6F7F9`, surface `#FFFFFF`, border `#DDE1E6`, text `#161A20`, muted text `#5A626E`, accent `#1F5FD1` with white text.
- Status chips (background / text): Sorted `#E3F3E8` / `#1B6337`; Ready `#E3EDFB` / `#17499C`; Waiting `#ECEEF1` / `#434A54`; Needs you `#FFEFD0` / `#734600`; Duplicate `#EFE6FA` / `#57279A`; Problem `#FCE5E2` / `#93190F`.
- Radius 8 to 10 px. Rows 56 px high. Thumbnails 72 × 40 px.


## 7. Changes this makes to SPEC.md (apply as version 0.8)

- §3.1 and §3.2: the activity model's place in the process; the footprint rules (no timers or polls while idle).
- §4.9 and §8.1 of the prompt: several folders per category; "New titles go here".
- §8.5: a user Delete is a move to quarantine; retention unchanged.
- §9: `lock`, `library_root` columns, `job` and `job_item`, `size_total`, the identity columns on `media_file` and `journal_op`.
- §10: the endpoints of plan §3.6, §3.9, §6.9, §8.4 and §8.5; the requests that become jobs.
- §13: locks; Pause and Stop never leave a partial file.
- §14 and §17: §17.2 new kinds and what a row records; §17.3 the overlap rule replaced by the window (C2) and the superseded steps (C3); §17.4 restore that follows the file, with every refusal and its words; a new §17.5 the organization backup.
- §18: where Compress is reached from Files, and that its restore follows a renamed file.
- A Phase 10 row in §15, a "Files" section and an "Activity" section.

The changes that UI_SPEC v4 makes are listed in `docs/plans/phase10-plan.md` §9.


## 8. History tab (v4; v2 and v3 text in §8 below stays where it still holds)

`/history`: every change the app has made, newest first: sorts, renames, deletions to quarantine, removed duplicates, compress runs, restores, reverts, cleanups, undo, and imports of a backup. The last N (Settings › History, default 10) can be reverted.

**Header.** The title "History". Two buttons, **Export backup** and **Import backup**, are this tab's own controls and not Files actions.

- **Export backup:** a confirmation: "Export a backup of how your content is organized? It holds names, folders, matches and rules. No media." (Buttons "Export backup" and "Cancel".) It runs as a job in the activity bar and ends in a download named with the date. Before it starts it says when each library was last checked, and offers "Scan first".
- **Import backup:** a file picker for a backup file. Then the **import preview** (the preview dialog, §9 below, with the import's sections):
  - a title "Import a backup from 12 Nov: N files will change" with the counts exact;
  - the lists by outcome, paged, each with its words (plan §6.7): "Will be moved: <from> → <to>" (From is "where it is now", To is "where the backup has it"); "Already as in the backup"; "Match will be put back"; "This file is in the backup but mediaMaster can't find it."; "In Quarantine now" with a link to the Quarantine view; "Several files match this one. Choose which one"; "Something else is at <target>, so this file is not moved. It is not overwritten."; "Locked: unlock it first"; "In use by a running job"; "Not in the backup. Left as it is."; "This folder has not been checked since the backup was made. Scan first."; "This file changed since the preview. Preview again to include it." (only that file; the others go ahead);
  - the rules that differ, each its own section with a tick (C8): "Now → In the backup"; the naming pattern unticked shows "The next tidy may rename the files again.";
  - each backup folder that is not one of this install's folders: "The backup's TV folder /mnt/media/TV is not one of your folders. Use which folder?" with the folders of that library to choose from, or "Leave these files out";
  - the buttons **Apply these N changes** (its count is the moves and the rules ticked) and **Close**; Escape closes.
  - A choice made here (a backup folder's target, a candidate for an ambiguous file, a rule ticked or unticked) builds a new plan with `POST /backup/import/{plan_job_id}/plan`, and the preview shows that plan with its new token. Nothing changes until Apply, which sends `POST /backup/import/apply` with `plan_job_id`, the token, the ticked rules, the folder map and the choices (plan §6.8). A file whose step changed since the preview is shown and refused with "This file changed since the preview. Preview again to include it."; the others go ahead.
  - Nothing changes until Apply. Apply runs as a job in the activity bar. The result links to the change in this list.
- The import is one row of the list: "Imported a backup from 12 Nov: 1,204 files renamed or moved", with **Revert**.

**Banner** above the list: "You can revert your last N changes." (N from Settings), the quarantine's count, size and folder, and "Clear old files from quarantine" as a link to Settings › Quarantine. No setting controls here.

**List** (paginated on the server, virtualized, rows 76 px):

- Each row: title in plain words, when (relative; exact on hover), trigger (You, Automatic, Nightly), counts, status chip (Done, Partly done, Failed, Reverted, Too old to revert, Superseded, Deleted permanently, Originals cleared), and Revert or Restore while the change can be reverted.
- Filters: kind (Sorts, Renames, Removals, Restores, Compress, Imports, and All; kept in the URL as `?kind=`), "Can be reverted", and a file or folder filter (`?file=` / `?folder=`, set by "Show history"); search by file name or path.
- A file's or folder's history (`?file=…`): every change that touched it, oldest to newest, following it through its renames and moves, with "Restore this name and place" on each earlier state.
- Empty state: "Nothing has changed yet. Sorted files, renames and removed duplicates will show up here." With a filter: "No change matches these filters."
- Keyboard: Tab reaches the rows; arrows move the selection; the menu (Shift+F10) offers Revert, Restore, Show history.

**Expanding a change** (the pane beside the list, below it on a phone) lists its files: name; From → To (long paths cut in the middle, full path on hover); size; result; error; and "Put this file back" or "Restore this file" while that file can be reverted. Paginated.

- For each file the pane says where it is now when that differs from where the change left it: "Now at …/Season 02/Show - S02E03.mkv, renamed by you on 29 Nov".
- A file that cannot be found says so with the reason and what would help: "mediaMaster can't find this file yet. Scan Movies, then try again." A file that cannot be told apart says that and lists the candidates. Nothing is shown as restorable when its plan step would refuse it.
- A superseded step: "Superseded: this file was restored to an earlier place on <date>." Not offered as a way back.

**Revert / Restore:** a confirmation that says what will happen and to how many files (§5); then, in preview mode, the preview dialog (§9); then the result as a job in the activity bar and a summary: put back N, restored N, refused N, each with its reason. A change blocked by a newer one no longer exists (C3): the newer change is listed as superseded for that file, with a link to it.


### 8.1 Compress changes (v3 §8, kept)

**Compress changes (v3)**

- One change per run: "Compressed 12 videos, saved 4.1 GB" or "Optimized 340 images, saved 120 MB", counts "12 compressed" (an image run: "340 optimized"; images are optimized, never "compressed"), button "Restore" while any original is still in quarantine. While the run is in progress its title is the working title ("Compressing videos") and its counts say what is done so far. They take none of the last-N positions; they can be restored until their originals are purged.
- Status chip "Originals cleared" (Waiting colors) once the originals have left quarantine; the pane then says "Originals cleared: the originals were deleted from quarantine, so this can't be restored."
- The file list shows one row per file: "Compressed" (an image: "Optimized"), From = the original's path, To = the new name when it changed (a container change to .mkv), size before → after, and "Restore this file". Restore asks first: "Restore the original of <name>? The compressed file is removed and the original comes back from quarantine." Restoring the whole change asks the same for N files.
- A file that was not finished while its original waits in quarantine (a swap or a Restore that stopped halfway: the original's row is done, the new file's row is not): "Not finished", result "Original in quarantine", a Needs-you box "This file was not finished, and its original is not lost: it is whole in quarantine. Restore this file moves it back to where it was.", the server's words after "What happened:", and a primary "Restore this file", which asks "Restore the original of <name>? It moves back from quarantine to where it was. Nothing is overwritten."
- A Restore change lists, per file, "Compressed file set aside", "Restored" and "Compressed file removed": the compressed file is moved aside into quarantine first and removed only once the original is back.
- The banner's count ("In quarantine: N files, X") is of removed duplicates only, so one sentence follows it: "Originals of compressed videos and optimized images are not in this count: they are counted on the Compress screen (N originals, X now)." with "Compress screen" a link to `/compress`.
- Empty state with the Compress filter: "Nothing has been compressed yet. Compressed videos and optimized images will show up here."

## 9. The preview dialog (v2; v4 addendum below)

One dialog for every action that changes files (Sort this file, Sort all, removing approved duplicates, Undo, Revert, Restore, quarantine cleanup, and v3: Compress, Optimize, Purge now, restoring a compressed file) while preview mode is on.

- Title "Preview: N changes". It lists the exact operations grouped by kind (v3: Compress video, Optimize image, Remove the compressed file; then Move, Copy, Link, Quarantine, Delete permanently, Restore, Put back) and the operations that will not be done with their reasons (heading "Will not be done (N)"; for Purge now "Not deleted, stays in quarantine (N)"). "Apply these N changes" counts only what will be done. Folders are not listed. A Compress or Optimize row shows From → To only when the name changes.
- Buttons "Apply these N changes" and "Close". Escape closes. Apply is the explicit say-so: the same request with `preview=false` and the preview's token. If something changed since the preview, the server refuses and the dialog offers "Preview again". Applying does not turn preview mode off.
- v3: when the dialog closes, focus goes back to the control that started the action.

v4 adds the import preview to this dialog (UI_SPEC v4 §8, Import backup): the same token, the same Apply, and the import's sections: moves, rules, folder questions. Apply runs as a job in the activity bar.

## 10. Compress facts, results and confirmations (v3, kept; the Compress screen is gone)

`/compress` (its own lazy chunk; the tab is in the URL, `?tab=images`). It makes files smaller: video is re-encoded to HEVC with audio and subtitles copied bit for bit; PNG and JPEG are rewritten with identical pixels. Every file is checked before it takes the original's place, and the original waits in quarantine.

**The quality promise is shown, not only kept** (Jalon, 2026-11-29: compression must never lose frames, frame rate or picture quality). Every video is compared with its original, frame by frame, before the swap; the screen says so under the heading, shows what was measured after Test and on every Done row, and on a refused file gives the server's reason and says the original was left as it was. The numbers and the reasons are the server's (`quality` on jobs and Test results, `reason` on candidates); scores are shown rounded down, so a failing score never reads as its threshold.

**Two fixed labels.** The Videos tab is titled "Compress video (audio and subtitles untouched)", the Images tab "Optimize images (lossless)". Video compression is never called lossless: that word appears nowhere on the Videos tab.

**Layout (1280 px)**: header as on the other screens; the encoder strip; the tabs; under the tab its title and a short explanation (Videos: "Re-encodes the picture to HEVC. Every file is compared with its original, frame by frame, before it replaces it: one that would drop a frame, change the frame rate or look visibly different is discarded and the original stays as it was. Audio, subtitles, attachments and chapters are copied bit for bit and checked. Originals wait in quarantine, so you can restore them."); then two columns: the candidates (fluid) and, 360 px wide, the Queue card above the Totals card.

**Encoder strip** (one line): what this machine encodes video with, in the server's words, and "Re-detect". CPU mode shows a Needs-you chip "CPU mode: slow" before the sentence; no working encoder shows a Problem chip "No video encoder", and Test and Compress on the Videos tab are disabled with that sentence as their description. While looking: "Checking what this machine can encode with…". A server that has never looked is asked to look once when the screen opens.

**Tabs**: "Videos" and "Images" (ARIA tabs: arrows, Home and End move and select).

**Candidates**

- Toolbar: "Scan" (while it runs: "Scanning… N files seen"), filter chips Ready · In queue · Done · Skipped · All, a search box (placeholder "Search name or path", shown whole at every width; it looks in the file name and the path) and an order list (Largest first, Biggest saving first, Highest bitrate first, Name, Folder).
- Videos only: Quality, three radio cards with one line each (Transparent "Best quality, largest files", Balanced "Smaller files, same quality check", Smaller "Smallest files; grainy videos are refused more often"), starting on the Settings value. No preset is described as accepting a visible change: a preset only says how hard the encoder tries to save space, and every result must pass the same check; "Video format" (HEVC / AV1) only when AV1 is available.
- Action bar: "N selected · X GB · about Y GB smaller (rough guess)", **Test** (videos; up to 20 files at a time; encodes short samples, writes nothing) and **Compress** / **Optimize**. While preview mode is on, under the buttons: "Preview mode is on: you see the list first."
- Table, virtualized, pages of 100 from the server, rows 56 px. Columns: checkbox; Name with the folder under it (full path in a tooltip; "becomes .mkv" first when the container changes, and never cut. The folder gives way instead: its start first, then the start of its last folder, so what shows always ends with the folder's closing characters, for example "becomes .mkv · /… /Old Film (1999)"); Video (codec · resolution); Size; Bitrate; Estimated saving ("about 45 %" as a rough guess, or the test result "46 % · 41 fps · 1 h 30 min"; for a Done row what was saved, "38 % smaller"); VMAF only when the server can measure it; State. Images have Name, Size and State only.
- State chips (word plus color): Ready (Ready colors); In queue, Compressing / Optimizing (Waiting); Done (Sorted colors; on images "Done · 19 % smaller"); Skipped and Restored (Waiting) and Failed (Problem), with the reason in plain words under the name in place of the folder.
- Selection: only Ready rows. The header checkbox selects the rows loaded so far; when all of them are selected and the server has more, a line offers "Select all N ready files" (the action then covers every ready file that matches the search). Changing the filter or the search clears the selection.
- **Result line.** A row that has something measured, or a reason, says it under the name in place of the folder (the path stays in the name's tooltip). The line has the row's width up to the State column and up to two lines (three on a phone), so the sentence is read whole; every score with its threshold is in its tooltip.
  - After Test: "Test on 3 samples · picture checked: SSIM 0.93, worst frame 0.91" ("becomes .mkv · " first when the container changes). When the samples would not pass: "Test on 3 samples · the picture would change visibly (average PSNR 33.8 dB, needed 35 dB), so this quality would be refused for this file".
  - Done (video): "Every frame kept · picture checked: SSIM 0.93, worst frame 0.91". A Done row without scores (an image, or a job from before the check) keeps its folder line.
  - Failed: the server's reason as it is, for example "Failed before: The picture would change visibly (average PSNR 33.8 dB, needed 35 dB); the original was left as it was. It is tried again when the file changes."; when the server's sentence does not say it (a frame count, a frame rate, a picture format that would change), "The original was left as it was." follows it. A phone row has three short lines, so there it gives the job's own reason (the server's `job.error`, the same sentence without "Failed before:" and "It is tried again…" around it; the chip says Failed) and, without a Restore button, the sentence also takes the width under the chip.
  - Skipped: the server's reason, the picture-format ones included (4:2:2 or 4:4:4 colour, a transparent layer, an unknown picture format, 12-bit colour, 10-bit colour with an 8-bit encoder, closed captions inside the picture).
  - Under the table, while a row shows scores, one line explains the term: "SSIM says how alike the new picture and the original are, from 0 to 1 (1 is identical). A file replaces its original only with every frame in place and at least 0.91 on average and 0.89 on its worst frame." (the two numbers are the server's thresholds).
- History: each file of a video run shows the same Done line under its path ("Every frame kept · picture checked: SSIM 0.93, worst frame 0.91"), read from the compress jobs (the newest 2000; an older run lists its files without scores).
- A Done row has "Restore" while its original is in quarantine.
- A file that was not finished while its original waits in quarantine (a swap or a Restore that stopped halfway; the server reports a failed job with `original: "quarantined"`): Needs-you chip "Not done", under the name "Original is safe in quarantine" (both short enough to show whole), and the same "Restore". Its question: "Restore the original of X? This file was not finished, and its original is not lost: it is whole in quarantine. Restore moves it back to where it was. Nothing is overwritten." followed by "What happened: <the server's words>".
- A file the server refuses to queue (for example "Already in the queue." when another window queued it first): no question opens; the server's words show beside the buttons with the file's name ("Dune (2021).avi: Already in the queue."; for several files "3 files: Already in the queue."), the selection is cleared and the table is read again. When only some are refused, the question says how many are left out, and after queuing "N files were left out: <reason>".

**Queue card**: one line of state ("Compressing 1 of 12", "Pausing after this file", "Paused · N files waiting", "Waiting for your say-so · N files", "Waits until 01:00", or "Nothing is queued. Select files and press Compress."); the current file with a progress bar and "20 % · 38 fps · about 52 min left" ("Checking the new file" while it is verified); Pause / Resume and Cancel; a Needs-you box with the server's words when the queue paused itself (disk nearly full, after a restart, or because preview mode was switched on while files were queued: "Preview mode is on, so 2 queued files wait for your say-so. Press Resume to let them run, or Cancel.", with Resume and Cancel under it); "Next": up to five waiting names and "and N more". A screen-reader live region repeats the progress at most every 10 seconds.

**Totals card** (for the open tab): "Saved so far" (size, number of files); "Reclaimable": size and number of the originals in quarantine that a purge can clear now, "Freed on <date>, or now." when a date is known, and **Purge now** (only when there is one); when originals wait in quarantine that a purge does not clear (a file that was not finished, or a new file gone or changed since; `totals.*.held_files`), one more sentence after it: "N other originals wait in quarantine (X) and are not cleared: their files were not finished, or the new file is gone or changed. Restore from History." and, when nothing can be cleared, "Nothing that can be cleared now." instead of "Nothing in quarantine."; "Reclaimed": what earlier purges freed. One more line when it applies: "Originals are not cleared automatically while preview mode is on." / "Originals stay until you purge them." / "Originals are deleted as soon as each new file is checked." A link "See these changes in History".

**Confirmations** (a modal question that states what happens and to how many files; Escape closes; focus returns to the button that opened it; a destructive one starts on the safe answer). The numbers come from the server (a preview request, which changes nothing).

- Compress: "Compress 12 videos (38.2 GB)? Each one is re-encoded to HEVC (quality: Transparent) and checked. The new file takes the original's name; the original moves to quarantine for 7 days, so you can restore it. 3 of them become .mkv files." Buttons "Compress 12 videos" / "Cancel". With "Delete right after checking" and preview mode off: "The original is **deleted** as soon as the new file is checked. This can't be undone.", danger button. With "Keep until I purge them": "…moves to quarantine until you purge it…".
- Optimize: "Optimize 340 images (410 MB)? Each one is rewritten smaller with identical pixels and checked. Originals move to quarantine for 7 days."
- Purge now: "Delete 12 originals from quarantine (30.1 GB)? After this the compressed files can't be turned back into the originals." Buttons "Delete 12 originals" (danger) / "Keep them" ("Keep it" for one). The count and the size are what the server will really clear. Originals it refuses to clear (their compressed file is gone or was changed) are not in them; the question adds "2 other originals are not deleted. <the server's reason, which says they stay in quarantine and can be restored>", and the preview dialog lists them under "Not deleted, stays in quarantine (2)", apart from "Delete permanently (12)"; "Apply these 12 changes" counts only the deletions. When none can be cleared no question opens: "No original can be cleared now. <reason>" beside the button.
- Cancel: "Stop compressing? The file in progress is left as it was, and 11 waiting files leave the queue. Files that are already done stay done." Buttons "Stop" / "Keep going".
- Restore: "Restore the original of Dune (2021).avi? The compressed file is removed and the original comes back from quarantine." (for an image: "The optimized file is removed…").

The request a question was made from (the files, the preset, the video format) is the one the preview dialog and its Apply send: picking another quality, or a changed default in Settings, between the preview and Apply changes nothing about it. The question names the quality it will use.

Order: the confirmation, then (preview mode on) the preview dialog (§9), then a result line ("12 videos are in the queue.", "Restored the original of …", "Deleted 12 originals from quarantine, 30.1 GB freed."). A line about work in progress goes away with the work: "N videos are in the queue." when that queue is empty again (the Queue card then says "Last run: N done."), "Testing N files…" when their results are in the table. Scan, Test, Pause, Resume and Cancel change no media file and need no preview.

**Empty and error states**

- Never scanned: "Nothing scanned yet. Scan looks through your Movies, TV and Anime folders and lists what can be made smaller. It changes nothing." with a Scan button.
- No folders: "Add your folders in Settings first." with a link.
- Nothing ready: "Nothing to compress here. Everything is already efficient or was skipped; see Skipped for the reasons." with "Show skipped files". While the queue is working: "No more files are ready. The files you chose are in the queue…" with "Show the queue".
- A filter or search without a match: "No file matches."
- Images switched off: "Image optimizing is switched off in Settings." with a link. Image tools missing: "The image tools are not installed, so images can't be optimized."
- A request that fails shows the server's sentence in an alert line beside the control.

**Phone (390 px)**: everything stacks: encoder strip, tabs, Queue card, Totals card, candidates. Rows are two lines (name and state chip; codec · size · saving), 72 px. The action bar ("N selected", Test, Compress) sticks to the bottom of the screen. No sideways scroll; every control is at least 44 px high.

**Keyboard**: Tab reaches every row; arrows move the row focus, Home and End jump, Space selects, Shift + arrows extend the selection, Ctrl / Cmd + A selects the loaded rows. Focus ring: accent, 2 px.

**Live**: the queue, the progress, test results, scan progress and the totals update over the existing event stream (event `compress`); nothing polls.

No new colors: chips reuse the six status pairs of §6.
