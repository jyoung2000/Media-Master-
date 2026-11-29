# Phase 9, step 2: build the Compress backend (prompt for Opus 5.5)

You are Claude Code (Opus 5.5) running headless in a Linux cloud copy of the mediaMaster repo
at `/home/claude/mm`. Build the backend of the Compress feature: video re-encoded to HEVC with
audio, subtitles, attachments and chapters copied bit for bit, and lossless PNG / JPEG
optimization. The design is finished; your job is to implement it test first.

## Read first

1. `docs/plans/phase9-plan.md`, all of it. It is the design. §5 is the API contract the UI
   step builds against.
2. `COMPRESS_PROMPT.md` (the feature request). Where it differs from the plan, the plan wins
   (plan §11 lists each difference and why).
3. `session-notes.md`: only "Build environment", the Phase 8 lines under "Decisions so far",
   and "Files created or changed in Phase 8". Ignore the Build environment lines about
   `$HOME/mnt`, rsync, `.transfer` and delete permission. Ignore Docker Desktop and Windows
   paths in `COMPRESS_PROMPT.md`.
4. Code you build on (search, then read the ranges you need): `backend/mediamaster/history.py`,
   `duplicates/executor.py` (`_remove_file`, `discard_app_file`, `_trash_target`, `_dispose`,
   `quarantine_copy_problem`, `purge_quarantined`), `organize/apply.py` (`rename_noreplace`,
   `_inverse`, `plan_revert`, `_undo_step`, `_run_group`, `revert_ops`), `maintenance.py`,
   `settings_store.py`, `api/routes.py` (settings), `api/history_routes.py`, `app.py`
   (lifespan, `_recover`), `models.py`, `migrations/versions/0009_history.py`, `media.py`
   (`tool`, `_low_priority`, `_run`), `organize/libraries.py`, `tests/conftest.py`,
   `tests/history_util.py`, `tests/test_single_deleter.py`, `tools/check_phase8.sh`.

## Environment and rules

- The orchestrator moves your commits to Jalon's PC and re-runs every check there. The PC has
  uv 0.13, Python 3.12, Node 22, **ffmpeg and ffprobe 4.4** with libx265 and the streamhash
  muxer; no libsvtav1, no libvmaf, no usable GPU, no Docker, no browser; 2 CPUs, about 4 GB
  RAM. **Each shell call there is capped at 180 s** and background processes die with the call.
- This cloud copy has ffmpeg and ffprobe 6.1 with libx265 and libsvtav1; `hevc_qsv`,
  `hevc_nvenc` and `av1_qsv` are compiled in with no hardware, so their probes fail. No
  libvmaf. 2 CPUs. Chromium and Node Playwright exist (never run `playwright install`); you do
  not need them in this step.
- Code must work on both ffmpeg versions: use only the 4.4-safe forms in plan §6.4. Never
  decide anything from ffmpeg's error text.
- `uv sync --frozen` and `npm ci` in `frontend/` are done. Run Python with `uv run`.
- **Never read or touch real media.** Tests and checks use generated fixtures only (ffmpeg
  lavfi, Pillow) in pytest `tmp_path` or a `mktemp` folder on the Linux filesystem.
- New runtime dependencies allowed: `pyoxipng`, `mozjpeg-lossless-optimization`, `Pillow`. Add
  them with `uv add` so `uv.lock` is updated and `uv sync --frozen` works on the PC. One line
  of justification each in `docs/dependencies.md`. Import them only inside the functions that
  use them: idle RAM must stay ≤ 150 MB (SPEC §3.1) and they must not be loaded at startup.
- SPEC §13 safety rules hold. In particular: no `os.unlink`, `os.remove`, `Path.unlink`,
  `rmtree` or `send2trash` outside `duplicates/executor.py`, and exactly one `os.unlink` there
  (`tests/test_single_deleter.py` must pass unchanged); never overwrite (`rename_noreplace`,
  `O_EXCL`); journal before every write; every path resolved and checked inside the roots.
