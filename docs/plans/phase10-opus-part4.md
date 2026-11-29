# Phase 10, Part 4: History that follows the file (restore after moves and renames), and the backup of how the content is organized (export, import)

Run on: Haiku 5.5 (the 18:30Z model rule in `session-notes.md`; the file name keeps the phase table's name). Commit messages start `phase 10 part 4:` and end with the attribution lines the run's own system reminder gives. Never push. Do not start Part 5.

This prompt is standalone. The decisions are in `docs/plans/phase10-plan.md`: §5 (restore that follows the file), §6 (the organization backup), §10.1 (migration `0014`), §10.2 (the test list). Parts 2 and 3 are built and committed: use the activity runner (`backend/mediamaster/activity/`), `sizes.py`, the identity columns and `filemgr/identity.py`, `filemgr/locks.py`, `filemgr/selection.py` and the restore code in `api/history_routes.py`. Do not re-decide the plan. If something looks wrong, take the plan's choice and record the doubt under Open questions in `session-notes.md`.

## Goal and done means

For any change the History setting still allows to be reverted, and for any file in quarantine, mediaMaster puts a file back under the name and in the place it had, from wherever it is now, proven to be the same file. The overlap refusal is replaced as §5.5 says. Compress restore works after a rename. A backup of how the library is organized can be exported; importing it puts the content back that way, as a previewed, applied, revertible change. Done means the tests of §Tests pass, the check lines of §Check pass, every earlier check still passes, migration `0014` upgrades and downgrades, Phase 8's and Phase 9's revert and restore tests pass or are rewritten as listed, and `tests/test_single_deleter.py` still passes.

## Read first

1. `session-notes.md`: the first three bullets under "## State"; the whole "## Build environment"; Decisions dated 2026-11-29T17:35Z and later.
2. `docs/plans/phase10-plan.md` §0, §2 (C2 to C9 and the defaults), §5, §6, §10.
3. `FILE_MANAGER_PROMPT.md` §9.1 and §9.2 and §11.
4. Parts 2 and 3: `backend/mediamaster/activity/`, `sizes.py`, `filemgr/identity.py`, `filemgr/locks.py`, `filemgr/selection.py`, migrations `0012` and `0013`, the scan rebind in `pipeline/scan.py`, `movedir` rows.
5. The code this part replaces or extends: `backend/mediamaster/history.py` (`guard`, `blockers`, `touched`, `chain_of`, `why_not`, `recover_interrupted`); `organize/apply.py` (`_inverse`, `plan_revert`, `revert_ops`, `undo_file`, `undo_batch`, `_REVIVED`, `rename_noreplace`); `api/history_routes.py` (`/history`, `/history/{id}/revert`, `/history/ops/{op}/revert`, the `with_newer` parameter); `compress/swap.py` and `compress/service.py` (the swap, the Restore original path, `recover`); `organize/routing.py` (routing rules and their API); `organize/naming.py` and the settings store (`setting` table, the naming pattern and preset); `models.py` (`Setting`, `Match`, `Identity`, `ChangeSet`); `maintenance.py` (`JOURNAL_DAYS`).
6. The Phase 8 and Phase 9 tests that cover revert, overlap (`guard`, `blockers`, `with_newer`), restore and compress restore: `grep -rln "guard\|with_newer\|blockers\|restore" tests/`. Each one that asserts the old refusal is rewritten to the new rule (plan §5.5); the old and new wording of each goes in `session-notes.md`.

## What to build

### A. Migration `0014_restore_backup`

- `journal_op.superseded_by` String(32), nullable: the batch of the restore that superseded the row. Status `superseded` (String(10)) joins `pending`, `done`, `failed`, `undone`.
- Index `(uid, id)` exists from `0013`; add a `setting` key `install_id` (random hex, made on first need, not a migration) and nothing else.
- Downgrade drops `superseded_by`. Test both directions.

### B. Restore follows the file (plan §5.3 and §5.4)

- `restore/follow.py` (or inside `organize/apply.py` if that is cleaner; keep the names): `chain(uid, from_row) -> Place` where `Place` is `{path, size, mtime, fingerprint, row_ids}`. Read the file's later `done` steps (not `superseded`, not `undone`), in id order: `move`, `copy`, `hardlink`, `symlink`, `restore`, `quarantine` (the place becomes the quarantine path), `swap` (the expected size, mtime and fingerprint change), `movedir` (rewrite the path when it lies under `src`). For legacy rows (no uid) follow by `media_file_id` and path equality, as today.
- `prove(place)`: the file is at `place.path`, `size` equals the expected size, and either `mtime` equals or the fingerprint equals (computed now, at most 2 MiB). If `mtime` differs and no fingerprint was recorded, the answer is "changed" (§5.8 words), not proven.
- Identity search (plan §5.3 step 3): `media_file` by uid (the scan's rebind keeps the uid on the row, so the row's current path is the place); if no row, the rows that are missing and match `dev`/`inode`, or size plus fingerprint, that exist on disk inside the roots: exactly one is proof, more than one is "cannot be told apart". Never walk. If the folder was not checked since the file went missing, the answer is "Scan <folder>, then try again" with a Scan job offered.
- `plan_restore(change_id, file_selection)`: per file, one move from the found place to the original place (the change's own `src` for that file), with missing parents made again inside the roots (`mkdir` journal rows), sidecars following by the existing rules, empty folders removed (`rmdir`), `rename_noreplace`. Returns the preview lines "From (where it is now) → To (where it was)" and the refusals with their §5.8 words.
- The restore is one change of kind `restore`; its rows carry the file's identity.
- Restore runs as a job (kind `restore`) through the runner. Stop leaves the change `partial`, the done steps in History.

### C. The overlap rule is replaced (plan §5.5; C2 and C3)

- The window (C2): a change can be reverted while it is among the latest `history_keep` changes of the kinds `sort`, `sort_auto`, `duplicates`, `undo`, `rename`, `remove`, `import`, is `done` or `partial`, and is not reverted, backfilled or a permanent delete. Compress keeps its Phase 9 rule. Moves and renames after the change do not affect it.
- Restore past newer changes (C3): restoring a file to an earlier place marks its later `done` rows (the file's uid, after the restored change's row) as `superseded` with `superseded_by` = the restore's batch. Other files of those changes are untouched.
- Reverting the restore sets the rows with `superseded_by = batch` back to `done`.
- Remove `guard`, `blockers`, `touched`, `chain_of` from the revert path. Keep `history.why_not` (window and permanent deletes). The `with_newer` parameter is accepted and ignored; document it in the API's OpenAPI description.
- Keep: the check that the step's `src` is free, and the check that nothing sits at the original place (§5.8).

### D. Compress restore after a rename (plan §5.6)

- "Restore original" finds the compressed file by its uid (the chain gives where it is), not by the swap's path. The compressed file is set aside into quarantine and removed by Phase 9's steps at its current place; the original comes back first. The quarantine lock, the "compressed file was changed" refusal and the verification gate are unchanged. Test: rename, then restore; no moment with neither file.

### E. Legacy rows (plan §5.7)

- A row with no uid is followed as before; its proof is size and mtime. A restore of a legacy row that cannot be proven says the §5.7 sentence and changes nothing. Do not backfill in bulk.

### F. Recovery

- `history.recover_interrupted` understands every new op and status (`movedir`, `swap`, `match`, `setting`, `lock`, `superseded`). Test a kill between journal and move at each step; recovery settles it; a second restore works.

### G. The backup format (plan §6.1)

- `backup/format.py`: gzip-compressed JSON Lines, UTF-8, Python standard library only. Lines: header (`type: header`, `format: "mediamaster-backup"`, `version: 1`, `created_at`, `app_version`, `install_id`, `counts`, `roots`); one `file` line per file; one `rule` line per rule; a trailer (`type: trailer`, `lines`, `sha256` of the uncompressed bytes of all lines before it).
- Limits, refused whole: uncompressed file at most 512 MiB; a line at most 64 KiB; a string at most 4 KiB; a path at most 4,096 bytes; counts equal the lines read.
- Reading: gzip, then line by line; a missing or mismatched trailer is "This backup is incomplete or damaged. Nothing was changed."; an unknown version is "This backup was made by a newer mediaMaster. Update mediaMaster to import it."
- Every field validated for type and length. Nothing in it is executed. A path is rebuilt from a configured root of this install plus `rel`, every part of `rel` passing the name rules (no `..`, no leading `/`, no drive letter, no control character, NFC, at most 255 bytes a part), and must resolve inside the root. An absolute path or `..` refuses the whole file.

### H. Export (plan §6.2 and §6.3)

- `backup/export.py` as a job (`backup_export`). Its total is the file count from the database, fixed before it starts. Missing fingerprints are computed during the export (at most 2 MiB each).
- Records per file (videos and their sidecars; never quarantine): `uid`, `name`, `category`, `root` (the root's path), `rel`, `status`, the match (`source`, `external_ids`, `title`, `year`, `season`, `episode`, `absolute`), `size`, `mtime`, `fingerprint`, `dev`, `inode` (trusted only on the same `install_id`), `locked` and `locked_by`.
- Rules: the naming pattern and preset; the routing rules; the library flags per root (`organize_in_place`, `deletions_allowed`, `new_titles`) (C9); the Files filters and column order (`files_prefs`); the locks (C8, C9). An allow-list of setting keys is read; no other key is read. Never: media bytes, thumbnails, stills, passwords, API keys, source credentials, session data, the History list, the journal.
- Writes `<data>/.mediamaster-tmp/export-<job id>.mmbackup`, then `GET /backup/export/{job_id}/download` (the same auth; the temporary file is removed after download or after a day). Changes no file and no setting; not a History change.

### I. Import plan (plan §6.4 to §6.7)

- `backup/plan.py` as a job (`backup_plan`). Reads and validates the file (§G), then for each record decides its outcome in this order: (1) same install (`install_id` equal), same device and inode, same size: proof; (2) the uid is in this database: the chain (§B) gives the place, proof as in §B; (3) exactly one existing file on disk inside the roots with the same size and fingerprint: proof; more than one is "cannot be told apart"; (4) otherwise not found. Never walk. A folder not checked since the backup was made: "This folder has not been checked since the backup was made. Scan first." and a Scan job offered.
- Outcomes and words exactly as plan §6.7's table. The plan's items are `job_item` rows; the outcome counts are exact; `GET /jobs/{id}/items?state=…` pages them.
- Folder mapping (plan §6.6): a backup root equal to one of this install's roots of the same category maps to it; any other asks, with the folders of that category or "Leave these files out". The answer is sent on apply as `folder_map`. The import never adds, removes or changes a folder path (flags are a rule, §6.7).
- Rules (C8): each rule in the backup that differs from the one in force is a section with "Now → In the backup", ticked by default. The naming pattern unticked shows "The next tidy may rename the files again".
- The plan's `preview_token` is stored in `params` (valid until applied or one day). Stale: 409 "Something changed since the preview. Preview again."
- `POST /backup/import` (multipart upload) → 202 `{job}`; its result holds `preview_token`, the counts and the first page of each outcome.

### J. Apply (plan §6.8)

- `POST /backup/import/apply {preview_token, rules, folder_map, choices}` → 202 `{job}` (kind `backup_import`).
- Order: the ticked rules are written first, each as its own journaled row (`setting` for settings and the Files prefs, `routing_rule` changes and the root flags as rows with the previous values in `src` and the new in `dst`); then the file moves, each through §B's restore step with its identity; then the `match` rows (`op = match`, previous and new JSON); then the `lock` rows.
- One change of kind `import`: title "Imported a backup from 12 Nov: 1,204 files renamed or moved", listing every step and every rule changed. Revert (window §C) puts every file, match and rule back, reversing the rows in reverse order.
- Stop between files: the files already placed stay, the rest untouched, the change is `partial`. A second import finishes the rest, and the outcomes are recomputed (placed files show "Already as in the backup").
- Importing the same backup twice finds everything already as in the backup and offers nothing.
- Locks checked again at run; a file locked, in use, or moved since the preview is refused with its words.

### K. API summary

- `POST /backup/export` → 202 `{job}`; `GET /backup/export/{job_id}/download`.
- `POST /backup/import` → 202 `{job}` (kind `backup_plan`).
- `POST /backup/import/apply {preview_token, rules, folder_map, choices}` → 202 `{job}`.
- `GET /jobs/{id}/items` pages the outcomes (from Part 2).

## Tests (write them first; watch them fail)

`tests/test_p10_follow.py` (restore), each on generated fixtures in `tmp_path`, with the tree and the journal compared before and after, and bytes compared by sha256:

- Sorted, then renamed by the user, then moved by a re-sort into another library folder, then renamed to the pattern. Restoring the first sort puts it back at its first name and place in one move. Repeat for each intermediate state.
- The same with the folder above renamed in between, and with sidecars.
- Moved and renamed outside the app with `os.rename`. Before a scan: "can't find, Scan first". After the scan: restored. Moved to another filesystem (a new inode; fingerprint proves it).
- Two byte-identical files where one went missing: both listed, nothing moved until one is chosen.
- Deleted outside the app: "can't find this file", nothing changed, the change stays as it was.
- Something sits at the earlier place: refused, nothing overwritten; "Restore as renamed" works.
- A change of 3 files where one was later moved: restoring the older change restores all 3; the newer change shows that file superseded, its other files untouched; reverting the restore brings the newer change back into effect for that file.
- A compressed file renamed, then "Restore original": the original is back, the compressed file is gone from its new place, and there is never a moment with neither.
- A file moved between preview and Apply makes the token stale; a locked file is refused; a restore of a restore works.
- A scan that finds a file moved outside the app keeps its `media_file` row, match and lock.
- Kill between journal and move at each step: recovery settles it and a second restore works.
- The window: a change outside the latest N is refused with its reason; a change inside it is restorable after moves and renames of its files.
- Legacy rows: a legacy row that cannot be proven says the §5.7 sentence and changes nothing.
- Phase 8's and Phase 9's revert, restore and overlap tests still pass, or each one that asserted the old refusal is rewritten to the new rule. List each in `session-notes.md` with its old and new wording.

`tests/test_p10_backup.py` (backup):

- Round trip: export; then rename files by hand, re-sort some into another library folder, rename a folder, change the naming pattern and tidy, and move and rename one file outside the app (then scan); import the backup. The preview lists exactly the moves that then run, and afterwards every file has the name, folder, library and match the backup recorded, with its sidecars.
- The export changes no file and no setting, contains no media bytes and no credential, key or session value, and its counts equal the database's. Its progress follows the accuracy sequence of Part 2.
- The plan step changes nothing (tree, settings and journal snapshots); without Apply nothing changes.
- A file in the backup deleted since is "not found"; a file added since is "not in the backup"; neither is touched; the other files are still put back.
- Something at a target path: that file is refused, nothing overwritten, the others are put back.
- Two byte-identical files with two places in the backup: both placed. Three copies for two places: nothing moves until the user picks.
- A file compressed since the backup is recognised through the journal and put back under its name and place. A file in quarantine is reported and stays there.
- A locked file is refused; a file locked or moved between preview and Apply is refused as stale.
- Rules: with the section ticked, the naming pattern, routing, filters and locks equal the backup's after Apply, and a tidy that follows renames nothing; unticked, no setting changes (C8).
- A backup whose TV folder is not configured here asks for the folder; with one chosen, files are placed under it; with "Leave these files out", none of them moves.
- The import is one History change; reverting it puts every file, match and rule back as before the import. Stop halfway leaves the placed files in History and the rest untouched; a second import finishes the rest.
- Importing the same backup again reports everything as already there and changes nothing.
- A truncated file, a wrong version, an oversized field, an absolute path and a path with `..` are each refused whole, changing nothing.
- Kill between journal and move during Apply: recovery settles it and a second import works.
- Planning an import of the scale fixture lists no directory (monkeypatch `os.scandir`).
- Backups of a file with a fingerprint that must be computed: the fingerprint is computed at most once per file.

## Check lines (`tools/check_phase10.sh`)

Replace the `part 4` SKIP line with a function `part4`:

1. follow: sort, rename, re-sort, pattern rename, each intermediate restore (`tests/test_p10_follow.py -k intermediate`)
2. follow: folder renamed in between, and sidecars (`-k folder or sidecar`)
3. follow: moved outside the app, scan, other filesystem (`-k outside`)
4. follow: identical files, deleted, occupied place (`-k ambiguous or deleted or occupied`)
5. follow: superseded steps and reverting the restore (`-k superseded`)
6. follow: compressed file renamed then restored (`-k compress`)
7. follow: stale token, lock, restore of a restore, scan keeps identity (`-k token or lock or identity`)
8. follow: kill at each step (`-k kill`)
9. follow: window and legacy rows (`-k window or legacy`)
10. backup: round trip (`tests/test_p10_backup.py -k round_trip`)
11. backup: export contents and no change (`-k export`)
12. backup: plan changes nothing and outcomes (`-k plan or outcome`)
13. backup: rules and folder mapping (`-k rules or folder`)
14. backup: refusals and malformed files (`-k malformed or refused`)
15. backup: apply, stop, revert, repeat (`-k apply or revert or repeat`)
16. migration 0014 upgrade and downgrade
17. Phase 8 and 9 revert tests (the rewritten ones) pass
18. parts 2 and 3 still pass (one item each: `tests/test_p10_activity.py -q`, `tests/test_p10_lock.py -q`)
19. `tests/test_single_deleter.py` still passes

Each item runs under the 180 s part budget; split with `-k`.

## Rules that apply (`FILE_MANAGER_PROMPT.md` §11, SPEC §13)

- Never overwrite: `rename_noreplace` for every move; restores too.
- The single deleter stays the only code that removes a media file.
- Resolve real paths and check they are inside the configured folders before every write.
- Journal before every write, with the file's identity.
- A file is restored only when proven to be the file the record is about. A guess is never acted on: no proof means "cannot be found", more than one candidate means the user chooses.
- A backup holds the record and never media. Importing one changes nothing until its preview is applied, never overwrites, moves a file only when proven, leaves alone every file the backup does not know, and is one revertible change in History.
- Preview mode is on by default and not weakened: every file-changing action has a plan step and a run step built by the same code and honours the token.
- Every planner checks locks when it plans and when it runs.
- Phase 9's verification gate is not relaxed or bypassed, including Pause, Stop, restart recovery and restore.
- Generated fixtures only, in `tmp_path` on Linux.
- No new dependencies. No library is walked to answer a request or to find a file.
- Do not push. Commit locally in logical steps: migration; follow and proof; the window and supersession; compress restore; recovery; the backup format; export; plan; apply; check lines and docs notes.

## Record in `session-notes.md`

- Decisions: the commit list; each place you chose differently from the plan, with why.
- Deviations from SPEC §17: the old refusal and its replacement, and each rewritten Phase 8 or 9 test with its old and new wording.
- Open questions: each choice C2 to C9 that the code makes (the default is built; say so: "built by default, waiting for Jalon").
- Do not edit the Phase log rows.

## Report (under 200 words)

Commit hashes; pytest counts per file; check lines and results; the rewritten old tests; what is unverified (a real move across filesystems, a 50,000-file backup, a second install); what Part 5 and Part 6 need (the restore and backup endpoints and their job kinds).
