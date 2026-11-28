# mediaMaster UI spec v1

Replaces SPEC.md section 11. Written 2026-11-28.

Source: the design canvas "mediaMaster UI" (https://claude.ai/artifact/CwREQ74FKJdUXknUPf5yG1), artboards Main and Settings. When `design/Main.dc.html` and `design/Settings.dc.html` are present in the project, treat them as reference markup: match their structure, spacing, colors and wording. The titles and drawn thumbnails in them are stand-ins for real data.

## 1. Screens

Two screens: **Browse** (`/`) and **Settings** (`/settings`). Login and the first-run wizard stay; the wizard reuses the Folders, Sources and API keys cards from Settings.

The earlier five destinations collapse into these two. Sorted and Duplicates become status views in the Browse sidebar. Activity becomes a card in Settings.

## 2. Browse screen

A file-manager layout: header on top, then three columns (sidebar, file list, preview pane) that stack on narrow screens.

**Header**

- App name.
- Progress sentence with a bar: "N of M sorted · X left to sort · Y need you". Live over SSE.
- Search box (file name and matched title).
- A pill "Preview mode: nothing moves until you say so" while dry-run is on.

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
- **More cards in the same style**, not drawn in the design: Naming, Rules, Advanced (preview mode, deletions allowed, anime layout), Activity (journal with Undo), About (source credits).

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
