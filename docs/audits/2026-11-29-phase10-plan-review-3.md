# Phase 10 plan review 3 (Part 1): the Part 3 and Part 4 prompts, independent

Reviewed on 2026-11-29 by Opus 5.5 (read-only, except this file), at `b1b04b3`. Scope:
- A: whether review 2's findings are closed (`git diff 5f24d52 HEAD`, the plan, P2);
- B: P3 and P4 read in full, as their builders will read them, against `FILE_MANAGER_PROMPT.md` §8, §9, §10 and §11, the plan, and the code.

Notation: "prompt" is `FILE_MANAGER_PROMPT.md`; P2, P3 and P4 are `docs/plans/phase10-opus-part{2,3,4}.md`; code paths are under `backend/mediamaster/`.

---

## A. Review 2: status

N-B1, N-B2 and N-I1 to N-I7 are closed in the plan and in P2. I checked:
- P2 lines 35, 36, 40, 58 and 69 to 75;
- plan §3.4 line 147 (where the claims are rebuilt from), §5.6, §6.8 and §12 line 734;
- P4 §D, §I and §J.

Still open (wording only):
- **P4 §I, "one of the twelve keys listed in plan §3.1".** Plan line 99 now lists 13 keys, including `stale`, and P4 §J writes `stale`. Replace with: "one of the thirteen keys listed in plan §3.1 (`already`, `move`, `match`, `not_found`, `in_quarantine`, `ambiguous`, `refused_target`, `refused_locked`, `refused_busy`, `refused_fs`, `not_in_backup`, `unchecked`, `stale`)".
- **P4 "Record in session-notes.md" and "Read first" item 3 contradict plan §12 line 734.**
  - P4 still asks for a whole-apply 409 deviation and says "§12 of the plan records the staleness deviation".
  - Plan line 734 says no import deviation is recorded.
  - Fix: delete the clause "the whole-apply 409 … N-B1)" from "Deviations from SPEC §17", and in Read first item 3 replace "and §12 of the plan records the staleness deviation" with "and §12 of the plan records the staleness rule".

---

## B. Parts 3 and 4

### Blockers

#### B-1. The chain breaks at every compressed file: `swap_in`'s `src` is the `.part`, not the file's place (P4 §B, plan §5.2 table and §5.3)
**What is wrong:**
- P4 §B says "a step applies only when its `src` equals the expected place … if it does not, the chain stops … 'cannot be found'".
- The swap writes `ch.journal(fid, "swap_in", str(part), str(final), …)` (`compress/swap.py:247`). The `src` is the `.mm-compress.part` path (`compress/__init__.py:16`), never the original's path.
- Plan §5.2's table says "`src` = the original's path" for `swap_in`. That is wrong for the code, and P3 §B keeps "Phase 9's rows otherwise unchanged".
- So every file compressed since the change ends with "cannot be found". These tests fail, or the builder special-cases them by guessing:
  - `test_compress_renamed_then_restore_original_never_neither`
  - `test_compress_folder_renamed_then_purge_waits_for_proof`
  - `test_compressed_since_backup_recognised_through_journal`
  - prompt §9.2's "compressed in place, by following the journal's chain"

**Correction.** P4 §B, the `swap_in` bullet:
> "`swap_in` applies when the expected place equals the `src` of the `quarantine` row with the same `unit` and `batch` (the `orig-<uid>` row: the original's path). Its own `src` is the `.part` and is never compared. It sets the expected place to its `dst`, and the expected size, mtime and fingerprint to its own."

Plan §5.2 table, `swap_in` row: replace "`src` = the original's path" with "`src` = the `.part` path (as Phase 9 writes it); the original's path is the `src` of the batch's `orig-<uid>` `quarantine` row".

