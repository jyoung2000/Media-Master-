# Phase 10: UI losses found by the earlier browser checklists (hand-over to the fix pass)

Written by Phase 10 part 6b (Haiku 5.5, cloud copy, 2026-11-30). The three earlier browser checklists were rewritten to the new navigation (UI_SPEC v4). Every item keeps what it proves. An item that still FAILS does so because the new screen really lacks what it proves, or because the screen does not yet do what it should (a defect), or because UI_SPEC v4 is silent and the difference needs a decision. Nothing was weakened to pass. `tools/check_phase10.sh 6b` passes only when every failing item id below is recorded here.

Each entry: the item id, what it proves, what the screen does now, and where UI_SPEC v4 says it should be (or that v4 is silent). The fix pass owns `frontend/` and `backend/`; the checklists are not to be relaxed to match the screens.

## Failing item ids (all three checklists)

Phase 6 (`tools/ui_acceptance.cjs`, `tools/check_phase6.sh`, last run in part 6 at 38be915 or later: 62 passed, 0 failed, 2 deferred): fixed, all with commits: `2.12` group rows (`cda9278`, UI_SPEC v4 §2.4/§2.5 corrected); `2.21` duplicates (`ef54b93` harness picks a member the view lists; `fb26c21` fixture makes a real duplicate pair in a library root, waits out the stability window); `2.14` (`83d76da`); `5.7` sidebar folder entry is a row (`b6ea69e`), Views entry keeps its width (`89b884e`); `5.8` (`b6ea69e`, `225333a`, `38be915`); `5.9` pane stacks under the list with its line (`89b884e`); `5.10` focus ring drawn above the list rows (`89b884e`). Earlier: `2.2` `2.5` `2.11` `2.13` `2.16` `2.17` `2.19` `3.3` `5.3` `5.4` `5.8` `2.17` `5.8` per their commits in the part 6 notes.

Phase 8 (`tools/ui_history.cjs`): fixed. 30 of 30 (20 browser items, all pass). `8.10` and `8.11`: `c4f73be` (revert job marks its items). `8.15`: `fb9eb7b`. `8.18`: `a5ea9af` (pane is a divider; selected ring inside the row).

Phase 9 (`tools/ui_compress.cjs`, 22 of 30): `9.3` `9.4` `9.6` `9.7` `9.8` `9.9` `9.10` `9.11` `9.12` `9.13` `9.15` `9.16` `9.17` `9.19` `9.23` `9.24` `9.25` `9.26` `9.27` `9.28` `9.29` `9.30`

## Frontend defects seen while checking (not checklist items)

- The menu reads "Sort the ready ready files" when no ready rows are selected (Phase 8 run).
- Ctrl+A selections drop the row status that the menu needs (Phase 8 run).


## Phase 8 browser checklist: where the History screen lost what an item proves (part 6b)

