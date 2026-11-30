# Phase 10, Part 4: History that follows the file (restore after moves and renames), and the backup of how the content is organized (export, import)

Run on: Haiku 5.5 (the 18:30Z model rule in `session-notes.md`; the file name keeps the phase table's name). Commit messages start `phase 10 part 4:` and end with the attribution lines the run's own system reminder gives. Never push. Do not start Part 5.

This prompt is standalone. The decisions are in `docs/plans/phase10-plan.md`: §5 (restore that follows the file), §6 (the organization backup), §10.1 (migration `0014`), §10.2 (the test list), §11.1 (what this part builds). Do not re-decide the plan. If something looks wrong, take the plan's choice and record the doubt under Open questions in `session-notes.md`.

Parts 2 and 3 are built and committed. Use them: the activity runner (`backend/mediamaster/activity/`: `start`, `checkpoint`, `claimed_by`), `sizes.py`, the identity columns, `filemgr/identity.py` (`identity_for`, `fingerprint`), `filemgr/locks.py` (`is_locked`), `filemgr/selection.py` (`resolve`), the `movedir` and `orig-<uid>` rows, the scan merge in `pipeline/scan.py`. Do not build a second job system or a second restore.

## Goal and done means

For any change the History setting still allows to be reverted, and for any file in quarantine, mediaMaster puts a file back under the name and in the place it had, from wherever it is now, proven to be the same file. The overlap refusal is replaced as §5.5 says. "Restore original" of a compressed file works after a rename or a move. A backup of how the library is organized can be exported; importing it puts the content back that way, as a previewed, applied, revertible change. Done means: the tests named under "Tests" pass, in the groups of "Check lines"; the check items of "Check lines" print PASS; migration `0014` upgrades and downgrades; Phase 8's and Phase 9's revert and restore tests pass or are rewritten as listed in `session-notes.md`; `tests/test_single_deleter.py` still passes.

## Read first

1. `session-notes.md`: the first three bullets under "## State"; the whole "## Build environment"; Decisions dated 2026-11-29T17:35Z and later.
2. `docs/plans/phase10-plan.md` §0, §2 (C2 to C9 and the defaults), §5 (all), §6 (all), §10, §11.1, §12.
3. `FILE_MANAGER_PROMPT.md` §9.1, §9.2 and §11 (the plan's §5 and §6 are its digest; the plan wins where they differ, and §12 of the plan records the staleness rule).
4. Parts 2 and 3 (see above).
5. The code this part replaces or extends: `history.py` (`guard`, `blockers`, `touched`, `chain_of` and `why_not`, `mark_reverted` at `:427-437`, `counts_of` at `:136-172`, `KINDS` at `:35`, `WINDOW_KINDS` at `:38`, `REVERTIBLE_KINDS` at `:39`, `REVERSIBLE_OPS` at `:46`, `WORKING` at `:131`, `Change()` at `:194`, `Change.journal` at `:209-220`, `token_of` and `check_token` at `history.py:94-115` (the token is the hash of the plan), `recover_interrupted` at `:812`, `_settle_pending` at `:718`, `_follow` at `:765`); `organize/apply.py` (`_inverse` at `:548`, `_run_steps` at `:913`, `_swap_out` at `:764`, `_roll_back` at `:823`, `plan_revert`, `revert_ops`, `undo_file`, `undo_batch`, `_REVIVED`, `rename_noreplace`); `api/history_routes.py` (`/history`, `/history/{id}/revert`, `/history/ops/{op}/revert`, the `with_newer` parameter); `compress/swap.py` (`_current_path` at `:659-672`, `replacement_problem` at `:675-691`, `_in_place` at `:694-707`, the purge call with `recheck=` at `:765`; the Restore original path is not in `swap.py`: it runs through `organize/apply.py` `_run_steps`, `_swap_out` and `_roll_back`, and `swap.py:522-580` holds `drop_asides`, `part_removable` and `discard_part`) and `compress/service.py` (`recover`); `organize/routing.py` (the `routing_rules` setting at `:34,44`, `save` at `:135-143`); the naming pattern and preset (the `setting` table); `models.py` (`Setting`, `Match`, `Identity`, `ChangeSet`, `JournalOp`); `maintenance.py` (`JOURNAL_DAYS`).
6. The Phase 8 and Phase 9 tests that cover revert, overlap (`guard`, `blockers`, `with_newer`), restore and compress restore: `grep -rln "guard\|with_newer\|blockers\|revert\|restore" tests/`. Each that asserts the old refusal is rewritten to the new rule (plan §5.5); the old and new wording of each goes in `session-notes.md`.

## What to build

### A. Migration `0014_restore_backup`

- `journal_op.superseded_by` String(32), nullable. Status `superseded` joins `pending`, `done`, `failed`, `undone`, and the existing `undoing`, `refused`, `rolled_back`, `purged`, `kept`.
- A `setting` key `install_id` (random hex, made on first need; not a migration).
- Downgrade drops `superseded_by`. Test both directions on a database with history and compress rows.

### B. Following a file (plan §5.2, §5.3)

Create `restore/follow.py` (keep the names; the plan names them `chain`, `prove`, `plan_restore`).

**`chain(uid, change_row) -> Place`**, where `Place` is `{path, size, mtime, fingerprint, dev, inode, row_ids, ended}`:

- Start at the change's own row for the file (the first step row of that file in the change, as the rules below define a step). The expected place is that row's `dst` (where the change left the file), with the row's size, mtime, fingerprint and dev and inode.
- Each step reads two indexed queries: the rows with the file's uid and `id > current` (`journal_op(uid, id)`), and the `movedir` rows with `id > current` whose `src` is a prefix of the expected place (`journal_op(op, id)`). Follow every row that ran on disk, in id order: status `done`, `undone` or `superseded`, and also `purged` or `kept` for a quarantine row. `undone` and `superseded` describe History, not the disk: the step did run, and the reversal or restore that came later is the next step. Skip `pending`, `failed` and `refused` rows. Follow `undoing` like `undone`, and `kept` on any row like `done`. Skip a `rolled_back` row together with the `rollback` row that reverses it (the pair cancels out). Keep the `orig-<uid>` restart rule below.
- A step applies only when its `src` equals the expected place (for `movedir`: the expected place lies under `src`). The first step that does not apply stops this chain, and the search goes on to step 3 below ("Finding the file"). "cannot be found" (§5.8) is the answer only when step 3 also finds nothing. Phase 9's purge never uses step 3.
- Rules per op:
  - `move`, `rollback` and `restore` set the expected place to `dst`.
  - `movedir` rewrites the expected place: `dst + expected[len(src):]`.
  - `swap_in` applies only when the expected place equals the `src` of the `quarantine` row with the same `unit` and `batch` (the `orig-<uid>` row, whose `src` is the original's path). The `swap_in` row's own `src` is the `.mm-compress.part` path, as Phase 9 writes it (`swap.py:247`), and is never compared. It sets the expected place to `dst` and the expected size, mtime and fingerprint. (Before this rule, every compressed file ended "cannot be found" at once.)
  - `aside` ends the chain with `ended = "set_aside"`: Phase 9 has set the file aside into quarantine. `swap_out` removes that copy; it is not a place step and never ends or breaks a chain. A `restore` whose `src` is the `dst` of an earlier `orig-<uid>` `quarantine` row (the original brought back, below) starts the chain again at its `dst`, with its own size, mtime and fingerprint, because the chain ended at `aside`.
  - `copy`, `hardlink`, `symlink` are never steps of the source's chain. They carry the new file's uid, and the chain never reads them.
  - Rows of the `orig-<uid>` identity are never steps of the file's chain.
  - `quarantine` of the file's own uid (a delete or a duplicate removal) sets the expected place to its `dst`, the quarantine path. From there the file is in quarantine and is proved by `quarantine_copy_problem` (below).
  - Rows of kinds `compress` are followed only by the rules above (`swap_in`, `aside`, `swap_out`, `rollback`); the original's `orig-<uid>` rows are never followed (above).
  - **Steps:** `move`, `restore`, `rollback`, `movedir`, `swap_in`, `aside`, `quarantine`, `delete`. `delete` ends the chain as a permanent delete (`ended = "deleted"`, §5.8). `uncopy`, `unhardlink` and `unsymlink` end the chain of the copy they remove (`ended = "removed"`). A removal row keeps the copy row's `dst`, which is the copy's place (`organize/apply.py:939-941` writes the copy row's own paths for it), so it matches on `dst` and applies only when that is the expected place. A `copy`, `hardlink` or `symlink` row with `undoes` set (the redo written when an Undo of such a removal is reverted) starts the chain of its uid again at its `dst`, as the `restore` of an `orig-<uid>` copy does, whether or not the chain had ended. An ended `removed` chain answers "mediaMaster removed this copy; the original is still at <source>." Every other op is skipped: it never moves the expected place and never ends the chain. Skipped ops are `mkdir`, `rmdir`, `nfo`, `unnfo`, `match`, `lock`, `setting` and `swap_out`. `copy`, `hardlink` and `symlink` are never read by the source's chain (their rows carry the new file's uid); each is the start row of its own new file's chain. Without this, a `mkdir` written with the file's uid (`apply.py:124`) would be read as the file's first step and stop the chain.
  - **A `rollback` is a step only when its `undoes` row is a step taken in this chain.** A `rollback` whose `undoes` row is `rolled_back`, `failed`, or of the `orig-<uid>` identity (the swap's `rollback` rows, `swap.py:253, 322`) is skipped: it put the file back where the chain already has it.
  - **The change's own row for the file** is the first row of that file in the change whose op is a step. Never a `mkdir`.
  - **The `movedir` test** is `expected == src or expected.startswith(src + "/")`. In SQL it is written with `LIKE … ESCAPE`, escaping `%` and `_` in the path, because media names often contain `_` (an unescaped `_` matches any character).
- **Legacy rows** (no uid, written before Part 3): followed by `media_file_id` and by path equality, as today (`op` rows of that media file). The proof is size and mtime (§5.7).

**`prove(place)`**: the file exists at `place.path` and its size equals `place.size`, and either its mtime equals `place.mtime` or its fingerprint equals the expected fingerprint (computed now, at most 2 MiB). The expected fingerprint is the row's `fingerprint`, else its `hash`: Phase 8 and Phase 9 rows carry their fingerprint in `hash`, and a row of a backfilled change may hold a whole-file hash, which is compared through `quarantine_copy_problem(…, full_hash_ok=True)` only. If the size differs, or the mtime differs and no fingerprint was recorded, the answer is "changed" (§5.8 words: "This file was changed after that change. Confirm that this is the file to restore its name and place.", offered as Confirm, and only for a file outside quarantine). If the place is inside `.mediamaster-trash`, use `quarantine_copy_problem` (`duplicates/executor.py:501-523`) unchanged, and never offer Confirm.

**Finding the file when the chain does not prove it** (plan §5.3 step 3). Look up `media_file` by the uid: if the scan merge (Part 3) kept the uid on the row, the row's current path is where the file is; prove it. If no live row has this uid, the row of the uid with `gone_at` set is the subject. Candidates are live rows (`gone_at` null) created or merged after the file's last journaled place, inside the roots. Dev and inode rank candidates, and each candidate is proved as above. Exactly one proven candidate is proof. More than one is "cannot be told apart". Never walk. If the candidate's folder was not checked since the file went missing, answer "mediaMaster can't find this file yet. Scan <folder>, then try again." and offer Scan (a job).

**Words** (plan §5.8, copy exactly): "mediaMaster can't find this file. It is not where it was left and no scanned file matches it."; "More than one file matches this one: <list with paths>. Choose which to restore."; "Something else is at the original place, so this file is not restored." with "Restore as '<name> (restored).<ext>'"; "The original folder is not one of your folders. Restore to…"; "Locked: unlock it first."; "In use by a running job: <title>. Wait or stop it."; "This was deleted permanently and can't be restored."; "The copy in quarantine is missing or changed, so it can't be restored."; "The file is now on another drive than its earlier place, so it can't be moved back safely."; "This change was made before mediaMaster recorded file identities. It can be restored only while the file is still where the change left it." (legacy, unproven).

**`plan_restore(change_id, file_selection, mode, folder, pick, confirm_changed)`**: per file, one move from the found place to the original place (the change's own `src` for that file). Missing parents are made again inside the roots (`mkdir` rows). Sidecars move with the video, each by its own chain (not by stem). Folders left empty by the move are removed (`rmdir`). `rename_noreplace` for the move. A case-only restore (the earlier name differs only in case) runs the two steps of plan §5.4 through the hidden name, and its target check does not count the file itself as something else at the original place. The original place is the change's own `src` for the file, rewritten through each `movedir` row with a higher id whose `src` is a prefix of it (the §B prefix test), whether or not the file's chain passed through that `movedir`. This is the same rule as §D for a compressed original. The folder is never made again under its old name, and the preview says "restored to the folder's new name <name>". Test `test_quarantine_restore_after_folder_rename_goes_to_new_folder`. The preview lines are "From (where it is now) → To (where it was)". The plan is the same code run and preview (SPEC §17.1); its token is the hash of the plan (`token_of`).

**Who does what, so that nothing is built twice.** `plan_restore` finds each file's place (the chain and the proof above) and builds the steps. The moves are run by the existing executor, `revert_ops`'s `_run_steps` and `_roll_back` (`organize/apply.py`), given `_Inverse` steps whose `src` is the place found. There is no second restore executor. The steps `_run_steps` writes are the same kinds as today, with identity added.

- The restore is one change of kind `restore`. Its rows carry the file's identity, so a restore of a restore works.
- Runs as a job (kind `restore`), started through `runner.start` with `lock_keys` (the `lr:<id>` or `wr:<id>` of each root its steps touch, in sorted order), as Part 3's intro requires for every writer job. Stop leaves the change `partial`; the done steps stay in History and are revertible.

**Routes (I11).** Built here:
- `POST /history/ops/{op}/restore` with `{mode: "original" | "renamed" | "to_folder", folder?, pick? (a media id among several), confirm_changed?: true, preview, preview_token}`.
- `POST /history/{change}/restore` with the same body, for every file of a change.
- `POST /quarantine/restore {selection | op_ids, mode, folder?, preview, preview_token}`. Mode `renamed` gives "<name> (restored).<ext>", with a number when that is taken too. Mode `to_folder` is limited to the configured roots. The compressed file's original uses the Phase 9 rules through §D. One change of kind `restore`. Works for any recorded file still in quarantine, inside the window or not.
- `POST /items/restore {selection, mode, ...}`: the same plan for a selection of Files items (their latest change).
- `GET /history` gains: `file=<uid>` and `folder=<path>` filters (a change that touched the file or any file under the folder); for each file step, `now_at` (the path where it is now, when it differs from where the change left it); `superseded` (boolean) on a change whose file steps are all superseded or partly. `file=` returns every change of that file, oldest to newest, following it through its renames and moves (the chain's rows), so "Show history" can list them.
- `POST /history/{id}/revert` and `POST /history/ops/{op}/revert` keep working on top of the same plan.
- The `with_newer` parameter is accepted and ignored on every route; say so in the OpenAPI description.

### C. The overlap rule is replaced (plan §5.5; C2 and C3)

- **Window (C2).** A change can be reverted while it is among the latest `history_keep` changes of the kinds `sort`, `sort_auto`, `duplicates`, `undo`, `rename`, `remove`, `import`, `restore`, is `done` or `partial`, and is not reverted, backfilled or a permanent delete. Compress keeps its Phase 9 rule. Moves and renames after the change do not affect it. A `restore` change takes a window place only when it is made of `move` rows (the History code bullet below). A change with an `aside` or `swap_out` row (Phase 9's Restore original) takes none.
- **Restore past newer changes (C3).** Restoring a file to an earlier place marks, for that file only, its later rows that are file-place rows (`move`, `quarantine`, `restore`, and a `swap_in` only when it is not part of a compress change) as `superseded` with `superseded_by` = the restore's batch. The restored change's own row for that file becomes `undone`. The restore's own rows are new `done` rows.
- **Never superseded:** compress rows of any kind (`swap_in`, `aside`, `swap_out`, `rollback`, the original's `quarantine`); `match`, `lock`, `setting`; `movedir` (a folder rename is shared by other files; the chain follows it by prefix). Restoring past a compress moves the compressed file; only Phase 9's Restore original brings the original back.
- **Reverting the restore** sets its `superseded_by` rows back to `done`, which brings the newer changes back into effect for that file (as `_REVIVED` does for undo).
- **History code.** Part 3 has already added `rename` and `remove` to `KINDS`, `WINDOW_KINDS`, `REVERTIBLE_KINDS` and `WORKING` (P3 §F). This part adds `import` to `KINDS` (`history.py:35`), `WINDOW_KINDS` (`:38`) and `REVERTIBLE_KINDS` (`:39`); and `WORKING` gets "Importing a backup". `restore` joins `WINDOW_KINDS` and `REVERTIBLE_KINDS` for a change made of `move` rows only (the restore of §B to an earlier place). **A change with a `restore` row is not revertible, and no reversal row is written for a `restore` row** (decided at the fifth review, plan §5.5; `_inverse` keeps refusing it). Such a change brought a file back from quarantine (a Quarantine restore, a duplicates Restore, or Phase 9's Restore original). `window_ids` leaves it out, and `why_not` refuses it with NOT_REVERTIBLE_RESTORE, the words of plan §5.5 (the same words are in plan §9.7). A reversal row would be a `quarantine` row with `undoes`, and as written it leaves two `done` quarantine rows of one file; the purge protects a row only while its own change is in the window, so it could delete a copy whose delete change is still revertible. A change with an `aside` or `swap_out` row is refused with NOT_KIND, as today. `REVERSIBLE_OPS` never gains `restore`. Tests `test_restore_original_not_in_window_and_not_revertible` and `test_quarantine_restore_is_not_revertible`. Without the `WINDOW_KINDS` entries, a restore or an import is refused "Too old to revert" from the moment it is made. `Change()` (`:189`) accepts them. `mark_reverted` (`:427-437`) and `counts_of` (`:136`) learn `superseded`: a change whose rows are all superseded is not marked reverted by the restore that superseded it, and keeps its counts.
- **Removed from the revert path:** `guard`, `blockers`, `touched`, `chain_of`. `history.why_not` keeps the window and the permanent-delete rules. The UI's "Revert both" becomes "Revert the newer changes first", a link only (Part 5).
- **Kept:** the check that a step's `src` is free, and the check that nothing sits at the original place (§5.8).
- The Phase 8 tests that asserted the overlap refusal are rewritten to the new rule. Each rewritten test is listed in `session-notes.md` with its old and new wording.

### D. Compress restore after a rename or move (plan §5.6)

- "Restore original" finds the compressed file by the file's uid (the chain gives its place and proof), not by the swap's path. Order, as Phase 9 does it (N-I7): (1) the compressed file is set aside into quarantine (`aside`); (2) the original comes back from its `orig-<uid>` quarantine copy to where it was: a `restore` row with the file's uid, whose `src` is that copy and whose size, mtime and fingerprint are the original's (no `swap_in` is written, so a revert never runs `_swap_out` on it); (3) the set-aside copy is removed last (`swap_out`). If (2) fails, (1) is rolled back. The quarantine lock, the "compressed file was changed" refusal and the verification gate are unchanged. There is never a moment with neither file.
- **Replace** `swap._current_path` (`compress/swap.py:659-672`) and `_in_place` (`:694-707`) with the chain of §B. `replacement_problem` (`:675-691`) is replaced too, by the rule below. They follow only `move` rows that are `done`, by path text, and do not see `movedir`, `restore` or `superseded` rows. Say so in `session-notes.md`.
- **Purge** (Phase 9's purge path, the call with `recheck=` at `compress/swap.py:765`): an original is purged only when the chain gives the compressed file's place and `quarantine_copy_problem(place, size, mtime, fingerprint)` is None there, that is size, mtime and fingerprint all equal, as Phase 9 requires today. `prove`'s "mtime or fingerprint" rule never permits a purge: the fingerprint reads only the first and last 1 MiB, so a same-size edit in the middle would pass it. Otherwise the original stays, with the words "the compressed file is gone" or "the compressed file was changed". The re-check at run time for each file (`recheck=`) is kept. A test: a compressed file whose middle is edited (same size and same fingerprint, the edit's new mtime) keeps its original; `prove` alone would have passed it.
- **Where the original goes after a folder rename.** "Where it was" is the `orig-<uid>` `quarantine` row's `src`, rewritten through each `movedir` row after that row whose `src` is a prefix of it (the prefix test of §B). Its name is the original's own name, not the compressed file's current name. The folder is never recreated by guess. If that place is occupied, the step is refused as OCCUPIED and nothing moves; the preview shows the place. Test `test_compress_folder_renamed_then_restore_original_goes_to_new_folder`.

### E. Legacy rows (plan §5.7)

- A row with no uid is followed as before by `media_file_id` and path. Its proof is size and mtime. A restore of an unprovable legacy row says the §5.7 sentence and changes nothing. No bulk backfill: the fingerprint of a legacy row is computed lazily, only when a restore needs it and the file is still where the row left it.

### F. Recovery

- `history.recover_interrupted` understands every new op and status: `movedir`, `swap_in`, `aside`, `swap_out`, `rollback`, `match`, `setting`, `lock`, `superseded`, and the `copy` partial (discarded through `discard_partial`). The `movedir` settling (a folder at `dst` and none at `src` means done, and the prefix rewrite of rows and locks) is Part 3's (P3 §F); this part's recovery tests cover the rows of restores and imports, including `setting`, `match` and `lock` (§J). Test a kill between journal and move at each step; recovery settles it; a second restore works.

### G. The backup format (plan §6.1)

- `backup/format.py`: gzip-compressed JSON Lines, UTF-8, Python standard library only. Lines, in order: the header `{"type":"header","format":"mediamaster-backup","version":1,"created_at","app_version","install_id","counts":{"files":N,"rules":M},"roots":[{"category","path","new_titles","organize_in_place","deletions_allowed"}]}`; one `{"type":"file", …}` line per file; one `{"type":"rule","key","value"}` line per rule; the trailer `{"type":"trailer","lines":L,"sha256":"<hex of the uncompressed bytes of lines 1 to L>"}`.
- Limits, refused whole: the uncompressed file at most 512 MiB; a line at most 64 KiB; a string at most 4 KiB; a path at most 4,096 bytes; the header's counts equal the lines read.
- Reading: gzip, then line by line. A missing or mismatched trailer: "This backup is incomplete or damaged. Nothing was changed." An unknown version: "This backup was made by a newer mediaMaster. Update mediaMaster to import it."
- Every field is validated for type and length. Nothing in it is executed. A path is rebuilt from a configured root of this install plus `rel`; every part of `rel` passes the name rules (no `..`, no leading `/`, no drive letter, no control character, NFC, at most 255 bytes a part) and the result must resolve inside the root. An absolute path or a `..` refuses the whole file.

### H. Export (plan §6.2, §6.3)

- `backup/export.py` as a job (kind `backup_export`). Its total is the file count from the database, fixed before it starts. Missing fingerprints are computed during the export (at most 2 MiB each).
- Records per file (videos and their sidecars; never quarantine): `uid`, `parent_uid`, `name`, `category` (`movie`, `tv`, `anime` or `new`), `root` (the root's path), `rel` (NFC), `status`, the match (`source`, `external_ids`, `title`, `year`, `season`, `episode`, `absolute`), `size`, `mtime`, `fingerprint`, `dev` and `inode` (trusted only on the same `install_id`), `locked` and `locked_by`.
- Rules (C8, C9): the naming pattern and preset (the `naming` setting); the routing rules (the `routing_rules` setting, whole value); the library flags per root (`organize_in_place`, `deletions_allowed`, `new_titles`), by root path; the Files filters and column order (`files_prefs`); the locks on files and folders (as `locked`). An allow-list of setting keys is read; no other key is read. Never: media bytes, thumbnails, stills, passwords, API keys, source credentials, session data, the History list, the journal, the install's private settings.
- Writes `<data>/.mediamaster-tmp/export-<job id>.mmbackup`, then `GET /backup/export/{job_id}/download` (the same auth). The temporary file is removed through `executor.discard_app_file` after download or after a day. Changes no file and no setting; not a History change; preview mode does not apply. The confirmation text says when each library was last checked (that is the web's job, Part 5; the API returns `checked_at` per root in the header).

### I. Import plan (plan §6.4 to §6.7)

- `backup/plan.py` as a job (kind `backup_plan`). It reads and validates the file (§G), then decides each record's outcome in this order:
  1. Same install (`install_id` equal), same device and inode, then proof (§B `prove`'s size and mtime-or-fingerprint rule). Dev and inode rank only.
  2. The uid is in this database: the chain (§B) gives the place; proof as in §B.
  3. Live `media_file` rows (`gone_at` null) inside the roots with the record's size, whose fingerprint (computed now if null, and stored on the row) is equal. Group the records and the candidate rows by (size, fingerprint).
     - A group with as many candidates as records is paired: each candidate already at a record's target gets that record (`already`); the rest are paired in path order (`move`). Identical copies therefore place with the fewest moves.
     - A group with fewer records than candidates, or more records than candidates, makes every record of the group `ambiguous`, listing the candidates. Nothing moves until `choices` gives each record one candidate, no candidate twice, or `null` (that record is left out).
     - Test `test_two_places_two_copies_placed_three_copies_two_places_user_picks` follows these rules.
  4. Otherwise: not found.
  Never walk, and never read a directory to find a candidate: the candidates are `media_file` rows. A folder not checked since the backup was made: "This folder has not been checked since the backup was made. Scan first." and a Scan job offered.
- A sidecar record is planned only as a follower of its video's move, and its target name comes from its own record (I8).
- Outcomes and words exactly as plan §6.7's table. Each outcome is written to `job_item.outcome` with one of the thirteen keys listed in plan §3.1 (`already`, `move`, `match`, `not_found`, `in_quarantine`, `ambiguous`, `refused_target`, `refused_locked`, `refused_busy`, `refused_fs`, `not_in_backup`, `unchecked`, `stale`). `GET /jobs/{id}/items?outcome=` pages them. The counts are exact.
- **Folder mapping** (plan §6.6): a backup root equal to one of this install's roots of the same category maps to it. Any other root is asked about: "The backup's TV folder /mnt/media/TV is not one of your folders. Use which folder?", with the configured folders of that category or "Leave these files out". The answer goes on apply as `folder_map`. The import never adds, removes or changes a library folder's path.
- **Rules** (C8): each rule in the backup that differs from the one in force is a section, "Now → In the backup", ticked by default. The naming pattern when unticked shows "The next tidy may rename the files again".
- **Routing rules** are written only through a function that refuses any destination that is not a configured root (so an import never adds a library folder, I9).
- **Token** (N-B1): the plan's `preview_token` has two parts (plan §6.8). `inputs_token` is the hash of the backup file's SHA-256 with the `rules`, the `folder_map` and the `choices`; a choice made in the preview (a folder, a candidate, a rule ticked or unticked) builds a new plan and a new `inputs_token`. Each planned file step stores its `step_token` in its `job_item`. The uploaded backup is kept at `<data>/.mediamaster-tmp/import-<job>.mmbackup` until Apply or for one day.
- `POST /backup/import` (the raw file as the request body, `application/octet-stream`; not multipart, which would need a dependency the app does not carry) → 202 `{job}` (kind `backup_plan`, `?async=true`, or the compatibility rule of Part 2). Its result holds `preview_token`, the counts and the first page of each outcome.

### J. Apply (plan §6.8)

- `POST /backup/import/{plan_job_id}/plan {rules, folder_map, choices}` → 202 `{job}` (kind `backup_plan`). It re-plans from the upload kept for `plan_job_id`, and its result holds the new `preview_token`. 404 when the upload is gone, with the words "This preview has expired. Upload the backup again."
- `POST /backup/import/apply {plan_job_id, preview_token, rules, folder_map, choices}` → 202 `{job}` (kind `backup_import`, started through `runner.start` with `lock_keys` for each library root it writes to, sorted). The shapes: `rules` is a list of the rule keys left ticked; `folder_map` is `{"<backup root path>": <library_root id> | null}` (null leaves those files out); `choices` is `{"<record uid>": <media_file id> | null}`.
- **Staleness (N-B1):** the job checks `inputs_token` first and refuses the whole apply with 409 "Something changed since the preview. Preview again." when it differs. Then, per file, it rebuilds the step and compares its `step_token`; a step whose token differs, or whose file is now locked, claimed or moved, is refused for that file only, with outcome `stale` and the words "This file changed since the preview. Preview again to include it."; the other files go ahead (prompt §9.2).
- **Order:** the ticked rules are written first, each as a journaled `setting` row: a setting or the Files prefs with the previous value in `src` (the key, a tab, the previous value as JSON) and the new in `dst`; `routing_rules` as one `setting` row with key `routing_rules`; each library flag as a `setting` row with key `root:<id>:<flag>`. Then the file moves, each by §B's restore step with its identity. Then the `match` rows (previous and new match as JSON). Then the `lock` rows.
- One change of kind `import`, title "Imported a backup from <date>: <n> files renamed or moved", listing every step and every rule it changed. Revert (window, §C) puts every file, match and rule back by reversing the rows in reverse order. A `setting` row is put back only while the current value equals its `dst`; otherwise that row is refused with "This setting was changed after the import, so it is left as it is".
- Stop between files: the files already placed stay (in History), the rest stay untouched, the change is `partial`. A second import finishes the rest; its outcomes are recomputed, and placed files show "Already as in the backup".
- Importing the same backup twice finds everything already as in the backup and offers nothing to apply.
- Locks checked again at run. A file locked, in use, or moved since the preview is refused with its words.
- **Revert of an import (I8).** `_inverse` and `_run_steps` (`organize/apply.py`) gain three cases, each journaled first with `undoes`: `setting` writes `src`'s value back, while the current value equals `dst`'s, else it is refused with the words above; `match` writes the previous match from `src` (JSON); `lock` sets the previous lock state from `hash`. `movedir`, `setting`, `match` and `lock` join `REVERSIBLE_OPS` (`history.py:46`; `restore` never does, §C), so `mark_reverted` counts them; without that, an import that changed only rules would be marked reverted at once. `_settle_pending` (`history.py:718`) settles `setting`, `match` and `lock` as database-only rows: `done` when the database shows `dst`, otherwise `failed`. A `setting` row whose key is `root:<id>:<flag>` (a library flag: `organize_in_place`, `deletions_allowed` or `new_titles`) reads and writes the `library_root` column `<flag>` of root `<id>`, not the `setting` table; the same write-back test applies. The import's flag rows use these keys, and the naming pattern (`naming`), the routing rules (`routing_rules`) and the Files prefs (`files_prefs`) are ordinary `setting` rows.
- **Re-plan (I7).** A choice made in the preview (a folder, a candidate, a rule ticked or unticked) calls `POST /backup/import/{plan_job_id}/plan {rules, folder_map, choices}` (§K). It re-plans from the kept upload and returns a new `preview_token`. Apply then takes `plan_job_id`, that token, and the same `rules`, `folder_map` and `choices`.

### K. API summary (this part)

- `POST /backup/export` → 202 `{job}`; `GET /backup/export/{job_id}/download`.
- `POST /backup/import` → 202 `{job}` (kind `backup_plan`).
- `POST /backup/import/{plan_job_id}/plan {rules, folder_map, choices}` → 202 `{job}` (kind `backup_plan`; the re-plan).
- `POST /backup/import/apply {plan_job_id, preview_token, rules, folder_map, choices}` → 202 `{job}` (kind `backup_import`).
- `GET /jobs/{id}/items?state=&outcome=` pages the outcomes (Part 2's route, Part 4's values).

## Tests (write them first; watch them fail)

One pytest call per group of "Check lines". Each test name is required; the check script finds it by id in the junit file. Each restore test compares the tree and the journal before and after, and compares bytes by sha256.

`tests/test_p10_follow.py`:
- `test_sort_rename_resort_pattern_each_intermediate_restore`: sorted, renamed by the user, moved by a re-sort into another library folder, renamed to the pattern; restoring the first sort puts it back at its first name and place in one move; repeat for each intermediate state.
- `test_folder_renamed_in_between_and_sidecars`
- `test_moved_outside_app_needs_scan_then_restores`: `os.rename` outside the app; before a scan "can't find, Scan first"; after the scan, restored.
- `test_moved_to_new_inode_found_by_fingerprint`: copied and the original removed outside the app, so the inode is new on the same filesystem; found by size plus fingerprint. (A real move across filesystems is refused with the §5.8 words; that is not tested here.)
- `test_identical_files_one_missing_lists_both_and_moves_nothing`
- `test_deleted_outside_app_says_cannot_find`
- `test_occupied_place_refused_then_renamed_works`
- `test_superseded_steps_and_revert_of_restore`: a change of 3 files where one was later moved: restoring the older change restores all 3; the newer change shows that file superseded, its other files untouched; reverting the restore brings the newer change back into effect for that file.
- `test_compress_renamed_then_restore_original_never_neither`
- `test_compress_folder_renamed_then_purge_waits_for_proof` (the B1 test: compress, rename the folder, purge; the original is purged only when the compressed file is proven in place)
- `test_token_stale_lock_refused_restore_of_restore`: a file moved between preview and Apply makes the token stale; a locked file is refused; a restore of a restore works.
- `test_scan_keeps_match_and_lock_after_outside_move`
- `test_kill_at_each_step_recovers`
- `test_window_and_legacy_rows`: a change outside the latest N is refused with its reason; a change inside it is restorable after moves and renames of its files; a legacy row that cannot be proven says the §5.7 sentence.
- `test_chain_stops_when_src_is_not_expected_place`: a broken chain with no live row goes on to step 3, which finds nothing, and then answers "cannot be found" and changes nothing.
- The chain-rule walk-through (plan §5.11): each case is a test, named as in the plan's table, on generated fixtures, with the tree and the journal compared before and after and bytes equal by sha256:
  - `test_walk_plain_sort_restores_in_one_move` (case 1)
  - `test_walk_sort_rename_resort_pattern` (case 2): restore of each change, from each state
  - `test_revert_newer_then_older_follows_reversal` (case 3): sort, rename, revert the rename, revert the sort; one move back to the first place
  - `test_walk_compress_swap_then_folder_rename` (case 4)
  - `test_restore_original_after_extension_change_chain_restarts` (case 5): `.avi` to `.mkv`, Restore original, then restore the earlier sort; the chain ends at the original's path
  - `test_walk_delete_then_quarantine_restore` (case 6): the restore change is refused NOT_REVERTIBLE_RESTORE; the delete change answers 'already at its place'; deleting the file again works
  - `test_walk_case_only_rename` (case 7): restore through the hidden name; the scan does not list the hidden name; a kill between the two steps is finished by recovery
  - `test_walk_hardlink_and_copy_sort` (case 8): each copy's chain starts at its row; each reversal ends its chain, and runs only while the source is in place
  - `test_walk_sorted_video_with_sidecar` (case 9)
  - `test_walk_compressed_after_original_purged` (case 10)
  - `test_walk_undo_revert_then_restore` (case 11)
  - `test_quarantine_restore_after_folder_rename_goes_to_new_folder` (case 12)
  - `test_walk_hardlink_undo_revert_then_restore` (case 13): the removal matches on its `dst`, the redo row restarts the chain, and the restore removes the link only while the source is in place
- `test_revert_newer_then_older_follows_reversal` and `test_restore_original_after_extension_change_chain_restarts` are the two blocker tests of review 4; both must fail on the old rule.
- `test_restore_original_not_in_window_and_not_revertible`: a restore change with an `aside`, `swap_out` or `restore` row takes no window place; its revert is refused with NOT_KIND (`aside`, `swap_out`) or NOT_REVERTIBLE_RESTORE (`restore`). `test_quarantine_restore_is_not_revertible`: the file stays where the restore put it, deleting it again is a new `remove` change, and a restore of an earlier state still works.
- `test_kind_sets_after_part4`: `KINDS`, `WINDOW_KINDS`, `REVERTIBLE_KINDS` and `REVERSIBLE_OPS` equal the table of plan §5.2 (Part 3 and Part 4 rows).
- `test_compress_folder_renamed_then_restore_original_goes_to_new_folder`: compress, rename the folder, Restore original: the original goes to the folder's new name, not to the old one; an occupied place refuses and moves nothing.
- `test_copy_rows_never_in_source_chain`
- `test_movedir_followed_by_prefix_and_not_superseded`
- `test_quarantine_copy_changed_refused_no_confirm`
- The quarantine restore tests of the phase prompt's §10 list (they are Part 4's, because the restore is built here; they are in this file, group 1):
  - `test_quarantine_restore_byte_identical_with_sidecars`: sha256 of the restored file and its sidecars equals the quarantined bytes;
  - `test_quarantine_occupied_refused_then_renamed_works`: an occupied original path is refused, nothing overwritten; "Restore as '<name> (restored).<ext>'" then works;
  - `test_quarantine_restore_to_other_folder`: "Restore to…" another configured folder; a folder outside the roots is refused;
  - `test_quarantine_restore_outside_window`: a removal older than the revert window still restores;
  - `test_restored_duplicate_reopens_group`: a restored duplicate re-opens its duplicate group (SPEC §17.4);
  - `test_compressed_original_listed_and_restored_by_phase9_rules`: a compressed file's original in quarantine is listed and restored through Phase 9's rules (§D).
- `test_chain_through_compress_swap_and_skipped_ops`: a compressed file's chain continues through its `swap_in` whose `src` is the `.mm-compress.part` path; a `mkdir` and a `nfo` written with the file's uid are skipped; the swap's `rollback` rows (`orig-<uid>`) are skipped.
- `test_prefix_test_escapes_underscore`: a folder `a_b` does not claim the files of a folder `aXb`.
- `test_compress_middle_edit_with_same_fingerprint_keeps_original`: §D's purge rule (all three values equal), with the edit's new mtime.
- `test_rules_only_import_is_not_marked_reverted_at_once`: an import that changed only a rule is counted by `mark_reverted` through its `setting` row, and is revertible.
- `test_replan_then_apply_uses_new_token`: a choice in the preview re-plans with `POST /backup/import/{plan_job_id}/plan`; Apply with the old token is refused with 409, with the new token it runs.
- `test_apply_after_upload_expired_404`: the words of §K.

`tests/test_p10_backup.py`:
- `test_round_trip_rename_resort_folder_pattern_outside_move`: export; rename files by hand, re-sort some into another library folder, rename a folder, change the naming pattern and tidy, move and rename one file outside the app (then scan); import; the preview lists exactly the moves that then run; afterwards every file has the name, folder, library and match the backup recorded, with its sidecars.
- `test_export_changes_nothing_and_holds_no_secret`: no change to files or settings; no media bytes; no credential, key or session value; counts equal the database's; progress follows the accuracy sequence.
- `test_plan_changes_nothing_and_outcomes_are_exact`
- `test_not_found_and_not_in_backup_untouched`
- `test_target_occupied_refused_others_placed`
- `test_two_places_two_copies_placed_three_copies_two_places_user_picks`
- `test_compressed_since_backup_recognised_through_journal`
- `test_quarantine_reported_and_stays`
- `test_locked_refused_and_stale_when_locked_or_moved`
- `test_stale_step_refused_alone`: one file of an import changes between preview and Apply: that file is `stale` with its words, and the other files are placed.
- `test_rules_ticked_equal_backup_unticked_changes_nothing`
- `test_tv_folder_not_configured_asks_then_places_or_leaves_out`
- `test_import_is_one_change_and_revert_restores_all`
- `test_stop_halfway_then_second_import_finishes`
- `test_import_twice_reports_already_and_changes_nothing`
- `test_truncated_wrong_version_oversized_absolute_dotdot_refused_whole`
- `test_kill_between_journal_and_move_during_apply_recovers`
- `test_plan_of_scale_fixture_lists_no_directory` (`os.scandir` monkeypatched to fail)
- `test_fingerprint_computed_at_most_once_per_file`
- `test_setting_revert_refused_after_user_change`

`tests/test_p10_migration.py` (extend the Part 3 file):
- `test_0014_upgrade_and_downgrade`

Rewritten Phase 8 and Phase 9 tests keep their names and are listed in `session-notes.md`.

## Check lines (`tools/check_phase10.sh 4`)

The script runs one pytest call per group below (each under 180 s on 2 CPUs), each with `--junitxml`, and prints one line per required test id: `PASS  part 4: <id>`, `FAIL  part 4: <id>` (with the first lines of its failure, or "not run" when the id is missing), or `SKIP  part 4: <reason>`. The groups:
1. `tests/test_p10_follow.py`, one call;
2. `tests/test_p10_backup.py`, one call;
3. the Part 3 files a restore or an import depends on: `tests/test_p10_lock.py`, `tests/test_p10_identity.py` and `tests/test_p10_migration.py` (which holds `0013` and this part's `0014`), one call;
4. the Part 2 files: `tests/test_p10_activity.py`, one call; `tests/test_p10_sizes.py`, one call;
5. the rewritten Phase 8 and 9 overlap tests, one call, named by node id: `tests/test_history.py::test_overlap_blocks_the_older_change_and_revert_both_works`, `tests/test_compress_history.py::test_overlap_sort_then_compress`, `tests/test_compress_history.py::test_compress_change_is_blocked_by_a_newer_sort_of_the_new_file`, `tests/test_phase8_review.py::test_old_undo_endpoints_refuse_too_old_backfilled_and_overlapping`. Before the Part 4 commits, run `grep -rln "newer change\|with_newer" tests/` and add any further test that asserts the old refusal to this group and to `session-notes.md`; the list is final when the grep finds nothing else;
6. `tests/test_single_deleter.py`, as one item.

Required ids: every test name above, `test_0014_upgrade_and_downgrade`, the ids of groups 3 to 6. Split a group into calls that name the tests as pytest node ids (`tests/test_p10_follow.py::test_chain_stops_when_src_is_not_expected_place`), never by `-k` substring, only if one call would pass 180 s. A node id that matches nothing is a FAIL.

## Rules that apply (`FILE_MANAGER_PROMPT.md` §11, SPEC §13)

- Never overwrite: `rename_noreplace` for every move; restores too.
- The single deleter stays the only code that removes a media file.
- Resolve real paths and check they are inside the configured folders before every write.
- Journal before every write, with the file's identity.
- A file is restored only when proven to be the file the record is about. No proof means "cannot be found"; more than one candidate means the user chooses. A guess is never acted on.
- A backup holds the record and never media. Importing one changes nothing until its preview is applied, never overwrites, moves a file only when proven, leaves alone every file the backup does not know, and is one revertible change in History.
- Preview mode is on by default and not weakened: every file-changing action has a plan step and a run step built by the same code and honours the token.
- Every planner checks locks when it plans and when it runs.
- Phase 9's verification gate is not relaxed or bypassed, including Pause, Stop, restart recovery and restore.
- Generated fixtures only, in `tmp_path` on Linux.
- No new dependencies. No library is walked to answer a request or to find a file.
- Do not push. Commit locally in logical steps: migration; follow and proof; the window and supersession; compress restore; recovery; the backup format; export; plan; apply; check lines and notes.

## Record in `session-notes.md`

- Decisions: the commit list; each place you chose differently from the plan, with why.
- Deviations from SPEC §17: the old refusal and its replacement; each rewritten Phase 8 or 9 test with its old and new wording.
- Open questions: each choice C2 to C9 that the code makes; say "built by default, waiting for Jalon".
- Do not edit the Phase log rows.

## Report (under 200 words)

Commit hashes; pytest counts per file; check lines and results; the rewritten old tests; what is unverified (a real move across filesystems, a 50,000-file backup, a second install); what Part 5 and Part 6 need (the restore and backup endpoints and their job kinds; the `GET /history` filters; the `outcome` keys).