#### B-2. The chain stops on rows of the file's own uid that are not place steps (P4 §B; P3 §B)
**What is wrong:** P3 §B says "every journal row this part writes records `uid` …", and the file's id is on rows that are not moves. The chain reads every row with the file's uid, and stops on the first one whose `src` is not the expected place. Rows that would stop it:
- **`mkdir`.** Written with the file's id: `_makedirs(ch, fid, …)` → `_journal(ch, fid, "mkdir", "", …)` (`organize/apply.py:124`). Its `src` is "".
- **`rmdir`, `nfo`, `unnfo`.** Same pattern.
- **`match`, `lock`, `setting`.** P4 §J writes them, with the file's uid on `match` and `lock`.
- **A `rollback` from a failed revert group.** `_roll_back` (`organize/apply.py:835`) writes a `rollback` row with `src = j.src` and marks the reversal row `rolled_back`. The chain skips the `rolled_back` row, so the `rollback`'s `src` is not the expected place.
- **The swap's own `rollback`** (`swap.py:253, 322`). Its `src` is the quarantine path. Plan §5.2 gives it "the file's uid".

Also, **"the first row of that file in the change"** is a `mkdir` row whenever the sort made a folder (`_makedirs` runs before the move), so the chain starts at a folder.

Each of these produces "cannot be found" for a file that sits exactly where the app left it. The builder (Haiku) will not find this from the tests until they fail.

**Correction.** P4 §B, add after "Rules per op":
> "Only these ops are steps: `move`, `restore`, `rollback`, `movedir`, `swap_in`, `aside`, `quarantine`, `delete`. Every other op (`mkdir`, `rmdir`, `nfo`, `unnfo`, `match`, `lock`, `setting`, `swap_out`, `copy`, `hardlink`, `symlink`, `uncopy`, `unhardlink`, `unsymlink`) is skipped. It never moves the expected place and never ends the chain.
>
> A `rollback` whose `undoes` row is not a step taken in this chain (it is `rolled_back`, `failed`, or of the `orig-<uid>` identity) is skipped: it put the file back where the chain already has it.
>
> 'The change's own row for the file' is the first row of that file in the change whose op is a step."

P3 §B, add:
> "The swap's `rollback` rows (`swap.py:253, 322`) move the original back, so they carry `orig-<uid>`, not the file's uid."

#### B-3. Part 3 cannot create its changes, and its revert test cannot pass: `rename` and `remove` reach `history.py` only in Part 4 (P3 §F, §G, `test_history_revert_puts_it_back`)
**What is wrong:**
- `Change.__init__` does `assert kind in KINDS, kind` (`history.py:194`), and `ensure()` reads `WORKING[self.kind]` (`:198`, dict at `:126`).
- `KINDS` (`:35`) lacks `rename` and `remove`. P4 §C is the first place told to add them, so every P3 rename and delete fails on the assert.
- Revert also needs:
  - `rename` in `REVERTIBLE_KINDS` (`:39`) **and** in `WINDOW_KINDS` (`:38`). `window_ids` (`:287-289`) reads only `WINDOW_KINDS`, and `why_not` returns TOO_OLD for any change outside it.
  - an inverse for `movedir`. `_inverse` (`organize/apply.py:548-617`) has no case for it and returns NOT_BACK, "This step can't be reverted."
- `counts_of` (`history.py:136-172`) does not count `movedir`. So a change made of one folder rename has empty counts and no undone count.

P4 §C has the same gap: it names `KINDS` and `REVERTIBLE_KINDS` but not `WINDOW_KINDS`. As written, every `rename`, `remove`, `import` and `restore` change is refused "Too old to revert" from the moment it is made. That fails:
- prompt §9.2, "takes its place in the revert limit like any other change";
- `test_import_is_one_change_and_revert_restores_all`;
- `test_superseded_steps_and_revert_of_restore`;
- `test_window_and_legacy_rows`.

**Correction.** P3, a new bullet at the top of §F:
> "Before any rename or delete: add `rename` and `remove` to `KINDS`, `WINDOW_KINDS`, `REVERTIBLE_KINDS` and `WORKING` (`history.py:35-39, :126`; 'Renaming files', 'Moving files to quarantine').
>
> Teach `counts_of` the `movedir` op (count `folders_renamed`).
>
> Teach `_inverse` and `_run_steps` (`organize/apply.py:548`, `:913`) the `movedir` op: the inverse is `rename_noreplace(dst, src)`, journaled first as a `movedir` row with `undoes`. It is refused with OCCUPIED when `src` exists, and with 'Something inside is locked: <name>. Unlock it first.' when a lock lies under `dst`. In the same transaction it rewrites `media_file.path`, `unit_path` and `lock.path` from `dst` to `src` by prefix."

