# Phase 9 Compress backend: independent review (Opus 5.5, 2026-11-29, of `6ac5db1`)

Saved by the orchestrator as the reviewer wrote it. The repro scripts lived in the cloud session's `/tmp/p9-review/` and were not kept; `tests/test_phase9_review.py` holds the tests written from them. All seven defects were fixed in the fix pass (`4cf455d`..`da5fea4`).

The repro scripts are in `/tmp/p9-review/`. Run one with `.venv/bin/python -m pytest -p no:cacheprovider /tmp/p9-review/<file> --rootdir . -c pyproject.toml -s`. Outputs are in `out_*.txt`. Races, I/O errors and kills are simulated with monkeypatch at the stated instant. Everything else is the real code with real ffmpeg.

## Reproduced defects (most harmful first)

1. **An I/O error after the original went to quarantine deletes the verified new file.** `service._swap_and_finish` (`except OSError`) calls `_finish`, which discards the `.part`. It does so for every OSError from `swap.swap()`, including the `lstat`/`fingerprint` of the `.part` that run *after* the first rename. The job says the swap "could not start", nothing is left at the path, and the nightly purge then deletes the original. `test_swap_oserror.py`: `The swap could not start ([Errno 5]…)`, `at path: False | folder: []`, `after nightly: original in quarantine: False`. **Fix:** stat and fingerprint the `.part` before moving the original. Discard only when `job.op_id is None`; otherwise roll back.

2. **The automatic purge deletes originals that no compressed file replaces.** `swap.originals()` picks `quarantine` rows by their own status. It never checks the job's `swap_in` row or the job's status. Four ways into that state; each ends with nothing at the path and nothing in quarantine after `maintenance.nightly(+8 days)`:
   - B (`test_purge_after_restore.py`): mediaMaster killed during a Restore, after `swap_out`, before the original is renamed back. After restart: `('swap_in','undone'),('swap_out','done'),('restore','failed')`, the API still shows `job: done original: quarantined`, `at original path: False`.
   - C: a Restore whose rename fails after `swap_out`. `_roll_back` cannot undo `swap_out`: `compressed file anywhere: False`.
   - A: a same-name swap where step 2 and its rollback both fail. The job says "can be restored from History".
   - E (`test_swap_dberror.py`): "database is locked" between the renames. The job stays `swapping`, the file is missing while the queue goes on, and only `poster.png.mm-compress.part` survives.

   **Fix:** `originals()` requires `swap_in` `done`, job `done` and the final file present. In Restore, rename the compressed file into quarantine and delete it only once the original is back.

3. **Dropped streams pass verification.** `verify.layout` ignores video streams and the encode maps only `0:V:0`. So MP4 cover art and a second video stream are lost while the job ends `done` (`test_verify.py`): `[('h264', 0), ('png', 1)]` → `job: done` → `[('hevc', 0)]`; the same with two h264 streams in an MKV. **Fix:** compare every video stream (with attached_pic) in the layout, or skip such files at scan.

4. **Every video with no audio and no subtitles fails, with wrong words.** When `streamhash_argv`'s `-map 0:a? -map 0:s?` match nothing, ffmpeg hashes the video instead: `job: failed The copied audio or subtitles are not bit-identical.` **Fix:** skip the hash when the source has no audio or subtitle streams.

5. **Upper-case extensions are renamed without being shown.** `scan.apply_facts` stores the lower-cased extension: `IMG_0001.JPG` became `IMG_0001.jpg` while `candidate_json` said `container_changes: False` (`test_case_ext.py`). Only images were run. By reading, `Movie.MKV` would become `Movie.mkv`, and a case-insensitive share would refuse every such file. **Fix:** keep the source suffix when only its case differs.

6. **One file can get two active jobs.** `plan_jobs` and `create_jobs` are not atomic and there is no unique guard. With the interleaving forced: `queued jobs for one file: [1, 2]` (`test_double_queue.py`). The size and mtime checks usually stop the second job. **Fix:** a conditional `UPDATE … SET state='queued' WHERE id=? AND state='ready'` in `create_jobs`.

7. **The preview token ignores preset and codec.** A preview for `transparent` was accepted for `smaller` (`test_token_preset.py`: `queued job preset: smaller`). **Fix:** include both in the hashed steps.

## Suspected, not reproduced

- **1 % frame tolerance:** with a fake runner (`check_frame_tolerance.py`), 1550 missing frames (about 65 s of a 2-hour film) pass while the audio is intact. I could not make a real ffmpeg drop frames and still exit 0.
- **Same-size rewrite during the encode:** a source rewritten with the same size and its mtime put back goes unnoticed; no fingerprint from job start is compared. Not tried.
- **Preview mode switched on at runtime:** it does not pause jobs already queued; only a restart does. The plan doesn't ask for more; design question.
- **Recovery's `UNCLEAR` branch** leaves a quarantine row that ends up `done`, so it has the same purge exposure as #2. Not run.

## Checked and found sound

- Each crash point inside `swap()` is settled correctly by `recover()`; a requeue removes only the recorded `.part`.
- Restore refuses a changed compressed file and a purged original, and brings an `.avi` back under its own name.
- Phase 8 cleanup never takes compress originals; prune keeps their changes; compress takes no window slot; Undo of an older sort is blocked.
- Preview mode: queuing, purging and Restore need the token; keep=0 and nightly purges are skipped; Test writes nothing.
- API: wrong types answer 422, the limits hold, 40 000-id lists cause no 500, and every route answers 401 without auth.
- A 251-character name fails cleanly ("File name too long") and leaves nothing behind.
- Nothing is overwritten (O_EXCL, `rename_noreplace`). Hard links, symlinks and sources outside the roots are refused.
