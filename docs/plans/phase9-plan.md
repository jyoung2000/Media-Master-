# Phase 9 plan: Compress

Source: `COMPRESS_PROMPT.md`. Written by Fable 5.2 (step 1). Step 2 (Opus 5.5, backend) and
step 3 (Fable 5.2, UI) both build from this file. If either step has to change a contract in
§5, it updates this file in the same commit.

Precedence: `session-notes.md` > SPEC §13 > Phase 8 (SPEC §17) > `COMPRESS_PROMPT.md`. Where
the prompt conflicts with SPEC §13 or Phase 8, §13 and Phase 8 win; each case is listed in §11.

Never call video compression "lossless". Fixed labels: "Compress video (audio and subtitles
untouched)" and "Optimize images (lossless)".

---

## 1. Architecture

### 1.1 Modules

New package `backend/mediamaster/compress/`:

| Module | Job |
| --- | --- |
| `__init__.py` | Constants (`PART_SUFFIX = ".mm-compress.part"`, extension tables, presets), settings accessors. Imports nothing heavy. |
| `probe.py` | ffmpeg feature detection and the encoder ladder (§6.1). Result cached in the process and saved in setting `compress_capabilities`. |
| `commands.py` | Pure functions that build argv lists (encode, test sample, ffprobe, first frame, streamhash) and parse `-progress`. No I/O, so they are unit-tested as text. |
| `scan.py` | Walks the library roots, ffprobes videos, reads image headers, writes `compress_candidates` with a verdict and reason (§6.5). |
| `verify.py` | Video verification (§6.6) and image verification (§6.8). Returns `None` or the reason in plain words. |
| `picture.py` | (Quality pass, Jalon's request of 2026-11-29T17:35Z.) The picture's format from ffprobe: chroma, bit depth, alpha, colour tags, full range, rotation, frame-rate fields; `format_skip` (what the encoder can't keep, §6.5). Pure functions. |
| `quality.py` | (Quality pass.) The comparison run that decodes both files once (frame timestamps, per-frame SSIM / PSNR, VMAF with libvmaf) and the gate's thresholds and words (§6.6). |
| `images.py` | PNG / JPEG optimization. Imports `oxipng`, `mozjpeg_lossless_optimization` and `PIL` inside its functions only. |
| `swap.py` | The journaled swap (§2.3), the queue's plan step (`plan_jobs` → `Step`s, used for preview and run), DB follow-up after a swap and after a restore, purge of compress originals. |
| `service.py` | `CompressService`: one video worker thread, an image pool of 2 threads, the test queue, pause / resume / cancel, run window, free-space guard, startup recovery, SSE publishing. |
| `api/compress_routes.py` | The API in §5. |

Edited: `duplicates/executor.py` (three guarded removals, §2.1), `history.py` (kind, ops,
window, purge scope, recovery, §3), `organize/apply.py` (revert engine learns `swap_in`, §3.4),
`maintenance.py` (nightly purge of compress originals), `settings_store.py`, `api/routes.py`
(settings), `api/history_routes.py` (unit grouping, restore kind), `models.py`, `config.py`,
`app.py`, migration `0010_compress.py` (and `0011_compress_quality.py`, quality pass).

### 1.2 Reuse of Phase 8 (no second store)

- **change_set**: new kind `compress`. One change per uninterrupted queue run (§3.1), made by
  `history.Change`, lazily at the first journal row.
- **journal_op**: the original going to quarantine is the existing `quarantine` op, with size,
  mtime and fingerprint. The new file taking the name is the new op `swap_in`. Its reversal is
  `swap_out`. Purges are the existing `delete` op in a `cleanup` change.
- **Quarantine**: the same folder `<root parent>/.mediamaster-trash/<date>/…`, via
  `executor._trash_target` and `rename_noreplace`.
- **Preview tokens**: `history.Step`, `token_of`, `wants_preview`, `check_token`,
  `preview_payload`. New preview ops `compress`, `optimize`, `swap_out`.
- **Revert engine**: `plan_revert` / `revert_ops` / `_run_group` in `organize/apply.py`, reached
  through the existing History endpoints. No compress-specific restore endpoint.
- **Single deleter**: every removal ends in `executor._remove_file` (§2.1).
- **Crash recovery**: `history.recover_interrupted`, preceded by `compress` recovery (§1.8).
- **Settings**: flat keys in the `setting` table through `GET/PATCH /settings` (§4.3).

### 1.3 Scope of files

Candidates are files inside library roots (`libraries.roots(db)`, categories movie, tv, anime;
not the "New files" folder: files there are about to move). Every path is checked with
`libraries.is_allowed(path, allowed_roots(db))` after resolving, at scan, at job start and
before each write. The scan never follows symlinks and skips `.mediamaster-trash`, folders
starting with `.`, and names ending in `.mm-compress.part` or `.mm-partial`.

### 1.4 Workers, inside the one process (SPEC §3.1)

- **Video queue**: one dedicated thread, one job at a time, sleeping on a `threading.Event`
  when idle (no polling). It starts one ffmpeg subprocess per job at low CPU and IO priority
  (`media._low_priority`). Tests (sample encodes) run on the same thread, before the next job,
  never beside a running encode.
- **Image pool**: 2 threads, each takes one image job at a time. Separate from the video queue.
  The image libraries are imported on first use; after the queue drains nothing keeps running.
- **Scan**: one thread, at most 2 ffprobe subprocesses at a time (the §3.1 default). Manual
  only (the Scan button); no scheduled compress scan, so library disks stay asleep.
- Idle cost: three sleeping threads, no timers except the run-window wake-up (one
  `Event.wait(timeout)`), no heavy imports. Target: idle RAM unchanged (about 95 MB, budget
  150 MB). A test asserts `PIL`, `oxipng` and `mozjpeg_lossless_optimization` are not in
  `sys.modules` after startup.
- Progress SSE is throttled to one event per second per job.
- SPEC §3.1 wording changes in 0.7: "Processes: one Python process; ffprobe as short-lived
  subprocesses; one ffmpeg encode subprocess while the Compress video queue runs".

### 1.5 Encoder probe

At startup, in a background thread after the app is serving (never blocks startup), and on
`POST /compress/capabilities/redetect`. Off in tests (`MEDIAMASTER_COMPRESS_PROBE_AT_START=false`
in `tests/conftest.py`); when no result exists the first call that needs one runs the probe.
The result is cached per process (keyed by ffmpeg path and version line) so the test suite
probes once. Details in §6.1.

### 1.6 Free-space guard

Before each job: `shutil.disk_usage(source.parent).free >= source size` (video and image).
If not, the job stays `queued` and that queue pauses with `paused_reason: "disk_full"` and the
words "Not enough free space on this drive for the next file (needs X, Y free). Free some
space or purge originals, then press Resume." Resume is manual. The swap itself needs no extra
space: quarantine is a rename on the same drive.

### 1.7 `.part` files

- Name: `<final name>.mm-compress.part` in the source's own folder (for example
  `Movie.mkv.mm-compress.part`; for an AVI source `Movie.mkv.mm-compress.part`). It still ends
  in `.part` as the prompt asks, and the infix makes it the app's own (other tools use plain
  `.part`, see the Phase 5 review).
- Created by the app with `os.open(path, O_CREAT | O_EXCL | O_WRONLY)`: if anything already
  has that name the job fails ("A file named … is already there") and nothing is touched.
  `compress_jobs.part_path` is committed **before** the file is created (journal before write).
  ffmpeg then writes into it with `-y` and an explicit `-f`. Images are written by the app into
  the same kind of file and fsynced. The video `.part` is fsynced before the swap.
- Nothing media-sized goes to `/config`, cache or `/tmp`. Exception: with libvmaf, the three
  20-second test samples go to `<config>/compress-test/` and are removed through
  `executor.discard_app_file` (§6.7).

### 1.8 Restart safety

Order at startup, in the existing `_recover` thread, before workers start:

1. `compress.service.recover(db)`:
   - A job left `swapping`: `swap.settle` reads the disk (only renames, nothing deleted).
     Original in quarantine and nothing at either name: put the original back with
     `rename_noreplace`, journaled as a `rollback` row in the same batch (the Phase 8 op), then
     treat it as the next case. The journaled new file (size, mtime, fingerprint of its
     `swap_in` row) at the final path and `.part` gone: the swap ran; settle the rows as done
     and finish the job as `done`. Anything else is unclear: the job fails in plain words and
     nothing is touched; the `quarantine` row is set `done` while the original is provably
     whole in quarantine (so History can restore it), else `failed`. (Fix pass: before, the
     unclear branch left the row to Phase 8, which marked it failed or left it done.) Second
     review: nothing in quarantine and the file at the path is the original by the row's size,
     mtime and fingerprint → the rollback ran and its rows were not written (a second restart,
     or a database error and the retry): `rolled_back`, its `rollback` row `done`, "back". An
     unclear job's candidate gets its state from its verdict again (it said "running").
   - A job left `running` or `verifying` (or rolled back above): remove its recorded `.part`
     through `executor.discard_compress_part` (§2.1), set `queued`, clear progress.
   - Candidates left with a running test: test cleared.
   - Queues come back **paused** when there are queued jobs and preview mode is on; otherwise
     they resume.
2. `history.recover_interrupted(db)` (Phase 8) settles any row still `pending` (it learns
   `swap_in` like `move`, `swap_out` like `uncopy`) and finishes the `running` change with
   " (mediaMaster stopped partway)".
3. `compress.service.reconcile(db)` (fix pass): a `done` job whose `swap_in` row is no longer
   done (a Restore stopped after the compressed file was set aside and before the original went
   back) becomes `failed` with "The restore stopped partway: …"; its original stays in
   quarantine, restorable, and is never purged; the file set aside is removed by the next
   Restore that brings the original back. Second review: a `done` job whose `quarantine` row is
   `undone` by a `restore` row that is done (stopped right after the original's rename, before
   its rows followed) is finished as restored (job, candidate and media file follow, the file
   set aside is removed through `drop_asides`), so the totals lose its saving and the file can
   be compressed again.

Only `.part` paths recorded in `compress_jobs.part_path` are removed. The app never sweeps
folders for `*.part`. A `.mm-compress.part` file that the scan meets and no job row records is
reported in the scan counts as "leftover" and left alone.

---

## 2. Safety

### 2.1 Every removal path

| What is removed | When | Function (all in `duplicates/executor.py`, all end in `_remove_file`) |
| --- | --- | --- |
| The app's `.part` | encode failed, verify failed, not worth it, cancel, startup recovery | `discard_compress_part(path, recorded_path, allowed)` (new) |
| The new (compressed) file | Restore from History, last (set aside in quarantine first) | `remove_compressed_output(path, size, mtime, hash, original, allowed)` (new) |
| A quarantined original | Purge now, nightly purge, keep = 0 | `purge_quarantined(...)` (Phase 8) |
| VMAF test samples in `/config/compress-test` | after a test | `discard_app_file(...)` (existing) |

**One lock for every removal of an original or a compressed file (second review).** The first
fix pass made each removal check the other file, but a purge and a Restore of the same file
could still interleave (the purge checked every file first and deleted afterwards; the Restore
deleted the compressed file before the original was back), and both files were lost. Now
`executor.QUARANTINE_LOCK` (one re-entrant lock per process) is taken by every code path that
removes a compress original from quarantine or removes a compressed file, and its precondition
is checked again under it, immediately before the removal, from the disk and from rows read
again from the database (`expire_all`, so nothing is trusted from before the wait). The swap,
its settling and each Restore group hold the same lock while they move those files, and a
Restore no longer destroys the compressed file before the original is back: it renames it
aside into quarantine (`<quarantine copy's folder>/<name>.<job>.mm-aside`), brings the
original back, and removes the file set aside last. A caller commits before it waits for the
lock, so no thread holds SQLite's write lock while it waits (no deadlock with the 5 s busy
timeout). Every caller that removes or renames a compress-related file:

