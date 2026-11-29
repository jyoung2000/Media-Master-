# Phase 10, Part 6: the browser checklist, the earlier checklists updated for the new navigation, SPEC and UI_SPEC, and the session notes

Run on: Haiku 5.5 (the 18:30Z model rule in `session-notes.md`; the phase table named Fable 5.2 for the checklist and UI_SPEC, and the 18:30Z rule supersedes it, as plan §12 records). Commit messages start `phase 10 part 6:` and end with the attribution lines the run's own system reminder gives. Never push. This is the last part: when its checks pass, Phase 10 is done only if §Done below holds.

This prompt is standalone. Parts 1 to 5 are built and committed. The decisions are in `docs/plans/phase10-plan.md` and `UI_SPEC.md` v4. Do not re-decide them.

## Goal and done means

The browser checklist `tools/ui_files.cjs` exists and runs (headless Chromium and Playwright, as the earlier checklists do; SKIP with a reason when they are missing). The three earlier browser checklists (`tools/ui_acceptance.cjs` for Phase 6, `ui_history.cjs` for Phase 8, `ui_compress.cjs` for Phase 9) are updated to the new navigation: each item keeps what it proves and finds it in its new place; no item is deleted without a line saying why. SPEC.md and UI_SPEC.md are updated. `session-notes.md` records what was built, what is unverified and what was decided by default. Done means: the checks of §Check have no FAIL and no "not built yet" line; every earlier check passes (`tools/check_phase0.sh` … `check_phase9.sh`), with each one's SUMMARY line reported, and where a check passes 180 s give it a part argument rather than dropping items.

## Read first

