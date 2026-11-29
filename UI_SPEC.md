# mediaMaster UI spec v3

Replaces SPEC.md section 11. Written 2026-11-28; v2 (2026-11-29, Phase 8) adds the History screen, the header preview mode switch and the shared preview dialog (§1, §2, §4, §8, §9). v3 (2026-11-29, Phase 9) adds the Compress screen (§10), the Settings › Compress card (§4) and the compress entries in History and the preview dialog (§1, §8, §9).

Source: the design canvas "mediaMaster UI" (https://claude.ai/artifact/CwREQ74FKJdUXknUPf5yG1), artboards Main and Settings. When `design/Main.dc.html` and `design/Settings.dc.html` are present in the project, treat them as reference markup: match their structure, spacing, colors and wording. The titles and drawn thumbnails in them are stand-ins for real data.

## 1. Screens

Four screens: **Browse** (`/`), **Compress** (`/compress`, §10), **History** (`/history`) and **Settings** (`/settings`). Login and the first-run wizard stay; the wizard reuses the Folders, Sources and API keys cards from Settings.

The earlier five destinations collapse into Browse, History and Settings. Sorted and Duplicates become status views in the Browse sidebar. Activity becomes the History screen (§8); `/activity` redirects to `/history`. Every header has the links Files · Compress · History · Settings, with the current screen marked (Browse leaves out Files; its sidebar also has History and Compress buttons).

## 2. Browse screen

A file-manager layout: header on top, then three columns (sidebar, file list, preview pane) that stack on narrow screens.

**Header**

- App name.
- Progress sentence with a bar: "N of M sorted · X left to sort · Y need you". Live over SSE.
- Search box (file name and matched title).
- A labelled switch "Preview mode" (On / Off), on Browse, History and Settings. Flipping it saves `dry_run` at once (no Save button) and every open tab follows over SSE. While it is on, the pill "Preview mode: nothing moves until you say so" shows beside it. Turning it off asks inline: "Turn off preview mode? Sorting and deletions will change files on disk." (Turn off / Keep it on). Turning it on needs no question.
- Links to Compress, History and Settings.

**Sidebar**

- Status views with live counts: All files, Left to sort (Ready + Waiting), Needs you, Sorted, Duplicates, Problems. Default view: Left to sort.
- Folders with live counts: New files (only when configured), Movies, TV, Anime.
- Buttons to History, Compress and Settings.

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

## 5. Rules for every screen

- Lists are virtualized and paginated on the server.
- Plain words over jargon; technical terms get a one-line explanation in place.
- Destructive actions state what will happen and to how many files.
- Empty states say what to do next.
- Columns stack at phone width.
- Every control is a real button, link or input with a label. Text contrast at least 4.5:1. Touch targets at least 44 px.
- Buttons and their text are inline: a label is one line, centred in its button with its icon on that line; controls that share a row share its top and height; nothing wraps, clips or overflows from 390 px up (where a label cannot fit, the row stacks or the label is the shorter one, never two lines).
- Borders are complete: every bordered thing (button, input, card, table, row, tab, chip, dialog, selected and focused state) is closed on all four sides at every corner, with no side cut by a parent's overflow, no square corner over a rounded one, no doubled or missing line where two meet, and focus rings visible on all four sides.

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

- Each row: title in plain words ("Sorted 12 files into TV"), when (relative, exact time on hover), trigger (You / Automatic / Nightly), counts, status chip (word plus color: Done, Partly done, Failed, Reverted, Too old to revert, Deleted permanently, and v3: Originals cleared), and a Revert or Restore button while the change can be reverted.
- Filters: kind (v3: also "Compress"; the choice is in the URL, `/history?kind=compress`), "Can be reverted", search by file name or path.
- Empty state: "Nothing has changed yet. Sorted files and removed duplicates will show up here." With filters: "No change matches these filters."
- Keyboard: Tab reaches the rows, arrows move the selection.

**Expanding a change** (the pane beside the list; below it on a phone) lists its files: name, From → To (long paths cut in the middle, full path in a tooltip), size, result, error, and "Put this file back" / "Restore this file" while that file can be reverted. Paginated.

**Revert / Restore**: first a confirmation that says what will happen and to how many files (§5); then, in preview mode, the preview dialog (§9); otherwise, and after applying, a result summary: put back N, restored N, refused N with each reason. A change blocked by a newer one shows the newer change's title and offers "Revert both, newest first".

**Compress changes (v3)**

- One change per run: "Compressed 12 videos, saved 4.1 GB" or "Optimized 340 images, saved 120 MB", counts "12 compressed" (an image run: "340 optimized"; images are optimized, never "compressed"), button "Restore" while any original is still in quarantine. While the run is in progress its title is the working title ("Compressing videos") and its counts say what is done so far. They take none of the last-N positions; they can be restored until their originals are purged.
- Status chip "Originals cleared" (Waiting colors) once the originals have left quarantine; the pane then says "Originals cleared: the originals were deleted from quarantine, so this can't be restored."
- The file list shows one row per file: "Compressed" (an image: "Optimized"), From = the original's path, To = the new name when it changed (a container change to .mkv), size before → after, and "Restore this file". Restore asks first: "Restore the original of <name>? The compressed file is removed and the original comes back from quarantine." Restoring the whole change asks the same for N files.
- A file that was not finished while its original waits in quarantine (a swap or a Restore that stopped halfway: the original's row is done, the new file's row is not): "Not finished", result "Original in quarantine", a Needs-you box "This file was not finished, and its original is not lost: it is whole in quarantine. Restore this file moves it back to where it was.", the server's words after "What happened:", and a primary "Restore this file", which asks "Restore the original of <name>? It moves back from quarantine to where it was. Nothing is overwritten."
- A Restore change lists, per file, "Compressed file set aside", "Restored" and "Compressed file removed": the compressed file is moved aside into quarantine first and removed only once the original is back.
- The banner's count ("In quarantine: N files, X") is of removed duplicates only, so one sentence follows it: "Originals of compressed videos and optimized images are not in this count: they are counted on the Compress screen (N originals, X now)." with "Compress screen" a link to `/compress`.
- Empty state with the Compress filter: "Nothing has been compressed yet. Compressed videos and optimized images will show up here."

## 9. The preview dialog (v2)

One dialog for every action that changes files (Sort this file, Sort all, removing approved duplicates, Undo, Revert, Restore, quarantine cleanup, and v3: Compress, Optimize, Purge now, restoring a compressed file) while preview mode is on.

- Title "Preview: N changes". It lists the exact operations grouped by kind (v3: Compress video, Optimize image, Remove the compressed file; then Move, Copy, Link, Quarantine, Delete permanently, Restore, Put back) and the operations that will not be done with their reasons (heading "Will not be done (N)"; for Purge now "Not deleted, stays in quarantine (N)"). "Apply these N changes" counts only what will be done. Folders are not listed. A Compress or Optimize row shows From → To only when the name changes.
- Buttons "Apply these N changes" and "Close". Escape closes. Apply is the explicit say-so: the same request with `preview=false` and the preview's token. If something changed since the preview, the server refuses and the dialog offers "Preview again". Applying does not turn preview mode off.
- v3: when the dialog closes, focus goes back to the control that started the action.

## 10. Compress screen (v3)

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