P4 §C, first bullet of "History code": replace "`KINDS` (`history.py:35`) and `REVERTIBLE_KINDS` (`:39`) learn `rename`, `remove`, `import` and `restore`" with:
> "`KINDS`, `WINDOW_KINDS` (`history.py:38`; `window_ids` reads it) and `REVERTIBLE_KINDS` learn `import` and `restore` (Part 3 added `rename` and `remove`). `WORKING` gets 'Importing a backup'."

#### B-4. The case-only rename's hidden name is a `.mm-partial` that P3 says to remove through `discard_partial`: that deletes the only copy (P3 §F; plan §8.2 line 524)
**What is wrong:**
- P3: "a hidden temporary name in the same folder, removed through `discard_partial` if left behind". Plan line 524: "a `.<name>.mm-partial`-style name, discarded through `discard_partial`, whose check covers that name".
- The hidden name is the user's file itself, renamed, not a partial copy.
  - If the run dies between the two renames, the only copy sits at `.a.mkv.mm-partial`.
  - `discard_partial` (`duplicates/executor.py:84-92`) checks only the name, then calls `_remove_file`.
  - Any "left behind" cleanup, or a Part 2 restart that "discards a partial name" (plan §3.8, the copy row), deletes it for good.
  - `compress/scan.py:326` also skips `.mm-partial` names, so the file vanishes from view.
- This breaks SPEC §13 rule 2 and the never-lose rule.

**Correction.** P3 §F, replace the sentence:
> "A case-only rename runs as two journaled `rename_noreplace` steps (`move` rows with the file's uid) through a hidden name in the same folder, `.<name>.mm-rename`. No discard function accepts that name, and it is never removed: it is the file.
>
> If the second step fails, the first is reversed (`rename_noreplace(tmp, original)`, journaled as `rollback`). If that fails too, the file stays at the hidden name and the row's error says where.
>
> `history._settle_pending` treats the pair like any `move`. `recover_interrupted` then finishes the rename: to the target when it is free, otherwise back to the original name."

Plan line 524: same change.

### Important

#### I-1. Delete to quarantine is told to use `<data>/.mediamaster-trash`, but the quarantine is beside each library folder (P3 §G)
**What is wrong:** `_trash_target` (`duplicates/executor.py:469-478`) puts the file at `<parent of the library root>/.mediamaster-trash/<date>/<path relative to that parent>`. `trash_bases` (`history.py:526-527`) and the purge look only there. The `_dispose` docstring and the prompt say `<data>`, which is wrong for the code.
- A builder who follows P3 literally moves into the app's data folder. That is another filesystem (EXDEV, every file refused), or a folder that the purge and the quarantine list never see.
- New files folders (`wr:<id>`) have no `LibraryRoot`, and `_trash_target` needs one. P3 does not say where a file deleted from New files goes.

**Correction.** P3 §G, replace the path sentence:
> "Each file moves through `executor._trash_target(path, root, today)` and `rename_noreplace`, exactly as `_dispose(trash=True)` does: `<parent of its folder>/.mediamaster-trash/<date>/<relative path>`, on the file's own filesystem. For a file in a New files folder, `root` is that watch rule's folder (a `LibraryRoot`-like object with `.path`).
>
> Extend `history.trash_bases` to the parents of the watch rule folders, so that the purge, the quarantine list and the summary see those files."

#### I-2. The scan merge can give a quarantined or removed file's uid, match, lock and history to a new copy (P3 §B)
**What is wrong:**
- `G` is "rows marked `gone_at`". That includes the rows P3 §G and Phase 8 set to `gone_at` when they move a file into quarantine (`_follow`, `history.py:765-768`).
- A removed duplicate has the keeper's size and fingerprint. A copy of the keeper made later, or a delete followed by a copy back, is a unique `N` that matches a unique `G` by fingerprint.
- The new file then takes the quarantined file's uid. Two files share one identity, the quarantine restore's step 3 finds the wrong one, and the lock moves to the new file.

**Correction.** P3 §B, the scan merge, add:
> "`G` leaves out rows whose latest step row of their uid is a done `quarantine` or a `delete` (the file is in quarantine or deleted for good). Those are never merged.
>
> Before `N` is deleted, its child rows (`parent_id` = `N.id`) are moved to `G.id`.
>
> 'Created in this scan' means `first_seen_at` equal to this scan's start time; record that time before the walk."

