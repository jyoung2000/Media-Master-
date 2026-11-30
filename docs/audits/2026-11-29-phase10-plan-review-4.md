# Phase 10 plan review 4 (Part 1): the third fix pass, independent

Reviewed on 2026-11-29 by Opus 5.5 at `1f98b43`. The repo was read only; this file is the one change. Scope: `git diff 52c7e17 HEAD`, checked against review 3, `docs/plans/phase10-plan.md`, P3 and P4 (`docs/plans/phase10-opus-part{3,4}.md`), and the code under `backend/mediamaster/`. Nothing was run except `grep` and `sed` over the code.

---

## Blockers

### R4-B1. The chain still ends early after any revert: an `undone` row is skipped but its reversal is read (P4 §B; plan §5.3 step 1)
**What is wrong.**
- P4 §B: "Take the rows with status `done` (not `superseded`, not `undone`)", and "A step applies only when its `src` equals the expected place … otherwise the chain stops".
- A successful revert step sets the reversed row to `undone` (`organize/apply.py:968`). It also writes a `done` reversal row in the reverting change (`:939-941`) with `src` = the reversed row's `dst`. The fix pass gives that row the same uid ("A reversal row carries the uid of the row it reverses").
- The chain skips the `undone` row but reads its reversal. The reversal's `src` is not the expected place, so the chain stops. The fix pass handled this only for `rollback` (B-2). It applies to every reversal, `move` and `restore` included.

**Walk-through, as the code writes the rows.**
1. Sort A (`a`: src0→p1). Rename B (`b`: p1→p2). Revert B: `b` becomes `undone`, and `r` (move p2→p1, `undoes=b`) is `done`.
2. Revert A, which now runs on `plan_restore` (P4 line 73). The chain is at p1. It skips `b`, then reads `r`: `src` p2 ≠ p1, so it stops with "cannot be found". The file is at p1.
3. "Revert the newer change, then the older one" is the most common revert sequence.

The same break happens:
- in the case `test_superseded_steps_and_revert_of_restore` tests: restore A past B, revert the restore, then follow A or B again. The chain stops at the revert's `move` src0→p2.
- with Restore original when the compressed file's name differs from the original's (`.avi`→`.mkv`). `swap_in` is `undone` and skipped, so the chain stays at the original's path. Then the step `aside` has `src` = the `.mkv` path, and the chain stops before it reaches the `restore` that would restart it.

Step 3 (looking up `media_file` by uid) hides this only when the file has a live, current row. It does not help in two cases:
- a file deleted to quarantine after the revert: it has no live row, so the answer is "cannot be found";
- Phase 9's purge, which uses only the chain (P4 §D): it keeps the original for ever with the wrong words.

**Correction.** P4 §B, replace the sentence "Take the rows with status `done` (not `superseded`, not `undone`) in id order." with:
> "Follow every row that ran on disk, in id order: status `done`, `undone` or `superseded`, and also `purged` or `kept` for a quarantine row. `undone` and `superseded` describe History, not the disk: the file did make that step, and the reversal or restore that came later is read as the next step. Skip `pending`, `failed`, `refused` and `undoing` rows. Skip a `rolled_back` row together with the `rollback` row that reverses it (the pair cancels out)."

Make the same change in plan §5.3 step 1 ("Take the done rows … not `superseded` and not `undone`"). Keep the `orig-<uid>` restart rule for the `restore` that reverses an `orig-<uid>` row.

Add these tests to `tests/test_p10_follow.py`:
- `test_revert_newer_then_older_follows_reversal`: sort, rename, revert the rename, revert the sort. One move, back to src0.
- `test_restore_original_after_extension_change_chain_restarts`: compress `.avi`→`.mkv`, Restore original, then restore the earlier sort. The chain ends at the original's path.

---

## Important