- 8.15 (keyboard part): item proves History rows are keyboard reachable: Tab reaches each row, arrows move the selection, and Shift+F10 opens a menu with Revert, Restore and Show history (UI_SPEC v4 §8, Keyboard). Now: rows are buttons (`.hs-row-main`), Tab reaches them, ArrowDown leaves the selection on row 0 (`arrow down: row 0 → 0`). No row menu: `pages/History.tsx`, `components/HistoryPane.tsx` and `components/HistoryCards.tsx` use no ContextMenu, so Shift+F10 opens nothing on a History row. Per-file "Show history of this file" exists only as a button in the pane. Should be: UI_SPEC v4 §8 Keyboard bullet and §2.6 ("a History row" in the menu's list of openers; plan §9.4 "For a History row").


## Phase 6 browser checklist (tools/ui_acceptance.cjs): where the Files screen lost what an item proves (part 6b)

Final run: `tools/check_phase6.sh` SUMMARY 46 passed, 16 failed, 2 deferred (UI: 26 of 42 pass, 16 fail). Items 2.2 to 5.10 below are the failing UI items.

## Real losses (the screen lacks what the item proves; UI_SPEC v4 says it should be there)

- 2.13 virtualized and paginated (1,000-episode search). Proves: the list shows a few rows, not 1,000. Now: the page holds every loaded row (100 in the DOM for the search, up to 350 after scrolling), so the windowing does not cut them (cause not yet found; probably the scroll box has no height limit). v4 §2.4: "Virtualized (rows 56 px)".
- 2.16 player area with four stills. Proves: the pane shows a 16:9 player and four stills. Now: the pane has the poster and play button (16:9 ok), no stills; stills exist only in the Watch dialog after a failed load. v4 §2.5: the pane shows the four stills when the format cannot play.
- 2.19 facts. Proves: "Matched by" (source and confidence) is a fact in the pane. Now: no "Matched by" fact. v4 §2.5 lists "matched by source and confidence".
- 5.3 destructive action states how many files. Proves: the sort confirmation says how many files. Now: "Sort the ready files? … Each ready file moves to its place in your library." and no number (the dialog stays on "Counting…" then "Working…"); the count is only in the menu label. v4 §2.6 and v3 §5 (kept): the question states the count.
- 5.4 empty state. Proves: a search with no match says "No file matches these filters." with Clear filters. Now: the search with no match shows "Nothing scanned yet. Scan looks through your Movies, TV and Anime folders." (wrong state text). v4 §2.4 (filter with no match) and §2.9.

## Not losses, but not yet proven

- 2.21 (duplicate part): "Compare the copies" needs a duplicate group. The fixture's second copy is not grouped (`POST /duplicates/scan` finds 0 groups; the bytes differ), so the compare view never shows. Fixture gap, not a screen loss. Fix: give the fixture a real duplicate (same bytes) or add the groups in setup.
- 3.3 (stills on open): the fixture plays in the browser, so Watch makes no stills and the item cannot pass with it. Not a loss; needs a file that cannot play.

## Differences from v4 to decide (v4 is silent, or differs from the old checklist)

- 2.2 "N of M sorted · X left to sort · Y need you" and a whole-library bar: gone; the activity bar shows a bar only while a job runs (v4 §2.2). The three counts are in the sidebar.
- 2.5 default view: the Files screen opens on All files (`view || "all"` in components/files/model.ts). The old checklist expects Left to sort. v4 names no default.
- 2.11 folder rows: show "N files", not "sorted / total"; no breadcrumb (the list title only). v4 §2.3 gives a folder's file count and size.
- 2.12 status views: no collapsible title row for a series ("Series · N files · M sorted"); a series is a folder row that opens. v4 §2.4 has no group rows.
- 2.17 TV line in the pane: "S01E01" and the title on separate lines, not "Season N · Episode N" (v4 §2.7 says "Season N", "Episode N"). Movie line not checked separately.

## Observed defects (for the frontend, not checklist items)

- The menu label "Sort the N ready files" counts only the rows loaded so far (it read 50, 100 and 250 while about 300 were ready); v4 §2.6 wants the N of the view.
- Layout (§5.7 to §5.10, `tools/ui_polish.cjs`, unchanged): 84 wrap or inline findings (e.g. sidebar folder labels wrap to two lines: "lib/TV 0 · 0 B Checked 2 min"); the confirm dialog's two buttons differ in height (44 and 40 px); a pane and sidebar with no line between them at 390 px; focus rings not visible on the sidebar's "All files", the list rows and one input. Sweep states "Sort all question" and "preview dialog" at 800 px time out waiting for a dialog (not yet checked by hand).


## Part 6b: losses (check 9 item 22, tools/ui_compress.cjs), still failing

Each item keeps its original proof. A "loss" is a proof the new screens do not provide (UI_SPEC v4 or v3 kept text names it). Defects are listed after, for the frontend/backend run.

- 9.3 Never scanned: says what Scan does and offers Scan. Files "All files" empty state has the sentence "Nothing scanned yet…" but no Scan button, and its wording lacks "lists what can be made smaller". The videos view says "Nothing to make smaller here" with no Scan. Should be: UI_SPEC v4 §2.9 (Scan button in the empty state).
- 9.4 and 9.17 "becomes .mkv" on a container change (whole, not cut, at 1280/800/390). The Files row shows no such line (only the preview shows "to …mkv"). Should be: UI_SPEC v3 §10 (kept): the row's "becomes .mkv" line; v4 §2.4 lists no such column.
- 9.6 Tab keys: arrows and Home/End move between Videos and Images. Now two sidebar links with no arrow keys. Should be: UI_SPEC v4 §2.3 (views are links); no key rule written, so decide whether the views need arrow keys. The list keys (arrows, Space, Shift, Ctrl+A) pass in the same item.
- 9.7, 9.29, 9.30 Test and picture-check lines: the Test result ("about N %", fps), "Test on N samples · picture checked: SSIM …", "Every frame kept · picture checked: SSIM …" on Done rows, and the thresholds legend. Files shows "Can be smaller" and no "Checked and measured" line; the History file rows show no quality line. Should be: UI_SPEC v4 §2.5 ("Checked and measured" with SSIM, PSNR, frames kept, the reason for a refusal) and v3 §10 (kept). Defect behind it: see D3.
- 9.8 The question's facts: "re-encoded to HEVC (quality: Transparent) and checked", "moves to quarantine for 7 days", "1 of them becomes a .mkv file". The Files question says only "Each video is compared with its original… The original waits in quarantine". Should be: UI_SPEC v3 §10 (kept), the Compress question.
- 9.9 Totals: the link "See these changes in History" (→ /history?kind=compress). Settings › Compress has no link to History. The wording (saved so far, purge would free, not cleared while preview mode is on) is there. Should be: UI_SPEC v3 §10 (kept, the Totals card's link); v4 §4 does not mention it.
- 9.11 Pictures to optimize: a question before Optimize images (lossless), with "identical pixels… checked" and "quarantine for 7 days". Optimize goes straight to the preview. The view's title is "To make smaller", not the label. No screen starts a picture scan (D9), so the view is empty unless one ran. Should be: UI_SPEC v4 §2.3 (Pictures to optimize), §2.6 (menu), v3 §10 (kept).
- 9.12 History, picture run: the file row reads "Removed to quarantine", not "Optimized", and the change has no "1 optimized" count. Should be: UI_SPEC v3 §8.1 (kept): "Optimized" file rows and "N optimized" change titles.
- 9.19 History banner: no sentence that compressed originals are counted apart, and no link to where they are counted. The banner shows "Nothing is in quarantine." Should be: UI_SPEC v3 §8.1 (kept, its link pointed at the Compress screen; now Files › To make smaller or Settings › Compress). v4 §8 banner omits it.
- 9.23 Quality per run: the item expects the question to name the quality and the job to keep the preview's quality when Settings change between preview and Apply. Files has no per-run quality (only Settings › Quality). Changing the Settings default between preview and Apply makes the server refuse Apply as stale; the preview's quality is not sent. Should be: UI_SPEC v4 §4 (the starting Quality choice) and §8/§9 (stale preview refused, "Preview again"). Decide whether a stale refusal is wanted here.
- 9.25 History, half-finished file: "Not finished · Original in quarantine", "This file was not finished, and its original is not lost…". History shows "Removed to quarantine" for that file (the mocked state is not displayed). The "Restore this file" question appears and matches. Should be: UI_SPEC v3 §8.1 (kept).
- 9.26 Files row for a failed job with its original in quarantine: "Not done", "Original is safe in quarantine", and a Restore that returns the original. Files shows no such state (states: can be smaller, queued, compressed, skipped), and the server refuses the Files "Restore original" for compressed files (D2). Should be: UI_SPEC v4 §2.5 and v3 §8.1 (kept), "Not finished" rows.

Items that fail because of defects, not losses: 9.10, 9.13, 9.24 (D1, D2), 9.7/9.29/9.30 (D3), 9.15 (D4), 9.16 (D5), 9.27 (D6, D9), 9.28 (D7, D9).

Defects seen (the frontend and backend run owns these; nothing fixed here):
- D1 Settings › Compress "Purge now" posts to `/purge?async=true` (frontend/src/components/CompressCard.tsx:239). The route is `/api/v1/compress/purge`; `/api/v1/purge` returns 404 and nothing happens (9.13, 9.24).
- D2 Files menu "Restore original" on a compressed file: the server answers "Will not be done: Restore original is the way back for this compressed file." (backend/mediamaster/restore/follow.py, SET_ASIDE at lines ~355 and ~372, for every compress row). The restore path for compressed files is not reached from Files (9.10, 9.26).
- D3 Files compress rows get `test` as a JSON string (backend/mediamaster/filemgr/listing.py:169 passes `c.test`, which is stored as JSON text), and frontend/src/components/files/FilesList.tsx and Pane.tsx read `test.saving_pct` and `test.words`, which the backend does not send. Result: no saving "about N %", no fps, no "Checked and measured". lib/format.ts `qualityKept` is exported and never rendered.
- D4 At 390 px the touch selection bar is `position: sticky` inside the list, about 78 px below the bottom edge of the screen (9.15).
- D5 At 1280 px, controls under 44 px: header links, sidebar rows and count, column buttons (32 px), the row menu button (40 px), the Jobs button (9.16).
- D6 Polish sweep (9.27): 23 findings on the first sweep, e.g. sidebar folder labels wrap to two lines ("lib/TV 1 · 2.11 MB Checked 2…").
- D7 The file list's focus ring (`div.list-rows`) is not visible on the top, left and right edges at 1280 px (9.28).
- D8 Observed once in the sidebar: a folder size shown as a negative number ("Movies -2584623 B") during a purge run. Not reproduced.
- D9 No screen starts a picture scan: the menu's "Check what can be made smaller" scans videos only (backend/mediamaster/api/filemgr_actions.py:387 calls scan with kind video), so "Pictures to optimize" stays empty from the UI. Part b sets up the picture scan through the API.


## Part 6 status of the Phase 6 items (phase 10 part 6, 2026-11-30)

All Phase 6 items of `tools/ui_acceptance.cjs` now pass (62 passed, 0 failed, 2 deferred in `tools/check_phase6.sh`, the two deferred are the native-only checks). What was wrong, and what changed:

- `2.12` (group rows): built as a UI_SPEC v4 change (FILE_MANAGER_PROMPT selection section, orchestrator decision). Status views group files under a collapsible title row; a group is selected and acted on as its files (`cda9278`).
- `2.21` (Duplicate actions): the scan was right by SPEC §8.2 (library roots only). The fixture's copies sat in the staging folder, and the one library copy was a hard link (same inode), so there was no duplicate pair to find. The fixture now makes a real pair in a library root (`fb26c21`). The item opens a copy that the Duplicates view lists (`ef54b93`): a sorted hard link or copy is shown once, through its original, so the group's other copies are not in the list. Open question for the product: whether those copies should be listed in Duplicates.
- `5.7` (labels one line): the sidebar folder entry is a row (name on one line, count and check time each on one line, `b6ea69e`); the Views entry 'Videos to make smaller' fits at 800 px because the sidebar keeps 240 px (`89b884e`).
- `5.8`: the folder-view state opens a folder by URL in All files (the sidebar's folder link opens Left, which Movies has none of), `225333a`, `38be915`. Clicking a library heading opens the library's filter, which at Left can be empty: noted, not an item.
- `5.9`: at phone width the pane is stacked under the list with its top line, not a fixed sheet over the selected row (`89b884e`).
- `5.10`: the list's focus ring is drawn above its rows (`89b884e`).
- `footprint`: the child-process count at idle waits up to 10 s for startup helpers to end (`fb26c21`, measure.sh).