- Do not edit anything under `frontend/` (step 3 owns it). Do not write `tools/ui_compress.cjs`.
- Do not edit the Phase log table rows or the State bullets at the top of `session-notes.md`.
- Your Bash tool times out: give long runs a timeout of up to 10 minutes, or split them.
- Commit locally in logical steps (tests, backend, check script, docs). `git add` the paths
  you changed, never `git add -A`, never push. End every commit message with:

  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_018A7HaR6rtrRM7T5SHu5PQi
  ```

## The API contract

Implement plan §5 exactly: paths, query parameters, JSON field names, status codes, the
words in §5.13, SSE in §5.12, and the preview-mode behavior. The UI step reads only the plan,
not your code. If you must change the contract, change plan §5 in the same commit and say so
in your final message and in session-notes.md under Deviations.

## Order of work

### 1. Failing tests first

Write the tests, run them, and see them fail for the right reason (missing module or
endpoint) before writing backend code. Commit them as "phase 9: failing tests".

`tests/compress_util.py`: fixture builders and helpers.

- Session-scoped media fixtures built once with ffmpeg and copied into each test's `tmp_path`
  library: video `mandelbrot=s=320x240:r=24,noise=alls=12:allf=t`, 2 s, H.264
  `-preset ultrafast -qp 12 -pix_fmt yuv420p`; audio `sine`; a small `.srt`; an ffmetadata
  file with two chapters; an attachment made of generated bytes (`-attach`, with
  `-metadata:s:t mimetype=application/x-truetype-font`). File names with brackets, spaces and
  non-ASCII characters, for example `Mövie [1080p] (2020).mp4`, `Shöw [x] S01E01.mkv`.
- Fixtures: MP4 (AAC eng + AC3 jpn, mov_text fra, chapters); MKV (AC3, ASS + forced SRT with
  no default flags, attachment, chapters); AVI (`mpeg4` + `mp2`); WMV (`wmv2` + `wmav2`); FLV
  (`flv` + `aac`); WebM VP8 (`libvpx` + `libvorbis` + WebVTT); WebM VP9 (`libvpx-vp9`); MOV
  (H.264 + `pcm_s16le`, `-timecode 01:00:00:00`); already-HEVC MKV; MP4 tagged
  `-color_trc smpte2084`; interlaced (`-flags +ilme+ildct -top 1`); one 8-second 640x480 MKV
  for the kill test.
- Use only encoders that `ffmpeg -encoders` lists; a fixture whose encoder is missing makes
  its tests `pytest.skip` with the reason (the PC may lack libvpx). Never `libxvid` or
  `libmp3lame`.
- Image fixtures with Pillow: PNG with a text chunk saved at `compress_level=1`; JPEG quality
  92 with EXIF orientation 6; animated PNG; a hand-built 16-bit RGB PNG; a 16-bit grey PNG; a
  file named `.heic` with any bytes.
- Helpers: make a library root pointing at a `tmp_path` folder; say-so helper (preview, then
  apply with the token; see `tests/organize_util.say_so` and `tests/history_util.py`); a tree
  snapshot (relative path, size, mtime, sha256); sha256; ffprobe wrappers; set file times back
  20 minutes so the 15-minute rule does not skip fresh fixtures.

Test files and the cases they must hold (names are yours; keep one behavior per test):

- `tests/test_compress_video.py`
  - MP4 and MKV job (prompt §8.1): layout, chapter count, duration, packet count, stream
    hashes equal, output is HEVC and ≥ 10 % smaller, file at its original path, original in
    quarantine with the same sha256, one `compress` change with `counts.compressed == 1`.
  - MKV with two subtitle tracks and no default flag keeps both flags 0 (the 6.1 auto-default
    and the 4.4 `infer` mode are both defeated).
  - Restore (prompt §8.2): per file through `POST /history/ops/{op_id}/revert` and whole run
    through `POST /history/{id}/revert`: original back, sha256 identical, new file gone, job
    `restored`, candidate not offered again.
  - Skips with reasons (§8.3): already HEVC, `smpte2084`, interlaced, hard link, symlink,
    modified in the last 15 minutes, `Movie.mkv` already beside `Movie.avi`, unsupported
    extension.
  - `compress_min_saving = 99` (§8.4): `.part` gone, original untouched (sha256, mtime),
    status `not_worth_it`, rescan keeps it skipped; after the file changes it is ready again.
  - Containers (§8.8): AVI, WMV, FLV, VP8 WebM become `.mkv` and pass verification; MOV stays
    `.mov`; restore brings back the original file and extension; VP9 WebM is skipped.
  - AV1 opt-in: runs only where the probe finds an AV1 encoder, else skips with the reason.
  - Verification failures, forced by monkeypatching the encode step to produce a wrong file
    (an audio track dropped; fewer frames): job `failed` with the right words, `.part` gone,
    original untouched.
  - Command builders (`compress/commands.py`): exact argv for each container; Matroska output
    always has `-default_mode passthrough`; explicit `-disposition` per audio and subtitle
    stream; `-tag:v hvc1` only for HEVC in MP4 / MOV; `-fflags +genpts` before `-i` for legacy
    containers; libsvtav1 uses `-crf` when the encoder help lists it, else `-rc cqp -qp`;
    never `-map 0`, never a bitrate option.
  - Test endpoint: fps and estimated saving reported, `vmaf` null, nothing written anywhere
    under the library (tree snapshot equal).
- `tests/test_compress_images.py` (§8.9): PNG and JPEG become smaller, pixels identical,
  text chunk and EXIF (orientation 6) kept, restore byte-identical; animated PNG, 16-bit RGB
  PNG and `.heic` skipped with reasons; 16-bit grey PNG verified in its own mode;
  `compress_image_min_saving = 99` → `not_worth_it`; `compress_images` off → 409 in the plan's
  words; images run on the image pool while the video queue is paused.
- `tests/test_compress_safety.py`
  - Kill ffmpeg mid-job (§8.5): start a job on the 8-second fixture without `wait`, wait for
    the first progress, kill the ffmpeg process; `.part` removed, original untouched, job
    `failed`, queue alive.
  - Restart safety: a job left `running` with a recorded `.part` on disk → after a new app on
    the same config dir the job is `queued` and that `.part` is gone; a foreign `X.mkv.part`
    and an unrecorded `Y.mkv.mm-compress.part` in the same folder are still there.
  - Crash mid-swap: state "original in quarantine, `.part` present, nothing at the final
    path, job `swapping`, quarantine row done, swap_in row pending" → after startup the
    original is back at its path byte-identical, the `.part` is gone, the job is `queued`,
    the change is finished and no journal row is `pending`. And the other half: both renames
    done but the job still `swapping` → job `done`, rows `done`.
  - Preview mode changes nothing (§8.7): with preview on, Scan and Test leave the tree
    snapshot and the `journal_op` / `change_set` row counts identical; `POST /compress/jobs`
    and `POST /compress/purge` answer `preview: true` with a token and change nothing;
    `preview=false` without a token → 409 "Preview mode is on…"; a stale token → 409
    "Something changed since the preview; preview again"; the right token queues exactly the
    previewed files; preview mode stays on.
  - `executor.discard_compress_part`: refuses a wrong suffix, a symlink, a path that is not
    the recorded one, a path outside the roots; removes the recorded one.
  - `executor.remove_compressed_output`: refuses when the new file changed, when the
    quarantine copy is gone or changed, outside the roots.
  - Never overwrite: `.part` name already taken → job `failed`, the existing file untouched;
    final name appears during the encode → original put back, `rollback` row, nothing lost.
  - Source changed during the encode → job `skipped`, `.part` gone, the changed file untouched.
  - Free-space guard: with `shutil.disk_usage` monkeypatched low the job stays `queued`, the
    queue is `paused` with `paused_reason: "disk_full"`; Resume runs it once space is back.
  - A path outside the library roots is never accepted (candidate ids only; a symlinked
    folder pointing outside is not followed).
  - No heavy imports at idle: in a subprocess, create the app, start it, and assert `PIL`,
    `oxipng`, `mozjpeg_lossless_optimization` are not in `sys.modules`.
- `tests/test_compress_history.py`
  - One change per run: three files queued together → one `compress` change, title "Compressed
    3 videos, saved …"; a run after a pause is a second change.
  - Revert-window protection: `history_keep = 2`; one sort, then 12 compress runs → the sort
    is still revertible (`GET /history?revertible=true` lists it); the compress changes are
    revertible too.
  - A compress change is revertible until its originals are purged, then `why_not` is the
    originals-gone sentence and the revert endpoint answers 409 with it.
  - Overlap: sort a file, compress it → reverting the sort is 409 naming the compress change;
    `with_newer=true` restores the original and puts it back where it was, byte-identical.
  - Retention: keep 7 → nightly purge (`now` injected) leaves 6-day-old originals and removes
    8-day-old ones as a `cleanup` change through `purge_quarantined`; keep 0 → the original is
    purged right after the swap; keep -1 → never automatically; with preview mode on none of
    the automatic purges run; Phase 8's `history.purge_quarantine` never lists a compress
    original, and `GET /quarantine/summary` reports them under `compress`.
  - Purge now: preview lists `delete` ops with sizes; apply removes them; totals move from
    reclaimable to reclaimed; a quarantine copy that changed is refused and kept.
  - Restore when the new file was modified → refused with the plan's words, both files still
    there.
  - Phase 8 behavior unchanged: run `tests/test_history.py`, `tests/test_preview_mode.py`,
    `tests/test_phase8_review.py` after your `apply.py` / `history.py` edits.
- `tests/test_compress_api.py`
  - Capabilities (§8.6): real probe here → `hevc.encoder == "libx265"`, `cpu_mode` true,
    `words` contains "CPU mode"; ladder logic with an injected fake runner (rung 1 passes →
    `hevc_qsv`, hardware true, no CPU-mode words; nothing passes → `available` false and the
    no-encoder words; rung 6 only → 8-bit note; encoder not compiled in is not probed).
    `vmaf` false; `av1.available` matches the build.
  - Every endpoint in plan §5 answers the documented shape (assert the key sets), including
    pagination, `state` filters, `q`, `sort`, `totals`, 422 on wrong types, 409 words, auth
    required.
  - Settings: defaults, PATCH validation ranges, `compress_codec: "av1"` refused when
    unavailable, the window format.
  - Pause / resume / cancel semantics; cancel of one job id.
  - SSE: a `compress` event of type `job` arrives during a run (see how
    `tests/test_history.py` checks the `history` event).
  - Run window closed → queue `waiting` with words; opens → runs (clock injected).
- `tests/test_migration_0010.py`: upgrade from 0009 creates both tables and
  `journal_op.unit`; downgrade drops them; data in other tables survives both ways.

`tests/conftest.py`: add `MEDIAMASTER_COMPRESS_PROBE_AT_START=false`.

### 2. Backend

Build in this order, running the matching tests as you go:

1. Migration `0010_compress.py` and the models (plan §4).
2. `compress/commands.py`, `compress/probe.py` (plan §6.1 to §6.4). Probe result cached per
   process so the suite probes once.
3. `compress/scan.py`, `compress/verify.py`, `compress/images.py` (plan §6.5 to §6.8).
4. Executor additions `discard_compress_part`, `remove_compressed_output` (plan §2.1).
5. `compress/swap.py` (plan §2.3, §3.3, §3.5) and the Phase 8 edits: `history.py`
   (`WINDOW_KINDS`, `compress` in `KINDS` and `REVERTIBLE_KINDS`, `swap_in` / `swap_out` in
   the op lists, `counts_of`, `why_not`, `default_title` / `WORKING`, `_purge_candidates` and
   `quarantine_summary` excluding compress, `_settle_pending`), `organize/apply.py`
   (`_inverse`, `_undo_step`, the group-local view overlay, `unit` grouping, the compress
   branch after a restore), `api/history_routes.py` (unit grouping in `revert_op`, restore
   kind and title for compress), `maintenance.py` (nightly compress purge, only while preview
   mode is off). Share Phase 8's purge loop; do not copy it.
6. `compress/service.py` (plan §1.4 to §1.8, §3.1) and its wiring in `app.py` (recovery
   before `recover_interrupted`, start and stop, background probe).
7. `api/compress_routes.py` (plan §5), settings in `settings_store.py` and `api/routes.py`.

Notes that save time:

- ffmpeg subprocess: `-nostdin`, stdout = progress pipe, stderr to a bounded buffer, low
  priority via `media._low_priority`, terminate then kill on cancel and on shutdown.
- `?wait=true` on scan, test and jobs runs the work in the request thread; tests use it.
  The kill test and the SSE test are the only ones that need the real background worker.
- Existing tests that list every settings key or every change kind may need the new keys;
  update them, do not weaken them.
- A change's `counts` come from `(op, status)` rows only; saved bytes for the title come from
  `compress_jobs`.
- Journal statuses and ops are short strings; reuse Phase 8's values as they are.

### 3. `tools/check_phase9.sh`

Same style as `tools/check_phase8.sh`. Items 1 to 21 of plan §8, each a PASS / FAIL / SKIP
line mapped to the tests above (the `t LOG REGEX` helper), plus part 2: a live server on a
temp config and a temp fixture library (scan → test → compress with the token → status →
restore → purge preview, over HTTP with curl or a small Python client), RSS ≤ 150 MB after the
flow, frontend build with the first-load size, and the docs greps. Item 22 (browser): a block
that runs `tools/ui_compress.cjs` when the file exists and a browser can start, and otherwise
prints `SKIP  Compress UI checklist (tools/ui_compress.cjs not written yet)` or the
no-browser reason. Step 3 fills that block; mark it clearly.

- `CHECK9_PART=1` runs the pytest part, `CHECK9_PART=2` the live part, unset runs both.
- Items that cannot run print SKIP with the reason, never PASS: AV1 without an AV1 encoder,
  VMAF without libvmaf, WebM without libvpx, the browser block.
- **Budget: the whole script under 150 s on the PC.** Measure here: time both parts, print
  the elapsed seconds in the SUMMARY line, and aim for under 100 s total in the cloud. If you
  cannot get there, make each part fit under 100 s and say so in session-notes.md.
- Add the six new test files to the `--ignore` lists of the "rest of suite" steps in
  `tools/check_phase0.sh`, `check_phase1.sh`, `check_phase2.sh` and `check_phase4.sh`, exactly
  as the Phase 8 files were added.

### 4. Docs

- `SPEC.md` → 0.7: the §3.1 process line; §9 and §10 (tables, endpoints); §13 (rule 2 names
  the compress removals as executor functions; rule 4 lists Compress and Purge now); §15 row
  9; §17 (window kinds, compress restore, retention); a new §18 Compress summarizing plan §1
  to §6 briefly. Add a version-history line.
- `docs/dependencies.md`: the three packages, one line each, with wheel size and why.
- `Dockerfile`, `docker-compose.yml`, `unraid/mediamaster.xml`, `README.md`
  (`COMPRESS_PROMPT.md` §7): the image's ffmpeg becomes jellyfin-ffmpeg (with `hevc_qsv`,
  libx265, libsvtav1 and Intel's media driver), `ffmpeg` and `ffprobe` on PATH; document
  `--device /dev/dri:/dev/dri` and media mounted read-write. **Written, not built**: say so in
  the notes; if you expect the image to pass 400 MB, record it as an open question instead of
  deciding.
- `tools/docker/smoke.py`: a Compress step (written, not run).

### 5. session-notes.md

Add, without touching the State bullets or the Phase log rows:

- "### Files created or changed in Phase 9" (backend, tests, tools and docs; step 3 adds the
  frontend lines), then one line "Phase 9 API: …" in the style of the Phase 8 line.
- Decisions: one line each for the choices in plan §11 and any you made.
- Deviations from SPEC and from `COMPRESS_PROMPT.md`.
- Open questions (at least: Docker image size with jellyfin-ffmpeg; HDR switch; the
  remove-audio-tracks option; anything you found).
- The unverified list from plan §9, plus yours.
- Check results in the cloud: counts and seconds for `check_phase9.sh` (both parts), and what
  to expect on the PC (which items SKIP there).

## At the end

Run, and fix until green:

1. The six new test files.
2. The full suite: `uv run pytest -p no:cacheprovider -q` (10-minute timeout).
3. `tools/check_phase9.sh`.
4. Every earlier check: `tools/check_phase0.sh` through `tools/check_phase8.sh`, one call
   each. A check that fails once only because of its time budget: run it again and report both.

Commit. Your final message, under 250 words, reports: commits made; test counts (new files,
full suite); `check_phase9.sh` SUMMARY line with the seconds per part; one line per earlier
check (passed / failed / skipped counts); any contract change to plan §5; anything not done
or not verified; any question for Jalon.
