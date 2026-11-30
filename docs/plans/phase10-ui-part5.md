# Phase 10, Part 5: the three screens (Files with its sub-header, activity bar and menu; the History tab; the Settings cards)

Run on: Haiku 5.5 (the 18:30Z model rule in `session-notes.md`; the phase table named Fable 5.2 for UI work, and the 18:30Z rule supersedes it, as plan §12 records). Commit messages start `phase 10 part 5:` and end with the attribution lines the run's own system reminder gives. Never push. Do not start Part 6.

This prompt is standalone. It builds the screens of `UI_SPEC.md` v4 (the design; read it in full before you write any component) on top of the back end of Parts 2, 3 and 4, which are built and committed. The decisions are in `docs/plans/phase10-plan.md` §9 (screens) and §2 (C2 to C9). Do not re-decide them; if one looks wrong, take the plan's choice and record the doubt under Open questions.

## Goal and done means

The app has three tabs: Files, History and Settings. Files is the whole working screen: a sub-header with live sizes, an activity bar with progress and Pause, Resume and Stop, the sidebar with the views and folders and Quarantine, the list with its order and selection, the pane, and the right-click menu where every action lives. The History tab shows changes that follow files, with Export backup and Import backup. Settings holds every setting in its cards. Done means: `npm run typecheck` and `npm run build` are clean; the first-load JavaScript is within 300 KB gzipped (measured the way Phase 9 measures it, `check_phase9.sh` item 20, about 104 KB today; no new bundle script is written); the static test `tests/test_p10_ui_static.py` passes; the old routes redirect as UI_SPEC v4 §1 says; the polish rule holds in the shared styles; and nothing polls.

## Read first

1. `session-notes.md`: "## State" (first three bullets), "## Build environment", and Decisions from 2026-11-29T17:35Z on.
2. `UI_SPEC.md` v4, in full. It is the design. Where a v3 section it kept conflicts with a v4 section, v4 wins.
3. `docs/plans/phase10-plan.md` §0, §2, §3.7 (events), §3.6 (`GET /activity`), §4 (`GET /sizes`), §8 (the API you call), §9.
4. The frontend as it is: `frontend/src/App.tsx` (routes, lazy pages); `frontend/src/components/PreviewSwitch.tsx` (`HeaderLinks`); `frontend/src/pages/Browse.tsx`, `History.tsx`, `Compress.tsx` (the Compress screen goes away: its parts move as the plan's §8.7 says), `Settings.tsx`; `frontend/src/components/PreviewPane.tsx`, `VirtualList.tsx`, `DuplicatesBar.tsx`, `DuplicateCompare.tsx`, `CompressCard.tsx`, `FoldersCard.tsx`, `SettingsCards.tsx`, `ConfirmDialog.tsx`; `frontend/src/lib/events.ts` (the one `EventSource`) and the query code; `frontend/src/styles.css` (the shared rules; Phase 9's polish pass put its rules here).
5. The backend contracts you call (read each in its module; the part that builds each is in plan §11.1): `GET /activity`, `GET /jobs`, `GET /jobs/{id}`, `GET /jobs/{id}/items?state=&outcome=`, `POST /jobs/{id}/pause|resume|stop` (Part 2); `GET /sizes` (Part 2); `GET /libraries`, `PUT /libraries` (Part 3); `GET /browse/files` with `order`, `dir` and the filters, `GET /browse/folder`, `GET /browse/groups` (Part 3); `POST /selection/summary` (Part 3); `GET /files/{id}` with `links` (Part 3); `GET /files/{id}/download` (Part 3); `POST /items/*` (scan, sort, rename, rename_pattern, delete, duplicates, compress, optimize, test, check_compress, lock, Part 3; restore, Part 4); `GET /quarantine` (Part 3); `POST /quarantine/restore` (Part 4); `GET /prefs/files` and `PUT /prefs/files` (Part 3); `GET /history` with `file`, `folder`, `now_at` and `superseded` (Part 4), `GET /history/{id}`, `POST /history/{id}/revert`, `POST /history/{id}/restore`, `POST /history/ops/{op}/restore` (Part 4); `POST /backup/export`, `GET /backup/export/{job_id}/download`, `POST /backup/import`, `POST /backup/import/apply` (Part 4); the Compress endpoints (`/compress/*`, Phase 9) that the menu's Compress items use where Part 3 has no `/items/*` for them. Part 5 changes the callers to `?async=true` (or the 202 default) as Part 2 §C describes; that is the frontend's change in this part.

## What to build

### A. Routes and the header (UI_SPEC v4 §1)