### R4-I1. Sidecar rows and purge rows are written with another file's `media_file_id`, so a uid taken from `fid` breaks the chain (P3 §B)
**What is wrong.**
- `_apply_one` journals each sidecar with the video's id, `_journal(ch, m.id, …, str(sp), str(dp), …)` (`organize/apply.py:379`). `_dispose` does the same for sidecars, with `m.media_file_id` (`duplicates/executor.py:839`).
- The cleanup purge writes `delete` rows with `j.media_file_id` (`history.py:630, 641`). For a compressed original, that is the live compressed file's id.
- `Change.journal(fid, …)` has only `fid` to go on, so the obvious way to add a uid is `media_file[fid].uid`. Done that way:
  - a video's chain reads its own sidecar's `move` (`src` ≠ expected place) and stops on every sorted video that has a sidecar;
  - after Phase 9's purge, the compressed file's chain reads a `delete` (a step) whose `src` is the original's quarantine path, and stops. The original's purge is then held for ever, and Restore original falls back to step 3.
- P3 says "Their journal rows carry their own uid", but it does not warn that the code passes the wrong id. P3's writer list also leaves out the purge.

**Correction.** P3 §B, after "Sidecars are `media_file` rows …", add:
> "The uid of a row is never taken from the `fid` argument. A sidecar's row (`organize/apply.py:379`, `duplicates/executor.py:839`) is written with the video's `media_file_id`: its uid is the sidecar's own `media_file` row, found by `src` path, or null when it has none. The purge's `delete` rows (`history.py:630, 641`) carry the uid of the `quarantine` row they purge (`orig-<uid>` for a compressed original). Test `test_sidecar_and_purge_rows_carry_their_own_uid`."

### R4-I2. `restore` becomes revertible and counts toward the window, but Phase 8 and 9 already write `restore` changes that cannot be reverted (P4 §C "History code"; plan §5.2 "Change kinds")
**What is wrong.**
- `api/history_routes.py:105, 145` give kind `restore` to every revert of a `duplicates` or `compress` change, so Phase 9's Restore original is a `restore` change. Its rows are `aside`, `restore` and `swap_out`.
- With `restore` in `WINDOW_KINDS`, each Restore original takes one of the `history_keep` places and can push a sort out of the window. That breaks Phase 9's rule at `history.py:36-37`.
- With `restore` in `REVERTIBLE_KINDS` and `REVERSIBLE_OPS`, the change is offered as revertible. But `_inverse` has no case for `restore`, `aside` or `swap_out` (`organize/apply.py:548-617`; line 578 handles only the inverse of `quarantine`), so each step is refused "This step can't be reverted." (NOT_BACK).
- The set-aside compressed file has already been removed by `swap_out`, so a revert could never bring it back.
- P4's own quarantine restore (`restore` rows) cannot be reverted either, yet P4 says "a restore of a restore works".

**Correction.** In P4 §C "History code", after "adds `restore` to `WINDOW_KINDS` and `REVERTIBLE_KINDS`", add:
> "A `restore` change that has an `aside` or `swap_out` row (Phase 9's Restore original) is never revertible: `why_not` returns NOT_KIND for it. It takes no window position: `window_ids` leaves out `restore` batches that have an `aside` row.
>
> Teach `_inverse` and `_run_steps` the `restore` op. The inverse moves the file from the place the chain finds back to the row's `src` (the quarantine path), with `rename_noreplace`. It is journaled first as a `quarantine` row with `undoes` and the file's uid, and refused with Q_OCCUPIED when `src` exists.
>
> Test `test_restore_original_not_in_window_and_not_revertible` and `test_quarantine_restore_then_revert_returns_to_quarantine`."

Make the same change in plan §5.2 "Change kinds", Part 4 bullet.

### R4-I3. Restore original after a folder rename: where the original goes is a guess (P4 §D; plan §5.6)
**What is wrong.**
- P4 §D (2) says "the original comes back … to where it was", which is the `orig-<uid>` row's `src`.
- After a `movedir`, that folder no longer exists. `_make_parents` would make it again beside the renamed one, which splits a show's folder in two.
- P4 §C does say, for restores, "An original folder renamed since … is restored to its new name". §D does not say whether that applies.
- The prompt (`FILE_MANAGER_PROMPT.md:437, 497`) requires Restore original to work after a move.

