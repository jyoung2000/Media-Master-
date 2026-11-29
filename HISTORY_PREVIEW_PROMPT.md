# Claude Code prompt: preview mode toggle + History tab with revert and restore

You are working in the mediaMaster repo: FastAPI + SQLAlchemy/Alembic backend in `backend/mediamaster`, React 19 + Vite + TanStack Query frontend in `frontend/src`. SPEC.md and UI_SPEC.md are the source of truth; this prompt amends them (record the result as SPEC 0.6 and UI_SPEC v2). Read `session-notes.md` first, then this whole prompt, then the files named below, before changing anything.

## What exists today

Verified on 2026-11-28 at commit `f7d806a`. Re-check each point in the code before relying on it.

- **Preview mode** is the `dry_run` setting (`api/routes.py` `SETTING_FIELDS`, read with `settings_store.get_setting`). Its only switch is in Settings > Advanced (`components/SettingsCards.tsx`, around line 192). The header shows a static pill while it is on (UI_SPEC §2).
  - Honored by: watcher auto-apply (`organize/processor.py`, around line 119) and duplicate deletion (`duplicates/executor.py` `execute_group` / `execute_approved`, which report `would_delete`).
  - Not honored by: `POST /plans/apply` (`api/organize_routes.py` `plans_apply`, deliberately "until you say so"), `POST /files/{id}/undo`, `POST /journal/{id}/undo`.
- **Journal**: `JournalOp` in `models.py` with batch, media_file_id, op (`move|copy|hardlink|symlink|mkdir|rmdir`, `String(10)`), src, dst, size, mtime, status, error, created_at, undone_at. Written before each step (SPEC §13 rule 5) by `organize/apply.py` `_journal`. Undo through `undo_file`, `undo_batch` and `_undo_step`. The duplicate executor journals only subtitle moves to the keeper (batch `dup-<group>-<uuid>`).
- **Deletions**: `duplicates/executor.py` `_dispose` either calls `_remove_file` (permanent; the single deleter, SPEC §13 rule 2) or, in trash mode, renames the file to `<root parent>/.mediamaster-trash/<YYYY-MM-DD>/<relative path>`. Trash mode is the `duplicate_trash` setting and is **off by default**, so most deletions today cannot be undone. Removals are recorded in `DeletionAudit` (mode `deleted|trashed`) but **not** in the journal. `purge_trash` drops whole dated folders older than `duplicate_trash_days` (30).
- **History UI today**: the Activity card in Settings (`SettingsCards.tsx`, around line 288) lists move/copy/hardlink/symlink journal rows with Undo. The `/activity` route redirects to `/settings#activity`.

## Goal

1. A preview mode the user can flip from any screen, covering every action that changes files.
2. A History tab listing every change the app has made, with the last 10 changes kept revertible: put sorted media back where it was, and restore files removed as duplicates from quarantine to their original location.

## Part A: Preview mode toggle

- **A1. Header switch.** Replace the static pill with a labelled switch "Preview mode" (On/Off) in the header of Browse, History and Settings.
  - Flipping it saves `dry_run` through the existing settings endpoint at once (no Save button) and updates every open tab over SSE.
  - While it is on, keep the pill text "Preview mode: nothing moves until you say so".
  - Turning it off asks inline: "Turn off preview mode? Sorting and deletions will change files on disk."
  - Keep the Settings > Advanced switch, bound to the same value.
- **A2. Every file-changing action honors it.** That covers: Sort this file, Sort all N ready, approve a duplicate deletion, Undo, Revert a change, Restore from quarantine, and Quarantine cleanup.
  - In preview mode each action returns the exact operations it would run instead of running them: `[{op, src, dst, size, will: "ok" | "refused", reason}]`.
  - Nothing changes: no file on disk, no journal row, no DB state.