| Caller | File and what happens to it | Lock | Re-checked under the lock, right before |
| --- | --- | --- | --- |
| `history.purge_rows` ← `swap.purge_originals` (Purge now; nightly with keep N; keep 0 right after a swap) → `executor.purge_quarantined` | original in quarantine: deleted | `QUARANTINE_LOCK` per file (taken again inside `purge_quarantined`) | the `quarantine` row read again is still `done`; `swap.replacement_problem` (job done, `swap_in` done, compressed file at its place, followed through moves, with the size, mtime and fingerprint of the `swap_in` row); `quarantine_copy_problem` (the quarantine file is the app's copy) |
| `history.purge_rows` ← Phase 8 `purge_quarantine` | duplicate copies in quarantine: deleted (compress originals are never among them, `_purge_candidates`) | same | the row read again is still `done`; `quarantine_copy_problem` |
| `apply._run_group` for a compress group (Restore of one file or a run) | holds the lock for all the steps below | `QUARANTINE_LOCK` for the whole group | every row the group reverses, read again, is still `done` as planned; otherwise nothing runs ("…restored or cleared by something else while this waited") |
| `apply._swap_out` (Restore step 1) | compressed file: renamed aside into quarantine, never removed here | the group's | compressed file unchanged since the swap (`executor.compressed_output_problem`); original whole in quarantine (`quarantine_copy_problem`); `rename_noreplace` |
| `apply._undo_step` for `quarantine` (Restore step 2) | original: renamed from quarantine back to its path | the group's | `rename_noreplace` (never over another file; fails when the copy is gone); a failure rolls step 1 back |
| `apply._roll_back` for an `aside` row | compressed file: renamed back to its place | the group's | `rename_noreplace`; when that fails too, both files stay in quarantine and the job becomes failed ("The restore stopped partway…"), restorable |
| `swap.drop_asides` ← end of a Restore group; startup `reconcile` (a Restore stopped after the original's rename) → `executor.remove_compressed_output` | compressed file set aside: deleted (journaled `swap_out`) | `QUARANTINE_LOCK` (held by the group; taken again) | the job's `quarantine` row read again is `undone` (the original back by its rows); the file set aside is the journaled compressed file (regular file, size, mtime, fingerprint); the original is whole at its path (size, mtime, fingerprint); inside a quarantine folder. A refusal keeps it (row `kept`) |
| `swap.swap` (`_swap_locked`) | original → quarantine; `.part` → final name; on failure the original back | `QUARANTINE_LOCK` across both renames | size, mtime and fingerprint of both files read before; `rename_noreplace` each |
| `swap.settle` (at once after an error; at startup) | original back from quarantine (`rollback`) | `QUARANTINE_LOCK` | the disk read under the lock (original, quarantine copy, final name, `.part`); `rename_noreplace` |
| `swap.discard_part` ← `CompressService._discard_part` (failed, not worth it, cancelled, settled "back") and startup `recover` (requeue) → `executor.discard_compress_part` | the job's recorded `.part`: deleted | `QUARANTINE_LOCK` | `swap.part_removable` on rows read again: the job never moved its original, or the original is provably at its path, or provably whole in quarantine with its row `done`; plus the executor's own (name, recorded path, regular file, inside the roots). After an unclear swap the `.part` stays |
| `executor.discard_app_file` (VMAF sample) | the app's sample in `/config/compress-test` | none | never a user's file: under the app's folder, `.mkv` suffix |
| `apply._remove_left_folders`, `history._remove_empty_quarantine` | empty folders | none | `os.rmdir` only removes an empty folder |

Nothing else removes or renames a compress-related file: ffmpeg is never asked to delete, and the
scan never removes anything. `tests/test_phase9_review.py` forces the purge/Restore interleaving
both ways (purge checked first, for Purge now and the nightly purge; Restore first, Purge now in
its middle), two Restores of one file at once, and a kill at each Restore step.

- `discard_compress_part` removes only when **all** hold: the name ends with
  `.mm-compress.part`; it is a regular file, not a link; `path == recorded_path` where
  `recorded_path` is the `part_path` of a `compress_jobs` row the caller loaded; the resolved
  parent is inside `allowed`. Missing file: returns False. Anything else: `RemovalRefused`.
  That is the proof it is the app's own: the app made it with `O_EXCL` under a name it
  recorded first.
- `remove_compressed_output` removes the new file only while it is unchanged since the swap
  (size, mtime, fingerprint as journaled in the `swap_in` row), inside `allowed`, not a link,
  **and** the original is whole where it is now (`original`: since the second review the
  original back at its path, the compressed file set aside in a quarantine folder, which is
  then `allowed`; `quarantine_copy_problem(...) is None`). So the removal can never leave the
  user with neither file.
- `tests/test_single_deleter.py` stays as it is and stays true: no `os.unlink`, `os.remove`,
  `Path.unlink`, `rmtree` or `send2trash` anywhere under `compress/`, and still exactly one
  `os.unlink` in the executor. ffmpeg is never asked to delete anything. New tests cover the
  refusals of both new functions.

### 2.2 Rules

- **Never overwrite** (§13.1): `.part` is created with `O_EXCL`; both swap steps use
  `rename_noreplace`; a container change whose target name exists (`Movie.mkv` beside
  `Movie.avi`) is skipped at scan and guarded again at swap.
- **Journal before write** (§13.5): `part_path` committed before the file exists; each swap
  step writes its `pending` journal row first (`Change.journal`).
- **Inside the roots** (§13.3): source, `.part`, final path and quarantine path are resolved
  and checked before each write. Symlinked files are skipped at scan.
- **Unchanged source**: at job start and again right before the swap, the source's size and
  mtime must equal the candidate's, and right before the swap the source must still be exactly
  as the job started on it: device, inode, size, mtime, ctime and fingerprint (fix pass: a
  rewrite that keeps the size and puts the mtime back still changes the ctime). Otherwise the
  job is `skipped` ("The file changed while it was being compressed; scan again") and the
  `.part` is discarded.
- **Hard links**: a file with `st_nlink > 1` is skipped ("Another name shares this file's data
  (a hard link), so compressing it would not free space and would split the two").

### 2.3 Swap order (original recoverable at every instant)

After verification passed, job status `swapping`:

1. Journal `quarantine` (src = original path, dst = quarantine path, size, mtime, fingerprint)
   → `rename_noreplace(original, quarantine path)` → row `done`.
2. Journal `swap_in` (src = `.part`, dst = final path; size, mtime and fingerprint of the new
   file, taken from the `.part` before the rename; the rename keeps them) →
   `rename_noreplace(.part, final path)` → row `done`.
3. DB follow-up (§3.5), job `done`.

The size, mtime and fingerprint of both files are read before step 1, so an I/O error there
moves nothing. If step 1 fails: nothing moved; job `failed`, `.part` discarded. If step 2
fails (something appeared at the final path): the original is put back (`rename_noreplace`,
journaled `rollback`), job `failed`, `.part` discarded. Any other error after step 1 (a
database error, an unexpected exception) is settled from the disk at once by the same
`swap.settle` the startup recovery uses (§1.8): the original is put back, or the swap is
finished, or (unclear) nothing more is touched; never a deletion. When even that fails, the job
stays `swapping` for the startup recovery and the queue pauses with words. A crash between 1
and 2 is handled by §1.8. At no instant is the original gone: it is at its path or in
quarantine, whole.

**The purge rule (fix pass, the invariant):** an original leaves quarantine for good only when
the compressed file that replaces it is provably in place and the job is done: the job is
`done`, its `swap_in` row (same job, same batch) is `done`, and the file there (followed
through later `move` rows still in effect, when a sort moved it) has the size, mtime and
fingerprint the `swap_in` row recorded. This holds for every purge: nightly, keep = 0 and
"Purge now". Originals of a failed swap, a Restore stopped partway or an unclear recovery are
never offered; an original whose compressed file is gone or changed is listed as refused by
"Purge now" and skipped by the automatic purges, and stays restorable. Second review: the rule
is checked again under `executor.QUARANTINE_LOCK` right before each deletion, and a Restore
holds the same lock, so the two can no longer interleave (§2.1).

---

## 3. History and the revert window

### 3.1 One change per run

A run is the time one queue (video or image) works without stopping. The change is created at
the run's first swap and finished when that queue goes idle for any reason (drained, paused,
cancelled, window closed, disk full). Resuming starts a new change. Jobs added while a run is
active join it. Titles: "Compressed 12 videos, saved 4.2 GB" / "Optimized 340 images, saved
120 MB" (saved = source minus output). Counts gain `compressed` (done `swap_in` rows). Jobs
that fail or are not worth it write no journal row (nothing changed on disk); they are visible
in the job list only.

### 3.2 The window ("a big run must not push other changes out")

- `history.WINDOW_KINDS = ("sort", "sort_auto", "duplicates", "undo")`: only these take one of
  the `history_keep` positions (`window_ids`). **A compress change takes no position**, so no
  number of compress runs can make a sort or a duplicate removal "Too old to revert".
- `history.REVERTIBLE_KINDS` gains `compress`. For a compress change `why_not` skips the window
  test. It is revertible while at least one of its `quarantine` rows is still `done` (the
  original is still in quarantine); after that the reason is `ORIGINALS_GONE` = "The originals
  were cleared from quarantine, so this can't be restored".
- How long that is depends on `compress_keep_originals_days`, not on `history_keep`.
- Overlap rule (Phase 8) applies both ways because `compress` is in `REVERTIBLE_KINDS`: an
  older sort of the same file is blocked by the compress change (409 with its title, "Revert
  both" works: the original comes back first, then the sort is reverted); a compress change is
  blocked by a newer sort that moved the new file.

### 3.3 Quarantine retention for compress originals

- Phase 8's `_purge_candidates` excludes rows whose change is of kind `compress` (it would
  otherwise purge them by `duplicate_trash_days` because they are never in the window).
  `quarantine_summary` excludes them too and gains `compress: {files, bytes}`.
- `swap.purge_originals(db, *, preview, token, job_ids=None, now=None, trigger)` is the compress
  purge: candidates are compress `quarantine` rows still `done` that the purge rule (§2.3)
  allows; for the automatic paths only those older than `compress_keep_originals_days`. Same shape as `history.purge_quarantine`
  (share its loop; do not copy it): per file `quarantine_copy_problem`, journal `delete` in a
  `cleanup` change (title "Cleared N compressed originals from quarantine"), then
  `executor.purge_quarantined`. The quarantine row becomes `purged`; the job gets `purged_at`.
- `compress_keep_originals_days`: N ≥ 1 = nightly maintenance purges originals older than N
  days; `0` = purge each original right after its swap (one `cleanup` change per run); `-1` =
  manual only ("Purge now").
- While preview mode is on, **no automatic purge runs** (as in Phase 8): not nightly, not the
  `0` setting. Originals then wait for "Purge now", which goes through the preview dialog.

### 3.4 Restore

Through the existing endpoints: `POST /history/{id}/revert` (whole run) and
`POST /history/ops/{op_id}/revert` (one file). The resulting change is of kind `restore`.

- `journal_op.unit` (new column, the compress job id) groups a file's rows, because images and
  some videos have no `media_file` row. `plan_revert` buckets by `(batch, "u", unit)` when
  `unit` is set; `/history/ops/{op_id}/revert` gathers the rows with the same batch and unit.
- Per file, newest row first, all or nothing (Phase 8 `_run_group` with rollback), under
  `executor.QUARANTINE_LOCK` for the whole file, and only while every row it reverses is still
  `done` when read again under the lock (second review: a second Restore of the same file that
  waited for the first is refused with "This file was restored or cleared by something else
  while this waited, so nothing was done." and leaves the rows as they are):
  1. `swap_in` reversed by setting the compressed file aside (journaled `aside`, src = its
     place, dst = `<quarantine copy's folder>/<name>.<job>.mm-aside`, `undoes` the `swap_in`
     row): a rename beside the original's quarantine copy, only while the compressed file is
     unchanged and the original is whole in quarantine. Refused when the new file changed: "The
     compressed file was changed after mediaMaster made it, so it was left alone. The original
     stays in quarantine." When the new file is already gone there is nothing to set aside
     (`aside` with an empty dst) and the original comes back (fix pass).
  2. `quarantine` reversed as `restore` (Phase 8, unchanged): the original goes back to its
     original path, extension included, with `rename_noreplace`. When this fails, step 1 is
     rolled back (the compressed file renamed back to its place, journaled `rollback`).
  3. Last, with the original back: the file set aside is removed (journaled `swap_out`, src =
     the file set aside) through `executor.remove_compressed_output` (§2.1), which checks again
     that the original is whole at its path. Before the second review the compressed file was
     deleted in step 1, so a failure or a purge before step 2 could leave neither file.
- `plan_revert` change needed: inside one group the `quarantine` check must see that the
  `swap_in` reversal frees the original's path (same-name case). Use a group-local overlay of
  the `_View` that is merged into the view only when the group is not refused. Phase 8 results
  for other kinds must not change (its tests are the proof).
- Preview steps: `swap_out` (src = new file, dst = "") and `restore` (src = quarantine path,
  dst = original path).
- A file whose group fails after step 1 and whose rollback fails too (something took the
  name) is reconciled (fix pass): its job becomes `failed` with "The restore stopped partway:
  the original could not be put back where it was. It is whole in quarantine; restore it again
  from History.", the original stays in quarantine (`original: "quarantined"`) and can be
  restored again; that later Restore also removes the file set aside.
- Preview steps are unchanged (`swap_out`, `restore`); the run journals `aside`, `restore`,
  `swap_out` in that order.

### 3.5 DB follow-up

- After a swap: the `media_file` row for the original path, when one exists, gets the final
  path (and `unit_path` when it was the file itself), the new size, mtime, dev and inode;
  `fingerprint`, `full_hash`, `fingerprint_key`, `media_info`, `probe_key` are cleared so they
  are read again; `state` is untouched. The candidate becomes `done`.
- After a restore (`g.kind == "compress"` in `_run_group` → `swap.after_restore`): the
  `media_file` row gets the original path and stat back, same clears; the job becomes
  `restored`; the candidate is blocked like a "not worth it" one ("Restored by you; left alone
  until the file changes").

---

## 4. Data model

### 4.1 Migration `0010_compress.py` (down_revision `0009_history`)

`compress_jobs`:

| Column | Type | Note |
| --- | --- | --- |
| id | Integer PK | also `journal_op.unit` |
| kind | String(8) | `video` \| `image` |
| candidate_id | Integer, index | → compress_candidates.id (no FK cascade) |
| path | Text, index | source path |
| out_path | Text | final path (differs for a container change) |
| part_path | Text, nullable | set and committed before the file is created; cleared when gone |
| status | String(14), index | `queued`, `running`, `verifying`, `swapping`, `done`, `failed`, `skipped`, `not_worth_it`, `cancelled`, `restored` |
| encoder | String(16) | `hevc_qsv`, `hevc_nvenc`, `libx265`, `av1_qsv`, `libsvtav1`, `oxipng`, `mozjpeg` |
| preset | String(12) | `transparent` \| `balanced` \| `smaller`; null for images |
| src_codec | String(16) | |
| src_bytes, out_bytes | Integer | |
| src_mtime | Float | |
| fps, progress, eta_seconds | Float, nullable | progress 0 to 1 |
| created_at, started_at, finished_at, purged_at | DateTime(tz) | |
| error | Text | plain words; also the reason for skipped / not worth it |
| batch | String(32), index, nullable | the change's batch |
| change_id | Integer, nullable | "history ref" |
| op_id | Integer, nullable | the `quarantine` journal row (for per-file restore) |
| quality | Text, nullable | migration `0011_compress_quality.py` (Jalon's request of 2026-11-29T17:35Z): the measured picture check as JSON (§5.7 `quality`); null until the comparison ran, and for images |

`compress_candidates` (one row per file the scan saw):

| Column | Type | Note |
| --- | --- | --- |
| id | Integer PK | |
| kind | String(8), index | `video` \| `image` |
| path | Text, unique | |
| root_id | Integer | library_root.id |
| size, mtime | Integer, Float | do-work-once key: unchanged (size, mtime) is not probed again |
| container, codec, pix_fmt | String | |
| width, height | Integer | |
| duration | Float | seconds; null for images |
| bitrate | Integer | video bitrate, bits/s (estimated when the stream has none) |
| verdict | String(12), index | `ready` \| `skipped` \| `unsupported` |
| reason_code | String(20) | §6.5 |
| reason | Text | plain words |
| out_ext | String(8) | `.mkv` when the container changes, else the source's own extension, case kept (`IMG_0001.JPG` stays `.JPG`) |
| last_status | String(14), nullable | `done`, `not_worth_it`, `failed`, `restored` |
| last_size, last_mtime | Integer, Float | the file's stat when `last_status` was set |
| last_error | Text | |
| test | Text (JSON), nullable | §5.6 |
| scanned_at | DateTime(tz) | |
| gone | Boolean | not seen by the latest scan of its root |

`journal_op.unit` Integer, nullable, indexed. Downgrade drops both tables and the column.
No backfill. ORM models `CompressJob`, `CompressCandidate` in `models.py`.

### 4.2 Journal op names (`op` is `String(10)`)

`swap_in` (7), `swap_out` (8). Existing ops reused: `quarantine`, `restore`, `delete`,
`rollback`. `history.FILE_OPS` and `REVERSIBLE_OPS` gain `swap_in`; `counts_of` counts done
`swap_in` rows as `compressed`.

### 4.3 Settings (in `settings_store.DEFAULTS`, served by `GET/PATCH /settings`)

| Key | Default | Allowed |
| --- | --- | --- |
| `compress_codec` | `"hevc"` | `hevc` \| `av1` (422 "AV1 is not available with this ffmpeg" when the probe has no AV1 encoder) |
| `compress_preset` | `"transparent"` | `transparent` \| `balanced` \| `smaller` |
| `compress_min_saving` | `10` | 1 to 90 (percent) |
| `compress_window` | `{"always": true, "start": "01:00", "end": "06:00"}` | `HH:MM` times; a window may cross midnight |
| `compress_verify_hashes` | `true` | bool |
| `compress_keep_originals_days` | `7` | -1 to 365 |
| `compress_images` | `true` | bool; off: image scan and image jobs are refused (409 in plain words) |
| `compress_image_min_saving` | `3` | 1 to 90 |

Internal (not in `/settings`): `compress_capabilities` (last probe result).
Not built (§11): a "skip HDR" switch (HDR is always skipped) and "Remove audio tracks not in
[languages]".

Run window: when it is closed, queues wait (one timed wait until it opens). A file being
encoded when the window closes is finished; no new one starts.

---

## 5. API contract

All under `/api/v1/compress` (the prompt's `/api/compress`; every API in this app is under
`/api/v1`). Auth as everywhere. Errors are `{"detail": "<plain words>"}` unless shown.
Wrong body types: 422.

Timestamps (second review, B1; for the whole API, History and the journal included): UTC with
`Z`, `2026-11-29T15:27:37.159Z` (milliseconds; `models.iso_utc`). Before, times read from the
database were sent without a zone and a browser read them as local time.

Preview mode follows Phase 8 exactly: `preview` (bool, optional) and `preview_token` (string,
optional) as query parameters. `preview` omitted = follow the setting. With preview mode on,
`preview=false` without a token → 409 "Preview mode is on: preview these changes first, …";
a token that no longer matches → 409 "Something changed since the preview; preview again".

Allowed while preview mode is on, without a preview: capabilities, redetect, scan, candidates,
test, jobs list, status, pause, resume, cancel (they change no media file; cancel only removes
the app's own `.part`). Preview with token: `POST /jobs`, `POST /purge`, and the History
restore endpoints.

### 5.1 `GET /capabilities`

```json
{
  "state": "ready",                      // ready | probing | unknown (never probed yet)
  "probed_at": "2026-11-29T10:00:00Z",
  "ffmpeg": {"found": true, "version": "6.1.1"},
  "hevc": {"available": true, "encoder": "libx265", "rung": 5, "bit_depth": 10,
           "hardware": false, "cpu_mode": true, "label": "Processor (libx265)"},
  "av1": {"available": true, "encoder": "libsvtav1", "label": "Processor (SVT-AV1)"},
  "vmaf": false,
  "images": {"png": true, "jpeg": true},
  "words": "CPU mode: slow. No supported graphics hardware was found, so video is encoded on the processor.",
  "ladder": [{"rung": 1, "encoder": "hevc_qsv", "label": "Intel Quick Sync, 10-bit",
              "ok": false, "reason": "Not available on this machine."}]
}
```

`hevc.encoder` null and `available` false when no rung works; `words` then says "No working
HEVC encoder was found in this ffmpeg, so video can't be compressed. Images still can."
`words` for hardware: "Intel Quick Sync (hardware, fast)." / "NVIDIA (hardware, fast)."
For rung 6 (8-bit libx265) `words` adds "This ffmpeg can only make 8-bit HEVC."
`images.png` / `images.jpeg` are false when the Python package cannot be imported (checked
with `importlib.util.find_spec`, no import).

### 5.2 `POST /capabilities/redetect`

Runs the probe now and answers like 5.1 (can take up to about 20 s). 409 "Wait until the
current file is finished, then detect again." while a video job or test is running.

### 5.3 `POST /scan`

Body `{"kind": "video" | "image" | "all"}` (default `all`). 202 `{"scanning": true}`; the scan
runs in the background. `?wait=true` runs to completion and answers 200 with 5.9's `scan`
object (tests and the check use it; the UI does not). 409 "A scan is already running." 409
"Add your folders in Settings first." when there is no library root. 409 "Image optimizing is
switched off in Settings." for `kind: "image"` with `compress_images` off (`all` then scans
videos only).

### 5.4 `GET /candidates`

Query: `kind` (`video` | `image`, required), `state` (`ready` | `queued` | `done` | `skipped`
| `all`, default `ready`), `q` (file name or path contains), `sort` (`size` | `saving` | `name`
| `path` | `bitrate`, default `size`), `dir` (`asc` | `desc`, default `desc`), `limit` (default
100, max 500), `offset`.

```json
{
  "total": 1234,
  "totals": {"files": 1234, "bytes": 812345678901, "est_saving_bytes": 312345678901},
  "items": [{
    "id": 17, "kind": "video",
    "path": "/data/Movies/Dune (2021)/Dune (2021).avi", "name": "Dune (2021).avi",
    "out_name": "Dune (2021).mkv", "container_changes": true,
    "size": 8123456789, "codec": "mpeg4", "width": 1920, "height": 1080,
    "resolution": "1080p", "duration": 9321.5, "bitrate": 6900000,
    "state": "ready",
    "reason_code": null, "reason": null,
    "est_saving_bytes": 3650000000, "est_saving_pct": 45,
    "test": null,
    "job": null
  }]
}
```

- `state`: `ready` | `queued` | `running` | `done` | `skipped` | `unsupported` | `not_worth_it`
  | `failed` | `restored`. The filter `skipped` returns skipped, unsupported, not_worth_it,
  failed and restored (everything with a reason); `queued` returns queued and running.
- `reason_code` / `reason`: §6.5. Always set when `state` is not ready / queued / running / done.
- `est_saving_*`: rough guess for the current preset (§6.5); null for images and non-ready rows.
- `test`: null or `{"status": "queued"|"running"|"done"|"failed", "preset": "transparent",
  "codec": "hevc", "fps": 41.2, "est_out_bytes": 4400000000, "est_saving_pct": 46,
  "eta_seconds": 5400, "vmaf": null, "quality": {…}, "samples": 3, "sample_seconds": 20,
  "error": null, "tested_at": "…"}`. `vmaf` is a number only when capabilities say `vmaf: true`.
  `quality` (added for Jalon's request of 2026-11-29T17:35Z) has 5.7's `quality` shape,
  measured over all samples together: what the job's check would see, before compressing
  (null until the Test is done).
- `job`: null or the latest job for this file in 5.7's shape.
- `totals` covers the whole filtered set, not the page.

### 5.5 `POST /test`

Body `{"candidate_ids": [17, 18], "preset": "balanced", "codec": "hevc"}` (`preset`, `codec`
optional: default from settings). Videos only; at most 20 ids (422 above). 202
`{"queued": 2, "refused": [{"id": 19, "reason": "…"}]}`. Results arrive on the candidates'
`test` field and as SSE. `?wait=true` runs them in the request and answers
`{"queued": 0, "results": [{"id": 17, "test": {…}}], "refused": []}`. Writes nothing in any
media folder. 409 when no video encoder works (5.1's words).

### 5.6 `POST /jobs` (the Compress button)

Body, one of:

```json
{"kind": "video", "candidate_ids": [17, 18], "preset": "transparent", "codec": "hevc"}
{"kind": "video", "all": true, "q": "dune", "preset": "transparent"}
```

`all: true` takes every `ready` candidate of that kind matching `q` ("Select all N ready").
`preset` / `codec` optional (settings); ignored for images.

Preview answer (Phase 8 shape):

```json
{"preview": true, "title": "Compress 2 videos",
 "ops": [{"op": "compress", "src": "/data/Movies/…/Dune (2021).avi",
          "dst": "/data/Movies/…/Dune (2021).mkv", "size": 8123456789,
          "will": "ok", "reason": null}],
 "count": 2, "total_ops": 2, "refused_count": 0, "preview_token": "…",
 "bytes": 16000000000, "est_saving_bytes": 7100000000,
 "container_changes": 1, "keep_originals_days": 7}
```

`op` is `compress` for videos and `optimize` for images. A file that can no longer be queued
(changed since the scan, already queued, not ready) is listed with `will: "refused"` and the
reason. Run answer: `{"preview": false, "queued": 2, "job_ids": [5, 6], "refused": []}`.
Each refused entry is `{"id", "reason", "path", "name"}` (second review: the file's path and
name were missing, so the UI could not say which file). 409 `{"detail": "None of these files
can be compressed.", "refused": [...]}` when every file is refused, also when another request queued the same files a moment earlier (each file is
claimed with a conditional update, so one file never has two active jobs; the loser's reason
is "Already in the queue.").

The `preview_token` also covers the `preset`, the `codec` and `keep_originals_days` (fix
pass): the apply must send the same `preset` / `codec` as the preview (or leave both out in
both calls); a different one answers 409 "Something changed since the preview; preview again". 409 when no video encoder works. `?wait=true` (tests and the check only) runs the
queued jobs to the end before answering and adds `"jobs": [<5.7 objects>]`.

Queuing changes no media file by itself, but it is the user's say-so for everything the
queue then does to these files, so it is the previewed action.

### 5.7 `GET /jobs`

Query: `kind` (optional), `status` (comma list, optional; `active` = queued, running,
verifying, swapping), `limit` (default 100, max 500), `offset`, `order` (`newest` | `oldest`,
default `newest`; second review). Newest first by default; `order=oldest` lists the queue in
the order it runs (`?status=queued&order=oldest&limit=5` is what runs next). Active jobs first
when no status is given. Another `order` answers 422. (The Queue card still asks for the last
page of the newest-first list and reverses it; it can move to `order=oldest`.)

```json
{"total": 12, "items": [{
  "id": 5, "kind": "video", "candidate_id": 17,
  "path": "/data/Movies/…/Dune (2021).avi", "name": "Dune (2021).avi",
  "out_path": "/data/Movies/…/Dune (2021).mkv",
  "status": "running", "encoder": "libx265", "preset": "transparent", "src_codec": "mpeg4",
  "src_bytes": 8123456789, "out_bytes": null, "saved_bytes": null, "saved_pct": null,
  "progress": 0.42, "fps": 38.5, "eta_seconds": 3100,
  "created_at": "…", "started_at": "…", "finished_at": null,
  "error": null,
  "change_id": null, "op_id": null,
  "original": null,
  "quality": null
}]}
```

`quality` (Jalon's request of 2026-11-29T17:35Z; the only API addition, also on SSE job
events and `status.queues.*.current`): null until the job's comparison ran (images, jobs that
failed or were skipped before it, frames that no longer line up), else

```json
{"ssim": 0.9316, "ssim_min": 0.9172, "psnr": 37.99, "psnr_min": 36.73,
 "vmaf": null, "vmaf_min": null, "frames": 48, "passed": true,
 "needed": {"ssim": 0.91, "ssim_min": 0.89, "psnr": 35.0, "psnr_min": 33.0}}
```

`ssim` / `psnr` are the averages over every frame (PSNR of the mean error), `*_min` the worst
single frame, rounded down (a failing score never reads as its threshold); `vmaf*` only with
libvmaf (reported, not used to decide); `passed` is the gate's verdict; `needed` are the
thresholds (§6.6). A job that failed the gate keeps its scores and says why in `error`.

`original` (for `done` jobs): `"quarantined"` (restore possible; `op_id` is what
`POST /history/ops/{op_id}/revert` takes), `"purged"` or `"restored"`. Fix pass: a `failed` job
whose original waits in quarantine (a swap whose rollback failed, a Restore stopped partway,
an unclear recovery) also says `"quarantined"`, and the same restore works for it. `error` holds the plain
words for failed, skipped, not_worth_it and cancelled.

### 5.8 `POST /pause`, `POST /resume`, `POST /cancel`

Body `{"kind": "video" | "image"}` (optional; omitted = both). Answer: 5.9's `queues`.

- Pause: no new job starts; the file in progress finishes ("Pausing after this file").
- Resume: also clears a `disk_full` pause (the guard runs again), and, while preview mode is
  on, is the user's say-so for the files already queued: they may run while preview mode is on
  (fix pass). With preview mode off Resume approves nothing, and switching preview mode on
  (`PATCH /settings` `dry_run` false → true) ends every earlier say-so (second review: a Resume
  with preview mode off was a say-so forever).
- Cancel: body may carry `"job_ids": [5]` to cancel those only; without it, the file in
  progress is stopped (ffmpeg terminated, `.part` discarded, original untouched) and every
  queued job of that kind becomes `cancelled`. Answer adds `"cancelled": N`.

### 5.9 `GET /status`

```json
{
  "scan": {"scanning": false, "kind": "all", "started_at": "…", "finished_at": "…",
           "seen": 5321, "leftover_parts": 0,
           "video": {"ready": 812, "skipped": 4321, "unsupported": 3},
           "image": {"ready": 185, "skipped": 0, "unsupported": 0}},
  "queues": {
    "video": {"state": "running", "paused_reason": null, "words": null,
              "queued": 11, "current": { /* 5.7 job */ }, "run_done": 3, "run_failed": 0},
    "image": {"state": "idle", "paused_reason": null, "words": null,
              "queued": 0, "current": null, "run_done": 0, "run_failed": 0}
  },
  "totals": {
    "video": {"done": 40, "saved_bytes": 91000000000,
              "reclaimable_files": 12, "reclaimable_bytes": 30100000000,
              "held_files": 1, "held_bytes": 2400000000,
              "reclaimed_files": 28, "reclaimed_bytes": 61000000000},
    "image": {"done": 340, "saved_bytes": 120000000,
              "reclaimable_files": 340, "reclaimable_bytes": 410000000,
              "held_files": 0, "held_bytes": 0,
              "reclaimed_files": 0, "reclaimed_bytes": 0}
  },
  "keep_originals_days": 7,
  "next_purge_at": "2026-12-06T03:30:00Z"
}
```

- `queues.*.state`: `idle` | `running` | `pausing` | `paused` | `waiting` (run window closed).
  `paused_reason`: `user` | `disk_full` | `window` | `restart` | `preview` | null. `words`:
  plain sentence for disk_full, window ("Waits until 01:00"), restart ("Paused after a restart;
  press Resume") and preview ("Preview mode is on, so 2 queued files wait for your say-so.
  Press Resume to let them run, or Cancel.").
- `preview` (fix pass, COMPRESS_PROMPT §5.7 read the safer way): while preview mode is on, a
  queued file starts, and is swapped, only with the user's say-so: queued by the preview's
  Apply, or already queued when the user pressed Resume. Files queued with preview mode off
  wait when it is switched on (a file whose check ends after the switch goes back to the queue,
  its `.part` removed); the queue goes on by itself when preview mode is switched off. After a
  restart with preview mode on the reason stays `restart`. A swap that could not be settled
  after an error (§2.3) also pauses with reason `restart` and its own words.
- `saved_bytes`: Σ (source − output) over done jobs not restored.
- `reclaimable_*`: originals in quarantine that "Purge now" would clear now (their full size:
  what it frees): the purge rule holds, with the compressed file checked by size and mtime
  (the purge also compares its fingerprint). Second review (UI follow-up observation 2): an
  original whose compressed file is gone or changed was counted here although every purge
  refuses it.
- `held_*` (second review, UI follow-up observation 1): every other original in quarantine: a
  swap or a Restore that did not finish (job failed, `original: "quarantined"`), or a compressed
  file gone or changed. `reclaimable_files + held_files` of both kinds is
  `GET /quarantine/summary`'s `compress.files`.
- `reclaimed_*`: originals already purged (their full size).
- `next_purge_at`: null when keep is -1, when nothing is waiting, or while preview mode is on.

### 5.10 `POST /purge` ("Purge now")

Body `{"kind": "video" | "image"}` (optional) or `{"job_ids": [5, 6]}`. Ignores the day limit.
Preview answer: Phase 8 shape with `op: "delete"` per quarantined original (`src` = quarantine
path, `dst` = "", refused ones with the reason; fix pass: an original whose compressed file is
gone or changed is refused with "The compressed file that replaced it is gone, …" / "… was
changed since the swap, …" and left in quarantine, still restorable; originals no compressed
file replaced are not listed), `title: "Delete 12 originals from
quarantine"`, plus `"bytes": 30100000000`. Run answer: `{"preview": false, "deleted": 12,
"failed": 0, "bytes": 30100000000, "change_id": 77}`. 409 "There are no originals in
quarantine." when the list is empty.

### 5.11 Restore (existing History endpoints, behavior added)

- `POST /history/ops/{op_id}/revert?preview=&preview_token=` with a job's `op_id`: restores
  that one file (§3.4). Preview ops: `swap_out`, `restore`.
- `POST /history/{change_id}/revert?…`: the whole run.
- `GET /history?kind=compress` works; `change_json` for a compress change has `can_revert`
  true while any original is in quarantine, else `why_not: "The originals were cleared from
  quarantine, so this can't be restored"`. `counts.compressed` is set. While a change is still
  `running` its counts are read from its rows, so a run in progress says what is done so far
  (second review, B2; before, they were `{}` until the run ended). The title stays the working
  title ("Compressing videos") until the run ends.
- A Restore change's rows per file: `aside`, `restore`, `swap_out` (§3.4).
- `GET /quarantine/summary` gains `"compress": {"files": 12, "bytes": 30100000000}`; its
  `files` / `bytes` no longer include compress originals.
- `GET /settings` and `PATCH /settings` carry the keys in §4.3.

### 5.12 SSE

One event name, `compress`, on the existing `/events` stream. `data.type`:

| type | data |
| --- | --- |
| `capabilities` | `{state}` |
| `scan` | `{state: "started" | "progress" | "finished", seen, kind}` (progress at most 1/s) |
| `job` | a 5.7 job object (status changes; progress at most 1/s) |
| `queue` | `{kind, state, paused_reason, queued}` |
| `test` | `{candidate_id, test}` |
| `totals` | `{}` (after a swap, a restore or a purge: refetch status) |

History changes still publish the Phase 8 `history` event.

### 5.13 Error words (the UI shows `detail` as it is)

- "No working HEVC encoder was found in this ffmpeg, so video can't be compressed. Check
  ffmpeg, then press Re-detect."
- "ffmpeg was not found, so video can't be compressed."
- "Image optimizing is switched off in Settings."
- "The image tools are not installed, so images can't be optimized."
- "Add your folders in Settings first."
- "A scan is already running."
- "None of these files can be compressed."
- "There are no originals in quarantine."
- Job reasons: §6.5 (skip, new: `chroma`, `alpha`, `pix_fmt`, `deep`, `eight_bit`, `captions`)
  and §6.6 (verify, new: frames, timing, frame rate, picture format and "The picture would
  change visibly (…); the original was left as it was.").

---

## 6. Encoders and ffmpeg

Checked in this session with ffmpeg 6.1 on generated fixtures (320x240, 2 s, mandelbrot +
noise): MP4 (AAC + AC3 + mov_text + chapters), MKV (AC3 + ASS + forced SRT + attachment +
chapters), AVI (mpeg4 + MP2), WMV (wmv2 + wmav2), FLV (flv1 + AAC), WebM (VP8 + Vorbis +
WebVTT), MOV (H.264 + PCM + timecode): all convert with the commands below; audio and
subtitle stream hashes equal; frame counts equal (48 / 48); each encode about 0.75 s on 2 CPUs.
Nothing here was run on ffmpeg 4.4; the 4.4 notes are from knowledge of that release.

**Jalon's request of 2026-11-29T17:35Z ("Ensure compression doesnt lose fps or video
quality") supersedes COMPRESS_PROMPT where they differ** (its 1 % frame tolerance and its
"Smaller" preset that accepted small losses). Re-encoding can't be bit-exact and smaller at
once, so it reads: every frame is kept with its timing, the picture keeps its format and does
not visibly change, and a result that can't be shown to meet that is discarded with the
original untouched, whatever the encoder (the guarantee comes from §6.6's verification, not
from trusting encoder settings: Quick Sync and NVIDIA can't run here).

### 6.1 Probe

1. `ffmpeg -version` (first line) and `ffmpeg -hide_banner -encoders`, `-filters`: which
   encoders are compiled in; `libvmaf` filter present → `vmaf: true`. An encoder that is not
   compiled in is not probed (reason "Not in this ffmpeg build."). `ffmpeg -h long` lists
   `-fps_mode` (5.1 and later) → encodes use `-fps_mode passthrough`, else `-vsync
   passthrough` (4.4; also accepted, as deprecated, by 6.1 and 7); saved as `_timing`, and a
   result saved before this was probed uses `-vsync`.
2. For each remaining rung, in order, a real encode, 30 s timeout:
   `ffmpeg -hide_banner -nostdin -v error -f lavfi -i testsrc2=s=1280x720:r=24:d=1 <video args> -f null -`.
   First exit 0 wins. Failed rungs get "Not available on this machine." (the stderr tail goes
   to the log, never to the UI).

HEVC ladder (Q from §6.2):

| Rung | Encoder | Video args |
| --- | --- | --- |
| 1 | hevc_qsv 10-bit | `-c:v hevc_qsv -preset slow -global_quality Q -pix_fmt p010le -profile:v main10` |
| 2 | hevc_qsv 8-bit | `-c:v hevc_qsv -preset slow -global_quality Q -pix_fmt nv12` |
| 3 | hevc_qsv constant QP | rung 1, then rung 2, with `-q:v Q` in place of `-global_quality Q` |
| 4 | hevc_nvenc | `-c:v hevc_nvenc -preset p7 -tune hq -rc vbr -cq Q -b:v 0 -spatial-aq 1 -temporal-aq 1 -rc-lookahead 32 -pix_fmt p010le` |
| 5 | libx265 10-bit | `-c:v libx265 -preset fast -crf Q -pix_fmt yuv420p10le -x265-params log-level=error` |
| 6 | libx265 8-bit (added) | rung 5 with `-pix_fmt yuv420p`; for an x265 built without 10-bit |

Rungs 5 and 6 are "CPU mode: slow". Measured here: rungs 1 to 4 fail in 0.05 to 0.3 s, rung 5
passes in 1.4 s. AV1 ladder (only reported as available, used only when `compress_codec` is
`av1`): `av1_qsv -preset slow -global_quality Q -pix_fmt p010le`, then libsvtav1 (§6.4).

### 6.2 Presets (every one meets the same check)

| Preset | hevc_qsv | hevc_nvenc | libx265 | libsvtav1 / av1_qsv | Says |
| --- | --- | --- | --- | --- | --- |
| transparent (default) | 20 | 22 | 19 | 24 | Best quality, largest files |
| balanced | 23 | 24 | 21 | 27 | Smaller files, same quality check |
| smaller | 26 | 27 | 24 | 31 | Smallest files; the check refuses more grainy videos |

Quality-based rate control only; never a bitrate target. No preset is described or tuned as
accepting a visible change (Jalon's request of 2026-11-29T17:35Z): a preset only says how hard
the encoder tries to save space, and every result, whatever the preset or encoder, must pass
§6.6's measured check or it is discarded with the original untouched. Measured on the noisy
fixtures (libx265, the gate's average PSNR): transparent 36.7 – 38.9 dB, balanced 35.6 – 38.0
dB, smaller 33.9 – 36.5 dB (so "smaller" is refused on the noisiest clip, 160x120: "The picture
would change visibly (average PSNR 33.8 dB, needed 35 dB); …"). The backend has no
preset descriptions; the UI's words are §7.2.

### 6.3 Encode command

```
ffmpeg -hide_banner -nostdin -v error -y [-fflags +genpts] -noautorotate -i SRC
  -map 0:V:0 -map 0:a? -map 0:s? [-map 0:t?] -map_metadata 0 -map_chapters 0
  [-vf scale=in_range=pc:out_range=pc,format=PIX] [-color_primaries P] [-color_trc T]
  [-colorspace M] [-color_range R]
  <video args> <timing> [-tag:v hvc1]
  -c:a copy -c:s copy [-c:t copy]
  -disposition:a:0 F … -disposition:s:0 F …
  [-default_mode passthrough] [-movflags +faststart]
  -progress pipe:1 -f <matroska|mp4|mov> PART

<timing> = (-vsync | -fps_mode) cfr -r <r_frame_rate>      MP4 / MOV output, constant-rate source
         = (-vsync | -fps_mode) passthrough -enc_time_base:v -1    every other case
```

| Source | Output | Form |
| --- | --- | --- |
| `.mkv` | `.mkv` | `-map 0:t?`, `-c:t copy`, `-default_mode passthrough`, `-f matroska` |
| `.mp4`, `.m4v` | same | `-tag:v hvc1` (HEVC only), `-movflags +faststart`, `-f mp4` |
| `.mov` | `.mov` | as MP4 with `-f mov`; always HEVC, also when AV1 is chosen |
| `.avi`, `.wmv`, `.flv`, `.webm` (VP8) | `.mkv` | MKV form plus `-fflags +genpts` before `-i` |

- `0:V:0` skips cover art. Never `-map 0`.
- **Frames and timing** (Jalon's request of 2026-11-29T17:35Z): `-vsync passthrough` (or
  `-fps_mode passthrough`, §6.1) passes every frame with its own timestamp; without it MP4's
  default constant rate duplicated or dropped frames of variable-rate video (measured: a 48-frame
  24 → 30 fps clip came out with 45 frames in MP4 and 44 in MKV). `-enc_time_base:v -1` keeps
  the input stream's time base in the encoder: 4.4 otherwise sets 1/frame rate and rounds every
  timestamp of variable-rate video to it, even with passthrough. Both options exist in 4.4 and
  6.1; with `-v error` 6.1's deprecation warning for `-vsync` is never printed, and stderr is
  never parsed anyway.
- **Constant-rate source into MP4 / MOV** (fix after the PC run of check 9): ffmpeg 4.4's MOV
  muxer gets no duration for the last packet under passthrough and writes a bogus one (the
  48-frame 24 fps MOV fixture, time base 1/12288, came out 25.958 s long, avg 1152/623 =
  1.849 fps; `-enc_time_base -1`, `-video_track_timescale 24000` and `-vsync vfr` changed
  nothing; with ffmpeg's default constant rate: 48 frames, 24/1, 2.000 s). So when the output
  is MP4 or MOV and the source's rate is constant, the encode is `(-vsync | -fps_mode) cfr -r
  <r_frame_rate>` with the encoder's default time base 1/rate (the input's time base would make
  cfr duplicate frames). Constant means: `r_frame_rate` equals `avg_frame_rate` as numbers
  (`picture.constant_rate`), and every video packet timestamp (`ffprobe -select_streams V:0
  -show_entries packet=pts -of csv=p=0`, demux only), sorted, is one frame interval after the
  one before, less than half an interval off (`picture.steady`). Anything else (variable rate, a
  missing timestamp, an unknown time base, ffprobe failing) keeps passthrough. Matroska output
  always keeps passthrough (it passes on 4.4, VFR included), and the Test samples (Matroska)
  too. Verification is unchanged: same decoded frame count, every frame at its own time, both
  rate fields; a frame the constant rate dropped or duplicated fails the job and nothing is
  swapped. On 4.4 a variable-rate source into MOV may still get the bogus last duration and
  then fails the average-rate check (safe; the MP4 VFR fixture passes there).
- `-noautorotate`: by default ffmpeg turns a phone video's pixels and drops its rotation tag
  (measured: 320x240 with rotation 90 came out 240x320 without it); with it the stored picture
  and the display matrix are kept (MP4 and, in 6.1, MKV).
- **Colour**: the source's primaries, transfer, matrix and range (the first decoded frame's
  values, else the stream's: a VP8 stream says nothing at stream level while its decoder
  reports BT.601, which is what ffmpeg hands the encoder) are passed explicitly when both
  ffmpeg versions accept the value (`picture.COLOUR_VALUES`). **Full range** (`yuvj*` or
  `color_range=pc`): the conversion to the encoder's pixel format keeps PC levels
  (`scale=in_range=pc:out_range=pc,format=PIX`, `-color_range pc`); by default it squeezed
  them to TV levels (measured 30.7 dB against 42.8 dB on a fixture).
- **Frame rate for rate control** (libx265 only): `-x265-params log-level=error:fps=<the
  source's avg_frame_rate>` (else its `r_frame_rate`; only a plain `num/den`). ffmpeg hands the
  encoder `r_frame_rate`, which for variable-rate video is the rate every timestamp fits (120
  for a 24 + 30 fps clip); libx265 then gave each frame too few bits (SSIM 0.911 / PSNR 35.7 dB
  instead of 0.930 / 37.6 dB). It changes no timestamp and no frame-rate field of the output.
  `-r` can't be used beside passthrough (6.1 refuses it); Quick Sync, NVIDIA and SVT-AV1 get
  ffmpeg's value (not verified whether it matters for them; the gate decides).
- `-y` is safe here only because the app created `PART` itself with `O_EXCL` (§1.7).
- **Dispositions are set explicitly** for every mapped audio and subtitle stream from the
  source's ffprobe dispositions (`default`, `forced`, `hearing_impaired`, `visual_impaired`,
  `comment`, `original`, `dub`, joined with `+`; `0` when none). Reason, found here: ffmpeg
  6.1 marked the first of two subtitle tracks `default` when the source had none, which would
  fail the layout check and change what players pick.
- Progress: read `key=value` lines from stdout: `frame`, `fps`, `out_time_us` (use
  `out_time_ms` when absent; in both versions it is microseconds), `speed`, `progress`.
  `progress = out_time / duration`; ETA from elapsed time and progress. `fps` from ffmpeg is
  0.00 on short runs: fall back to frames / elapsed.
- stderr is kept (last 4 KB) for the log; never parsed for logic.

### 6.4 ffmpeg 4.4 (the PC) versus 6.1 (cloud)

| Item | 6.1 | 4.4-safe form (what the code does) |
| --- | --- | --- |
| Matroska default flags | muxer default is `passthrough` | 4.4's default is `infer` (marks a first track default). Always pass `-default_mode passthrough` for Matroska output; the option exists in both. |
| First-of-type auto default | ffmpeg ≥ 5 sets it when no stream is default | Explicit `-disposition` per stream (works in both). |
| libsvtav1 quality | `-preset 6 -crf Q -pix_fmt yuv420p10le` | `-crf` came in 5.1. Read `ffmpeg -h encoder=libsvtav1`: when it lists `-crf` use it, else `-preset 6 -rc cqp -qp Q -pix_fmt yuv420p10le`. The PC has no libsvtav1, so AV1 is "not offered" there either way. |
| hevc_nvenc `-preset p7 -tune hq` | yes | needs 4.4 or newer; an older build fails the probe and falls to the next rung, which is the design. |
| `-fps_mode` | exists (`-vsync` deprecated, still accepted) | `-fps_mode passthrough` when `ffmpeg -h long` lists it, else `-vsync passthrough` (§6.1). |
| `-enc_time_base:v -1`, `-noautorotate`, `-read_intervals %+#1` (ffprobe), `ssim` / `psnr` / `metadata` (mode print, `file=/dev/fd/N`) / `settb=AVTB` / `split` / `nullsink` filters, `scale` `in_range` / `out_range` = `pc` / `tv`, x265's `fps=num/den` param, `hevc_metadata` (tests only) | yes | same in 4.4 (names checked against the 4.4 sources from knowledge, not run) |
| `0:V:0`, `-map 0:t?`, `-map_chapters`, `-progress pipe:1`, `-f streamhash -hash md5` (4.2+), `ffprobe -count_packets -select_streams V:0`, `-fflags +genpts`, `-tag:v hvc1`, `-movflags +faststart`, `-x265-params` | yes | same in 4.4 |
| DOVI side data in ffprobe | `side_data_list[].side_data_type == "DOVI configuration record"` | present since 4.3 for MP4; unsure for Matroska in 4.4. Also treat `codec_tag_string` in `dvh1`, `dvhe`, `dva1`, `dvav` as Dolby Vision. |
| Error text | differs | never matched |

Fixture encoders the PC may lack: build fixtures only with encoders listed by
`ffmpeg -encoders`; prefer built-in ones (`mpeg4` not `libxvid`, `mp2` / `aac` / `ac3` /
`pcm_s16le` not `libmp3lame`, `wmv2`, `wmav2`, `flv`). VP8 / VP9 need `libvpx` /
`libvpx-vp9`: when missing, those cases SKIP with the reason. FLV does not take MP2: use AAC.

### 6.5 Scan: facts, verdicts, estimate

Video facts: one `ffprobe -v error -show_format -show_streams -of json FILE` (low priority,
30 s timeout). Images: extension and size only at scan (no decode); animated PNG and big or
16-bit images are found when the job runs.

Verdict, first match wins:

| reason_code | verdict | Rule | Words |
| --- | --- | --- | --- |
| `unsupported` | unsupported | extension not in §2 of the prompt | "This kind of file is not handled." |
| `heic` | skipped | `.heic`, `.heif` | "HEIC is already compressed with HEVC; nothing to gain without losing quality." |
| `link` | skipped | symlink | "This is a link, not a file." |
| `hardlink` | skipped | `st_nlink > 1` | §2.2 |
| `recent` | skipped | mtime within 15 minutes | "Changed in the last 15 minutes; it may still be written." |
| `unreadable` | skipped | ffprobe fails | "ffprobe could not read this file." |
| `no_video` | skipped | no `V` stream, or duration 0 | "No real video track." |
| `already` | skipped | codec `hevc`, `av1`, `vp9` | "Already HEVC" / "Already AV1" / "Already VP9: already efficient." |
| `hdr` | skipped | `color_transfer` in `smpte2084`, `arib-std-b67`, or Dolby Vision (§6.4) | "HDR or Dolby Vision video is left alone in this version." |
| `interlaced` | skipped | `field_order` not in (`progressive`, `unknown`, missing) | "Interlaced video is left alone." |
| `extra_video` | skipped | more than one video stream: cover art (MP4 attached picture, Matroska image attachment, which ffprobe lists as video) or a second video track; the encode maps `0:V:0` only and would drop them (fix pass) | "This file has cover art or a second video track, which compressing would drop, so it is left alone." |
| `alpha` | skipped | a transparent layer (`yuva*`, RGBA formats, WebM `alpha_mode=1`) | "This video has a transparent layer (alpha), which the compressed file can't keep, so it is left alone." |
| `chroma` | skipped | chroma other than 4:2:0 (or grey): the output is 4:2:0 | "This video keeps more colour detail (4:2:2) than the compressed file would (4:2:0), so it is left alone." (4:4:4 / RGB: "keeps full colour detail (4:4:4)") |
| `pix_fmt` | skipped | pixel format unknown (e.g. `pal8`) | "This video's picture format (pal8) can't be kept exactly, so it is left alone." |
| `deep` | skipped | more than 10 bits | "This video has 12-bit colour; the compressed file can hold at most 10 bits, so it is left alone." |
| `eight_bit` | skipped | 10-bit source and the encoder for the chosen codec is 8-bit (known from the saved probe; before a probe the job checks) | "This video has 10-bit colour, but this ffmpeg can only make 8-bit HEVC, which would lose colour precision, so it is left alone." |
| `captions` | skipped | `closed_captions` set on the video stream (EIA-608/708 in the picture stream; the HEVC output would drop them) | "This video carries closed captions inside the picture, which compressing would drop, so it is left alone." |
| `name_taken` | skipped | container changes and `<stem>.mkv` exists | "A file named X.mkv is already there." |
| `not_worth_it` | skipped | `last_status = not_worth_it` and size + mtime unchanged | "Tried before: the result was not at least N% smaller." |
| `failed_before` | skipped | `last_status = failed`, unchanged | "Failed before: <last_error>. It is tried again when the file changes." |
| `restored` | skipped | `last_status = restored`, unchanged | "Restored by you; left alone until the file changes." |
| `done` | (state done) | `last_status = done`, unchanged | none |
| none | ready | otherwise | none |

A changed file (size or mtime) clears `last_*` and `test` and is judged again. Facts saved
before the picture-format rules (no `chroma` key) are probed again. A job re-checks the
`alpha` … `captions` rules with the encoder it really uses (from the first decoded frame's
pixel format) before it encodes.

Rough estimate (labelled "rough guess" in the UI; Test replaces it): output ≈ non-video bytes
+ video bytes × factor, factor by source codec and preset: h264 0.55 / 0.45 / 0.35; mpeg4,
msmpeg4*, wmv*, vc1, mpeg2video, vp8, flv1 0.40 / 0.32 / 0.25; anything else 0.60 / 0.50 / 0.40.

### 6.6 Verification (video), all must pass

Jalon's request of 2026-11-29T17:35Z replaced the old checks "duration within max(2 s, 1 %)"
and "video packet count within 1 %" with exact ones and added the measured picture check.
Code: `compress/verify.py` (order and words), `compress/picture.py` (format facts),
`compress/quality.py` (the comparison run and the gate).

Commands: ffprobe JSON of source and `.part` (`-show_format -show_streams -show_chapters`);
the source's first decoded frame (`ffprobe -select_streams V:0 -read_intervals %+#1
-show_entries frame=pix_fmt,color_range,color_space,color_primaries,color_transfer`); one
comparison run (below); `ffmpeg -v error -nostdin -i F -map 0:a? -map 0:s? -c copy -f
streamhash -hash md5 -`.

1. ffmpeg exited 0 and the first video stream of the output is the codec asked for.
2. Same layout: the ordered list of audio, subtitle and attachment streams, each as (type,
   codec, channels, language, default, forced); attachments also by `filename` tag. A missing
   language, "" and `und` are equal. Data streams (MP4 chapter and timecode tracks) are ignored.
   Same number of video streams, cover art included (fix pass: "The cover art or a second video
   track would be lost …"); the scan already skips such files, and a job re-checks the source
   before encoding. Same chapter count.
3. **Picture format** (rule 2): width and height ("The picture size would change (160x120
   instead of 320x240)."), sample aspect ratio (unknown = 1:1), field order (unknown =
   progressive), chroma 4:2:0 (or grey source), bit depth not lower ("The colour depth would
   drop (8-bit instead of 10-bit)."), colour primaries / transfer / matrix / range equal or
   absent in both, the source's values being the first frame's, else the stream's, and an
   untagged range counting as TV (as players assume; PC for `yuvj*`) ("The colour information
   would change (primaries: none instead of bt709)."), display rotation ("The picture's rotation
   would change (0° instead of 90°)."), closed captions not lost.
4. **Frame rate field** (rule 1): `r_frame_rate` equal within 0.1 % ("The frame rate would
   change (25 fps instead of 24 fps).").
5. Output at least `compress_min_saving` % smaller → else `not_worth_it` (before the slow steps).
6. **The comparison run** (rules 1 and 3), one ffmpeg process that decodes each file once:

   ```
   ffmpeg -hide_banner -nostdin -v error [-fflags +genpts] -noautorotate -i SRC -noautorotate -i PART
     -filter_complex "[0:V:0]scale=in_range=R:out_range=R,format=F,split=3[s0][s1][s2];
       [1:V:0]scale=in_range=R:out_range=R,format=F,split=2[o0][o1];
       [s0]settb=AVTB,metadata=mode=add:key=mm:value=1,metadata=mode=print:file=/dev/fd/A,nullsink;
       [o0]settb=AVTB,metadata=mode=add:key=mm:value=1,metadata=mode=print:file=/dev/fd/B,nullsink;
       [s1]settb=AVTB,setpts=N[ra];[s2]settb=AVTB,setpts=N[rb];[o1]settb=AVTB,setpts=N[da];
       [da][ra]ssim[x];[x][rb]psnr[y];[y]metadata=mode=print:file=-[out]"
     -map "[out]" -f null -
   ```

   F is the output's pixel format (the source is converted up to it, as the encoder's input
   was), R the source's range (`pc` / `tv`, passed explicitly so a level change is measured,
   not hidden). Each file's frame timestamps (µs) arrive on their own pipe (A, B: `pass_fds`);
   the per-frame `lavfi.ssim.All` and `lavfi.psnr.psnr_avg` on stdout; only sums, minimums and
   two int64 arrays are kept. `setpts=N` pairs frame n with frame n whatever the containers'
   time bases (matching by time paired a frame with its neighbour after MKV's 1 ms rounding).
   With libvmaf a third branch adds `libvmaf=log_fmt=json:log_path=<config>/compress-test/
   job-N-vmaf.json` (only for plain paths; the log is removed through the executor; a run that
   fails with VMAF is tried once more without it). The process is registered as the video
   process, so Cancel and a stop end it; its time limit is 600 s + 4 × the duration.
   Then, in order:
   - the same number of decoded frames ("The new file has a different number of frames (119
     instead of 120)."): decoded, not container packets, so an AVI's N-VOP placeholder (a packet
     that decodes to nothing) is no false result;
   - the video track's length (last − first timestamp) within one frame interval (+1 ms);
   - every frame's time, both lists sorted and taken from their first frame, within half the
     shortest frame interval of the source (at least 1.5 ms: containers round to 1 ms) ("The
     frame timing would change (frame 25 at 1.042 s instead of 1.000 s)."): variable-rate video
     keeps its timestamps;
   - `avg_frame_rate` within rounding: max(0.2 %, 1 / (frames − 1)), because it divides by a
     length that includes the last frame's duration, which the encoder assigns (measured: the
     24 → 30 fps clip said 26.544 before and 26.422 after with identical timestamps);
   - the gate: average SSIM ≥ **0.91**, worst-frame SSIM ≥ **0.89**, average PSNR ≥ **35 dB**
     (PSNR of the mean error), worst-frame PSNR ≥ **33 dB**. Words: "The picture would change
     visibly (average SSIM 0.865, needed 0.91); the original was left as it was." (first
     failing score, in the order average SSIM, worst SSIM, average PSNR, worst PSNR; shown
     rounded down). The scores go on the job (`quality`, §5.7) whenever the frames line up.
7. Stream hashes equal (when `compress_verify_hashes` is on). Skipped when the source has no
   audio and no subtitle stream (fix pass: `-map 0:a? -map 0:s?` then matches nothing and
   ffmpeg hashed the video instead, so every such file failed); check 2 has proven the output
   has none either.

Failure words name the check (above, and "The audio or subtitle tracks came out different
(track 2: language).", "The copied audio or subtitles are not bit-identical.", "The new file is
only N% smaller (less than M%).", "ffmpeg stopped with an error.", "The new file could not be
compared with the original, so it was not kept."). The `.part` is discarded through the
existing path, the original is untouched, `last_status` blocks a retry until the file changes.

**How the thresholds were chosen (measured in the cloud, ffmpeg 6.1, libx265 3.5 `-preset
fast`, the comparison above).** Fixtures: the Phase 9 ones (mandelbrot + temporal noise
`alls=12`, 320x240, 2 s: MP4, MKV, AVI mpeg4, WMV wmv2, FLV, MOV, WebM VP8), an 8 s 640x480
one, a 160x120 5 s one, a 10-bit FFV1 one, a full-range one, a 24 → 30 fps one, plus two clean
ones (mandelbrot without noise, testsrc2) for the degraded side. SSIM is ffmpeg's `All`
(4:1:1 weighted Y/U/V), PSNR its `psnr_avg`. The table's average PSNR is the prototype's mean
of the per-frame dB values; the gate uses the PSNR of the mean error, 0.1 – 0.3 dB lower (the
lowest Transparent result is 36.74 dB that way, the highest degraded one 31.80 dB).

| Encode | avg SSIM | worst SSIM | avg PSNR | worst PSNR |
| --- | --- | --- | --- | --- |
| Transparent (CRF 19), noisy 320x240 h264 (MP4/MKV/MOV) | 0.9316 | 0.9173 | 37.99 | 36.74 |
| Transparent, noisy 640x480 8 s | 0.9258 | 0.9090 | 38.07 | 36.98 |
| Transparent, noisy 160x120 120 frames | 0.9501 | 0.9309 | 37.04 | 34.95 |
| Transparent, AVI / WMV / FLV / VP8 | 0.942 – 0.951 | 0.922 – 0.942 | 38.35 – 39.08 | 37.08 – 37.89 |
| Transparent, 10-bit FFV1 / full range | 0.9275 / 0.9276 | 0.9127 / 0.9121 | 37.71 / 37.30 | 36.43 / 35.89 |
| Transparent, clean mandelbrot / testsrc2 | 0.9920 / 0.9967 | 0.9889 / 0.9954 | 42.26 / 46.63 | 39.67 / 45.14 |
| 8-bit rung (CRF 19, yuv420p), noisy | 0.9305 | 0.9172 | 37.93 | 36.79 |
| Balanced (CRF 21), noisy | 0.920 – 0.944 | 0.909 – 0.928 | 35.80 – 38.05 | 33.55 – 36.51 |
| Smaller (CRF 24), noisy | 0.903 – 0.938 | 0.894 – 0.922 | 34.10 – 36.56 | 32.33 – 34.94 |
| CRF 30, noisy / clean | 0.893 – 0.921 / 0.969 – 0.979 | | 32.64 – 33.22 / 33.76 – 36.83 | 30.87 – 31.35 / 31.17 – 35.23 |
| CRF 35, noisy / clean | 0.874 – 0.903 / 0.952 – 0.962 | | 30.81 – 31.33 / 31.80 – 33.41 | 29.02 – 29.44 / 29.47 – 32.13 |
| CRF 45 | 0.795 – 0.893 | 0.760 – 0.878 | 27.29 – 28.15 | 25.77 – 26.85 |
| half size and back (`scale=iw/2:ih/2,scale=iw*2:ih*2`) | 0.877 – 0.950 | | 28.72 – 30.95 | 28.51 – 30.07 |
| blur (`gblur=sigma=1`) | 0.883 – 0.956 | | 30.33 – 31.87 | 30.12 – 30.70 |
| blur (`boxblur=1:1`) | 0.857 – 0.899 | | 27.74 – 30.46 | 26.82 – 29.72 |

As the gate computes them, every Transparent encode is at least SSIM 0.9258 average / 0.9090
worst and PSNR 36.74 / 34.95 dB (job scores: MP4 / MKV / MOV / mkv2 0.9315 / 0.9172 / 37.80 /
36.73; AVI / WMV / FLV 0.950 / 0.935 / 38.8 / 37.4; VP8 0.9423 / 0.9221 / 38.15 / 37.08; the
24 → 30 fps clip 0.9296 / 0.9166 / 37.58 / 36.41; full range 0.9276 / 0.9120 / 37.07 / 35.88;
640x480 0.9258 / 0.9090 / 37.91 / 36.97; 160x120 0.9500 / 0.9309 / 36.74 / 34.95); every
clearly degraded one (CRF 35 and above, half size and back, a blur) at most PSNR 31.80 dB
average and 30.70 dB worst (job scores of the test's broken encodes: boxblur 0.8655 / 28.51 dB,
half size and back 0.8744 / 28.83 dB, CRF 45 0.7585 / 25.54 dB). PSNR separates them (≥ 4.9 dB
gap); SSIM on this heavy noise does not (a blurred noisy clip keeps 0.911, a clean CRF 30 one
0.979), so the SSIM thresholds sit under the noisy Transparent results with 0.016 / 0.019 to
spare and catch gross structural damage, and PSNR does the separating: 35 / 33 dB leave 1.74 /
1.95 dB under the lowest Transparent result and 3.2 / 2.3 dB over the highest degraded one.
Known limit (session-notes Open questions): fixed thresholds that pass heavy synthetic noise
also pass a clean picture at about CRF 30 (36.62 dB on testsrc2); real films will tell whether
stricter values are wanted. Found while measuring: libx265 is handed `r_frame_rate` as the frame
rate, 120 for the 24 → 30 fps clip, and gave it SSIM 0.911 / 35.7 dB; told the real average
(`-x265-params fps=<avg_frame_rate>`, §6.3) it scores like the constant-rate clips. The comparison of a 2 s 320x240 clip takes about
0.3 s here; on a film it decodes both files once more (not measured).

### 6.7 Test (samples)

Sample length L = min(20, duration / 3); positions 10 %, 50 %, 85 % (one sample from 0 when
duration < 6 s). Each sample is encoded into the config folder, never next to the media:

`ffmpeg -hide_banner -nostdin -v error -y -ss T -t L -noautorotate -i SRC -map 0:V:0 [colour, range as §6.3] <video args> (-vsync | -fps_mode) passthrough -enc_time_base:v -1 -an -sn -dn -progress pipe:2 -f matroska <config>/compress-test/test-<id>-<n>.mkv`

then compared with the same stretch of the original (the comparison run of §6.6 with `-ss T
-t L` before the original's `-i`, so it decodes exactly the frames the sample was made from),
then removed through `executor.discard_app_file`. fps = frames / encode wall time. Output
video bitrate = sample bytes × 8 / L; source video bitrate from the stream's `bit_rate`, else
(size × 8 / duration) minus audio bitrates. `est_out_bytes` = size − (source − output video
bitrate) × duration / 8. `eta_seconds` = total frames / fps. `quality` (§5.4) adds up the
samples' frames: the SSIM and PSNR the job's check would measure, with `passed` against the
same thresholds, so the user sees the quality before compressing. `vmaf` (the average) and
`quality.vmaf*` only with libvmaf; unverified: no libvmaf on either machine.

### 6.8 Images

- PNG: `oxipng.optimize_from_memory(data, level=4)`; `optimize_alpha` and `scale_16` stay off;
  default settings keep metadata chunks. JPEG:
  `mozjpeg_lossless_optimization.optimize(data, copy=COPY_MARKERS.ALL)`.
- Skipped at job time, with the reason: animated PNG (an `acTL` chunk before `IDAT`); PNG with
  bit depth 16 and colour type 2, 4 or 6 ("16-bit colour PNG: it can't be checked exactly, so
  it is left alone"; checked here: Pillow 13 opens it as 8-bit RGB); more than 50 megapixels;
  a file Pillow cannot open.
- Verify with Pillow: same size in pixels; PNG compared as RGBA bytes (8-bit modes) or in its
  own mode for 16-bit grey (`I;16`); JPEG compared in its own mode; PNG text chunks equal
  (`Image.text`); JPEG EXIF bytes equal (`info["exif"]`) when the source had one.
- Whole picture only (audit 2026-11-29, open item A; review 3): the optimizer may touch a picture
  only when its end is found with certainty and is the last byte of the file. A JPEG is walked
  segment by segment (a byte that is not FF between segments, a segment past the end of the file
  or no end-of-image marker = the end cannot be found); a PNG by its chunk headers up to IEND.
  Only headers are read, with seeks and reads, never a memory map (a file cut short while mapped
  kills the server with SIGBUS; a short read is "end not found"): the scan of a 200 MB PNG holds a
  few bytes, not the file. The walks give up after 4096 segments or chunks (`too_many`, "This
  picture has too many parts to check, so it is left as it is."), so their memory stays small for
  any input. A picture changed in the last 15 minutes is not read at scan (it is skipped as
  `recent`, as videos are). Three cases are refused with their words, never with "could not tell, so
  fine":
  - a picture whose end cannot be found (a stray byte, a cut file): reason `no_end`, "The end of
    this picture could not be found, so it is left as it is.";
  - bytes after the end (a motion photo keeps its MP4 there): reason `trailing`, "This picture has
    extra data after its end, such as a motion photo's video; it is left as it is.";
  - a file that is not a PNG or JPEG by its first bytes: reason `unreadable`, "The image could not
    be read.".
  A JPEG with a JFIF thumbnail (in its APP0, or a JFXX extension) is skipped with reason
  `thumbnail` ("This JPEG has a JFIF thumbnail, which the optimizer would drop, so it is left as it
  is."), because the optimizer writes its own JFIF without it.
  Four more, all decided at scan unless the note says otherwise:
  - a non-empty IEND chunk is "end not found" (`no_end`);
  - a JPEG Adobe APP14 segment with bytes beyond its 16 (the optimizer drops them): `adobe`, "This
    JPEG's Adobe colour segment has extra bytes, which the optimizer would drop, so it is left as it
    is.";
  - a PNG with a `bKGD` or `sBIT` chunk: `png_meta`, "This PNG has a background colour or
    significant-bits note, which the optimizer may rewrite, so it is left as it is." (oxipng
    rewrites both when it reduces the colour type; they are skipped, not compared);
  - two cases only the job can tell, at job start and in verification: a PNG whose zlib stream ends
    before its last IDAT byte (`idat_extra`, "This PNG has bytes after the end of its compressed
    picture data, so it is left as it is."), and a JPEG with a byte the decoder does not read
    (`unaccounted`, "The decoder does not read some bytes of this JPEG, and the optimizer would drop
    them, so it is left as it is."). The JPEG test removes each byte before a marker that follows
    entropy-coded data, and also replaces it with an all-ones byte (`FF 00`); a byte is unread only
    when the decode is the same both times. It costs one or two more decodes per scan of the
    JPEG, so it is not run at scan.
  All of these are decided at scan (the result is kept in the candidate's facts as `picture`, and
  an old scan without it is read again) and again at job start (`images.inspect`); verification
  refuses any source that is not whole, as a second guard.

  **Governing rule.** A picture is optimized only when every byte of the source is accounted for:
  picture data that the pixel comparison covers, or metadata compared byte for byte (or by its
  inflated profile, for an iCCP). Anything the checks cannot account for means the file is left
  as it is.
- Segments and chunks: every APPn and COM segment of a JPEG source (XMP, ICC, EXIF, comments),
  including those after the first scan, must be in the output, byte for byte (in any order: libjpeg
  writes JFIF first); every ancillary PNG chunk other than IDAT must be in the output, in order.
  Left out of the byte comparison because the pixel comparison already covers them: a PNG's tRNS
  (RGBA carries the transparency; the optimizer rewrites it when it reorders a palette; 16-bit
  grey is compared as it is) and a JPEG's Adobe APP14 (its colour transform changes the decoded
  pixels; Photoshop's flags are rewritten). An iCCP is compared by its inflated profile, because
  oxipng recompresses it and may rename the profile. A result that lost one fails with "The JPEG's
  <name> segment was not kept, so the optimized file was not used." or "The PNG's <chunk> chunk was
  not kept, …", and the original stays untouched.
- Keep only when at least `compress_image_min_saving` % smaller, else `not_worth_it`.
- Then the same `.part`, swap, quarantine and History path as video. Same name, same format.

Checked here (Pillow 13.0, pyoxipng, mozjpeg-lossless-optimization from PyPI, Python 3.12):
PNG 37.6 KB → 12.9 KB in 0.5 s, pixels equal as RGBA, text chunk kept; JPEG 23.6 KB → 20.6 KB,
pixels equal, EXIF bytes equal, orientation 6 kept; 16-bit grey PNG equal in `I;16`.

---

## 7. UI and UX design (step 3)

### 7.1 Navigation

Four screens: Browse `/`, **Compress** `/compress`, History `/history`, Settings `/settings`.
`HeaderLinks` becomes Files · Compress · History · Settings (`here` gains `"compress"`).
`/compress` is its own lazy chunk; the tab is in the URL (`?tab=videos` | `images`). Browse's
sidebar gets a "Compress" button under History. First-load JS budget (300 KB gz) must hold.

### 7.2 Compress screen layout (1280 px)

Header: brand, preview switch and pill, header links (as the other screens).

1. **Encoder strip** (full width, one line): `capabilities.words` and "Re-detect". CPU mode is
   a Needs-you chip "CPU mode: slow" followed by the sentence. While probing: "Checking what
   this machine can encode with…". No encoder: Problem chip and the sentence; the Videos tab's
   Test and Compress are disabled with that sentence as their description.
2. **Tabs** (`role="tablist"`): "Videos" and "Images". Under the tab, the heading and one line:
   - Videos: "Compress video (audio and subtitles untouched)". "Re-encodes the picture to HEVC
     at near-transparent quality. Audio, subtitles, attachments and chapters are copied bit for
     bit and checked. Originals wait in quarantine, so you can restore them."
   - Images: "Optimize images (lossless)". "Makes PNG and JPEG files smaller without changing
     a single pixel. Every file is checked before the swap; originals wait in quarantine."
3. **Two columns.** Left (fluid): candidates. Right (360 px): Queue card, then Totals card.

**Candidates (left)**

- Toolbar row 1: "Scan" (shows "Scanning… N files seen" while it runs), filter chips Ready ·
  In queue · Done · Skipped · All, search box.
- Toolbar row 2 (Videos): preset picker (Transparent, Balanced, Smaller, each with one line:
  "Best quality, largest files", "Smaller files, same quality check", "Smallest files; grainy
  videos are refused more often"; Jalon's request of 2026-11-29T17:35Z: no preset is described
  as accepting losses, every result must pass the measured check, §6.6); codec picker only when `av1.available`; "N selected · X GB · about Y GB smaller
  (rough guess)"; **Test**; **Compress**. Images: no preset; **Optimize**.
- Table, virtualized (`VirtualList`), server-paginated (pages of 100), rows 56 px. Columns:
  checkbox; Name (path below, middle-trimmed, full path in a tooltip); Video (codec ·
  resolution); Size; Bitrate; Estimated saving ("about 45 %", or the test result "46 % ·
  41 fps · 1 h 30 min"); VMAF (only when `vmaf`); State (chip: Ready = Ready colors, In queue
  / Compressing = Waiting, Done = Sorted colors with "38 % smaller", Skipped = Waiting with the
  reason as text, Failed = Problem with the reason). A container change shows "becomes .mkv"
  under the name. Images drop Video, Bitrate, VMAF.
- Selection: checkbox per row; header checkbox selects the loaded rows; when everything loaded
  is selected a line offers "Select all N ready files" (switches to `all: true` with the
  current search). Only `ready` rows can be selected.
- Done rows show "Restore" while `job.original == "quarantined"`.

**Queue card (right)**: state line ("Compressing 1 of 12", "Paused", "Waits until 01:00",
"Nothing is queued. Select files and press Compress."); current file name, progress bar
(`role="progressbar"`), "38 fps · about 52 min left"; buttons Pause / Resume and Cancel; a
`disk_full` or `restart` pause shows `words` in a Needs-you box. Below: next 5 queued names and
"and N more". Progress text is in an `aria-live="polite"` region updated at most every 10 s.

**Totals card (right)**: "Saved so far: X" (`saved_bytes`); "Reclaimable: Y in quarantine
(N originals). Freed on <date>, or now." with **Purge now**; "Reclaimed: Z". With keep = -1:
"Originals stay until you purge them." With preview mode on: "Originals are not cleared
automatically while preview mode is on." A link "See these changes in History" →
`/history?kind=compress`.

### 7.3 Confirm texts (UI_SPEC §5: what happens, to how many files)

- Compress: "Compress 12 videos (38.2 GB)? Each one is re-encoded to HEVC and checked. The
  new file takes the original's name; the original moves to quarantine for 7 days, so you can
  restore it. 3 of them become .mkv files." Buttons "Compress 12 videos" / "Cancel".
  keep = 0 and preview off: the middle sentence becomes "The original is **deleted** as soon
  as the new file is checked. This can't be undone." and the button is the danger style.
  keep = -1: "…moves to quarantine until you purge it."
- Optimize: "Optimize 340 images (410 MB)? Each one is rewritten smaller with identical pixels
  and checked. Originals move to quarantine for 7 days."
- Purge now: "Delete 12 originals from quarantine (30.1 GB)? After this the compressed files
  can't be turned back into the originals." Buttons "Delete 12 originals" (danger) / "Keep them".
- Cancel: "Stop compressing? The file in progress is left as it was, and 11 waiting files
  leave the queue." Buttons "Stop" / "Keep going".
- Restore (row and History): "Restore the original of Dune (2021).avi? The compressed file is
  removed and the original comes back from quarantine."

Order as in History: the confirmation first, then (preview mode on) the preview dialog, then
the result. All file-changing calls go through `useSaySo`.

### 7.4 Preview mode

Scan and Test work as usual. Compress, Optimize, Purge now and Restore open the shared preview
dialog; "Apply these N changes" queues or runs them. The dialog gains groups "Compress video"
(`compress`), "Optimize image" (`optimize`), "Remove the compressed file" (`swap_out`); for
`compress` rows it shows From → To only when the name changes. Under the Compress button while
preview mode is on: "Preview mode is on: you see the list first." After a restart with preview
mode on and files queued, the queue is paused with its `words`.

### 7.5 Empty and error states

- Never scanned: "Nothing scanned yet. Scan looks through your Movies, TV and Anime folders
  and lists what can be made smaller. It changes nothing." Button "Scan".
- No folders: "Add your folders in Settings first." (link).
- Scanned, nothing ready: "Nothing to compress here. Everything is already efficient or was
  skipped; see Skipped for the reasons."
- Filter or search without a match: "No file matches."
- Images switched off: "Image optimizing is switched off in Settings." (link).
- Image tools missing: the capability sentence.
- API errors: the server's `detail`, in a `role="alert"` line beside the control that failed.

### 7.6 Settings › Compress card

Joins the page's Save (`saveRegistry`). Fields: Video format (HEVC; "AV1" only when
available, with "Smaller files, slower, fewer devices play it"); Quality (the three presets);
"Keep a result only if it is at least [10] % smaller"; "When to compress": Any time | Between
[01:00] and [06:00]; "Check that audio and subtitles are bit-identical" (switch, on; help:
"Slower, and the proof that nothing but the picture changed"); "Originals": Keep for [7] days
| Delete right after checking | Keep until I purge them (choosing "Delete right after
checking" asks: "Originals will be deleted as soon as each new file is checked. You will not
be able to restore them."); "Optimize images" (switch); "Keep an image only if it is at least
[3] % smaller"; a read-only line "HDR and Dolby Vision videos are always left alone in this
version."; the detected encoder with "Re-detect".

### 7.7 History screen additions

Kind filter gains "Compress". Rows: title from the server, counts "12 compressed", button
"Restore" while `can_revert`; status chip "Originals cleared" when `why_not` is the
originals-gone reason. The file list shows per file "Compressed" (From = original, To = new
name when it changed) with "Restore this file". Banner text is unchanged.

### 7.8 Phone (390 px), keyboard, tokens

- Columns stack: encoder strip, tabs, Queue card, Totals card, candidates. Table rows become
  two lines (name + state chip; codec · size · saving), 72 px. A sticky bottom bar holds
  "N selected", Test and Compress (44 px high). No sideways scroll.
- Keyboard: tabs follow the ARIA tabs pattern (arrows move, Home / End); every row is
  reachable by Tab, arrows move the row focus, Space toggles the checkbox, Shift + arrows
  extend, Ctrl/Cmd + A selects the loaded rows; Escape closes confirms; focus returns to the
  button that opened a dialog; visible focus ring (accent, 2 px).
- Every control is a real button, link or input with a label; targets ≥ 44 px; contrast
  ≥ 4.5:1. Tokens only from UI_SPEC §6 (no new colors; chips reuse the six status pairs).

### 7.9 Browser checklist `tools/ui_compress.cjs` (step 3)

Against a server the check prepares (fixture library, CPU mode): nav link and route; encoder
strip says "CPU mode: slow"; never-scanned empty state; Scan fills the table and Skipped shows
reasons; select + Test shows fps and saving; with preview mode on Compress → confirm → preview
dialog → Apply → queue runs → row Done; Totals show reclaimable; Restore puts the original
back; Purge now confirm names count and size; Images tab optimizes a PNG; Settings card saves;
tabs and rows by keyboard; 390 px: no sideways scroll, targets ≥ 44 px; labels: the two fixed
labels are present and the word "lossless" appears nowhere on the Videos tab.

---

## 8. Checks

`tools/check_phase9.sh`, same style as `check_phase8.sh` (PASS / FAIL / SKIP per item,
SUMMARY line, per-step time limits, offline env, temp dirs removed).

**Runtime budget:** the whole script under 150 s on the PC (2 CPUs, libx265). Fixtures are
320x240, 24 fps, 2 s, H.264 at `-qp 12` (about 2 MB; x265 CRF 19 gives about 0.4 MB, so the
10 % rule passes), built once per pytest session and copied per test. One 8-second 640x480
fixture for the kill test (encode takes about 10 s; it is killed after the first progress
line). Expected: about 15 encodes of about 1 s. `CHECK9_PART=1` runs part 1, `CHECK9_PART=2`
part 2, unset runs both. Step 2 measures both parts in the cloud and records the times; if
the total is over 100 s in the cloud, the notes tell the orchestrator to run the parts in two
PC calls.

New test files: `tests/compress_util.py` (fixture builders, helpers),
`tests/test_compress_video.py`, `tests/test_compress_images.py`,
`tests/test_compress_safety.py`, `tests/test_compress_history.py`,
`tests/test_compress_api.py`, `tests/test_migration_0010.py`. All six test files join the
`--ignore` lists of the "rest of suite" steps in `check_phase0.sh`, `check_phase1.sh`,
`check_phase2.sh` and `check_phase4.sh` (as the Phase 8 files did), so those stay under the cap.

| # | Item | Prompt §8 | Part | PC |
| --- | --- | --- | --- | --- |
| 1 | MP4 and MKV: after a job every verify item holds, file at its path, original in quarantine, one History change | 1 | 1 | runs |
| 2 | Restore returns the byte-identical original (sha256), new file removed; per file and whole run | 2 | 1 | runs |
| 3 | Already-HEVC and `smpte2084` fixtures skipped with reasons; interlaced, hard link, recent, name taken | 3 | 1 | runs |
| 4 | `min_saving=99`: output discarded, original untouched, `not_worth_it`, not retried on rescan | 4 | 1 | runs |
| 5 | ffmpeg killed mid-job: `.part` removed, original untouched; restart: job `queued`, recorded `.part` removed, a foreign `.part` left alone; crash mid-swap recovers the original | 5 | 1 | runs |
| 6 | Probe: no GPU → libx265, `cpu_mode` true, words say "CPU mode"; ladder order with a fake runner | 6 | 1 | runs |
| 7 | Preview on: disk tree (names, sizes, mtimes, sha256) and DB journal / change tables identical before and after Scan and Test; Compress and Purge answer previews; token applies; stale token 409 | 7 | 1 | runs |
| 8 | AVI, WMV, FLV → `.mkv`; MOV stays `.mov`; restore brings back file and extension | 8 | 1 | runs |
| 8b | VP8 WebM → `.mkv`; VP9 WebM skipped | 8 | 1 | SKIP if no libvpx |
| 9 | PNG (text chunk) and JPEG (EXIF orientation): smaller, pixels identical, metadata kept, restore byte-identical; animated PNG, 16-bit colour PNG, `.heic` skipped with reasons | 9 | 1 | runs |
| 10 | AV1 opt-in encode | 3 | 1 | SKIP (no libsvtav1); runs in the cloud |
| 11 | VMAF column | 5.2 | 1 | SKIP on both (no libvmaf); test asserts `vmaf: false` and `test.vmaf` null |
| 12 | Single deleter (`test_single_deleter.py`) and the new executor refusals | — | 1 | runs |
| 13 | Revert window: 12 compress runs leave an older sort revertible; compress change revertible until purged; overlap both ways | 5.4 | 1 | runs |
| 14 | Retention: keep 7 / 0 / -1; no automatic purge in preview mode; Phase 8 cleanup never takes compress originals | 5.5 | 1 | runs |
| 15 | Free-space guard pauses the queue; never overwrite (`.part` name taken, final name taken) | 5.3.1 | 1 | runs |
| 16 | Migration 0010 up and down | — | 1 | runs |
| 17 | Command builders: exact argv per container, 4.4-safe forms (`-default_mode`, dispositions, svtav1 fallback) | — | 1 | runs |
| 18 | Live server over HTTP: scan → test → compress with token → status totals → restore → purge preview | 1, 2, 7 | 2 | runs |
| 19 | Footprint: RSS after the live flow ≤ 150 MB; image libraries not imported at idle | — | 2 | runs |
| 20 | Frontend build; first-load JS ≤ 300 KB gz | — | 2 | runs |
| 21 | Docs: SPEC 0.7 has §15 row 9; `docs/dependencies.md` has the three packages; Dockerfile / Unraid notes mention `/dev/dri` | — | 2 | runs |
| 22 | Browser checklist `tools/ui_compress.cjs` (§7.9) | — | 2 | SKIP (no browser); runs in the cloud. Step 2 leaves the slot printing SKIP "tools/ui_compress.cjs not written yet" |

Quality pass (Jalon's request of 2026-11-29T17:35Z): `tests/test_compress_quality.py` joins
part 1's first pytest call (its fixtures in `tests/quality_util.py`; most of its tests share
one module-scoped server and one run of 23 jobs), one line per rule: Q1 frames and timing, Q2
picture format and the scan skips, Q3 the measured check (blur, half size and back, CRF 45
fail; Transparent passes on every fixture; scores in `GET /compress/jobs`), Q4 every preset
meets the same check and Test reports SSIM / PSNR, Q5 command forms and migration 0011. Item
18's live flow prints both jobs' scores and the Test's. It joins the `--ignore` lists of the
earlier checks like the other Phase 9 test files.

Fix pass (after the independent review): `tests/test_phase9_review.py` runs in part 1 as its
own pytest call, with one line per review defect (R1 to R7), the suspicions found real (S2 a
same-size rewrite during the job, S3 preview mode switched on with files queued, S4 the
recovery's unclear branch) and the fixture check (B: every video fixture asserts its packet
count and length after it is built; no `-shortest`, an explicit output `-t`). It joins the
`--ignore` lists of the earlier checks like the other Phase 9 test files.

---

## 9. Unverified list (for session-notes.md)

From the prompt:

- Quick Sync rungs 1 to 3 and the NVIDIA rung have never run on real hardware. First check on
  Unraid: `GET /api/v1/compress/capabilities` reports `hevc_qsv`.
- Quality preset numbers are not tuned; every preset meets the measured check of §6.6
  (thresholds measured on generated fixtures only, never on real films).
- `.heic` is recognize-and-skip only; no HEIC file was tested.
- Legacy-container and image results come from generated fixtures, not real library files.

Added by this design:

- ffmpeg 4.4 behavior (`-default_mode passthrough`, explicit dispositions, WebVTT copy into
  MKV, DOVI detection) is reasoned, not run, until the PC check.
- The libsvtav1 4.4 form (`-rc cqp -qp`) and `av1_qsv` never ran (no such build here).
- VMAF path (no libvmaf on either machine): measured and reported when present, not used to
  decide; no VMAF threshold could be measured.
- The picture check with Quick Sync / NVIDIA output (whether their Transparent results pass on
  real footage), on 4.4 (`-enc_time_base:v -1`, `scale` range names, `metadata` print to
  `/dev/fd/N`, the `-noautorotate` side-data copy into MKV), and its run time on a film.
- Dolby Vision and HLG detection: no such fixture; only the `smpte2084` tag was tested.
- The Docker image with jellyfin-ffmpeg was written, not built: image size against the 400 MB
  budget and the Intel driver are unknown.
- Encode speed and RAM of ffmpeg on real 1080p / 4K files; the app's own RAM while the image
  pool works on large posters.
- Restore and purge were proven on a Linux tmp filesystem, not on Unraid shares (where the
  library root's parent may be another filesystem: the swap then fails safely with "quarantine
  is on another drive").
- Rough saving estimates are guesses by codec, not measured.
- The browser checklist ran only in the cloud (Chromium), at 1280 px and 390 px.

---

## 10. Split of work

**Step 2 (Opus 5.5) owns:** everything under `backend/`, `tests/`, `pyproject.toml`,
`uv.lock`, `tools/check_phase9.sh` (items 1 to 21 and the SKIP slot for 22), the `--ignore`
edits in `tools/check_phase0/1/2/4.sh`, `tools/make_fixtures.py` if needed,
`tools/docker/smoke.py`, `Dockerfile`, `docker-compose.yml`, `unraid/mediamaster.xml`,
`README.md`, `docs/dependencies.md`, `SPEC.md` 0.7 (§3.1 process line, §9 data model, §10 API,
§13 wording for compress, §15 row 9, new §18 Compress, §17 edits for the window and compress
restore), and the Phase 9 sections of `session-notes.md`.

**Step 3 (Fable 5.2) owns:** everything under `frontend/` (including `lib/api.ts`,
`lib/events.ts`, `render-check/`), `tools/ui_compress.cjs`, item 22's wiring in
`tools/check_phase9.sh` (only that block), updates to `tools/ui_history.cjs` and
`tools/ui_acceptance.cjs` if the header change breaks them, `UI_SPEC.md` v3 (§1 four screens,
new §10 Compress, §4 Compress card, §8 and §9 additions), and its own lines in
`session-notes.md`.

Step 2 does not edit `frontend/`. Step 3 does not edit `backend/` or `tests/`; if it finds a
backend defect it records it in session-notes.md for a fix pass, unless the fix is a one-line
contract mismatch, which it may fix with a test.

---

## 11. Ambiguities and conflicts, with the safer choice taken

1. **"Preview on: nothing is queued" vs Phase 8.** SPEC §13.4 / §17.1 win: Compress and Purge
   answer a preview; the user's "Apply" from the preview dialog is the say-so and does queue.
   Nothing is queued, swapped or purged without that. No automatic purge in preview mode.
2. **"Delete the `.part`" / "stray `.part` files are removed" vs §13.2.** Removal goes through
   the executor; only `.part` paths recorded in `compress_jobs` are removed; no folder sweep.
3. **`.part` name.** `<final name>.mm-compress.part`, not `<name>.<ext>.part`, so the app can
   prove a file is its own.
4. **`/api/compress` → `/api/v1/compress`.**
5. **"Skip HDR (on)" setting.** Not built as a switch: HDR and Dolby Vision are always skipped.
   Re-encoding HDR without carrying its metadata would damage it, and nothing here can test it.
6. **"Remove audio tracks not in [languages]"** (optional in the prompt): not built in Phase 9.
7. **`keep_originals_days = 0`.** Purges right after each swap, but only while preview mode is
   off; the Compress confirm says plainly that originals are deleted.
8. **Hard-linked and symlinked files** are skipped (not in the prompt).
9. **16-bit colour PNGs** are skipped: Pillow cannot compare them without down-converting.
10. **Pause** lets the file in progress finish; **Cancel** stops it at once.
11. **Scope** is the library folders, not the "New files" folder.
12. **Restore when the new file was changed by something else**: refused for that file; the
    original stays in quarantine (never two half-states, never an overwrite).
13. **Window.** Compress changes take no revert-window position and are restorable until their
    originals are purged.
14. **Statuses added** to the prompt's list: `swapping`, `cancelled`, `restored`.
15. **Docker.** The default image moves to jellyfin-ffmpeg (QSV); written, not built. If it
    does not fit 400 MB that is a question for Jalon (budget or a build flag), not silently
    resolved.
16. **AV1 in `.mov`**: MOV output is always HEVC.
17. **Rung 6** (8-bit libx265) added so an ffmpeg without 10-bit x265 still works.
18. **Preview mode switched on while files are queued** (fix pass): §5.7 of the prompt read the
    safer way. No queued file starts and no swap or purge happens without the user's say-so;
    the queue pauses with reason `preview` and words (§5.9). Resume counts as the say-so for
    what is already queued, as after a restart.
19. **Cover art and second video tracks** (fix pass): skipped at scan (`extra_video`), not
    carried over: copying attached pictures into MP4 / Matroska could not be checked on
    ffmpeg 4.4 here. Open question for a later version.
20. **The purge rule** (fix pass): §2.3. It also covers "Purge now" (an explicit request), so
    an original whose compressed file is gone or changed stays until it is restored.
