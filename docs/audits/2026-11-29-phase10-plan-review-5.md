# Phase 10 plan review 5 (Part 1): the fourth fix pass, independent

Reviewed on 2026-11-29 by Opus 5.5 at `ad7b9ba`. Scope: `git diff 747f563 HEAD` (plan §5.2, §5.3, §5.4, §5.5, §5.6, §5.11; P3 §B and §F; P4 §B, §C and §D; the response). I checked it against review 4 and against the code under `backend/mediamaster/` (`history.py`, `organize/apply.py`, `duplicates/executor.py`, `compress/swap.py`, `api/history_routes.py`, `pipeline/discover.py`, `compress/scan.py`). I ran only `grep` and `sed`. This file is the only change.

---

## Blockers

None.

---

## Important

### R5-I1. The new `restore` inverse is written backwards, has no disk step, and leaves two `done` quarantine rows, so a still-revertible file can be purged (P4 §C "History code"; plan §5.2 Part 4 bullet; §5.11 case 6)
**What is wrong.**
- P4 says the inverse of a `restore` row is "journaled first as a `quarantine` row … with `undoes`". It does not give the row's `src` or `dst`.
- `_run_steps` (`organize/apply.py:939-941`) writes `inv.src`/`inv.dst` only when `inv.op in ("move", "restore")`. For any other op it writes the reversed row's own paths, `j.src`/`j.dst`.
  - For op `quarantine`, the row is therefore written Q → P, the reverse of a quarantine row.
  - The chain at P then reads `src` Q ≠ P and stops. Case 6's "`quarantine` U: P → Q" holds only if this line changes.
- `_undo_step` (`:784-806`) has no `restore` case and raises NOT_BACK.
- `_roll_back` (`:823-869`) has no `quarantine` inverse either, so it raises NOT_BACK.
- After the step, `_restore_prior` (`:680-686`) sets the delete's own `quarantine` row back to `done`. With the new reversal row, there are now two `done` `quarantine` rows on Q:
  - `quarantine_summary` (`history.py:534-544`) counts the file twice.
  - `_purge_candidates` (`history.py:547-568`) protects a row only while its own change is in the window. The reversal row sits in a `revert` change, which never is. So 30 days later the purge deletes Q, even though the delete change is still in the window and still offers Restore.
  - That breaks Phase 8's rule "still revertible: never purged" (`history.py:566`).

**Replacement wording.** In P4 §C "History code", replace "the inverse moves the file from the place the chain finds back to the row's `src` (a quarantine path), journaled first as a `quarantine` row of the file's uid with `undoes`, and refused as OCCUPIED when `src` exists." with:
> "the inverse moves the file from the place the chain finds back to the row's `src` (a quarantine path). It is journaled first as a `quarantine` row of the file's uid with `undoes`, `src` = the place found and `dst` = the `restore` row's `src`: extend the `inv.op in ("move", "restore")` test at `organize/apply.py:939-940` to `quarantine`. `_undo_step` gains the case (`rename_noreplace(place, j.src)`), and `_roll_back` gains its reverse. It is refused as Q_OCCUPIED when `src` exists. This reversal row is a chain step only. `_purge_candidates` and `quarantine_summary` read only `quarantine` rows with `undoes` null, because `_restore_prior` has set the original `quarantine` row back to `done` and that row alone stands for the copy in quarantine. Test `test_quarantine_restore_then_revert_returns_to_quarantine` also asserts one quarantine entry, and that no purge runs while the original change is in the window."

Make the same change in the plan §5.2 Part 4 bullet ("a `restore` row's inverse is a `quarantine` row back into quarantine").