- **A3. One shared preview dialog**, titled "Preview: N changes".
  - It lists the operations grouped by kind (Move, Copy, Link, Quarantine, Delete permanently, Restore, Put back) and shows refusals with their reasons.
  - Buttons: "Apply these N changes" and "Close".
  - Apply is the explicit "say so". It calls the same endpoint with `preview=false` and the `preview_token` from the preview response.
  - The server rebuilds the operation list. If the token (a hash of that list) no longer matches, it refuses with 409 "Something changed since the preview; preview again".
  - Applying from the dialog does not turn preview mode off.
- **A4. Backend.**
  - Endpoints take `preview: bool | None = None`; None means use the setting.
  - Build the operation list with the same code that executes it: split `apply_plans` / `_apply_one`, `execute_group`, undo and restore into a plan step and an execute step. Never write a parallel reimplementation, so preview and the real run cannot drift apart.
  - The watcher keeps skipping auto-apply in preview mode.
- **A5. Behavior change to record in SPEC.** `POST /plans/apply` now previews while preview mode is on. It applies only with `preview=false` and a valid token. That is what "until you say so" means from now on.

## Part B: Every change is recorded

- **B1. New table `change_set`** (Alembic `0008_history.py`).
  - Columns:
    - id; batch (unique, equal to `JournalOp.batch`)
    - kind: `sort | sort_auto | duplicates | undo | revert | restore | cleanup`
    - trigger: `user | watcher | maintenance`
    - title, in plain words (for example "Sorted 12 files into TV")
    - counts as JSON: moved, copied, linked, quarantined, deleted, restored, folders_made, folders_removed, failed
    - status: `done | partial | failed`
    - created_at, finished_at, reverted_at, reverted_by (FK to `change_set.id`)
    - backfilled (bool)
  - Every batch the app runs creates exactly one row: created before its first op and finished after its last.
- **B2. Journal every removal.** The duplicate executor journals each file it removes, in the group's batch:
  - New ops: `quarantine` (src = original path, dst = quarantine path) and `delete` (dst = ""), each with size, mtime and the file's hash.
  - Each op is written before `_dispose` runs (SPEC §13 rule 5), and its status is updated after.
  - Restores are journaled too, as `restore` ops.
  - `op` is `String(10)`, and "quarantine" fits exactly. Don't widen the column unless something needs it.
  - Keep `DeletionAudit` as it is.
- **B3. Backfill in the migration.**
  - Create one `change_set` per existing `journal_op.batch`. The kind comes from the batch prefix: `dup-` means duplicates; anything else is a sort.
  - Create one more `change_set` for each `deletion_audit` group that has no journal rows.
  - Add journal rows for past deletions: `quarantine` when the trashed file still exists at its computed trash path, otherwise `delete`.
  - Backfilled changes are never revertible. Label them "Recorded before history existed".
  - Downgrade drops the table and the added op rows.

## Part C: Quarantine instead of permanent delete

- **C1. Quarantine on by default.**
  - `duplicate_trash` now defaults to True, and the migration turns it on for existing installs. Write that in session-notes.md.
  - The UI calls it "Quarantine", never "trash": "Removed duplicates go to quarantine first, so you can restore them."
  - Keep the folder name `.mediamaster-trash`, so files already in it stay findable.
- **C2. Switching quarantine off** asks first: "Deletions will be permanent and can't be restored from History." History labels changes made that way "Deleted permanently, can't be restored".
- **C3. Retention is per file, driven by the journal**, and replaces the dated-folder purge.
  - A quarantined file is purged only when its change is outside the revert window (Part D) **and** older than `duplicate_trash_days`.
  - Purging goes through `_remove_file`, which stays the single deleter; `tests/test_single_deleter.py` must stay green.
  - Purges are journaled as `delete` ops and appear in History as a `cleanup` change.
  - Empty quarantine folders are removed afterwards.

## Part D: Revert window (last 10 changes)

- **D1. New setting `history_keep`** (default 10, range 1 to 50) in Settings > Advanced, labelled "How many recent changes you can undo".
- **D2. What can be reverted.**
  - A change is revertible when it is among the most recent `history_keep` changes of kind `sort | sort_auto | duplicates | undo`, its status is done or partial, it has not been reverted, and it is not backfilled.
  - Older changes stay visible as read-only, labelled "Too old to revert".
  - Revert and restore changes cannot themselves be reverted.
