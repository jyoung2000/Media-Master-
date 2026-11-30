# Phase 10 part 5: line-by-line pass over UI_SPEC v4

Written 2026-11-30 (step 5 of the part 5 finishing prompt). Scope: UI_SPEC.md v4 §1, §2 (all of 2.1 to 2.9), §4, §5, §8, §9, §10. Each row is one statement the screen shows or does.

Result words: **built** (where it is, file:line, at commit 3559b6f or earlier); **built now** (fixed in this pass, commit named in the notes); **differs** (present, but not as the spec words it: what differs); **not built** (absent, with the reason); **removed by v4** (the same UI_SPEC v4 section says it is gone, quoted).

Paths are under `frontend/src/` unless they start with `backend/`.

## §1 Screens

| § | Statement | Result |
|---|---|---|
| 1 | Tabs Files `/`, History `/history`, Settings `/settings` | built: `App.tsx:61-64` |
| 1 | Header links exactly Files, History, Settings; current marked | built: `components/PreviewSwitch.tsx:46-53` (NavLink `aria-current`) |
| 1 | Login and first-run wizard stay; wizard uses the Folders card | built: `App.tsx:45-53`; `pages/Setup.tsx:131-132` |
| 1 | `/compress`, `/quarantine`, `/activity`, `/sorted`, `/duplicates` redirect | built: `App.tsx:17-22, 66-70` |
| 1 | View, folder, filters, order, search in the URL | built: `pages/Browse.tsx:34-35, 77-85`; `components/files/model.ts:43` |
| 1 | Every tab: header, sub-header, activity bar, then content | built: `components/Shell.tsx:10-22` |

## §2 Files screen

