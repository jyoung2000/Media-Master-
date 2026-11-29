# mediaMaster UI spec v2

Replaces SPEC.md section 11. Written 2026-11-28; v2 (2026-11-29, Phase 8) adds the History screen, the header preview mode switch and the shared preview dialog (§1, §2, §4, §8, §9).

Source: the design canvas "mediaMaster UI" (https://claude.ai/artifact/CwREQ74FKJdUXknUPf5yG1), artboards Main and Settings. When `design/Main.dc.html` and `design/Settings.dc.html` are present in the project, treat them as reference markup: match their structure, spacing, colors and wording. The titles and drawn thumbnails in them are stand-ins for real data.

## 1. Screens

Three screens: **Browse** (`/`), **History** (`/history`) and **Settings** (`/settings`). Login and the first-run wizard stay; the wizard reuses the Folders, Sources and API keys cards from Settings.

The earlier five destinations collapse into these three. Sorted and Duplicates become status views in the Browse sidebar. Activity becomes the History screen (§8); `/activity` redirects to `/history`. Every header has links to History and Settings (Browse also has a History button in its sidebar).

## 2. Browse screen

A file-manager layout: header on top, then three columns (sidebar, file list, preview pane) that stack on narrow screens.

**Header**

- App name.
- Progress sentence with a bar: "N of M sorted · X left to sort · Y need you". Live over SSE.
- Search box (file name and matched title).
- A labelled switch "Preview mode" (On / Off), on Browse, History and Settings. Flipping it saves `dry_run` at once (no Save button) and every open tab follows over SSE. While it is on, the pill "Preview mode: nothing moves until you say so" shows beside it. Turning it off asks inline: "Turn off preview mode? Sorting and deletions will change files on disk." (Turn off / Keep it on). Turning it on needs no question.
- Links to History and Settings.

**Sidebar**

- Status views with live counts: All files, Left to sort (Ready + Waiting), Needs you, Sorted, Duplicates, Problems. Default view: Left to sort.
- Folders with live counts: New files (only when configured), Movies, TV, Anime.
- A button to Settings.

**File list**

- View title, file count, and a "Sort all N ready files" button when any file is Ready.
- Columns: thumbnail, name with one line under it, status, size.
- The line under the name: Ready → "Goes to <destination path>". Sorted → its path. Duplicate → "Second copy of <season and episode>". Anything else → the reason in plain words.
- Folder views browse like a file manager: breadcrumb, folders first (series, then seasons) each showing "sorted / total", then files.
- Status views group files under a collapsible title row ("Series name · 366 files · 340 sorted"), so a long series is one row until opened.
- Virtualized and paginated on the server.
- Selecting a row opens it in the preview pane. Keyboard: arrows move, Enter runs the primary action, `/` focuses search.

**Statuses** (word plus color, never color alone): Sorted, Ready, Waiting, Needs you, Duplicate, Problem. Internal states map as in the old section 11.2. A file in an open duplicate group shows Duplicate. Skipped shows as Problem with its reason.

**Preview pane** (the selected file; for a group row, its first file plus the group's counts)

- Player area (16:9) with a poster frame and play button, then four stills: start, 25%, 50%, 75%.
- Status chip, matched title, and "Season · Episode · Title" or "Movie".
- A note box when something needs explaining: an absolute number converted to a season, a file found in the wrong folder, why it waits, why it failed.
- Facts: quality, length, size, audio languages, subtitle languages, matched by (source and confidence).
- "Where it is now" and, for Ready, "Where it will go".
- Actions by status:
  - Ready: Sort this file, Change match.
  - Sorted: Undo (while the file is unchanged), Change match.
  - Needs you: pick from up to five candidates or search for a title, or Leave it here. The answer applies to the whole series group and is remembered (SPEC 4.8).
  - Duplicate: Compare the two copies. Side-by-side specs, keeper preselected, approve or keep both. The rules of SPEC 8.4 and 8.5 are unchanged.
  - Problem: Try again.

## 3. Thumbnails and preview

- Every video row shows a real frame from its file. A file that cannot be read shows "No preview".
- Poster: one frame at 10% of the runtime, 320 px wide, made the first time a row is shown by a single low-priority ffmpeg worker, cached under `/config/thumbs`.
- Stills: four frames, made only when the file is opened in the preview pane.
- Cache cap 300 MB, least recently used evicted first. Never pre-generate for a whole library.
- Playback: stream the original file with HTTP Range. No transcoding. Show the play button only when the browser reports it can play the format; otherwise show the stills with "This format cannot play in the browser".
- API: `GET /files/{id}/thumb`, `GET /files/{id}/frames/{n}`, `GET /files/{id}/stream`.

## 4. Settings screen

One scrolling page of cards. "Back to files" in the header. "Save changes" at the bottom, with the status "No changes yet", "You have unsaved changes" or "All changes saved".

- **Folders:** Movies, TV, Anime, and "New files folder (optional)". Each has a help line, a path box and Browse (the folder browser of SPEC 4.9).
- **Sources:** one ordered list each for Movies, TV and Anime. Each row: position, name, a note ("Used first", "Backup" or "Switched off", then "No key needed", "Key entered" or "Needs a key, add it below"), move up, move down, On/Off switch. The first switched-on source is primary (SPEC 5.1).
- **API keys:** only sources that need one: TMDB, TVDB, OMDb, AniDB client name. Each has a "Not set" or "Entered" tag, a help line, a masked box with Show/Hide, and Test (calls `POST /sources/{id}/test` and reports the result in words).
- **More cards in the same style**, not drawn in the design: Naming, Rules, Advanced (preview mode, bound to the header switch; deletions allowed; anime layout; **Quarantine**: "Removed duplicates go to quarantine first, so you can restore them.", switching it off asks first: "Deletions will be permanent and can't be restored from History."; days to keep quarantined copies; "How many recent changes you can undo", 1 to 50, default 10), Activity (one line: "All changes are on the History page", with a link), About (source credits). The UI never says "trash"; the folder keeps its name `.mediamaster-trash`.

## 5. Rules for every screen

- Lists are virtualized and paginated on the server.
- Plain words over jargon; technical terms get a one-line explanation in place.
- Destructive actions state what will happen and to how many files.
- Empty states say what to do next.
- Columns stack at phone width.
- Every control is a real button, link or input with a label. Text contrast at least 4.5:1. Touch targets at least 44 px.

## 6. Visual tokens

- Font: Inter with system-ui fallback, 14 px base.
- Ground `#F6F7F9`, surface `#FFFFFF`, border `#DDE1E6`, text `#161A20`, muted text `#5A626E`, accent `#1F5FD1` with white text.
- Status chips (background / text): Sorted `#E3F3E8` / `#1B6337`; Ready `#E3EDFB` / `#17499C`; Waiting `#ECEEF1` / `#434A54`; Needs you `#FFEFD0` / `#734600`; Duplicate `#EFE6FA` / `#57279A`; Problem `#FCE5E2` / `#93190F`.
- Radius 8 to 10 px. Rows 56 px high. Thumbnails 72 × 40 px.

## 7. Changes this makes to SPEC.md (apply as version 0.5)

- Section 1: in "Does not", replace "play" with "transcode or act as a media player". Add to "Does": previews media (stills for every file, playback where the browser supports the format).
- Sections 3 and 3.1: the image ships ffmpeg as well as ffprobe (static build). Image size target becomes 400 MB. `/config` target becomes 800 MB, which includes the 300 MB thumbnail cache.
- Section 10: add the three endpoints from section 3 above.
- Section 11: replaced by this file. Keep the old 11.2 state mapping.
- Section 4.9 and wherever the UI names it: the optional staging folder is called "New files", not "Inbox".
- Section 14, UI acceptance: check against sections 2 to 5 of this file.
- Section 15: Phase 2 builds the Sources and API keys cards in this layout. Phase 3 rebuilds the Phase 0 shell into the Browse and Settings screens and adds thumbnails, stills and playback. Phase 5 puts duplicate review in the preview pane's compare view. Phase 6 adds its settings as cards.

## 8. History screen (v2)

`/history`: every change the app has made, newest first. The last N (Settings › Advanced, default 10) can be reverted: sorted files put back, removed duplicates restored from quarantine.

**Banner** above the list: "You can revert your last N changes. Removed duplicates wait in quarantine until then." with the quarantine's file count, total size and folder, when files leave quarantine, and "Clear old files from quarantine". With quarantine off it says removed duplicates are deleted permanently.

**List** (paginated on the server, virtualized, rows 76 px)

- Each row: title in plain words ("Sorted 12 files into TV"), when (relative, exact time on hover), trigger (You / Automatic / Nightly), counts, status chip (word plus color: Done, Partly done, Failed, Reverted, Too old to revert, Deleted permanently), and a Revert or Restore button while the change can be reverted.
- Filters: kind, "Can be reverted", search by file name or path.
- Empty state: "Nothing has changed yet. Sorted files and removed duplicates will show up here." With filters: "No change matches these filters."
- Keyboard: Tab reaches the rows, arrows move the selection.

**Expanding a change** (the pane beside the list; below it on a phone) lists its files: name, From → To (long paths cut in the middle, full path in a tooltip), size, result, error, and "Put this file back" / "Restore this file" while that file can be reverted. Paginated.

**Revert / Restore**: first a confirmation that says what will happen and to how many files (§5); then, in preview mode, the preview dialog (§9); otherwise, and after applying, a result summary: put back N, restored N, refused N with each reason. A change blocked by a newer one shows the newer change's title and offers "Revert both, newest first".

## 9. The preview dialog (v2)

One dialog for every action that changes files (Sort this file, Sort all, removing approved duplicates, Undo, Revert, Restore, quarantine cleanup) while preview mode is on.

- Title "Preview: N changes". It lists the exact operations grouped by kind (Move, Copy, Link, Quarantine, Delete permanently, Restore, Put back) and the operations that will not be done with their reasons. Folders are not listed.
- Buttons "Apply these N changes" and "Close". Escape closes. Apply is the explicit say-so: the same request with `preview=false` and the preview's token. If something changed since the preview, the server refuses and the dialog offers "Preview again". Applying does not turn preview mode off.

