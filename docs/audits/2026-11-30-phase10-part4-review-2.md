# Phase 10, Part 4: second independent review (after the completion run and fix pass C), 2026-11-30

Reviewer: Opus 5.5. I did not change any product code. Branch `p10-ckpt` at `192963c`.

Scope:
- The fixes for the first review (`docs/audits/2026-11-30-phase10-part4-review.md`).
- The completion run, `0709c07` to `19df87d`.
- Fix pass C, the `phase 10 fix C:` commits.

Reproduction tests are in `tests/test_p10_review_part4_2.py`. There are five tests. Each is marked `xfail(strict=True)` with its id. All five fail on the code as reviewed (`pytest --runxfail` shows each assertion), and the file runs in 2.7 s. Where a finding depends on what the scan writes, the tests use real scans (`scan_rule`).

The rule applied throughout: a file is restored only when it is proven to be the file the record is about. When it cannot be told apart from another file, nothing moves.

## 1. The first review's findings, checked again

| Finding | Verdict | Evidence | Variation tried |
| --- | --- | --- | --- |
| **P4-B1** | **Not fixed (new blocker R2-B1)** | The review's test and the two fix C tests pass (`tests/test_p10_review_part4.py`, 13 passed together with my variations). | **Fails** in two cases: (1) an identical twin Y that existed before X was sorted is moved by hand and merged, then X is deleted outside the app; (2) X is deleted and its twin is moved in the same scan, so the scan cannot tell which file the new path is. In both, the twin is moved to X's original place. See R2-B1. **Passes**: three identical old files; X renamed outside the app and scanned twice while a live twin exists; a hard link of the missing file (merged by size and mtime, restored correctly). **Code reading only**: the same size and fingerprint on another device is a candidate, but `CROSS` refuses it at plan time and `rename_noreplace` cannot cross devices. A restore after a journaled folder rename is covered by the existing `test_folder_renamed_in_between_and_sidecars` and `test_quarantine_restore_after_folder_rename_goes_to_new_folder`. |
| **P4-B2** | Fixed | `follow.py:391-395` answers `QUARANTINE_BAD` before any search. Both tests pass. | The quarantine copy changed and confirmed: refused (fix C test). A file whose chain ends in quarantine and is then put back by hand: refused with `QUARANTINE_BAD`, nothing moves (code reading). **Still exposed through R2-B1**: the chain has left quarantine (a quarantine restore), the file is then deleted outside the app, and the keeper is moved by hand. The merged keeper then becomes the candidate (code reading, by analogy with the R2-B1 test). |
| P4-I1 | Fixed | `libraries.is_allowed` (resolved) is called at plan time and again at `apply.py:136`. The test passes. | `rel` through a symlink with a missing subfolder below it (`link/sub/x`). `is_allowed` resolves the existing link part, so the target is refused (code reading). |
| P4-I2 | Fixed for the History routes; **open on `/items/restore` (R2-I3)** | `restore_op` and `restore_change` call `_check`. The test passes. | `/items/restore` on a backfilled latest change is planned "ok". The run uses the same plan. |
| P4-I3 | Fixed | `follow.py:450-456` (plan) and `:609-615` (run). The test passes. | A claim on the target at run time is checked through `claimed_by(fr.target)`. |
| P4-I4 | Fixed for moves; **words lost (R2-M1)** | Videos are planned before sidecars, and `apply.py:138` refuses a follower whose video did not move. The test passes. | A sidecar whose video is not found, refused or in quarantine gets no line in the plan, only `left_out += 1`. The end-to-end run hit this with a quarantined `.srt`. |
| P4-M1 | Fixed | My variation passes: a restore of two files, one of them later locked at its restored place, then the restore is reverted. Only the file whose revert ran has its superseded rows back to `done`. The refused file's rows stay `superseded`. | Rows with a null `media_file_id` are never revived (`revive` drops them). This only matters for legacy or import rows. Noted, no finding. |
| P4-M2 | Half fixed; **the other half is open (R2-I2)** | The fix C test passes: the revert target goes through `original_place`. | Revert the sort, then revert the newer rename: the file moves from s0 into the sorted folder (a re-sort). The revert never supersedes the newer rows. |
| P4-M3 | Fixed (now tested by me) | My variation passes: X is moved by hand and merged at q, then q is edited. The restore answers `CHANGED`. With Confirm, the plan's place is q and q goes back to s0. | |
| P4-M4 | **Not enough (R2-I1)** | The header cap of 300,000 records and the surplus check work. | Measured: a 32 MiB uncompressed backup (120 KB gzip, 546 records, an unknown key holding `[[],[],…]`) took the process from 34 MiB to 786 MiB RSS in `read_backup`. |
| P4-M5 | Fixed | `test_broken_chain_with_no_live_row_is_not_found` passes. | |
| C-I1 | Fixed | The test passes. Preflight and run both check claims on the victims and on the sidecars. | The opposite direction is open: revert and Undo jobs claim nothing (R2-M4). |
| C-M1 | Fixed | The test passes. `recover_interrupted` discards the partial for `hardlink` rows too. | |
| C-M2 | Fixed | The fix C test passes. | |
| C-M3 | Fixed in code, untested | `organize/apply.py` catches `Stopped` in the sidecar loop, fails the row, settles the video and re-raises. | Code reading: the video's later sidecars in the same loop are not handled. In a copy or hard-link sort they stay only at the source, and the plan row is `applied`, so a re-run never adds them. Nothing is lost. It need not block shipping. |