- Header links exactly Files · History · Settings. The current one marked. No link to Compress or Quarantine.
- Routes: `/` Files (query: `view` (`compress`, `quarantine`, or a status view), `folder`, `q`, `order`, `dir`, `status`, `kind` (`video` or `image`, the kind of file in the compress view), `library`, `locked`, `compress` (the state filter only: `can_shrink`, `queued`, `compressed`, `skipped`), `file`); `/history` (query `kind`, `file`, `folder`, `q`); `/settings`. Redirects: `/compress` → `/?view=compress&kind=video` (the old `?tab=images` becomes `kind=image`); `/quarantine` → `/?view=quarantine`; `/activity` → `/history`; `/sorted`, `/duplicates` as now. Nothing else uses `compress=` (I11).
- Lazy chunks: History, the Quarantine list, the player dialog and the menu are lazy. First-load JavaScript (the entry chunk, gzipped) at or under 300 KB.

### B. Sub-header and activity bar on every tab (UI_SPEC v4 §2.1, §2.2)

- `components/SubHeader.tsx`: one line under the header, figures from `GET /sizes` and the `sizes` event. Each figure a real button that opens the library or the Quarantine view in Files (on the other tabs it navigates to Files). Tooltip and screen-reader text per §2.1. "Not checked yet" until a library is checked.
- `components/ActivityBar.tsx`: under the sub-header, the same on every tab. Reads `GET /activity` on mount, on reconnect and on `resync`, and the `job` event after that. Shows: quiet "Nothing is running"; the active job's title, the current file (middle-cut), the progress bar (`role="progressbar"`, `aria-valuenow` only when the total is known), the sentence of numbers, and Pause or Resume and Stop. "Counting…" with no percentage until `total_known`. Paused shows the server's `reason` and what Resume does. The Jobs control opens the list (waiting, other running, recently finished with result and link). Stop asks when the server says `needs_confirm` (show its question in a dialog, default focus on the safe answer, Escape cancels). Live region announces state changes at once and progress at most every 10 s.
- The bar has **no** button that starts work. The one keyboard shortcut is **F8**, which moves focus to the bar (plan §9.3; Alt+letter keys are not used), listed in the Jobs list's footer. Tab then reaches the bar's controls.
- Progress numbers come from the job object only: `done_items`, `total_items`, `done_bytes`, `total_bytes`, `pos_bytes`, `eta_seconds` (only when present, worded "about").

### C. Live data, no polling (plan §3.7)

- `lib/events.ts`: one `EventSource`. Track `epoch` and `seq`. On a changed epoch, a gap in `seq`, or `event: resync`, refetch `GET /activity` and every query the screen shows. Apply `job` and `sizes` events straight into the query cache (no refetch). Other events invalidate the matching queries. No `setInterval` or polling anywhere (`tests/test_p10_ui_static.py` greps for `setInterval` and `setTimeout` used as polling).
- A live update never moves the scroll position, drops the selection, or closes a menu or dialog. Test this by hand in the browser check (Part 6) and by code review here.

### D. Files: sidebar, list, selection, pane (UI_SPEC v4 §2.3 to §2.5, §2.7)