- **D3. Reverting runs as a new `revert` change**, newest op first:
  - move → move the file back to `src` with `rename_noreplace` (never overwrite).
  - copy / hardlink / symlink → remove the copy only through the existing `remove_own_copy` guard, which requires the original to still be in place.
  - mkdir → remove the folder if it is empty. rmdir → recreate the folder.
  - quarantine → check size, mtime and hash, then move the file from quarantine back to `src`, recreating missing parent folders inside the roots. Restore its sidecars the same way.
  - delete → can't be restored; report it as refused.
  - Reuse the logic and unchanged-file checks in `undo_batch`, `undo_file` and `_undo_step`. Extend them; don't fork them.
  - Restore DB state as well:
    - A reverted sort puts the file back in its pre-sort state, as Undo does today.
    - A restored duplicate clears `gone_at`, and its duplicate group goes back to reviewable or closed as SPEC §8.4 says.
- **D4. Outcomes are per op.** One bad file never aborts the whole revert.
  - Refuse a file, touching nothing, when:
    - it changed since the change (size, mtime or hash);
    - something already sits at the original path;
    - the path is outside the configured roots;
    - the quarantine copy is gone.
  - The revert's status becomes `partial`, listing each refused file with its reason in plain words.
  - Refused ops can be retried while the change is still in the window.
- **D5. Overlapping changes.** A change can't be reverted while a newer, un-reverted change touched any of the same paths. Return 409 with the newer change's title. The UI then offers "Revert both", newest first, as one preview.
- **D6. Per file.** Each op row in an expanded change has "Put this file back" or "Restore this file", following the same rules.
- **D7.** Everything in Part D runs as a preview while preview mode is on (Part A).

## Part E: History tab (UI)

- **E1. A third screen, `/history`.**
  - Update UI_SPEC §1 to three screens. Add a "History" link in the header next to Settings, and a History button in the sidebar.
  - `/activity` now redirects to `/history`.
  - Settings' Activity card becomes one line: "All changes are on the History page", with a link.
- **E2. The list of changes**, newest first, paginated on the server and virtualized (reuse `components/VirtualList.tsx`).
  - Each row: title, when (relative, with the exact time on hover), trigger chip (You / Automatic / Nightly), counts, and status chip (Done, Partly done, Failed, Reverted, Too old to revert, Deleted permanently).
  - A Revert or Restore button while the change is revertible.
  - Filters: kind, "Can be reverted", and search by file name or path.
  - Empty state: "Nothing has changed yet. Sorted files and removed duplicates will show up here."
- **E3. Banner above the list:** "You can revert your last N changes. Removed duplicates wait in quarantine until then." Include the quarantine's file count, total size and folder location.
- **E4. Expanding a change** shows its ops: file name, From → To (long paths cut in the middle, with the full path in a tooltip), size, result, error, and the per-file action.
- **E5. Revert / Restore button.**
  - First a confirm that says what will happen and to how many files (UI_SPEC §5).
  - Then, in preview mode, the preview dialog from A3.
  - Otherwise a result summary: put back N, restored N, refused N with reasons.
- **E6. Style.** Follow UI_SPEC §5 and §6 tokens. Statuses are a word plus a color, touch targets are at least 44 px, and everything is keyboard reachable.
- **E7. API**, documented in SPEC §10:
  - `GET /history?kind=&revertible=&q=&limit=&offset=`
  - `GET /history/{id}` (with its ops, paginated)
  - `POST /history/{id}/revert?preview=`
  - `POST /history/ops/{op_id}/revert?preview=`
  - `GET /quarantine/summary`
  - Publish an SSE `history` event whenever a change is created or updated.

## Rules (SPEC §13 still applies)

- Never overwrite a file; use `rename_noreplace`.
- Never delete outside the executor's single deleter. Removing empty folders is the only other removal.
- Resolve real paths and check `inside_roots` before every write.
- Journal before every write (SPEC §13 rule 5), including restores and purges.
- Tests use only generated fixtures in pytest `tmp_path` on a Linux filesystem. Never real media, never the mapped media drives (J: is the real jMedia library).
- No new dependencies unless unavoidable. Stay inside the footprint budget (SPEC §3.1).
- Do not push. Commit locally in logical steps.