### R5-I2. "An original folder renamed since (a `movedir` in the chain)" never fires: the chain follows the file, not its old folder (plan §5.4, §5.8 table row; P4 §B `plan_restore`)
**What is wrong.**
- The original folder is the folder of the change's own `src`. The file left that folder at the change itself.
- So a later `movedir` of that folder never has a `src` that is a prefix of the chain's expected place. It is never "in the chain".
- R4-I3 fixed this only for compress originals (§5.6: rewrite the `orig-<uid>` row's `src` through later `movedir` rows). Every other restore still targets the old path.
- `_make_parents` (`organize/apply.py:689-711`) then makes the old folder again beside the renamed one. That is the split folder R4-I3 named.
- Case 12 below shows it on a duplicate. The same happens for a sort whose inbox folder is renamed afterwards, and for §5.11 case 6 when the folder is renamed while the file is in quarantine.

**Replacement wording.** Plan §5.4, and P4 §B `plan_restore`: replace "An original folder renamed since (a `movedir` in the chain) is restored to its new name, and the preview says so." with:
> "The original place is the change's own `src` for the file, rewritten through each `movedir` row with a higher id whose `src` is a prefix of it (the §5.3 prefix test), whether or not the file's chain passed through that `movedir`. This is the same rule as §5.6 for a compressed original. The folder is never made again under its old name. The preview says 'restored to the folder's new name <name>'. Test `test_quarantine_restore_after_folder_rename_goes_to_new_folder`."

In the plan §5.8 table, change "Original folder renamed since (movedir in the chain)" to "Original folder renamed since (a later `movedir` whose `src` is a prefix of the original place)".

### R5-I3. A sidecar of a copy, hard-link or symlink sort gets two contradictory uid rules, and a third sidecar writer is missing (P3 §B; plan §5.2 "Which uid a row carries" and the copy row)
**What is wrong.**
- `_apply_one` writes the sidecar row with `plan.action` (`organize/apply.py:379-381`). For a hard-link sort, that row is a `hardlink` row.
- P3 §B gives it two uids:
  - bullet 1: "its uid is the sidecar's own `media_file` row's uid, found by `src` path", which is S, the source sidecar;
  - bullet 2: "Copy, hard link and symlink rows carry a new uid `N` … never the source's".
- If the row carries S:
  - S's chain starts at the link's `dst`, but the source sidecar is still at `src`;
  - the scan cannot adopt the new path, because a row already has S;
  - the new sidecar gets a fresh uid with no history, and the `unhardlink` carries S.
- `duplicates/executor.py:769` is a third sidecar writer. It journals the `move` of a removed duplicate's sidecar to the keeper with `v.member.media_file_id`, before the member's own `quarantine` row (`:798`). If its uid is taken from that id, the member's "own row in the change" (the first step row of its uid) is the sidecar's move, and the chain starts at the sidecar's new path.
- Neither P3 nor the plan names this writer.

**Replacement wording.** In P3 §B, replace "A sidecar's row (`organize/apply.py:379`, `duplicates/executor.py:839`) is written with the video's `media_file_id`, so its uid is the sidecar's own `media_file` row's uid, found by `src` path (null when it has none, plan §5.7)." with:
> "A sidecar's row (`organize/apply.py:379`, `duplicates/executor.py:769` and `:839`) is written with another file's `media_file_id`. Its `move` or `quarantine` row carries the sidecar's own uid, from its `media_file` row found by `src` path (null when it has none, plan §5.7). Its `copy`, `hardlink` or `symlink` row carries a new uid of its own, like every copy row (next bullet). The scan that adopts it sets `parent_uid` to the video copy's new uid from the same change and unit."

Make the same change in plan §5.2 "Which uid a row carries". Add to test `test_sidecar_and_purge_rows_carry_their_own_uid`: "a hard-link sort with a sidecar gives the sidecar's link a new uid; a duplicate removal that moves a sidecar to the keeper writes that move with the sidecar's uid".

### R5-I4. The redo of an `uncopy`, `unhardlink` or `unsymlink` (revert of an Undo) has no rule, so the chain answers "removed" while the copy is back (plan §5.3 "Steps"; P4 §B "Steps")
**What is wrong.**
- `undo` changes are revertible (`history.py:39`).
- Reverting one runs `REDO_OF` (`organize/apply.py:568-576`). It writes a `copy`/`hardlink`/`symlink` row with `undoes` = the `uncopy` row, so it carries N. Then `_restore_prior` sets the sort's `hardlink` row back to `done`.
- In N's chain, `unhardlink` ends the chain (`ended = "removed"`). The redo row is neither a step nor a skipped op, and only an `orig-<uid>` restore can restart a chain.
- So the chain says "removed", but the link is back at its place (case 13).
- `ended = "removed"` also has no words in §5.8.
- The scan adoption rule ("no row has `N`") refuses to revive the old row of N. The step-3 fallback therefore has no row to find either.

**Replacement wording.** In plan §5.3 "Steps" and P4 §B "Steps", after "`uncopy`, `unhardlink` and `unsymlink` end the chain of the copy they remove (`ended = "removed"`).", add:
> "A `copy`, `hardlink` or `symlink` row with `undoes` set (the redo of such a removal, written when an Undo is reverted) starts the chain of its uid again at its `dst`, as the `restore` of an `orig-<uid>` copy does. An ended `removed` chain answers 'mediaMaster removed this copy; the original is still at <source>.'"

In plan §5.2's copy row and P3 §B, replace "and no row has `N`" with "and no row has `N`, or the only row with `N` is gone (`gone_at` set), which is then revived at that path". Test `test_walk_hardlink_undo_revert_then_restore` (case 13).

### R5-I5. `compress` in the kinds table: "only through Restore original … the revert route is not offered" invites removing it from `REVERTIBLE_KINDS`, which would refuse Restore original (plan §5.2 table)
**What is wrong.**
- `why_not` (`history.py:325-328`) returns NOT_KIND for any kind not in `REVERTIBLE_KINDS`, before it reaches `_compress_why_not`.
- Phase 9's Restore original is the revert route of a `compress` change (`api/history_routes.py:105`). So `compress` must stay in `REVERTIBLE_KINDS`.
- The table's reason ("its `aside` and `swap_out` rows have no inverse") describes the `restore` change, not the `compress` change. The `compress` change's rows (`quarantine` orig-U, `swap_in`) both have inverses.
- `test_kind_sets_after_part4` is built from this table. A builder who reads "not offered" as "no" breaks every Restore original.

**Replacement wording.** Replace the row with:
> "| `compress` | yes | no (Phase 9's rule) | yes: stays in `REVERTIBLE_KINDS`; its revert is Phase 9's Restore original, gated by `_compress_why_not` (`history.py:304-322`) instead of the window |"

### R5-I6. A case-only rename killed between its two steps leaves the file hidden from the library with nothing to finish it (P3 §F "Never overwrite"; plan §8.2, §5.11 case 7)
**What is wrong.**
- The question was whether any code removes the hidden name. No code removes `.<name>.mm-rename`:
  - `discard_partial` accepts only `.mm-partial` (`duplicates/executor.py:85-92`);
  - `_remove_left_folders` and `_remove_empty_dirs` only `rmdir`, and the hidden file keeps the folder non-empty;
  - `compress/scan.py:316-333` ignores it, because its extension is not a media kind.
- But `recover_interrupted` (`history.py:812-860`) reads only `pending` and `undoing` rows.
- Step 1 is committed `done` before step 2 is journaled. A kill in that gap leaves no `pending` row, so "`recover_interrupted` then finishes the rename" never runs.
- The scan skips dot-files (`pipeline/discover.py:134`). It then marks the file's row gone, so the file disappears from the library until someone finds the dot-file.

**Replacement wording.** In P3 §F, after "`rename_noreplace` is never called with equal source and target.", add:
> "Both `move` rows of the pair are journaled (`pending`) before the first rename runs. `recover_interrupted` also finishes any `done` `move` whose `dst` name ends in `.mm-rename` and that has no later row of its uid with that `src`: to the target when it is free, otherwise back to the original name. Test `test_case_only_rename_killed_between_steps_is_finished` (a kill after step 1 commits)."

---

## Minor

- **`undoing` rows are skipped, but they did run on disk** (plan §5.3 step 1; P4 §B).
  - An `undoing` row is a step whose reversal is in flight. Its reversal row is `pending` and is skipped.
  - A chain read during a revert, a preview for example, therefore stops at the next row.
  - `recover_interrupted` can also write `kept` on a non-quarantine row (`history.py:843-844`), and the rule does not cover that.
  - Replace "Skip `pending`, `failed`, `refused` and `undoing` rows" with "Skip `pending`, `failed` and `refused` rows. Follow `undoing` like `undone`, and `kept` on any row like `done`."
- **Case 10's answer is not the code's words** (plan §5.11 case 10).
  - Restore original is refused by `_compress_why_not` with ORIGINALS_GONE, "The originals were cleared from quarantine, so this can't be restored" (`history.py:320-321`). It is not refused with "This was deleted permanently and can't be restored."
  - P4 keeps that rule ("Compress keeps its Phase 9 rule"). Replace the case-10 answer with: "Restore original is refused 'The originals were cleared from quarantine, so this can't be restored' (`_compress_why_not`)."
- **Plan §5.3's restart wording lags P4.** Plan says "A `restore` whose `src` is an `orig-<uid>` quarantine copy". P4 says "whose `src` is the `dst` of an earlier `orig-<uid>` `quarantine` row". Use P4's wording in the plan.

---

## The ten cases of §5.11, checked against the code

The rows the code writes were read at:
- `organize/apply.py:364-381` (sort and sidecars), `:935-941` (reversal, `aside`, `restore`), `:835` (rollback);
- `compress/swap.py:231, 247, 253, 322, 549`;
- `history.py:630, 641` (purge);
- `duplicates/executor.py:769, 798, 839`.

Each case uses the corrected chain rule, applied to the true rows.

| # | Rows as written | Chain gives the real place? |
| --- | --- | --- |
| 1 | as stated | yes |
| 2 | as stated | yes |
| 3 | as stated (`b` `undone`, `r` `move` p2→p1 `undoes=b`) | yes, p1 |
| 4 | `quarantine` (`:231`) before `swap_in` (`:247`), same `unit`; `movedir` | yes, Film2/film.mkv. Restore original goes to Film2/film.avi only if `_inverse`/`_undo_step`/`_make_parents` stop using `j.src` (P4 §D says so in words) |
| 5 | `aside` (`undoes`=swap_in), `restore` (`undoes`=orig row, carries U), `swap_out` (`:549`, no `undoes`) | yes, Film/film.avi |
| 6 | the reversal row is Q→P unless `:939` changes; the delete's `quarantine` row goes back to `done` | no, as the code stands: see R5-I1 |
| 7 | as stated | yes, while not interrupted; see R5-I6 |
| 8 | as stated (fallback hardlink→copy keeps a copy op, `:144-147`); no `media_file` row for the new file (`_settle_sorted(…, None)`) | yes for the videos; sidecars: see R5-I3 |
| 9 | as stated for a move sort | yes |
| 10 | as stated (`purged` orig row, `delete` orig-U) | place yes; words: see Minor |

Three added cases:

| # | Case and rows | Result |
| --- | --- | --- |
| 11 | Undo from Browse of a move sort, then revert of the Undo, then restore of the sort. Rows: `move` U s0→p1 (`done` again after `_restore_prior`); `move` U p1→s0 (`undone`); `move` U s0→p1 (`undoes`, `done`) | p1. Correct. |
| 12 | Duplicate removed to quarantine (`quarantine` U D/x→Q); folder D renamed to D2 (`movedir`); restore | The chain gives Q, which is correct. The target is D/x, and D is made again beside D2. Wrong: R5-I2 |
| 13 | Hard-link sort (`hardlink` N s0→p1), Undo from Browse (`unhardlink` N), revert of the Undo (`hardlink` N `undoes`), restore of the sort | The chain says "removed"; p1 exists. Wrong: R5-I4 |

## Kinds table (question 3)

- Plan §5.2, P3 §F and P4 §C agree on `KINDS`, `WINDOW_KINDS`, `REVERTIBLE_KINDS` and `REVERSIBLE_OPS` for `rename`, `remove`, `import` and `restore`.
- Against `history.py:34-46` today, the only error is the `compress` row (R5-I5).
- Reverting a `remove` change is a `revert` change (`api/history_routes.py:105, 145` name only `duplicates`/`compress` as `restore`), so it is not revertible. Case 6 therefore applies only to a kind-`restore` change, made by a Part 4 restore or a duplicates revert.
- Case-only rename: no discard, cleanup or recovery code removes the hidden name. The open gap is the kill window (R5-I6).

## Review 4 findings: status

- R4-B1: closed in plan §5.3 and P4 §B. The status list has a gap (Minor), and there is a new hole for redo rows (R5-I4).
- R4-I1: closed for `move` sidecars and the purge rows. Copy-kind sidecars and `executor.py:769`: R5-I3.
- R4-I2: closed for the window and NOT_KIND. The inverse as specified does not work: R5-I1.
- R4-I3: closed for compress originals. The same gap remains for every other restore: R5-I2.
- Minor, the revert of a folder rename rewrites rows and locks: closed (P3 §F, plan §5.2).
- Minor, the line number in plan §5.6: closed.
- Minor, a stopped chain goes on to step 3: closed (plan §5.3, P4 §B, test list).

## Not checked

- P5, UI_SPEC, `tools/check_phase10.sh`, and whether the new test names are wired into it.
- `plan_restore`'s use of `_undo_step`, which moves by the row's own paths, not by the place found. This predates the fix pass, and only its effect on case 4 is noted.
- `mark_reverted`, `counts_of` and `_REVIVED` against `superseded`.
- C3 superseding of Phase 9's `restore` row when an older sort is restored past it.
- Whether the scan's dev/inode identity merges a hard link into its source's row when the source is later deleted.
- The import paths (P4 §G to §K).
- Nothing was run.