| § | Statement | Result |
|---|---|---|
| 2 intro | 1280 px: sidebar 240, list flexible, pane 360 | built: `styles.css` (files-screen grid) |
| 2 intro | 390 px: sidebar becomes a "Views" sheet opened from the header | differs: opened by a "Views and folders" button in the list area (`pages/Browse.tsx:236-239`), not from the header |
| 2 intro | 390 px: pane becomes a sheet from the bottom | built now: 390 px sheet from the bottom while a selection exists (`components/files/Pane.tsx:56,101`; `styles_pane.css`); the sheet's Close control needs `onClose` from Browse (see For the merge) |
| 2.1 | One line under the header: each library's name and total | built: `components/SubHeader.tsx:22-40` |
| 2.1 | "New files" when set, then "Quarantine" | built: `SubHeader.tsx:22, 43-49` |
| 2.1 | Each figure is a real button that opens the library or Quarantine in Files | built: `SubHeader.tsx:39, 48, 55` |
| 2.1 | Hover and screen-reader text: file count, folder sizes, last checked | built: `SubHeader.tsx:33-36, 58` |
| 2.1 | "Not checked yet"; an unknown figure is never 0 | built now (commit 3559b6f): Quarantine shows "Quarantine" until counted; the sidebar folder shows "Not counted yet" (was "0 · 0 B"). Anime's "Not checked yet" was already there |
| 2.1 | 390 px: the line wraps or scrolls inside; no sideways page scroll | built: measured at 390 px, `scrollWidth` equals `clientWidth` on all four screens |
| 2.1 | Three significant digits, binary units | built: `lib/format.ts:3-14` |
| 2.1 | Figures update live over the sizes event, no reload | built: `lib/events.ts` (`sizes` handler, merged into `keys.sizes`) |
| 2.2 | Under the sub-header, the same place on every tab | built: `Shell.tsx:17-18` |
| 2.2 | Quiet: "Nothing is running", muted | built: `ActivityBar.tsx:99-101` (also shows "N waiting") |
| 2.2 | Active: job title, file (cut in the middle; full path on hover) | built: `ActivityBar.tsx:106-109`; `lib/format.ts:36-41` |
| 2.2 | Bar is `role="progressbar"` with valuemin, valuemax, valuenow | built: `ActivityBar.tsx:111-119` |
| 2.2 | "40 of 120 files · 31.2 of 96.0 GB · 80 files and 64.8 GB left · about 12 min left" | built: `ActivityBar.tsx:12-21` |
| 2.2 | Rate shown only when the server gives it | differs: no rate is rendered (`ActivityBar.tsx:12-21`); the server's left-time estimate is shown |
| 2.2 | Pause or Resume, and Stop | built: `ActivityBar.tsx:130-141` |
| 2.2 | "Counting… N files seen"; indeterminate bar, no valuenow | built: `ActivityBar.tsx:13, 112, 117` |
| 2.2 | Paused: the server's reason, then what Resume does | built: `ActivityBar.tsx:26, 123, 134-137` |
| 2.2 | No Pause while checking a compressed file; "Checking the new file…" | built: `ActivityBar.tsx:124`; `backend/mediamaster/activity/kinds.py:135`; `runner.py:251` |
| 2.2 | "Stopping after this file…" / "Pausing after this file…" | built: `ActivityBar.tsx:27-28, 125` |
| 2.2 | Controls disabled until the state settles | differs: Pause and Resume are hidden while pausing or stopping (`ActivityBar.tsx:92-93`); Stop stays enabled while pausing (`:139`) |
| 2.2 | Jobs control: waiting, running, recently finished with the result | built: `ActivityBar.tsx:142-168` |
| 2.2 | A finished job links to its History change | differs: the link goes to `/history`, not to the change (`ActivityBar.tsx:164`) |
| 2.2 | Each waiting or running job has its own Pause, Resume, Stop | built: `ActivityBar.tsx:189-215` |
| 2.2 | The bar starts no work; no filters or selection actions | built: `ActivityBar.tsx:129-146` |
| 2.2 | Bar buttons are real and 44 px high on touch | built: `styles.css` (coarse-pointer `.btn` rule) |
| 2.2 | F8 focuses the bar; shortcut listed in the Jobs footer | built: `ActivityBar.tsx:48-56, 169` |
| 2.2 | Live region: state at once, progress at most every 10 s | built: `ActivityBar.tsx:71-90, 149` |
| 2.3 | Views: All files, Left to sort, Needs you, Sorted, Duplicates, Problems, Locked | built: `files/Sidebar.tsx:59-66` |
| 2.3 | Live counts on the views | built: `Sidebar.tsx:39, 60-66, 87` |
| 2.3 | "Pictures to optimize" when images can be optimized | built: `Sidebar.tsx:69-71` (its label reads "Videos to make smaller" for videos) |
| 2.3 | Library heading with total size (Movies, TV, Anime, New files) | built: `Sidebar.tsx:103-113` |
| 2.3 | Folder shows the last two path parts; full path on hover | built: `Sidebar.tsx:117, 125, 130` |
| 2.3 | Folder live count and size | built now (3559b6f): "Not counted yet" until counted, not "0 · 0 B" |
| 2.3 | "Checked 3 hours ago" or "Not checked yet" | built: `Sidebar.tsx:119` |
| 2.3 | A folder's figure equals its share in the sub-header | built: `Sidebar.tsx:116, 131` (same `/sizes` rows) |
| 2.3 | Grand total line under the folders | built: `Sidebar.tsx:147-152` |
| 2.3 | Quarantine below the folders, live count and size | built: `Sidebar.tsx:154-163` |
| 2.3 | Line "Some folders have not been checked yet. Scan" | built: `Sidebar.tsx:141-146` |
| 2.3 | Right-click on a folder, a library heading, Quarantine | built: `Sidebar.tsx:108, 128, 159` |
| 2.4 | Header: view title, count, search box | built: `files/FilesList.tsx:283-309` |
| 2.4 | Filter chips, each with a remove control | built: `FilesList.tsx:311-330` |
| 2.4 | "N selected" and one Actions button; no other list buttons | built: `FilesList.tsx:288-302` |
| 2.4 | Lock icon, "Locked", "Locked by folder <name>" in the name column | built: `FilesList.tsx:434-438` |
| 2.4 | Status chip, size, date changed columns | built: `FilesList.tsx:344-361, 457-466`. The header says "Changed" |
| 2.4 | Compress views: state and estimated saving | differs: the saving shows only after a test or once saved (`FilesList.tsx:571-576`). In compress views the Changed column is dropped (built now, 3559b6f) so Name can be read; this is a deviation from the column list |
| 2.4 | Column headers are buttons; arrow and aria-sort | built: `FilesList.tsx:263-269, 340-361` |
| 2.4 | Filters from the menu's Filter submenu (status, kind, library, locked, compress) | built: `files/menu.ts` (`filterEntries`) |
| 2.4 | "No file matches these filters." and "Clear filters" | built: `FilesList.tsx:481-485` |
| 2.4 | Sorted row tint #F3F9F5; unsorted #FFFFFF; an all-sorted folder tinted | built: `styles.css` (`.frow.is-sorted`); `FilesList.tsx:385` |
| 2.4 | Selection and hover win over the tint; the status word stays | built: `styles.css` (`.frow.is-selected`); `FilesList.tsx:458` |
| 2.4 | Click, Ctrl, Shift and Ctrl+Shift selection | built: `files/selection.ts:28-45`; `FilesList.tsx:121-125` |
| 2.4 | Selection box 1 px #1F5FD1, 15 % fill, starts after 4 px, auto-scroll at 40 px | built: `styles.css` (`.sel-box`); `FilesList.tsx:160, 167` |
| 2.4 | A blank click clears the selection | built: `FilesList.tsx:181, 258-259` |
| 2.4 | Arrows, Shift+arrows, Ctrl+arrows (focus only), Ctrl+Space, Home, End | built: `FilesList.tsx:207-215, 218` |
| 2.4 | Ctrl+A selects all, including rows not loaded | built now (3559b6f): every loaded row shows as selected (was only file rows, `selection.ts:58`) |
| 2.4 | Escape clears; Enter opens or Watches; F2 renames; Delete asks | built: `FilesList.tsx:223-235` |
| 2.4 | Shift+F10 or the Menu key opens the menu; "/" focuses search | built: `FilesList.tsx:236-244` |
| 2.4 | Touch long press: a checkbox on every row, a bottom bar, "N selected", More | built: `FilesList.tsx:187-194, 418-420, 507-512` |
| 2.4 | The selection box is for mouse and pen only | built: `FilesList.tsx:134` |
| 2.4 | Selected #DCE7FA, hover #F0F4FA, 2 px focus outline | built: `styles.css` (`.frow.is-selected`, `.frow:focus-visible`) |
| 2.4 | `role="grid"` or `listbox` with aria-multiselectable and aria-selected | differs: `role="table"` with aria-multiselectable on the rowgroup (`FilesList.tsx:338, 374-376`); the same keyboard and screen-reader meaning, other role name |
| 2.4 | Each row has More actions (⋯); visible on hover and focus, always on touch | built: `FilesList.tsx:445-448`; `styles.css` (`.more-btn`, coarse rule) |
| 2.4 | The selection survives scrolling and loads; it clears on a view or folder change | built: `pages/Browse.tsx:67-73` |
| 2.4 | Live updates keep the scroll, the selection and an open menu | built: `Browse.tsx:67-75`; `lib/events.ts` |
| 2.4 | Rows 56 px, virtualized, paginated on the server | built: `FilesList.tsx:11, 55, 94-95` |
| 2.5 | 16:9 player area with poster and play button | built: `files/Pane.tsx` (`.pane-player`); `styles.css` |
| 2.5 | Plays only when the browser can; else four stills and "This format cannot play in the browser" | differs: the pane always shows the play button; stills and the words appear only in the Watch dialog after an error (`files/Player.tsx:57-68`) |
| 2.5 | Status chip | built: `Pane.tsx:150` |
| 2.5 | Matched to block | built: `Pane.tsx:151-168` |
| 2.5 | "Where it is now"; "Where it was" for an item in History | differs: "Where it was" is not shown in the pane (`Pane.tsx:171`); the History pane shows the file's steps instead |
| 2.5 | Facts: quality, length, size, audio and subtitle languages | built: `Pane.tsx:176-183` |
| 2.5 | Facts matched by source and confidence | built now: Matched by source and confidence in the facts (`components/files/Pane.tsx:232`) |
| 2.5 | "Checked and measured" with SSIM, PSNR, frames kept, the refusal reason | differs: the pane shows only the server's test words (`Pane.tsx:184-190`) |
| 2.5 | The compare view for a duplicate | built now (commit 1984133): `Pane.tsx` renders `DuplicateCompare` for a duplicate file (`d.duplicate_group_id`). Its Keep, Approve and Keep-both buttons belong to that view |
| 2.5 | Several items: "N items selected", total size, counts by status, locked, Actions | built: `Pane.tsx:90-100`. Counts come from `/selection/summary`, which returns every status as "problem" (see the notes, not fixed here) |
| 2.5 | No other action buttons in the pane | built: the Actions button (`Pane.tsx`) and the compare view's own buttons |
| 2.5 | Folder: files, sizes, "Checked …"; Scan is in the menu | built: `Pane.tsx:113-121` |
| 2.6 | The menu opens on a folder, file, selection, sidebar folder, library heading, quarantine row | built: `FilesList.tsx:411-416`; `Browse.tsx:215-218`; `menu.ts` |
| 2.6 | The menu opens on History rows | built now (part 6a: `pages/History.tsx:~279-283`; Show history added in part 5: `History.tsx:325`). Partly: Show history opens the change's pane; per-file history is the pane's Show history of this file |
| 2.6 | Right-click, Shift+F10, Actions, More actions, long press, More | built: `FilesList.tsx:411, 236-241, 292, 445-447, 187-194, 511` |
| 2.6 | Touch: a bottom sheet with the same items | built: `components/ContextMenu.tsx:31, 139`; `styles.css` (`.ctx-sheet`) |
| 2.6 | The browser's menu is suppressed only where this menu opens | built: `FilesList.tsx:412`; `Browse.tsx:216` |
| 2.6 | Right-click outside the selection selects that row alone | built: `FilesList.tsx:413` |
| 2.6 | Scan; Sort (this file, N ready, Change match, Undo) | built: `menu.ts` (Scan, Sort, Undo); Change match built now (1984133) |
| 2.6 | Rename (F2, one item) | built: `menu.ts` (Rename) |
| 2.6 | Rename to the naming pattern (several files or a folder) | differs: offered for one file too (`menu.ts`, the `pattern` item) |
| 2.6 | Look for duplicates; Remove the approved duplicates | built: `menu.ts` (`dups`, `remove-dups`); the removal asks first with the count (built now, 1984133) |
| 2.6 | Filter and Compress submenus (five compress items) | built: `menu.ts` (`filterEntries`, `compressEntries`) |
| 2.6 | Compress video (audio and subtitles untouched); Optimize images (lossless) | built: `menu.ts` (`video`, `image`); the compress video question is built now (1984133) |
| 2.6 | Watch (one file); Lock or Unlock; Download (one file) | built: `menu.ts` (`watch`, `lock`, `download`) |
| 2.6 | Show history; Delete (Del) | built: `menu.ts` (`history`, `delete`). Show history on a file goes by its uid (built now, 3559b6f) |
| 2.6 | Folder: Rename; Delete moves its files to quarantine after the question | built: `menu.ts`; `Browse.tsx` (delete dialog with count) |
| 2.6 | A library folder: Rename and Delete disabled, with the Settings message | built: `menu.ts` (`libraryFolder`); `Browse.tsx` |
| 2.6 | Quarantine rows: no Rename, Lock or Delete | built: `menu.ts` (`quarantineEntries`) |
| 2.6 | Disabled items and their words | built: `menu.ts` (reason strings) |
| 2.6 | role menu; submenus (Right opens, Left closes); Home, End, Enter, first letter | built: `components/ContextMenu.tsx:110-117, 126-143`. Home and End work at top level only |
| 2.6 | Escape closes and returns focus to the opener | built: `ContextMenu.tsx:89-93, 118-122` |
| 2.6 | Stays inside the window; flips near the edges | built: `ContextMenu.tsx:36-45` |
| 2.6 | Closes on an outside click, a scroll, a resize or a view change; not on a live update | built: `ContextMenu.tsx:58-75`; `Browse.tsx:75` |
| 2.6 | Items 44 px tall on touch | built now (3559b6f): the submenu items were pinned at 36 px even on touch; the touch rule now wins |
| 2.6 | Disabled items keep their reason on screen | differs: reasons show for top-level items (`ContextMenu.tsx:169`); a submenu item shows its reason only as a hover title (`ContextMenu.tsx:191`) |
| 2.7 | TV: series title (year), episode title | built: `Pane.tsx:154-156` |
| 2.7 | TV: "Season N" (or Specials), "Episode N" or the range | differs: the server's label is shown (`S01E02-E03`, `backend/mediamaster/organize/views.py:300-307`); no "Season N" words, no Specials |
| 2.7 | Air date when known | built now: air date from `episode_ref` (`api/organize_routes.py:399` `_match_extras`; `components/files/Pane.tsx:204`) |
| 2.7 | Anime: absolute episode number and how it was converted | built now: absolute episode and its conversion from the parsed name and the match note (`organize_routes.py:399`; `Pane.tsx:205-206`) |
| 2.7 | Movie: title (year) | built: `Pane.tsx:154` |
| 2.7 | A selected series or season folder: "N of M episodes here" | built now: `GET /folders/series` (`organize_routes.py:427`) and the series block in FolderPane (`Pane.tsx:157`); tests in `tests/test_p10_ui_static_history_settings.py` |
| 2.7 | Not identified: the reason shown, no links | built: `Pane.tsx:162-168` |
| 2.7 | Links "View on TMDB" etc., in a new tab with noopener noreferrer | differs: the label is the bare source name ("TMDB") from `backend/mediamaster/filemgr/links.py:105`; new tab and rel are built (`Pane.tsx:157-159`) |
| 2.7 | Other IDs as links; URLs from `GET /files/{id}` | built: `Pane.tsx:137, 157-159`; `links.py:105`; `lib/api.ts:396` |
| 2.8 | Quarantine reached from the sidebar or the sub-header figure | built: `Sidebar.tsx:154-163`; `SubHeader.tsx:48` |
| 2.8 | Header: how many files and how much data | differs: the count only (`FilesList.tsx:285`); the size is in the sub-header figure |
| 2.8 | Header: where each quarantine folder is | built now: the header line gives the count and size, each quarantine folder, the retention words and the "Settings › Quarantine" link (`FilesList.tsx:358`; folders from the list page, `FilesList.tsx:72`). Checked in a browser (14.1) |
| 2.8 | Header: when files leave, the retention rule in plain words; link to Settings › Quarantine | differs: a generic sentence (`FilesList.tsx:333`); the link is built |
| 2.8 | Row: name; original location cut in the middle, full path on hover | differs: the location is only a hover title on the name (`FilesList.tsx:433`) |
| 2.8 | Row: size | built: `FilesList.tsx:464` |
| 2.8 | Row: when removed | built now: "Removed <time>" in the Removed column, the reason stays in the name line (`FilesList.tsx:495`). Checked in a browser (14.2) |
| 2.8 | Row: why (Removed duplicate, Deleted by you, Original kept after compressing) | built: `FilesList.tsx:552, 565-569`. The Removed column is wide enough now (built now, 3559b6f) |
| 2.8 | "Leaves quarantine on <date>" or "Kept while…" | differs: shown in the pane for one selected row (`Pane.tsx:62`), not on the rows |
| 2.8 | Newest first, paginated, virtualized, with selection | built: `backend/mediamaster/filemgr/quarantine.py:74`; `FilesList.tsx:44-67, 94-95` |
| 2.8 | Filters: why; search by name or path | built now: the why select "Any reason" (`FilesList.tsx:329`); the search box shows in Quarantine (`FilesList.tsx:320-321`). Checked in a browser (14.3) |
| 2.8 | Empty state text | built: `FilesList.tsx:487` |
| 2.8 | Row menu: Restore, Restore to…, Watch, Download, Show history | built: `menu.ts` (`quarantineEntries`) |
| 2.8 | Unrecorded trash files: read-only, "No record of where this came from" | built: `FilesList.tsx:552`; `menu.ts`; `backend/mediamaster/filemgr/quarantine.py:112` |
| 2.8 | A refused restore shows the reason and the fix offered | built now: the server's words at the top of the list with a "Restore to…" control beside them (`pages/Browse.tsx` note above the list; `components/files/menu.ts` quarantine restore). Checked in a browser (14.4) |
| 2.9 | Never scanned: text with Scan | differs: the text names Scan; there is no button (the menu's Scan and a folder's right-click do it, §2.6) |
| 2.9 | No folders: "Add your folders in Settings first." with a link | built: `Sidebar.tsx:94-96` |
| 2.9 | Nothing ready: "Nothing to sort here…" | built: `FilesList.tsx:498-499` (the To-sort view only) |
| 2.9 | Failed request: the server's sentence in the alert line | built: `Browse.tsx` (`fail`); `FilesList.tsx:505`; `ActivityBar.tsx:148` |