1. `session-notes.md`: "## State" (first three bullets), "## Build environment", Decisions from 2026-11-29T17:35Z on.
2. `docs/plans/phase10-plan.md` §10, §11, §12, §13.
3. `UI_SPEC.md` v4 (the design the checklist measures).
4. `FILE_MANAGER_PROMPT.md` §10 (the checklist's items), §13 (done when: the "Done" section below repeats it) and §14 (the conflicts table: items about what this phase removes must be rewritten, and each rewrite listed).
5. The existing browser checklists: `tools/ui_acceptance.cjs`, `tools/ui_history.cjs`, `tools/ui_compress.cjs`, `tools/ui_polish.cjs`, `tools/ui_compress_prep.py`, and `tools/check_phase6.sh`, `check_phase8.sh`, `check_phase9.sh`: how they start a server, find Chromium and Playwright (`require('playwright')` works from any directory on this machine; never run `playwright install`), skip when missing, and print PASS / FAIL / SKIP.
6. The fixtures: `tools/make_fixtures.py`, `tools/measure.sh` (the scale fixture; `--50k` is not run here), `tests/p10_fixtures.py` (Part 2).

## What to build

### A. `tools/ui_files.cjs` (the browser checklist for Phase 10)

Same shape as the earlier checklists: start the server on a free port with a generated fixture library (the scale fixture, or a smaller one if the scale one is too slow for two CPUs; say which in the output), sign in, run each item, print one line per item. At 1280 px and at 390 px as the items say. Items (the prompt's §10, made concrete):

1. **Navigation:** the header has exactly three links, Files, History, Settings. `/compress` lands in Files at `/?view=compress&kind=video`; `/quarantine` lands in Files at `/?view=quarantine`; `/history` is the History tab.
2. **Sub-header:** present on all three tabs; shows a figure for TV, Movies, Anime, Quarantine (and New files when set). Each figure equals the size of its fixture folders on disk (sum the sizes in Node). It changes without a reload when a file is deleted, restored and compressed (through the UI or the API, then read the figure with no reload). Each figure is reachable with Tab and opens its view.
3. **Menu:** right-clicking a folder, a selection of several files and a single file each shows the items that apply, including Scan, Sort, Rename or Rename to the naming pattern, Look for duplicates, Filter and Compress. The same menu opens with Shift+F10, from the row's "More actions" button and from "Actions". At 390 px it opens from a long press and from "More". Escape returns focus to where it was opened.
4. **No action button outside the menu:** count the buttons in the activity bar (only Pause or Resume, Stop, and the Jobs control); in the list header (Actions and search and sort controls); in the pane (Actions). Assert the names.
5. **Actions from the menu, staying in Files:** scan a folder; filter to "can be made smaller"; compress one video (the Phase 9 confirmation, then the job in the bar); look for duplicates and remove an approved one; rename a file (inline); rename a folder's files to the pattern (preview, then apply); delete a file and restore it from the Quarantine view.
6. **History tab:** the rename, the sort and the delete just made are listed. After a file is sorted, renamed and re-sorted through the UI, restoring its first change shows a preview "From where it is now, to where it was" and puts it back. "Show history" on a file opens the tab filtered to it. Export backup downloads a file; Import backup of that file at once reports everything as already there. After a file is renamed and another is re-sorted into a different folder through the UI, Import backup of the same file shows a preview with exactly those two files "from where it is now, to where the backup has it", changes nothing until Apply, then puts both back as a job in the activity bar and appears as one change in the History list, whose Revert undoes it.
7. **Activity bar during a real job on fixtures:** "Counting…" with no percentage first; then the percentage never decreases across samples (sample the bar's `aria-valuenow` every 200 ms) and ends at 100 % with state done; files left and bytes left reach 0; Pause changes the state within the stated time (2 s for a reader and a copy, 5 s for a sort between items, 1 s for a suspended encode; not offered during the check of a compressed file, and the bar says so) and the numbers stop; Resume continues; Stop asks where it should, then leaves the stated result and a fixture tree with no partial file (a `.<name>.mm-partial` or other temporary name left behind fails the item). After a page reload mid-job the bar shows the same job and numbers. It is in the same place on all three tabs (compare bounding boxes).
8. **Folder size:** a folder's size in the sidebar equals its share of the sub-header and the size of the fixture folder on disk.
9. **Live without reload:** counts, row states and the History list change without a reload when another client makes a change through the API (open a second browser context), and an open menu stays open.
10. **Settings:** the Compress, History and Quarantine cards with every control of plan §9.6; Files and History have none of them.
11. **Polish rule**, measured on every button and bordered control in every state the checklist visits (sub-header, menu, bar included): the label is one line box (its height equals one line-height); the label and icon centres are within 1 px of the button's centre line; buttons in one row have equal heights; all four border widths equal and non-zero where a border is drawn; no control's box is cut by a clipping ancestor (compare its rect with each ancestor's `overflow` clip rect).
12. **File-manager items:** a mouse drag from one row to a row 30 rows further down, with auto-scroll, selects exactly those rows; Ctrl+drag adds; Shift+click selects a range; after Ctrl+A the pane's count equals the view's count; the box is visible during the drag with the accent border; a sorted row's computed background differs from an unsorted row's; the right items are disabled for a folder, a locked file and a two-item selection; Delete shows the dialog and nothing moves until it is confirmed; the Matched-to block shows series, season and episode and a link with the expected href.
13. **Phone:** no sideways scroll at 390 px; touch targets at least 44 px.

Each item prints `PASS`, `FAIL` (with the value it saw) or `SKIP` (with the reason: no Chromium, no Playwright, no fixture). Items that need the scale fixture on this machine may run on the smaller one; say so in the line.

### B. Update the earlier checklists

- `tools/ui_acceptance.cjs` (Phase 6): its items about the header's four links, the Compress tab, the action buttons in the list header and pane, and the banner's clearing button are rewritten to the new rule (the header has three links; the actions are in the menu; clearing is in Settings). Each rewritten item is listed in `session-notes.md` with its old and new wording.
- `tools/ui_history.cjs` (Phase 8): the overlap refusal item ("Revert both, newest first") is rewritten to the superseded rule (plan §5.5); the History banner's clearing and setting items point to Settings; the History tab keeps its filters and panes.
- `tools/ui_compress.cjs` (Phase 9): the Compress screen's items find the same things in Files (compress views) and Settings (Compress card, Purge now); the Queue card items find the activity bar; the Totals card items find Settings › Compress and the Quarantine view.
- The number of items per checklist does not go down without a line in `session-notes.md` saying why. Keep each item's proof.
- Check 8 and check 9 took about 175 s and 195 s on a cloud machine with a browser. If one passes 180 s on this machine, give it a part argument (its own script split) rather than dropping items.

### C. `tools/check_phase10.sh` parts 6a and 6b

Replace the `part 6` SKIP line with two functions:

- `part6a`: run `node tools/ui_files.cjs` (its own PASS / FAIL / SKIP lines, one per item, reported in the summary; SKIP as a whole with a reason if Chromium or Playwright is missing). Run in a log under `/tmp`, with a timeout under 180 s, and the scale fixture or a smaller one as §A says.
- `part6b`: run the three updated checklists (`ui_acceptance.cjs`, `ui_history.cjs`, `ui_compress.cjs`), each from its own script with its own timeout under 180 s, and report each one's item lines; then run `tools/check_phase0.sh` … `check_phase9.sh` (or report that you ran them natively, and their SUMMARY lines). If one of them passes 180 s, run it as its own argument rather than dropping items (§B).

### D. SPEC.md (version 0.8)

Apply the changes listed in `UI_SPEC.md` v4 §7 and `docs/plans/phase10-plan.md`: §3.1 (activity model's place; footprint); §4.9 (several folders; "New titles go here"); §8.5 (user Delete is a move to quarantine; retention unchanged); §9 (`lock`, `library_root` columns, `job` and `job_item`, `size_total`, identity columns); §10 (new and changed endpoints, the backup endpoints; which requests are jobs); §13 (locks; Pause and Stop never leave a partial file); §14; §17 rewritten where it changes (17.2 new kinds and what a row records; 17.3 the overlap rule replaced by the window and superseded steps; 17.4 restore that follows the file with every refusal and its words; a new 17.5 the organization backup); §18 (Compress reached from Files; its restore follows a renamed file); a Phase 10 row in §15; a "Files" section (rename, lock, download, delete, the Quarantine view) and an "Activity" section (the model, the per-kind table in brief, sizes). Bump the version line at the top to 0.8 and the date.

### E. UI_SPEC.md

Already v4 as a draft (Part 1). Review it once against what Parts 5 and 6 built: where the built screen differs for a reason, correct the spec's text and say so in the top note ("Corrected after Phase 10 build: …"). Remove any sentence that would make a builder think a Compress screen exists.

### F. `docs/providers.md`, `docs/dependencies.md`

- `providers.md`: the link templates (Part 3) with "not live-verified" where the build could not reach the site.
- `dependencies.md`: one line for each new dependency, if any (the plan adds none; say so).

### G. `session-notes.md` (the notes; do not edit the Phase log rows)

- **Files:** list the files of Phase 10, by part.
- **Decisions:** the choices of C2 to C9 as built, each marked "built by default, waiting for Jalon" (plan §2 gives each default); the model that ran each part (Haiku 5.5 under the 18:30Z rule, Opus 5.5 for the independent reviews if they ran).
- **Deviations from SPEC:** each departure, with the reason (for example the Windows pause of a compress encode, plan §12).
- **Open questions:** the C2 to C9 choices waiting for Jalon; every other thing the plan left open.
- **The checklist items rewritten**, with old and new wording (from B above).
- **Not verified** (plan §13), said plainly.

## Check lines (`tools/check_phase10.sh`)

`part6a` and `part6b` as §C. Items: `ui_files.cjs` (its SKIP or its PASS and FAIL lines); the three updated checklists; checks 0 to 9 with their SUMMARY lines; the Phase 9 bundle measurement (`check_phase9.sh` item 20; no `tools/bundle_size.cjs` is written); no line reads "not built yet" in the whole script.

## Done (the phase's done-when, prompt §13)

- Every part's tests pass on Linux and the full suite is green (report the counts).
- `tools/check_phase10.sh` has no FAIL and no "not built yet" line; every earlier check passes (report their SUMMARY lines).
- Frontend typecheck and build clean; first-load JavaScript within 300 KB gzipped.
- SPEC.md and UI_SPEC.md updated; `session-notes.md` records, for each choice C2 to C9, that the default was built and waits for Jalon.
- The final message (under 200 words) lists the changed files, the test and check result lines, what is unverified, and what users will notice.

## Rules that apply (`FILE_MANAGER_PROMPT.md` §11, SPEC §13)

- Generated fixtures only; never real media; never the mapped media drives. The browser checks use a fixture library in `/tmp` or a `tmp_path`.
- Do not push. Commit locally in logical steps: the checklist; the updated checklists; SPEC; UI_SPEC corrections; providers and dependencies; session notes.
- Keep the final message under 200 words.
