# Phase 9 Compress backend: second independent review (Opus 5.5, 2026-11-29, of the fix pass `da5fea4` at `eaadd3b`)

Saved by the orchestrator as the reviewer wrote it. The scripts lived in the cloud session's `/tmp/p9-review2/` and were not kept; `tests/test_phase9_review.py` holds the tests written from them.


Scripts and outputs are in `/tmp/p9-review2/{q1,q2,q3}`; run them with pytest as the first review did. Kills, errors and races are injected at a real instant; the rest is real code and real ffmpeg. The author's 20 tests in `tests/test_phase9_review.py` pass and assert the real outcome, not something weaker.

## Question 1

1. **Gone** (script adapted: nothing is journaled now): `nothing was moved.` and `original at its path, unchanged: True`.
2. **Gone.** A, C: `after nightly: original in quarantine: True`. B (startup now also runs `reconcile`): `API job: failed original: quarantined`, kept after the nightly purge. E: `('quarantine', 'rolled_back')`, `at path: True`.
3. **Gone** (adapted: the queue now answers 409): `candidate state: skipped This file has cover art…`.
4. **Gone.** `job: done None`.
5. **Gone.** `folder now: ['IMG_0001.JPG']`.
6. **Gone.** `queued jobs for one file: [1]`.
7. **Gone.** `…preset=smaller: 409`.

## Reproduced defects

**1. A purge racing a Restore loses both files.** This covers Purge now, the nightly purge and keep 0. Nothing makes `apply.revert_ops` and `swap.purge_originals`/`history.purge_rows` wait for each other. The purge checks `replacement_problem` for every file, then deletes them one by one. The Restore checks the original, deletes the compressed file, then renames the original back. `q2/test_race_purge_restore.py` (real API; events only pause the threads):
`purge: replacement_problem -> None` → `restore: compressed file removed` → `purge: original deleted from quarantine` → `AFTER: anything at path: False | original in quarantine: False`. The job then says, wrongly, `It is whole in quarantine`.
The purge's gap between check and delete covers the whole run. The Restore's gap is one unlink plus a few commits. **Fix:** one process-wide lock around each Restore group and each purge deletion, with `replacement_problem` re-checked under it. Or: the Restore renames the compressed file into quarantine and deletes it only once the original is back.

**2. Preview mode does not hold files resumed earlier.** `service.resume` approves every queued job even with preview mode off, and approvals never expire. `q3/test_regressions.py::test_resume_before_preview_on_bypasses_hold`: `preview mode on: True`, `queue: idle`, `jobs: ['done', 'done'] | originals replaced: [True, True]`. **Fix:** approve only while `dry_run` is on, and clear `approved` when preview mode is switched on.

**3. A finished rollback is reported as "unclear" (nothing lost).** `swap.settle` sees "the original is back at its path" only while the `quarantine` row is `pending`. This bites when a rollback rename ran but its commit did not: a kill and a second restart, or a database error and then the retry in `_settle_now`. `q2/test_restart_paths.py::test_two_restarts…`: `at path is the original: True | in quarantine: False`, but `original: quarantined … Check the file and its original in quarantine.`, and Restore answers `409 This step can't be reverted.` **Fix:** nothing in quarantine and the file at the path matches the row's fingerprint → `rolled_back`, `"back"`.

**4. The candidate stays "running" after an in-process unclear swap.** `_swap_and_finish` never updates it in that case: `candidate after the job ended: running`. Queuing it again is refused (`it is not ready`) until the next scan. **Fix:** `cand.state = state_of(cand)` there and in `recover`'s unclear branch.

**5. A Restore killed right after the original's rename leaves the job "done".** `reconcile` does not cover it: `('restore', 'done')`, `job: done | original: None | saved_bytes: 68`, `candidate: done`. The totals keep the saving, and the file can't be compressed again. **Fix:** at startup, apply `after_restore` to a done job whose `restore` row is `done`.

## Suspected, not reproduced

- Two Restores of one file at once: the second one's failure path may set the `quarantine` row back to `done`. Wrong rows, no loss.
- The scan's `active` map is taken once at the start, so a job that starts or ends mid-scan can get a stale candidate state.

## Checked and found sound

- Every failure point in `swap()` ends with the original at its path or restorable.
- keep 0 with an error after both renames: `original: purged | at path: compressed`. With the new file gone: put back.
- Restore while a swap is between its renames (allowed: `_compress_why_not` ignores a running change): no loss; the job's text is wrong.
- Originals of failed, unclear and partly restored jobs are never purged. Purge now lists them as refused and follows `move` rows.
- A foreign file at the path: purge holds the original, Restore waits for the path to be free, nothing is deleted.
- Not skipped, every stream kept: MKV with font, subtitles and chapters; MOV and MP4 with timecode; MP4 with chapters; video-only MKV with a font. Stale facts are caught at job start.
- The stream hash still runs when the source has audio or subtitles.
- `.AVI` becomes `.mkv` and Restore brings back `.AVI`; `.Mp4` keeps its name.
- No file stuck as "Already in the queue" after a failure or a cancel.
- The preview hold ends on Cancel and lifts within 5 s when preview mode goes off.
- The token refuses a changed keep-days value, preset or codec.