#### I-3. The compress purge would be relaxed from "size, mtime and fingerprint all equal" to `prove`'s "mtime or fingerprint" (P4 §D, "Purge")
**What is wrong:**
- Today `replacement_problem` (`swap.py:675-691`) requires `quarantine_copy_problem` at the compressed file's place: size **and** mtime **and** fingerprint.
- P4 says "purged only when the compressed file is proven in place (§B's `prove`)". `prove` accepts a changed mtime when the size and the fingerprint match.
- The fingerprint reads only the first and last 1 MiB (`duplicates/hashing.py:12-22`). So a compressed file edited in the middle, same size, would let the original be deleted for good.
- This relaxes Phase 9's gate (P4 rules: "not relaxed or bypassed").

**Correction.** P4 §D, Purge:
> "An original is purged only when the chain gives the compressed file's place and `quarantine_copy_problem(place, size, mtime, fingerprint)` is None there (all three equal, as today). `prove`'s mtime-or-fingerprint rule never permits a purge. `_in_place` (the totals) keeps size and mtime at the chain's place."

#### I-4. The reversal rows of Phase 9's Restore original would carry `orig-<uid>`, so the chain never restarts (P3 §B; P4 §D)
**What is wrong:**
- Phase 9's Restore original runs through the revert path. `_run_steps` writes the reversal of the original's `quarantine` row as `ch.journal(g.fid, "restore", j.dst, j.src, j.size, j.mtime, hash=j.hash, undoes=j.id)` (`organize/apply.py:939-941`).
- P3 tells the builder to add identity to "the undo rows", and the natural reading copies the reversed row's uid, `orig-<uid>`.
- The chain "never reads `orig-` rows". So after any Restore original, the file's chain ends at `aside` (`ended = "set_aside"`) for good, and every later restore, import or purge of that file says "cannot be found".

**Correction.** P3 §B, add:
> "A reversal row (`undoes` set) carries the uid of the row it reverses, with one exception: the reversal of an `orig-<uid>` `quarantine` row, which is the original brought back, carries `<uid>` with the original's size, mtime and fingerprint (the `restore` row of plan §5.2). The `aside` and `swap_out` rows carry the file's uid."

#### I-5. A folder rename moves locked files and loses their locks; there is no recovery for `movedir` (P3 §D, §F; P4 §F)
**What is wrong:**
- **Locks.** P3 §F renames a folder and "every row below it is updated". It says nothing about `lock` rows below the folder, or about locked files inside it.
  - Prompt §8.5: a lock means "no … move"; "a file's lock follows it through the user's own rename".
  - Lock rows keyed by the old path stop matching, so the files silently become unlocked.
- **Recovery.** `_settle_pending` has no `movedir` case. It returns `("failed", UNCLEAR)` (`history.py:756`) even when the folder was renamed, and `_follow` never rewrites the rows below it.
  - A kill between the rename and the database transaction leaves every row below the folder pointing at a path that no longer exists, and the journal says "failed".
  - P4 §F lists `movedir` for recovery, but Part 3 writes those rows, and nobody says that recovery must rewrite the paths.

**Correction.** P3 §F, Folders, add:
> "Refused when the folder or anything below it is locked ('Something inside this folder is locked: <name>. Unlock it first.') or claimed (§D's words).
>
> Journal the `movedir` row first, then rename, then rewrite `media_file.path`, `unit_path` and every `lock.path` under `src` to `dst` by prefix, in one transaction.
>
> `history._settle_pending` treats `movedir` like `move` (a folder at `dst` and none at `src` means done), and `_follow` does the same prefix rewrite. Test: a kill between the rename and the database update recovers with every row and lock under the new name."

Also add to P3 §G (delete):
> "`_follow` (`history.py:765`) sets `gone_at` for a `quarantine` row of a `remove` change, as it does for `duplicates`."