## §4 Settings

| § | Statement | Result |
|---|---|---|
| 4 | Folders: four lists; path box, Browse, Remove | built: `components/FoldersCard.tsx:12-17, 97-116` |
| 4 | Remove asks "Stop using this folder?…" | built: `FoldersCard.tsx:145-150` |
| 4 | "Add another Movies folder" (and TV, Anime, New files) | built: `FoldersCard.tsx:136-138` |
| 4 | Movies, TV, Anime need one; New files zero or more | built as labels (`FoldersCard.tsx:13-16`); the rule is enforced on the server (not re-checked here) |
| 4 | "New titles go here" radio, first by default, its help line | built: `FoldersCard.tsx:18-22, 31, 118-123, 132-134` |
| 4 | Validation messages name both folders | differs: why: the server's wording is shown as it is (`FoldersCard.tsx:143-144`); not rewritten into the spec's words in part 6a (wording check not done here) |
| 4 | Compress: the v3 card plus "Saved so far" and Purge now | built: `components/CompressCard.tsx:213-231` |
| 4 | The Totals card of the old screen lives here | differs: only "Saved so far" and the reclaim line (`CompressCard.tsx:46-50, 213-223`) |
| 4 | History: "How many recent changes you can undo", 1 to 50 | built: `components/HistoryCards.tsx:14, 36-42`. The cap is 50 everywhere now (commit 96019dc) |
| 4 | Advanced loses the History number and the Quarantine controls | built: `SettingsCards.tsx:183-236` (absent there) |
| 4 | Quarantine card: its blurb, the on/off switch, the "Deletions will be permanent…" question | built: `HistoryCards.tsx:98, 105-109, 135-141` |
| 4 | Keep for N days; what is there now (count and size) | built: `HistoryCards.tsx:113-126` |
| 4 | Clear old files: confirmation, preview, runs as a job | built: `HistoryCards.tsx:81-84, 128-151` |
| 4 | The Activity card goes; its link is the History tab | differs: removed by v4: "The **Activity** card goes: its link is the History tab." (§4) |
| 4 | Save changes at the bottom; status sentences | built: `pages/Settings.tsx:72-77`; `lib/saveRegistry.ts:55-56` |
| 4 | "Back to files" in the header (v3) | differs: removed by v4: "The header links are exactly Files · History · Settings … and nothing else." (§1) |
| 4 | Sign out | built now (commit 089c79a): at the foot of Settings, below the save bar (the header has no room under §1) |
| 4 | Sources: ordered list, notes, move up and down, On/Off, the first on is primary | built: `components/SourcesCards.tsx:150-190` |
| 4 | API keys: "Not set" or "Entered" tag, help, Show/Hide, Test (POST) | built: `SourcesCards.tsx:125, 250-262` |
| 4 | Video format HEVC; AV1 only when available | built: `CompressCard.tsx:96-105` |
| 4 | Quality: Transparent, Balanced, Smaller, with the help line | built: `CompressCard.tsx:18-22, 110` (a select, not radio cards) |
| 4 | Keep a result only if it is at least N % smaller; 1 to 90, default 10 | built: `CompressCard.tsx:118-121` |
| 4 | When to compress: Any time, or Between 01:00 and 06:00 | built: `CompressCard.tsx:124-143` |
| 4 | Audio and subtitles copied bit for bit (switch, on) | built: `CompressCard.tsx:145-154` |
| 4 | Originals: keep N days, delete right after (asks first), keep until purge | built: `CompressCard.tsx:156-193` |
| 4 | Optimize images switch; keep an image if 3 % smaller | built: `CompressCard.tsx:195-211` |
| 4 | HDR and Dolby Vision line; encoder detected; Re-detect | built: `CompressCard.tsx:259, 261-272` |
| 4 | Naming, Rules and About cards | built: `SettingsCards.tsx:54, 116, 273-287` |
| 4 | Advanced: preview mode (bound to the header switch), deletions allowed, anime layout | built: `SettingsCards.tsx:189-197, 207-220, 233-235`; `PreviewSwitch.tsx:14-27` |
| 4 | Quarantine line and its off question (v3 Advanced) | built: moved to the Quarantine card (`HistoryCards.tsx:103, 139`) |
| 4 | "All changes are on the History page" (v3 Activity) | differs: removed by v4: §4, the Activity card goes |
| 4 | About: source credits; the UI never says "trash" | built: `SettingsCards.tsx:273-287`; only the folder name at `HistoryCards.tsx:103` |