- **Sidebar:** views with live counts (All files, Left to sort, Needs you, Sorted, Duplicates, Problems, Locked, Pictures to optimize when available); folders by library with live counts and sizes and "Checked …"; the grand total; Quarantine with its count and size. Folder names are the last two path parts, full path on hover. Right-click menu on folders, library headings and Quarantine.
- **List:** header with title, count, search, filter chips (removable), "N selected" and one **Actions** button. No other action buttons. Columns with order buttons and `aria-sort`. Selection per UI_SPEC v4 §2.4: click, Ctrl, Shift, Ctrl+Shift; the selection box (1 px `#1F5FD1`, fill `rgba(31, 95, 209, 0.15)`, 4 px threshold, auto-scroll within 40 px of the edges, computed in list coordinates, never from DOM nodes); keyboard as listed; touch long press starts selection mode with checkboxes and a bottom bar. Virtualized (rows 56 px) and paginated with `GET /browse/files`.
- **Row colours:** sorted rows `#F3F9F5`; selected `#DCE7FA`; hover `#F0F4FA`; focus 2 px accent outline. The status word stays.
- **More actions** (⋯) on every row, visible on hover and focus, always on touch.
- **Pane:** one file (player area, stills, status chip, Matched to block with links from `GET /files/{id}` `links`, where it is now and where it will go, facts, for a compressed file the checked-and-measured facts from Phase 9's result); several items ("N items selected", total size, counts by status, locked count, the **Actions** button); a folder (its counts and sizes). No other action buttons in the pane.
- **Download:** a menu item for one file; the link is `GET /files/{id}/download`.
- **Player dialog:** most of the window; `GET /files/{id}/stream`; previous and next in the view; "Open in the side pane"; Escape closes; a format the browser cannot play shows the stills and "This format cannot play in the browser".

### E. The menu (UI_SPEC v4 §2.6; plan §9.4)

- `components/ContextMenu.tsx`: `role="menu"`, `menuitem`s, real submenus (Filter, Compress), arrow keys (Right opens, Left closes), Home, End, Enter, first-letter jump, Escape closes and returns focus, flips near edges, closes on outside click, scroll, resize, view change, not on live updates. Items 44 px tall on touch; on touch a bottom sheet.
- Opens from: right-click (Explorer rule: a row outside the selection is selected alone first), Shift+F10 and the Menu key, **Actions**, **More actions**, a long press, **More** on the selection bar. The browser menu is suppressed only where this one opens.
- Items per kind of selection, in the order of plan §9.4 (its "The order and the items" list, which includes Rename, Delete, Remove the approved duplicates and Restore original, I12): a folder (including a library folder, whose Rename and Delete are disabled with "This is one of your library folders; change it in Settings"), several items (Rename disabled, Watch and Download disabled for several), one file, a sidebar folder or library heading, a quarantine row (Restore, Restore to…, Watch, Download, Show history; no Rename, Lock or Delete), a History row (Revert or Restore, Show history). Items that apply but cannot run now are disabled with the reason, read from the server or the client rule, on hover and for screen readers.
- Each item calls the backend contract of Part 3 or 4 (`POST /items/*`, `POST /history/...`, `POST /quarantine/restore`). Every action that changes files: its confirmation; then, while preview mode is on, the preview dialog (`PreviewPane`'s shared dialog, `ConfirmDialog`), with the server's preview request and token, Apply sending `preview=false` and the token; then it runs as a job (its id appears in the bar). A result line says what happened.
- Rename (F2) is inline in the row (Explorer): Enter saves, Escape cancels, clicking away saves. The lock checkbox "Lock it, so mediaMaster keeps this name" is on by default; unchecked, it says "The next tidy may rename it back to the naming pattern." Extension change asks first. Rename to the naming pattern is a menu item on several files or a folder, with its preview.

### F. Filters and ordering (UI_SPEC v4 §2.4)

- Filters are set from the menu's Filter submenu: status, kind of file, library, locked, compress states. Each active filter is a chip in the list header, removable. A filter with no match says "No file matches these filters." with "Clear filters".
- Ordering by clicking a column header (name, size, date changed, status, saving). Server-side (`order`, `dir`).

### G. Quarantine view (UI_SPEC v4 §2.8)

- Reached from the sidebar or the sub-header figure. Header line with counts, folders, retention in words, and a link to Settings › Quarantine. Paginated list (`GET /quarantine`), virtualized, selection as the Files list. Menu: Restore, Restore to…, Watch, Download, Show history. Empty state as UI_SPEC says. Unrecorded files listed read-only.

### H. History tab (UI_SPEC v4 §8)

- The header buttons **Export backup** (a confirmation, then a job, then the download link from the job's result) and **Import backup** (a file picker; the browser sends the file as the raw request body of `POST /backup/import` with `Content-Type: application/octet-stream`, not as multipart form data, because the app has no multipart parser; then the import preview as the preview dialog with the sections of UI_SPEC v4 §8: moves and their words, rules ticked, folder questions, counts; A choice the user makes in that preview (a backup folder's target, a candidate for an ambiguous file, a rule ticked or unticked) calls `POST /backup/import/{plan_job_id}/plan {rules, folder_map, choices}` and shows the new plan with its new `preview_token`. Apply sends `POST /backup/import/apply {plan_job_id, preview_token, rules, folder_map, choices}`, with the shapes of plan §6.8: `rules` is the list of ticked keys, `folder_map` maps each backup root path to a library folder id or `null`, `choices` maps each record uid to a media file id or `null`. A 404 from either route ("This preview has expired. Upload the backup again.") returns the user to the file picker; a 409 ("Something changed since the preview. Preview again.") re-runs the plan.)
- The list: rows with their titles, status chips (including Superseded), filters (kind, can be reverted, file, folder, search), "Show history" sets the file or folder filter. The pane lists each file's steps with "Now at …" and "From (where it is now) → To (where it was)" in the preview; cannot-be-found and cannot-be-told-apart shown with their words; superseded steps marked.
- Revert and Restore as UI_SPEC v4 §8 says; "Revert both" is now "Revert the newer changes first", a link to the newer change only (plan §5.5).

### I. Settings cards (UI_SPEC v4 §4)

- **Folders**: four lists (Movies, TV, Anime, New files), add-another, Remove with its question, "New titles go here" radios. Save through `PUT /libraries`; validation messages from the server shown beside the list.
- **Compress**: the v3 card plus Saved so far and Purge now (confirmation and preview as v3 §10 says; the purge runs as a job).
- **History**: the number of changes to keep (1 to 50: SPEC.md and the server; UI_SPEC v4 §4 said 100 and was corrected) with its help line.
- **Quarantine**: on or off with its question; days to keep; what is there now; "Clear old files from quarantine" (confirmation, preview, job).
- The Advanced card loses the History number and the Quarantine controls; the Activity card is removed.
- Card style, help lines and the page's one **Save changes** as before.

### J. The polish rule (prompt §7.7; UI_SPEC v4 §5)

- Fix it in `frontend/src/styles.css`, shared: `button`, `.btn`, chips, inputs, cards, menus and their submenus, the sub-header figures, the bar's buttons. A label is one line (`white-space: nowrap`), centred, with its icon on the same line; controls in a row share height and centre line; every border closed on all four sides and at every corner (no clipped border: check `overflow` on each container that holds a bordered control); focus rings on all four sides.
- The browser check of Part 6 measures this. In this part, check by reading the computed styles in the built page once, and note in `session-notes.md` what you checked.

### K. Static tests and the bundle budget

- `tests/test_p10_ui_static.py` (pytest, reads the source tree and the built bundle):
  - the header links are exactly Files, History, Settings (no `/compress` link in the header component);
  - the activity bar component and the list header and pane contain no button whose label starts a job (a whitelist of allowed buttons: Pause, Resume, Stop, Jobs, Alt shortcuts, and the list header's Actions; the pane's Actions);
  - no `setInterval` polling in `frontend/src`;
  - the redirects are present in the router;
  - the built bundle's entry chunk, gzipped, is at most 300 KB: the test calls the same measurement that `check_phase9.sh` item 20 makes (copy its command, do not write another measurement).

## Check lines (`tools/check_phase10.sh`)

Replace the `part 5` SKIP line with a function `part5`:

1. `cd frontend && npm run typecheck` clean (log in `/tmp`, tail it)
2. `cd frontend && npm run build` clean
3. the Phase 9 bundle measurement (`check_phase9.sh` item 20's command; entry chunk gzipped ≤ 300 KB)
4. `uv run pytest tests/test_p10_ui_static.py -q`
5. the earlier browser checks (`tools/ui_acceptance.cjs`, `ui_history.cjs`, `ui_compress.cjs`) are Part 6's job; do not run them here unless they are quick and their items still apply; say which you ran.

Each item prints `PASS`, `FAIL` (with the first lines of its log) or `SKIP` (with the reason). Each part under 180 s on 2 CPUs: `npm run build` may take long; run it in the foreground with a timeout and a log in `/tmp`.

## Rules that apply (`FILE_MANAGER_PROMPT.md` §11, UI_SPEC v4 §5)

- Every control is a real button, link or input with a label; contrast at least 4.5:1; touch targets 44 px; every control reachable without a mouse.
- Lists virtualized and paginated on the server; nothing polls; live updates never move the scroll, drop the selection or close a dialog or menu.
- Destructive actions state what happens and to how many files; preview mode dialogs are the one dialog for them.
- The activity bar starts no work. The menu is the one place work is started in Files (C5).
- The polish rule (§J above) on every control this part builds or rebuilds.
- No new frontend dependency unless unavoidable (one line in `docs/dependencies.md`).
- Do not push. Commit locally in logical steps: routes and header; activity and sub-header; events; sidebar and list; selection; menu; pane; History; Settings cards; static tests; the `async` default and the callers changed to it; check lines and notes.

## Record in `session-notes.md`

- Decisions: where you chose differently from UI_SPEC v4, with why.
- Deviations from UI_SPEC: anything you could not build as written.
- Open questions: anything you left for Part 6 or Jalon.
- Do not edit the Phase log rows.

## Report (under 200 words)

Commit hashes; typecheck and build results; the bundle size numbers; the static test counts; check lines; what is unverified (no browser run here; Part 6 runs the checklist); what Part 6 needs (the selectors and text it should look for, the shortcut keys).