#### I-6. Import: the identical-copies rule and the candidate lookup are left to guesswork (P4 §I)
**What is wrong:**
- **Identical copies.** Step 3 says "More than one: 'cannot be told apart'". The prompt (§9.2 and the test at line 508) and plan §6.7 say: when the backup has as many places as there are copies, place them with the fewest moves; with more copies than places, the user picks. P4 never says how. `test_two_places_two_copies_placed_three_copies_two_places_user_picks` cannot pass as P4 reads.
- **Walking.** Step 3 says "existing file on disk inside the roots", which invites a walk. Plan §6.5 says a `media_file` row.
- **Fingerprint never stored.** P4 never says to store a fingerprint computed during the plan, yet `test_fingerprint_computed_at_most_once_per_file` needs it stored.

**Correction.** P4 §I, step 3:
> "3. Live `media_file` rows (`gone_at` null) inside the roots with the same size, whose fingerprint (computed now if null, and stored on the row) is equal.
>
> Group the records by (size, fingerprint), and the candidate rows the same way.
> - If a group has as many candidates as records, pair them: first each candidate already at a record's target gets that record (`already`); then the rest in path order (`move`).
> - If it has fewer records than candidates, or more records than candidates, every record of the group is `ambiguous`, listing the candidates, and nothing moves until `choices` names one candidate per record."

#### I-7. Import re-plan and Apply have no way to find the plan's upload, and `choices` has no shape (P4 §I, §J, §K)
**What is wrong:**
- "A choice made in the preview builds a new plan", but there is no route to re-plan without uploading again.
- `POST /backup/import/apply {preview_token, rules, folder_map, choices}` carries nothing that names the plan job. The upload is kept at `import-<job>.mmbackup`, so Apply cannot find it.
- The shapes of `rules`, `folder_map` and `choices` are not given. Part 5 must match whatever the builder guesses.

**Correction.** P4 §K, add:
> "`POST /backup/import/{plan_job_id}/plan {rules, folder_map, choices}` → 202 `{job}` (kind `backup_plan`). It re-plans from the kept upload.
>
> `POST /backup/import/apply {plan_job_id, preview_token, rules, folder_map, choices}`.
> - `rules`: a list of rule keys left ticked;
> - `folder_map`: `{"<backup root path>": <library_root id> | null}` (null leaves those files out);
> - `choices`: `{"<record uid>": <media_file id> | null}`.
>
> 404 when the upload is gone: 'This preview has expired. Upload the backup again.'"

#### I-8. Revert of an import: `setting`, `match` and `lock` rows have no inverse, and `mark_reverted` miscounts them (P4 §J, §C)
**What is wrong:**
- `_inverse` returns NOT_BACK for any op it does not know (`organize/apply.py:617`). P4 §J asks the revert to put rules, matches and locks back, but never says to extend `_inverse`, `_run_steps` or `_settle_pending`.
- `mark_reverted` counts only `REVERSIBLE_OPS` rows that are `done` (`history.py:433-434`). An import that changed only rules has 0 "live" rows and is marked reverted at the first `mark_reverted` call.

**Correction.** P4 §J, add:
> "Extend `_inverse` and `_run_steps` with:
> - `setting`: write `src`'s value back while the current value equals `dst`'s; otherwise refused with the §J words;
> - `match`: write the previous match from `src`;
> - `lock`: set the previous lock state from `hash`.
>
> Each is journaled first, with `undoes`.
>
> Add `movedir`, `restore`, `setting`, `match` and `lock` to `REVERSIBLE_OPS`, so that `mark_reverted` counts them.
>
> `_settle_pending`: `setting`, `match` and `lock` are database-only and settle as `done` when the database shows `dst`, otherwise `failed`."

#### I-9. The legacy `hash` column is not mentioned in P3 or P4, so the proof ignores Phase 8 and Phase 9 fingerprints (P3 §A, P4 §B)
**What is wrong:**
- Plan §5.2 says `hash` "is read as `fingerprint` when `fingerprint` is null". Plan line 34 adds that a `hash` from the deletion audit can be a whole-file hash, readable only through `full_hash_ok`.
- Neither prompt says either thing. A builder reading P4 §B uses only `fingerprint`, so every Phase 8 and Phase 9 quarantine and swap row (all of which carry `hash`) has "no fingerprint recorded". `prove` then answers "changed", where today's code proves the file.