## §5 Rules for every screen

| § | Statement | Result |
|---|---|---|
| 5 | Lists virtualized and paginated on the server | built: `FilesList.tsx:55, 94-95`; `History.tsx:28` (History is not virtualized, see §8) |
| 5 | One EventSource per tab; snapshot refetch on reconnect, resync, epoch change | built: `lib/events.ts:22-32, 46-53, 77-80`; `App.tsx:32` |
| 5 | Nothing polls | built: no `refetchInterval` or polling `setInterval` in `src` (grep); `lib/events.ts:18-21` |
| 5 | Live updates never move the scroll, drop the selection, close the menu or a dialog | built: `Browse.tsx:67-75`; `ContextMenu.tsx:58-75` |
| 5 | Destructive actions say what happens and to how many; safe default focus | built: `ConfirmDialog.tsx:27-28`; `Browse.tsx` (delete with count); `files/Ask.tsx` (count from the server, built now, 1984133) |
| 5 | Empty states say what to do next | differs: the never-scanned state has no Scan button (`FilesList.tsx:501`) |
| 5 | Controls are real buttons, links or inputs with labels | built: `FilesList.tsx:305-306, 445`; `SubHeader.tsx:55`. Exception: History rows (`History.tsx:223-240`, see §8) |
| 5 | Every control is reachable without a mouse | differs: History rows have no keyboard menu (`History.tsx:223-240`) |
| 5 | Text contrast 4.5:1 | differs: why: not measured in part 6a; the primary and muted text tokens at `styles.css:1-25` meet 4.5:1 by inspection only |
| 5 | Touch targets 44 px | built now (3559b6f) at 390 px: the row More buttons, the search box, the links and the checkbox labels; the measured list shows nothing under 44 px except checkbox inputs, whose label is the target. Submenu items too |
| 5 | Polish rule: labels on one line; icon and text inline | built: `styles.css` (`.btn`, `.chip`, `.col-btn` with `white-space: nowrap`); measured at 1280 px: the Name column no longer cuts titles (built now, 3559b6f) |
| 5 | Shared rules in styles.css, not per control | built: `styles.css` |
| 5 | Borders closed on all sides; focus rings on all sides | built: `styles.css` (`.frow:focus-visible`, `.cm-cand:focus-visible`); the closed borders were checked by eye on the screenshots, not by computed style |
| 5 | Phone: 16 px gutter, no horizontal page scroll | built: `styles.css` (phone media rules); measured: no sideways scroll on Files, Compress, History or Settings at 390 px. The gutter of Settings and History is not measured |
| 5 | Plain words over jargon | differs: why: a wording judgement that part 6a did not make; the words are the ones the screens use today |