## 2. New findings

| Id | Where | What goes wrong | Reproduction | Fix expected |
| --- | --- | --- | --- | --- |
| **R2-B1** | `backend/mediamaster/restore/follow.py:229-241` (`find`) and `backend/mediamaster/filemgr/merge.py:165-167` (`_merge`) | **A restore still moves a different, identical file.**<br><br>Fix C takes as candidates the rows whose `first_seen_at` is at or after the last place, with no journal rows of their own. It also makes a merge overwrite the merged row's `first_seen_at`. A merged row is, by definition, proven to be another identity (its own uid, which existed before X's last place). Yet it becomes "X's" candidate.<br><br>When the scan could not merge, because two gone rows prove the same new path (§5.1 rule 3: "no merge, and the restore later reports cannot be told apart"), the new row is a candidate too. Restore then picks it as X.<br><br>In both cases the twin Y is moved to X's original place, and Y's own row is left gone. | `test_r2_b1_a_twin_moved_by_hand_and_merged_later_is_never_restored_as_x`: scan; sort X; move Y by hand; scan (the merge keeps Y's uid); delete X outside the app; scan; restore. Output: `AssertionError: Y (uid 6a9a…) was moved to …/lib/Movies/incoming/x.mkv`.<br><br>`test_r2_b1_a_twin_the_scan_could_not_tell_apart_is_never_restored_as_x`: X deleted and Y moved before one scan. Output: `AssertionError: the twin was moved to …/incoming/x.mkv`. | Keep `first_seen_at` as the insert time and revert the `merge.py:167` line. A merged row is never a candidate for another uid.<br><br>Then refuse as "cannot be told apart" (AMBIGUOUS, listing the paths, or NOT_FOUND) when any other row of another uid, live or gone and not gone for good, has the same size and fingerprint as the record. This is the rule the scan's merge already applies.<br><br>Test both of the cases above, plus the existing "first seen after, unique" case, which must stay restorable. |
| **R2-I1** | `backend/mediamaster/backup/format.py:250-286` (`check_file` keeps every key of the parsed object) and `:454-511` (`read_backup` holds every record); cap at `:36` | **A small hostile backup can exhaust memory.**<br><br>The 300,000-record cap does not bound memory. Unknown keys are accepted and kept, and `[]` or `{}` cost about 20 times more in Python than in JSON. A file at the 512 MiB uncompressed limit compresses to about 2 MB, and by the measured ratio it reaches about 12 GB.<br><br>This must be fixed before shipping, because an import of a file someone else gave you is exactly the case the reader is hardened for. | Measured with a scratch script, not a pytest. The 32 MiB file above gave peak RSS 786 MiB (+752 MiB) in 4.4 s, and `read_backup` accepted it. The 512 MiB figure is extrapolated, not run. | Refuse unknown keys, or copy only the validated fields into a fresh small record (a tuple or slots object), so each record is bounded by its checked strings. Better, as the first review said: stream the records into a spool table and plan from there. Test: a backup with an unknown key is refused, and the RSS growth for N records stays under a fixed number per record. |
| R2-I2 | `backend/mediamaster/organize/apply.py:770-812` (`_inverse`, move) and `revert_ops` | **The P4-M2 half fix C left open, now reproduced.**<br><br>A revert follows the file but does not supersede the file's newer rows, as a restore does (§5.5). After "Revert the sort", the newer rename is still offered. Its revert moves the file from s0 to the rename's `src`, inside the sorted folder: a re-sort that nobody asked for. History also still shows the rename in effect while the file sits at s0.<br><br>It cannot restore to a place outside the library (`original_place` and `_parents_allowed`), and I found no case where it refuses wrongly. Fix before shipping: it is a wrong move, although the preview does show it. | `test_r2_i2_reverting_the_newer_rename_after_reverting_the_sort_does_not_re_sort`. Output: `AssertionError: reverting the rename moved the file from s0 into the sorted folder`. | Run the move revert through `follow.plan` and `follow.run` (Part 4 §B: "keep working on top of the same plan"), or at least call `_supersede` for the file's later move, quarantine and restore rows when a move revert runs. A revert of a change whose file rows are all superseded then has nothing to do. |
| R2-I3 | `backend/mediamaster/api/history_routes.py:268-292` (`restore_items`) | **`/items/restore` skips the window and `why_not`.**<br><br>Part 4 §B defines it as "the same plan for a selection of Files items (their latest change)". Only `/quarantine/restore` is exempt ("inside the window or not", plan §8.4 and Part 4 §B). That covers both of its forms, so fix C is right about the selection form of `/quarantine/restore` and wrong about `/items/restore`.<br><br>A file whose latest change is backfilled, outside `history_keep`, or a `restore` change brought back from quarantine is restored from Files while the History route answers 409. | `test_r2_i3_items_restore_honours_the_window_like_the_history_routes`: `restore_op` answers 409, while `/items/restore` previews the move with `will: ok` and a token. | Call `_check(db, change_of(last.batch), window_ids)` per file. Leave a refused file out with its words in `refused`, rather than failing the whole selection. |
| R2-M1 | `backend/mediamaster/backup/plan.py:636-643` | When a sidecar's video is not placed (not found, refused, ambiguous or in quarantine), the sidecar's own item and words are dropped and only `left_out` is counted. In the end-to-end run a quarantined `.srt` had no line, no path and no words. The file was safe in quarantine. | `test_r2_m1_a_sidecar_left_out_with_its_video_still_has_a_line_with_words`. Output: `the sidecar has no line in the plan (left_out=1)`. | Keep the item. Turn a `move` outcome into a refusal with the follower words (e.g. "Its video is not placed, so it stays"). Keep `already` and `in_quarantine` as they are. |
| R2-M2 | `backend/mediamaster/filemgr/merge.py:167` affects `backend/mediamaster/duplicates/rank.py:204-206` | Fix C's overwrite of `first_seen_at` also changes the duplicate keeper's tie-break: "kept the copy that has been in the library longest". A long-held copy that the user moved by hand now counts as the newest, so it is the one sent to quarantine, and the words are wrong. | Code reading. | Revert `merge.py:167` (as in R2-B1). If a merge time is needed, store it in its own column. |
| R2-M3 | `backend/mediamaster/restore/follow.py:558-562`, `backend/mediamaster/history.py:185-192` | Part 4 §B says "Stop leaves the change `partial`". A stopped restore (and a stopped revert, `c7bffc7`) finishes with only the rows that ran. `status_of` sees no failed rows and records `done`. The done steps are journaled and revertible (a restore made of move rows is in the window), so this is about the words only. | Code reading. | On Stop, finish with status `partial` when planned files were not run, or count them as `stopped`. |
| R2-M4 | `backend/mediamaster/api/history_routes.py:109` and `backend/mediamaster/activity/writer.py:37-50` | Revert, Undo and the old revert routes start their job with no items. The runner's claims are the item paths, so these writers claim nothing. A compress encode (a reader allowed beside a writer) can start on a file the revert is about to move. Phase 9's swap then refuses the changed source: no loss, but a wasted encode. It is the other side of C-I1. Their activity row also has a known total of 0. | Code reading. | Pass one item per planned step (as `_restore` does, `722e96b`). |
| R2-M5 | `backend/mediamaster/restore/follow.py:509-529` (`move_row`) | `_supersede` runs in the same transaction as the row's `done`, after the rename. A crash between the rename and the commit leaves the row `pending`. Recovery settles it as `done` and follows the media rows, but the restored change's own row stays `done` and the newer rows are not superseded. History is then wrong for that file (the same symptom as R2-I2). The window is narrow. | Code reading, not reproduced. | In `recover_interrupted`, call `follow._supersede` for a settled `done` row of a `restore` change that has `undoes` set. |

The completion run's code, checked and found sound:
- Restore jobs take their lock keys sorted (`writer.start`: `sorted(set(keys))`).
- The job plans again with its own claims excluded (`job_id`), checks the preview token again, and checks locks and claims again per file in `_run_plans`.
- `mark_item` only moves pending items, so the "skipped" loop after the run does not overwrite done items.
- The restart policy `stopped` for undo, revert and restore leaves no orphan. A half-done restore leaves done move rows that a revert can take back. A crash is settled by `recover_interrupted`, apart from R2-M5.
- The `GET /history` filters (`file=`, `folder=`, `now_at`, `superseded`) are covered by `test_history_file_and_folder_filters_and_now_at`, which passes. I read them and have no finding.
- The selection form of `/quarantine/restore` picks done `quarantine` rows by `media_file_id`. That also picks up the video's sidecar rows, which is intended. Compressed originals in the selection are refused with `SET_ASIDE`, and the other files still run.

## 3. The open items fix pass C left

- **P4-M4: must be fixed before shipping.** This is R2-I1. The header cap is not enough.
  - Scenario: an admin imports a backup someone else sent. The file is about 2 MB gzip, with 8,000 records, each carrying `"x":[[],[],…]` up to 64 KiB. It reaches about 12 GB of dicts and lists before planning starts.
- **P4-M2: must be fixed before shipping.** This is R2-I2.
  - Scenario: sort, rename, revert the sort, then revert the rename. The file is re-sorted into the sorted folder.
  - Fix C's `original_place` part is sound. It follows renames through undone and reverted `movedir` pairs in id order. I found no wrong target outside the library and no wrong refusal.
- **P4-M1 is not a blocker.** It is now verified by my variation (it passes).
- **P4-M3 is not a blocker.** It is now verified by my variation (it passes).
- **C-M3 is not a blocker.** It is untested, and by code reading it is sound for the stopped sidecar. The later sidecars of the same video stay unmoved (copy or hard-link sorts only), and nothing is lost.

## 4. Backup import end to end

A helper ran this for me. The scratch test was `tests/scratch_e2e_backup_r2.py`, deleted before commit, and the run was repeated three times with the same result. Command: `uv run pytest tests/scratch_e2e_backup_r2.py -p no:cacheprovider -s`. The app's data folder was the test's own tmp folder.

**Setup.** A generated library of 14 files (8 videos, 6 sidecars, `.en.srt` and one `.nfo`, in Movies and TV) was scanned and exported (14 records). After the export, each change went through the app's journaled writers:
- a move of Bravo and its `.srt` into TV;
- a file rename through `/items/rename`;
- a folder rename through `/items/rename` with `folder`;
- a delete to quarantine through `/items/delete` (video and `.srt`);
- Echo moved and renamed by hand, then rescanned;
- a compress swap of Golf.

**Plan.** `already 5, move 7, in_quarantine 1, left_out 1`. There were no questions and nothing `not_in_backup`. Each sidecar move goes to its video's folder.

**Apply.** `done 7, refused 0, failed 0, stale 0`. It made one History change: "Imported a backup from 30 Nov: 7 files renamed or moved".

**After the import:**
- Every file is at its backup path with the same sha256, except two:
  - The quarantined video is listed with "In Quarantine now. Restore it from the Quarantine view." That is correct.
  - **Its `.srt` is neither at its backup path nor listed.** This is R2-M1. The file is safe in quarantine.
- Golf is `already`, with its new bytes.
- The database rows match the disk, quarantine was not touched, and the file count and bytes are unchanged.
- Nothing is outside the library folders.
- Folders the import emptied were removed, and `Charlie (2003)` was made under the backup's name.

**A second import.** All `already` plus `in_quarantine 1, left_out 1`. There was nothing to move and no new change.

**Revert of the import** (preview, then token):
- The preview showed `put_back 7, refused []`.
- Every file is back at its pre-import path with the same sha256: 14 files and 24,370 bytes, before and after.
- The rows are back, and the three removed folders were made again while `Charlie (2003)` was removed. The folder list equals the one before the import.
- The change is marked reverted.

There were no 500s and no exceptions, no sidecar was split from its video, and no quarantine file moved.

## 5. Check results

Run in this clone on 2 shared CPUs, one script at a time, in the background. During the first script my own tests and the helper were also running.

- `tools/check_phase10.sh 4`: `SUMMARY: 73 passed, 1 failed, 0 skipped in 98 s`.
  - The FAIL was "group 4 activity, sizes: assert True is False". It was run under that extra load.
  - Re-run alone (`pytest tests/test_p10_activity.py tests/test_p10_sizes.py`): 24 passed, exit 0. I read it as a timing failure, not a regression.
- `tools/check_phase10.sh 3`: `SUMMARY: 65 passed, 0 failed, 0 skipped in 81 s`.
- `tools/check_phase10.sh 2`: `SUMMARY: 46 passed, 0 failed, 0 skipped in 148 s`.
- `tools/check_phase8.sh`: `SUMMARY: 53 passed, 0 failed, 0 skipped in 244 s`.
- `tools/check_phase9.sh`: `SUMMARY: 95 passed, 0 failed, 1 skipped in 392 s`. The skip is item 11, VMAF: there is no libvmaf in this ffmpeg.
- `tests/test_p10_review_part4_2.py`: 5 xfailed (strict) in 2.7 s, and `ruff check` is clean.
- `tests/test_p10_review_part4.py`: all pass, which includes fix C's variants.

**Note for the orchestrator.** Part 1 of `check_phase10.sh` requires every `tests/test_p10_*.py` to be named in the script. This run commits only the report and the test file, so `check_phase10.sh 1` will print one FAIL for `test_p10_review_part4_2.py` until the next pass adds it to part 4.