**Correction.** P4 §D, after (2), add:
> "'Where it was' is the `orig-<uid>` row's `src`, rewritten through every `movedir` after the compress row whose `src` is a prefix of it (the same prefix test as §B). Its name stays the original's own name, not the compressed file's current name. When that place is taken, the step is refused with OCCUPIED and nothing moves. The preview shows that place. Test `test_compress_folder_renamed_then_restore_original_goes_to_new_folder`."

---

## Minor

- **The revert of a folder rename does not say to rewrite the rows** (P3 §F, first bullet, and plan §5.2). The `movedir` inverse text omits review 3's sentence; only `test_folder_rename_revert_puts_it_back` mentions it. Add to the inverse: "In the same transaction it rewrites `media_file.path`, `unit_path` and every `lock.path` from `dst` back to `src` by prefix (the same `LIKE … ESCAPE` test)."
- **A stale line number in the plan.** Plan §5.6 still says "`_in_place` (`:675-691`)". It is at `swap.py:694-707` (P4 §D was corrected).
- **Who rescues a stopped chain.** P4 §B says "the chain stops and the answer is 'cannot be found'", and the next paragraph sends a file "when the chain does not prove it" to step 3. Say: "A stopped chain goes on to step 3 ('Finding the file …'). 'Cannot be found' is the answer only when step 3 also finds nothing. Phase 9's purge never uses step 3." `test_chain_stops_when_src_is_not_expected_place` then needs a case with no live row.

---

## Review 3 findings: status

- B-1 `swap_in`'s `src` is the `.part`: closed (P4 §B, P3 §B, plan §5.2 and §5.3).
- B-2 skipped ops, swap `rollback` rows and the change's first step: closed as written. The rollback-only fix is generalised in R4-B1.
- B-3 kinds, `WINDOW_KINDS`, `counts_of` and the `movedir` inverse: closed (P3 §F, P4 §C, plan §5.2). Row rewrite: see Minor.
- B-4 the case-only rename's hidden name: closed (`.mm-rename`, never discarded; P3 §F, plan §8.2).
- I-1 the quarantine location: closed (P3 §G, plan §8.3).
- I-2 the scan merge leaves out quarantined rows, child rows and `first_seen_at`: closed (`pipeline/scan.py:136` already sets `first_seen_at=now`).
- I-3 the purge needs all three values: closed (P4 §D, plan §5.6).
- I-4 the uid of the original's reversal: closed (P3 §B, plan §5.2).
- I-5 folder rename locks and recovery: closed (P3 §F, plan §5.2 and §8.2).
- I-6 the import's identical copies and candidates: closed (P4 §I, plan §6.5).
- I-7 the re-plan route and the shapes: closed (P4 §J and §K, plan §6.8, §6.9 and §11.1).
- I-8 the import revert ops and `REVERSIBLE_OPS`: closed for `setting`, `match` and `lock`. `restore`: see R4-I2.
- I-9 the legacy `hash`: closed (P4 §B, P3 §B, plan §5.2 and §5.3).
- I-10 check groups: closed (P3 and P4 Check lines, plan §11).
- Review 3 Part A wording and every review 3 Minor: closed, except the plan §5.6 line number (Minor above).

## Not checked

- P5, UI_SPEC, `tools/check_phase10.sh`, and whether the new test names are wired into the check script.
- Whether the scan or the list skips a dot-file such as `.a.mkv.mm-rename` left by a killed rename. If the scan lists it, it becomes a new row.
- The `superseded` handling in `mark_reverted` and `counts_of`, and `_REVIVED`, against R4-B1's change.
- How long the check groups take; nothing was run.
- Hardlink and symlink sorts beyond their rows: a copy sort's new file has no `media_file` row when the sort writes it, so the "new file's uid" on that row has nothing to match. That needs a sentence in P3, but I did not trace its revert path (`uncopy`).
- The import paths in §G to §J beyond the fix-pass lines.