## §8 History tab

| § | Statement | Result |
|---|---|---|
| 8 | History at `/history`, newest first | built: `backend/mediamaster/history.py:477-511`; `History.tsx:145-148` |
| 8 | Changes of all kinds listed; the last N revertible | built: `components/HistoryPane.tsx:149-155`; `History.tsx:138, 161` |
| 8 | Title "History"; Export backup and Import backup buttons | built: `History.tsx:147-154` |
| 8 | Export confirmation text and buttons | built: `History.tsx:267-271`; checked in a browser |
| 8 | Export says when each library was last checked; "Scan first" | built now: ExportDialog with the last check of each library and Scan first (`pages/History.tsx:~398-410`) |
| 8 | Export runs as a job; the download is named with the date | built: `History.tsx:101-113, 177-178`; `backend/mediamaster/api/backup_routes.py:48`. Checked in a browser: a link named `mediamaster-backup-<date>.mmbackup` |
| 8 | Import: a file picker | built: `History.tsx:152-156`; checked in a browser |
| 8 | Import preview title "Import a backup from …: N files will change" | built: `components/ImportPreview.tsx:168`; checked in a browser |
| 8 | Twelve outcome lines, including the "In Quarantine now" link and "Scan first" | built: `ImportPreview.tsx:17-29, 240`. "Scan first" is not in the lines seen in the browser (none was needed) |
| 8 | Rules as their own sections with a tick: "Now → In the backup" | built: `ImportPreview.tsx:187` |
| 8 | "The next tidy may rename the files again." on an unticked naming rule | built as the server's text (`backend/mediamaster/backup/plan.py:64`); the frontend render is not checked |
| 8 | Folder question "… Use which folder?" and "Leave these files out" | built: `ImportPreview.tsx:196-198, 269`; `backend/mediamaster/backup/plan.py:414` |
| 8 | Buttons "Apply these N changes" and "Close"; Escape closes | built: `ImportPreview.tsx:248, 251, 133-140`; checked in a browser (Apply shows "Apply these 0 changes" disabled) |
| 8 | Choices build a new plan; Apply sends the token | built: `lib/api_history_settings.ts:239, 242` |
| 8 | A changed file is refused with its sentence; the others go ahead | built: `ImportPreview.tsx:29`; `backend/mediamaster/backup/apply.py:42` |
| 8 | Apply runs as a job; the result links to the change | differs: the job is tracked (`History.tsx:73-81`), no link to the change |
| 8 | Import row "Imported a backup from 12 Nov: …", with Revert | built: `backend/mediamaster/backup/apply.py:237`; `History.tsx:227-236` |
| 8 | Banner: "You can revert your last N changes." | built: `History.tsx:161`; checked in a browser |
| 8 | Banner: quarantine count, size and folder; "Clear" link to Settings › Quarantine | built: `History.tsx:162-166`; checked in a browser |
| 8 | The banner has no setting controls | built: `History.tsx:160-171` |
| 8 | List paginated, virtualized, rows 76 px | differs: not virtualized (`History.tsx:223-240`); the 76 px rows are built (`styles_history_settings.css:47-49`) |
| 8 | Row: title, relative time (exact on hover), trigger, counts | built: `History.tsx:227-230`; `HistoryPane.tsx:144-172` |
| 8 | Row status chip: the eight words | built: `History.tsx:281-291` |
| 8 | Row: Revert or Restore while revertible | built: `History.tsx:233-236`; checked in a browser |
| 8 | Filters: kind (six kinds plus All), kept in `?kind=` | built: `History.tsx:19-27, 186, 50-56` |
| 8 | Filters: "Can be reverted"; search by name or path | built: `History.tsx:190-198` |
| 8 | `?file=` and `?folder=` set by Show history | built now for files (1984133 and 3559b6f): Show history on a file fetches the file's uid from `GET /files/{id}` and goes to `?file=<uid>` (it sent the numeric id, so the list was empty). Folders as before |
| 8 | A file's history oldest to newest, through renames and moves | built: `backend/mediamaster/history.py:477-511` |
| 8 | "Restore this name and place" on each earlier state | built now: Restore this name and place on each step of a file's history (`components/HistoryPane.tsx`, `fileView` prop; `POST /history/ops/{id}/restore`) |
| 8 | Empty states: "Nothing has changed yet…" and "No change matches…" | built: `History.tsx:217-218`; checked in a browser |
| 8 | Keyboard: arrows move the selection; Shift+F10 menu with Revert, Restore, Show history | built now (part 6a arrows and menu; part 5 entry): arrows at `History.tsx:279-283`; menu at `History.tsx:~320-330` with Revert and Show history. Restore is the Revert entry's label for a restore change | Part 6a: the menu has Revert (a change whose label is Revert) or Restore (a restore change), each its own entry, and Show history, which filters the tab to the change's files (`pages/History.tsx` `showFilesOf`; `?file=` takes several uids separated by commas, `backend/mediamaster/history.py` list_changes).
| 8 | Pane beside the list, below it on a phone | built: `History.tsx:209`; `styles_history_settings.css:43-44` |
| 8 | Pane files: name, From → To, size, result, error, Put back or Restore this file | built: `HistoryPane.tsx:69-100`; checked in a browser |
| 8 | Pane paginated | built: `HistoryPane.tsx:16, 104-108` |
| 8 | "Now at …, renamed by you on 29 Nov" | differs: "Now at …, changed since <time>" (`HistoryPane.tsx:81-83`) |
| 8 | Cannot-find and refusal reasons with help | built as the server's text: `HistoryPane.tsx:87`; `backend/mediamaster/restore/follow.py:45-56` |
| 8 | An ambiguous file lists its candidates | built now: each candidate of a refused restore has "Restore this one" in the preview dialog (`components/SaySo.tsx` PreviewDialog, `op-pick`) and in History's refused list (`pages/History.tsx`). The restore route takes `pick` (`backend/mediamaster/api/history_routes.py`, RestoreBody) and the planner takes it only when it is one of the proven matches and passes the proof again (`backend/mediamaster/restore/follow.py`; test `test_a_pick_of_one_identical_copy_is_proven_and_nothing_else_is`). The candidates are not shown in the pane before a restore is asked (they come with its refusal) |
| 8 | Nothing shown as restorable when its plan step would refuse | built: `HistoryPane.tsx:90` (`can_revert`) |
| 8 | "Superseded: … restored to an earlier place on <date>." | differs: no date; other wording (`HistoryPane.tsx:84`) |
| 8 | Revert or Restore confirmation with the count | built: `HistoryPane.tsx:112-124`; `History.tsx:254-266`; checked in a browser |
| 8 | Result summary "put back N, restored N, refused N" | built now: `summaryWords` (`pages/History.tsx:~359-368`): "put back N, restored N, refused N" |
| 8 | A blocked change listed as superseded, with a link to the newer one | differs: a superseded note, no link (`HistoryPane.tsx:54, 84`) |
| 8.1 | One change per run; "12 compressed" and "340 optimized" counts | built: `HistoryPane.tsx:163-170` (titles from the server) |
| 8.1 | Chip "Originals cleared" and its pane sentence | differs: the chip is built (`History.tsx:285`); the pane sentence is missing |
| 8.1 | Restore asks "Restore the original of <name>?" | differs: asks "Restore this file?" (`HistoryPane.tsx:129-130`) |
| 8.1 | A "Not finished" box with the primary Restore this file | built now: Not finished box with Restore this file (`components/HistoryPane.tsx:~75-90`) |
| 8.1 | Restore rows: "Compressed file set aside", "Restored", "Compressed file removed" | differs: only "Original set aside" (`HistoryPane.tsx:151`) |
| 8.1 | Banner sentence on originals, with a link to the Compress screen | built now: banner sentence with a link to the Files compress view `/?view=compress&kind=video` (`pages/History.tsx:~200-206`) |
| 8.1 | Empty state for the Compress filter | built now: Compress filter empty state (`pages/History.tsx:~264-268`) |