## Order of work

1. **Write failing tests first.** Add `tests/test_history.py` and `tests/test_preview_mode.py`, and extend `tests/test_executor.py` where needed. Cover at least:
   - Preview mode: sort, sort all, duplicate approve, revert, restore and cleanup each change nothing on disk (snapshot the fixture tree before and after) and write no journal or change rows. Applying with a matching token runs exactly the previewed ops. A stale token gets 409.
   - Recording: each run creates exactly one `change_set` with correct counts. Quarantine, delete and restore ops are journaled before they run.
   - Revert window: with 11 changes, the oldest is too old and its revert is refused with a clear message.
   - Reverting a sort: every file goes back to its original path with its bytes unchanged, empty folders the sort made are removed, and DB state is as before.
   - Restoring from quarantine: the file returns to its original path with the same hash, sidecars included. An occupied original path is refused with nothing overwritten. A changed quarantine file is refused. Partial status lists the reasons.
   - Overlap: an older change is blocked while a newer one touched the same path; "Revert both" works newest first.
   - Purge: files of changes inside the window are never purged, even past the day limit. Files outside the window and past the limit are purged through `_remove_file` and recorded as a cleanup change.
   - Migration 0008: upgrade on a DB that already holds journal and deletion_audit rows (check the backfill), then downgrade.
   - `tests/test_single_deleter.py` still passes.
2. **Backend:** migration, models, executor and apply changes, routes.
3. **Frontend:** header switch, preview dialog, History page, Settings changes. `npm --prefix frontend run typecheck` and `npm --prefix frontend run build` must be clean.
4. **Docs and check script.**
   - SPEC.md becomes 0.6: update §4.6, §8.5, §9, §10, §13 rule 4 wording and §14, and add a new "History" section.
   - UI_SPEC.md becomes v2: §1, the §2 header, a new History section, and the §4 Advanced card.
   - Add `tools/check_history.sh` in the style of the phase checks, ending with a SUMMARY line.
5. **Run the checks.**
   - Run the new tests, then the full suite, then `tools/check_phase5.sh` and `tools/check_phase6.sh` (duplicate and maintenance regressions).
   - If Docker Desktop and the repo's `docker-test.ps1` are available, run the smoke test. Add a history step to `tools/docker/smoke.py` main: sort, revert, check the files are back; delete a duplicate, restore it.
6. **Finish.** Update `session-notes.md` (what changed, check results, what is unverified) and commit.

## Where to run things

The app targets Linux (Docker / Unraid). `rename_noreplace` uses Linux `renameat2`, and the tests rely on hard links and inodes. Run the Python tests and the `tools/check_*.sh` scripts on Linux, not native Windows:

- In WSL if it is installed.
- Otherwise in a throwaway container from `D:\mediaMaster` in PowerShell. The virtualenv lives in the container, so the Windows folder gets no Linux `.venv`, and `tmp_path` stays on the container's Linux filesystem:

```powershell
docker run --rm -v "${PWD}:/src" -w /src -e UV_PROJECT_ENVIRONMENT=/tmp/venv ghcr.io/astral-sh/uv:python3.12-bookworm sh -c "apt-get update -qq && apt-get install -y -qq ffmpeg >/dev/null && uv sync --frozen && uv run pytest tests/test_history.py tests/test_preview_mode.py -q"
```

The frontend `npm` commands can run natively on Windows.

## Done when

- All the tests above pass on Linux and the full suite is green (report the counts).
- `tools/check_phase5.sh`, `tools/check_phase6.sh` and `tools/check_history.sh` pass (report their SUMMARY lines).
- Frontend typecheck and build are clean.
- The final message lists the changed files, the test and check result lines, anything unverified, and the two behavior changes users will notice: Sort now previews while preview mode is on, and quarantine is now on by default.