**Correction.** P4 §B, `prove`, add:
> "The expected fingerprint is `fingerprint`, else `hash`. For a row whose batch is a backfilled change, `hash` may be a whole-file hash: compare it through `quarantine_copy_problem(…, full_hash_ok=True)` only."

P3 §B, add: "New rows write the fingerprint into both `fingerprint` and `hash`, so Phase 8 and Phase 9 readers keep working."

#### I-10. P3's check line puts everything in one pytest call; P4 allows a split (P3 "Check lines")
**What is wrong:**
- P3's one call runs:
  - ten P3 test files with a 5,000-file scale fixture;
  - two migration up and down runs;
  - P2's `test_p10_activity.py` (real ffmpeg pauses, one fixture job per kind) and `test_p10_sizes.py`;
  - `test_single_deleter.py`.
- That has to fit in 180 s on 2 CPUs, which is unmeasured and likely to fail. P4 allows `-k` splits.

**Correction.** In P3's Check lines, replace "one pytest call for the files above" with:
> "one pytest call per group (the P3 files; then `tests/test_p10_activity.py` and `tests/test_p10_sizes.py`; then `tests/test_single_deleter.py`), each under 180 s; split a group with a `-k` list of test ids (never substrings) only if one call would pass 180 s".

### Minor

- **The uid column is too short** (P3 §A). `uid` String(32) cannot hold `orig-<32 hex>` (37 characters). SQLite does not enforce the length, but the model and migration should say `String(40)` for `journal_op.uid`.
- **The prefix test is unsafe** (P4 §B, `movedir`). "Is a prefix of" must mean `expected == src or expected.startswith(src + "/")`. If it is done in SQL, escape `%` and `_` (`LIKE … ESCAPE`): media names often contain `_`.
- **Proof needs a different file** (P3 §B, `test_same_inode_reuse_is_not_a_merge`). The new file must differ in content: same bytes give an equal fingerprint, which is proof. Assert that the inode was really reused (it was 5 of 5 on this ext4 `/tmp`), and `pytest.skip` otherwise.
- **The token does not cover a changed file** (P3 §G, "changed since the dialog opened (the token covers it)"). `token_of` hashes `[op, src, dst, size, will]` (`history.py:94-99`), not mtime. A same-size change is caught only by the run-time check. Say: "and the run re-checks size and mtime before each move".
- **Not Phase 8's words** (P3 §H, "a separate query over the folder"). It is a directory listing of each `trash_bases` folder (never a library), paged. Say so, so that the builder does not think it must avoid listing.
- **"Default false in the API"** (P3 §F, `lock`) differs from the prompt's "on by default" in the UI. Say: "the UI sends `lock: true` by default (Part 5)".
- **The P4 §D line numbers are off.** `replacement_problem` is at `swap.py:675-691` and `_in_place` at `:694-707`, not both at `:675-691`. Restore original is not at `swap.py:526-576` (that range is `drop_asides`, `part_removable` and `discard_part`); it runs through `organize/apply.py` `_run_steps`, `_swap_out` and `_roll_back` (`:756-870`, `:913-960`).
- **P4 contradicts itself on the restore** (P4 §B; prompt §8.7, "through the Phase 8 restore code (`plan_revert` / `revert_ops`, extended, not forked)"). P4 builds `restore/follow.py`'s `plan_restore` and also says "Do not build a second restore". Say: "`plan_restore` finds each file's place (chain, proof). The moves are run by `revert_ops`'s executor (`_run_steps`, `_roll_back`), given `_Inverse` steps whose `src` is the found place."

## Not checked

- P5, P6, UI_SPEC v4, and `tools/check_phase10.sh` beyond its part dispatch.
- The time each check line takes: nothing was run except one inode-reuse experiment on `/tmp` (ext4, 5 of 5 reused).
- `organize/plan.py` (the tidy planner and the routing for several folders), `organize/views.py`, `api/organize_routes.py` and the list API's SQL, at the 5,000-file scale.
- The source link templates against the live sites.
- `api/history_routes.py`'s current routes, and the download route's Range code.
- The Part 2 code, which is still being built; I read only the text of P2.
- `history._REVIVED` interacting with `superseded_by`.
- Whether `Match` and `Identity` can carry a JSON round trip for `match` rows.