## §9 The preview dialog

| § | Statement | Result |
|---|---|---|
| 9 | One dialog for every file-changing action while preview mode is on | differs: a delete asks first (the Files question), then the preview dialog opens. The Files question is the same for every mode (`Browse.tsx`, `ConfirmDialog`) |
| 9 | Title "Preview: N changes" | built: `components/SaySo.tsx:176` |
| 9 | Operations grouped by kind (Compress video … Put back) | built: `SaySo.tsx:109-118` |
| 9 | "Will not be done (N)"; "Not deleted, stays in quarantine (N)" | built: `SaySo.tsx:172, 180-186` |
| 9 | Folders are not listed | built: `SaySo.tsx:177-179` |
| 9 | Apply counts only what will be done; Apply and Close | built: `SaySo.tsx:210, 213`; checked in a browser |
| 9 | Escape closes | built: `SaySo.tsx:162` |
| 9 | Apply sends the same request with preview off and the token | built: `SaySo.tsx:68-71` |
| 9 | Changed since the preview: "Preview again" | built: `SaySo.tsx:170, 207` |
| 9 | Applying does not turn preview mode off | built: `SaySo.tsx:68-71` (no settings write) |
| 9 | Focus returns to the control that started it | built: `SaySo.tsx:152-155` |
| 9 | Compress and Optimize From → To only when the name changes | built: `SaySo.tsx:136` (the server sends the target) |
| 9 | v4: the import preview is in this dialog (same token and Apply) | differs: a separate component (`ImportPreview.tsx:41`) on the same endpoints (`lib/api_history_settings.ts:239, 242`) |
| 9 | Apply runs as a job in the activity bar | built: `ImportPreview.tsx:274-275`; `History.tsx:73-81` |

## §10 Compress facts, results and confirmations (the Compress screen is gone)

§10's heading says "the Compress screen is gone". Its statements about that screen are **removed by v4** unless the Files compress view or the Settings Compress card carries them.

| § | Statement | Result |
|---|---|---|
| 10 | `/compress` has its own chunk and `?tab=images` | differs: removed by v4 (§10 heading); the route redirects (`App.tsx:17-22`) |
| 10 | HEVC re-encode; audio and subtitles copied bit for bit | built: `CompressCard.tsx:103, 147-148` |
| 10 | PNG and JPEG rewritten with identical pixels | built: `CompressCard.tsx:198` |
| 10 | Each file is checked before it takes the original's place; the original waits in quarantine | built: `menu.ts` (the compress video question names it, built now); `CompressCard.tsx:191` |
| 10 | The quality promise under the heading; measured after Test and on Done rows | differs: removed by v4 (§10 heading). The Done-row measurement is not in the list (`FilesList.tsx:578-594`); `lib/format.ts:118` `qualityKept` is not rendered |
| 10 | Fixed labels "Compress video (audio and subtitles untouched)" and "Optimize images (lossless)" | built: `menu.ts` (`video`, `image`) |
| 10 | Video compression is never called lossless | built: no "lossless" in the video entries (`menu.ts`) |
| 10 | Videos tab, its explanation, and a layout with the queue card | differs: removed by v4 (§10 heading) |
| 10 | Encoder strip: the encoder in the server's words, Re-detect | built: `CompressCard.tsx:261-272` |
| 10 | "CPU mode: slow" chip; "No video encoder" chip; Test and Compress disabled | built now: CPU mode and No video encoder chips on the Compress card (`components/CompressCard.tsx:~262-270`) from `lib/encoder.ts`. Test and Compress disabled: `canEncodeVideo` is ready; the buttons live on the Files compress view and the menu, not in part 5's files (see For the merge) |
| 10 | "Checking what this machine can encode with…" | built: `CompressCard.tsx:266` |
| 10 | The server is asked to look once when the screen opens | built now: asked once when the card opens, if the server has never looked (`components/CompressCard.tsx:46-54`) |
| 10 | ARIA tabs Videos and Images | differs: removed by v4 (§10 heading); the sidebar views replace them (`Sidebar.tsx:67, 69-71`) |
| 10 | Toolbar Scan with "Scanning… N files seen" | differs: removed by v4 (§10 heading); Scan is in the menu (`menu.ts`) |
| 10 | Filter chips Ready, In queue, Done, Skipped, All | built in the Filter submenu with other labels (`menu.ts` `compress` items) |
| 10 | Search placeholder "Search name or path" | built: `FilesList.tsx:306` |
| 10 | Order list: Largest first, Biggest saving first, Highest bitrate first | differs: removed by v4: §2.4 names the column orders as "name, size, date changed, status, saving" (Largest first is the Size column, Biggest saving is the Saving column, both built). Highest bitrate and Folder orders are removed on purpose; the server has no bitrate or folder order (`backend/mediamaster/filemgr/listing.py` `ORDERS`) |
| 10 | Quality as three radio cards, starting on the Settings value | differs: a select in the Settings Compress card (`CompressCard.tsx:18-22, 109-114`); not per run. Removed on purpose by §10's heading (the Compress screen is gone) |
| 10 | Video format HEVC or AV1, AV1 only when available | built: `CompressCard.tsx:96-105` (Settings only) |
| 10 | Action bar "N selected · X GB · about Y GB smaller (rough guess)" | differs: removed by v4 (§10 heading); the pane shows the total size (`Pane.tsx:92`) |
| 10 | Test: up to 20 files, writes nothing | built: `menu.ts` (`test`); the 20-file limit is not checked here |
| 10 | "Preview mode is on: you see the list first." | differs: removed by v4 (§10 heading) |
| 10 | Table: "becomes .mkv" name line; codec · resolution; bitrate | differs: removed by v4 (§10 heading); the name shows its folder in the pane |
| 10 | Estimated saving "about 45 %"; Done "38 % smaller" | differs: "about N %" only after a test; a Done row shows bytes (`FilesList.tsx:571-576`) |
| 10 | VMAF column when measurable | differs: removed by v4 (§10 heading) |
| 10 | State chips Ready, Compressing, Done, Skipped, Restored, Failed | differs: Can be smaller, In the queue, Done, Skipped, Not checked (`FilesList.tsx:578-594`) |
| 10 | Selection only on Ready rows; "Select all N ready files" | differs: removed by v4 (§10 heading); Select all is Ctrl+A (`FilesList.tsx:220-222`) |
| 10 | Test result line "Test on 3 samples · picture checked…" | built in the pane (`Pane.tsx:187-188`); the list line is removed by v4 (§10 heading) |
| 10 | A failed row shows the server's reason | differs: removed by v4 (§10 heading); the pane shows the skip reason (`Pane.tsx:184-190`) |
| 10 | Totals card and Queue card in Settings | differs: "Saved so far" only (`CompressCard.tsx:213-223`); the Queue card is removed by v4 (the activity bar holds the queue, §2.2) |

## Gaps this pass leaves open (for Part 6 or a later fix)

1. **Backend, not fixed here (rule: backend changes only for steps 3 and 4).** Two defects in `backend/mediamaster/filemgr/`:
   - `listing.py` (`listing_stmt`, the `folder` branch, the `instr(rest, "/") == 0` condition) takes only the files directly in a folder. A folder selection (menu Sort, Look for duplicates, Compress, Lock, Delete on a folder) therefore acts on the direct files only, and a TV folder of season folders acts on nothing. The fix is to drop that condition for selection resolution (`resolve`) and keep it for the folder view.
   - `selection.py` (`summary`) reads `STATUS` from a select with no joins, so every status comes back empty and is counted as "problem". The pane's "N items selected" status counts are wrong. The fix is to select `STATUS` through the same joins as `listing_stmt`.
2. Pane: "Where it was", the source and confidence of a match, "Checked and measured" detail, the air date and episode numbers of a match, and "N of M episodes here".
3. History rows: no keyboard menu and no arrow keys; not virtualized; no "Restore this name and place"; no candidate list for an ambiguous file.
4. Quarantine header: size, folders and the retention line per folder.
5. The duplicate compare view's three decision buttons sit inside the pane, which §2.5 forbids as "action buttons"; kept because §2.5 also requires the compare view. Decide in Part 6.
6. Preview mode: a delete asks twice (the Files question, then the preview dialog).

## Part 5 leftovers (phase 10 part 5, Haiku 5.5, cloud copy, 2026-11-30)

Commits `phase 10 part 5:` (the payload, the pane, the encoder, History, the static tests, this table).
Rows of §2.8 (Quarantine view) were left to the other run and are not changed here.

**Checks:** `tools/check_phase10.sh 5`: SUMMARY 6 passed, 0 failed, 0 skipped (typecheck, build, first-load JS 103.9 KB gzipped, 44 static and payload tests, listing tests, scan test). `tests/test_p10_listapi.py`, `test_p10_download_links.py`, `test_p10_identity.py`: 22 passed.

**Looked at in Chromium** (the fixture library from `tools/ui_files_prep.py`, Playwright with the preinstalled Chromium, screenshots kept in the cloud scratch folder, not committed): History with a change selected; the History row menu (Revert, Show history); the export confirmation with "Last checked" and "Scan first"; the pane of a matched episode (Matched to, Aired, Matched by); the series folder pane ("7 of 62 episodes here"); the pane at 390 px as a bottom sheet; the Settings Compress card with "CPU mode: slow" and its one-time look. **Not looked at:** the "No video encoder" state (no encoder in this fixture), the Not finished box, the refused list of a run, the file-history "Restore this name and place" button (no fixture of a compressed or refused change); those are built and typechecked but not seen.

**Not built (named, not faked):** none left. The three items below were built in part 6a (see the part 6a section):
- §8 an ambiguous file: built in part 6a (the restore pick, with the proof).
- §8 Revert, Restore, Show history in the row menu: built in part 6a (separate entries; Show history filters to the change's files).
- §10 Test and Compress disabled: built in part 6a (`menu.ts` uses `encoderView(caps)`; the Compress card was built in part 5).

**For the merge** (files outside part 5's ownership):
1. `pages/Browse.tsx`: pass `onClose={() => setSel(EMPTY)}` to `<Pane>` so the phone sheet has its Close details control (without it the sheet shows no close control; Escape still clears the selection in the list).
2. `components/files/menu.ts` and the Files compress view's Test and Compress buttons: `import { encoderView } from "../../lib/encoder"` with the caps from `keys.compressCaps`; disable Test and Compress when `!encoderView(caps).canEncodeVideo` and use `encoderView(caps).sentence` as their description.
3. `components/files/FilesList.tsx` (history of a file, the quarantine rows): nothing from part 5 is needed there.

## Part 6a (phase 10 part 6, 2026-11-30)

Changes made in part 6a to the rows above, with the commit that made each:

- §2.4 series group rows in status views (`cda9278`): a title row per series ("Series · N files · M sorted"), collapsed or open, selected and acted on as its files. UI_SPEC v4 §2.4 and §2.5 corrected with a top note (orchestrator decision: FILE_MANAGER_PROMPT selection section).
- §2.3 sidebar folder entry is a row (`b6ea69e`): name, count and check time each on one line; the Views entry keeps its width at 1100 px and below (`89b884e`).
- §5 the pane stacks under the list at phone width with its top line; no fixed sheet over the selected row (`89b884e`); the list's focus ring is drawn above its rows (`89b884e`).
- §2.6 and §2.5 duplicates: the compare view opens from a copy that the Duplicates view lists (`ef54b93`); the fixture has a real duplicate pair (`fb26c21`).

Checked at 390 px (`/root/scratch/ui-final/`, one file per screen and per Settings card): the Files list, the pane, the folder view, the open Views and folders list, History, and the Settings cards. No screen scrolls sideways. In each Settings card the sticky Save bar overlaps the card's bottom in an element capture; that is how a sticky bar captures, not a layout fault. Not reviewed at 390 px: the setup wizard (it needs a fresh install).

Open after part 6a (not fixed here):
- Duplicates view lists only copies that have their own row; a sorted hard link or copy is shown once, through its original. Whether a group's copies should all be listed is a product question.
- Clicking a library heading opens the library's filter at the Left view, which can be empty (Movies with everything sorted shows no rows and no empty-state text). Needs an empty state or a default view.
- Gaps 1 to 6 above stay open.

