# Phase 10 plan review 2 (Part 1): the fix pass, independent

Reviewed on 2026-11-29 by Opus 5.5 (read-only), at `8dfc40b`. Scope: the fix pass `git diff 7133120 HEAD`, the response file, the plan, P2 in full, P3 and P4 by grep. I checked these against `FILE_MANAGER_PROMPT.md` and the code.
Notation: "prompt" is `FILE_MANAGER_PROMPT.md`; P2 to P6 are the part prompts; code paths are under `backend/mediamaster/`.

---

## Blockers

### N-B1. A whole-token 409 for an import fails the phase prompt's tests and rules (I5 is still open for imports)
**Where:** plan §6.8 (Token and choices), §6.9 (last bullet), §12 row "Stale apply"; P4 §J (Staleness), P4 test `test_locked_refused_and_stale_when_locked_or_moved`.
**What is wrong:**
- The prompt asks for staleness per file in three places:
  - §9.2 Apply, line 471: "makes it stale for that file" and "one refused file never stops the others";
  - line 507: "Something sits at a target path: that file is refused … the others are put back";
  - line 510: "a file locked or moved between preview and Apply is refused as stale".
- The plan's own §5.10 (line 399) repeats "One refused file never stops the others".
- With a whole-token 409, one file moved by the watcher, one new file at a target, or one lock refuses every file. The tests at lines 507 and 510 cannot pass, and on a live 50,000-file library the import would almost never apply. Recording it as a "deviation" does not help, because the prompt is the source of truth and the tests are required.
- A whole-token rule is right for restore (prompt §9.1 line 439 and the test at line 498: "makes the token stale") and for `/plans/apply` (SPEC §17). Keep it there.

**Correction (plan §6.8, P4 §J, plan §12):** "The import's token has two parts.
- `inputs_token` is a hash of the backup file's SHA-256, `rules`, `folder_map` and `choices`. If it differs, Apply is refused as a whole with 409 'Something changed since the preview. Preview again.'
- Each planned file step stores its own `step_token` in its `job_item` (a hash of the step's src, identity, dst and outcome). At Apply, the job rebuilds each step. A step whose `step_token` differs, or whose file is now locked, claimed or moved, is refused for that file only, with outcome `stale` and the words 'This file changed since the preview. Preview again to include it.' The other files go ahead.
- Restore and sort keep the whole-token rule."

Delete the §12 "Stale apply" deviation for imports. Add `stale` to the `job_item.outcome` values.

### N-B2. Stop and recovery are told to remove a compress `.part` through `discard_partial`, which bypasses Phase 9's only-copy guard
**Where:** P2 §C, Compress video, "Stop … discards the `.part` through `executor.discard_partial`"; plan §3.8 compress_video row; plan §3.4, Temporary files ("every other temporary file … removed only through `discard_partial`, whose accepted names are extended"); P2 §C, Compress test and Speech model rows.
**What is wrong:**
- Today a `.part` is removed only by `swap.discard_part` (`compress/swap.py:581-592`). It works under `QUARANTINE_LOCK` and only while `part_removable` holds. After an unclear swap, the `.part` can be the only copy (`swap.py:567-578`). `service._discard_part` (`compress/service.py:535-545`) keeps the `.part` in that case.
- `discard_partial` (`duplicates/executor.py:84-92`) checks only the name. A builder told to "extend its accepted names" so that a `.part` passes would delete the only copy on Stop or at recovery. That is permanent loss.
- The executor already has the entry points the plan asks for:
  - `discard_app_file(path, base, suffixes)` (`executor.py:95-108`) for app files under a base folder;
  - `discard_compress_part` for the `.part`.

**Correction (P2 §C, plan §3.4 and §3.8):**
- "Stop and recovery discard a compress `.part` only through `swap.discard_part` (under `QUARANTINE_LOCK`, only while `part_removable`), exactly as `service._discard_part` does today. When it returns False the `.part` stays and is logged."
- "Compress samples, exports, uploads and speech or dataset downloads are removed through `executor.discard_app_file(path, base=<data>/.mediamaster-tmp or the existing check folder, suffixes=…)`."
- "`discard_partial` keeps its current `.<name>.mm-partial` check, unchanged."

---

## Important

### N-I1. The compatibility rule makes requests that are asynchronous today wait, which can block for hours
**Where:** plan §3.9 first paragraph; P2 §C, "Compatibility rule (I10)".
**What is wrong:**
- Both say "the request waits for its job". Several routes answer at once today:
  - `/compress/scan`, `/compress/test` and `/compress/jobs` answer 202 (`api/compress_routes.py`), with `wait=true` as an option;
  - `/libraries/{id}/scan` returns `{"status":"started"}` (`organize_routes.py:213-224`);
  - `/watch-rules/{id}/scan` answers 202 (`pipeline_routes.py:249`).
- A builder who follows the rule makes `POST /compress/jobs` block until the whole queue ends, which breaks check 9 and the current frontend.
- The default wait does not say it returns on `paused`. Only `?wait=true` does. A sync request behind a paused writer on the same root hangs.

**Correction:**
- "Each route keeps today's default exactly.
  - A route that answers synchronously today waits for its job.
  - A route that answers 202 or 'started' today still answers at once, with `job` added.
  - `wait=true` keeps its meaning per route.
- Any wait (default or `wait=true`) returns when the job is terminal, `paused`, or `queued` behind a paused job, with the job's state in `job`."

### N-I2. The restart order is contradictory in the plan and in P2
**Where:**
- plan §3.4 "Restart": "settled first by the existing recovery (`compress.service.recover` …), then the job state is set";
- plan §3.4 "The encoder process": "`recover_on_boot()` first … only then does `compress.service.recover` run";
- P2 §B `recovery.py`: called "after … `compress.service.recover`" and also "SIGKILL … before `compress.service.recover` runs".

**Correction (both files):** "Start-up runs, in this order:
1. `activity.end_orphan_encoders()`: SIGKILL each recorded pid whose `/proc/<pid>/cmdline` is ffmpeg and names the job's `part_path`, then wait for it;
2. `history.recover_interrupted()`;
3. `compress.service.recover()`;
4. `activity.recover_on_boot()`, which sets the job states and rebuilds the path claims (N-I3)."

### N-I3. Path claims are under-specified in four ways that make a builder guess
**Where:** plan §3.4 "Path claims"; P2 §B runner.
**What is wrong:**
- **A job refuses itself.** "A job claims the paths of its `job_item` rows" and every writer asks `claimed_by(path)`. So a job's own items, and the compress swap, hit their own claim.
- **Folders are not covered.** Exact-path claims don't stop a folder rename, delete or move that contains a claimed file. After such a move, a queued encode is wasted at swap time.
- **Readers claim too.** Read literally, `duplicates_scan` and `backup_export` claim every file, so every writer is refused while they run.
- **Claims are lost on restart.** The registry is in memory. After a restart, the paused jobs' pending items and the queued compress items are unclaimed until Resume.

**Correction:** "`claimed_by(path, asking_job_id) -> Job | None` returns a claim held by another job on `path`, or on any path below `path` when `path` is a folder. Paths are compared after `realpath`. Only writer jobs and the compress and optimize queues claim. Readers never claim. `recover_on_boot()` rebuilds the claims from the `pending` `job_item` rows of unfinished jobs and from queued and running `CompressJob` rows, before any job can resume. Test: a folder rename that contains a queued compress item is refused."

### N-I4. Writer locks cannot express New files folders, and a paused writer's locks are unspecified
**Where:** plan §3.1 `library_root_id`, §3.4 "Several jobs"; P2 §B (`library_root_ids`, `threading.Condition` per library root).
**What is wrong:**
- **New files has no lock.** New files is a `WatchRule` (plan §4 now keys it `wr:<id>`), but locks are keyed by `library_root` id. `sort_auto` out of New files and a user rename in New files are not exclusive.
- **A paused writer may hold locks for days.** Nothing says whether a paused writer keeps its root locks. If it does, the compress swap, which now waits for the root lock, blocks the video thread for as long as the pause lasts.

**Correction:**
- "Writer locks are keyed like sizes (`lr:<id>`, `wr:<id>`). `start()` takes `lock_keys`, not `library_root_ids`. `job.params.lock_keys` stores them."
- "A job in `paused` releases its locks and keeps its claims. Resume queues for the locks again, and each pending item re-checks its identity, target and lock (as §3.8 already says)."
- "The compress swap takes the lock through `runner.writer_lock(keys)`, a context manager."

### N-I5. Two locks are nested now, with no stated order
**Where:** plan §3.4, "The compress swap is one locked section"; P2 §C.
**What is wrong:** The swap now takes the root lock and then `QUARANTINE_LOCK` (`swap.py:224,301,537`). The same lock is also taken by `history.py:636`, `organize/apply.py:906` and `service.py:538,1227`. A writer job that holds `QUARANTINE_LOCK` and then asks for a root lock deadlocks against the swap.
**Correction (plan §3.5, P2 §B):** "Lock order: writer locks in key order, then `QUARANTINE_LOCK`. No code asks for a writer lock while holding `QUARANTINE_LOCK`."

### N-I6. Pause, signals and the encoder process: the gaps that remain (I1 partly open)
**Where:** plan §3.4; P2 §C, Compress video.
**What is wrong:**
- **The Pause can hit the check.** `_procs["video"]` becomes the check's ffmpeg at `service.py:710`, through `register`. A Pause that reads "encoding" and then signals `_procs["video"]` can suspend the gate's ffmpeg. Its timer at `quality.py:212` then kills it, the job fails and is remembered.
- **Shutdown can leave a stopped orphan.** `service.stop` (`:234`) calls `terminate()` on a stopped encoder, which does nothing. It then waits 15 s and exits, leaving a stopped ffmpeg behind.
- **Pause skews the timing figures.**
  - The encode's `elapsed` (`:862`) counts paused time, so fps and ETA go wrong.
  - In `compress_test`, `wall` (`:986`) also counts paused time, so the speed estimate goes wrong.
- **P2's compress test bullet leaves out the rule** that Pause is not offered during a sample's check. The plan's §3.8 row has it.

**Correction:**
- "Pause and the change to `checking` happen under one lock. SIGSTOP is sent only to the encoder pid recorded for this file's encode, never to `_procs[...]`."
- "`service.stop` sends SIGCONT before SIGTERM, like Stop does."
- "Paused time is subtracted from `elapsed` and from `wall`."
- In P2 §C, Compress test, add: "Pause is not offered during a sample's check (same words)."

### N-I7. P4 inverts Phase 9's Restore original order, and reuses `swap_in` for a restore
**Where:** P4, the "Restore original" bullet (line 83).
**What is wrong:**
- **The order is inverted.** P4 says "The original comes back first … Order: original back first, then the compressed file removed". Phase 9 does it the other way: it sets the compressed file aside first (`_swap_out`), brings the original back, and removes the aside copy last, rolling back if the original cannot come back (`organize/apply.py:762-767`, `history.py:40-42`).
  - When the compressed file still sits at the original's path (the common case, same extension, no rename), "original first" gets EEXIST and fails.
  - "Never a moment with neither" holds because the aside copy exists, not because of the order P4 gives.
- **`swap_in` is reused.** P4 has the restore write a `swap_in` row for the original's values. `swap_in` is in `REVERSIBLE_OPS` (`history.py:46`), so reverting that restore would run `_swap_out` and fail with `NO_ORIGINAL`.

**Correction:** "Keep Phase 9's order: set aside → original back → drop the asides last → roll back on failure. The step that brings the original back is a `restore` row with the file's uid, carrying the original's size, mtime and fingerprint. The chain rule: a `restore` from an `orig-<uid>` quarantine row is 'content replaced; the place is its `dst`'."

---

## Minor

- **The timing targets differ.**
  - P2 `test_pause_timing` says "writers within 5 s", while plan §3.4 says "readers and copies within 2 s". Make it "readers and copies 2 s, a sort between items 5 s, a suspended encode 1 s".
- **The check-pause test is worded two ways.**
  - Plan §3.4's test says "pause during the check for longer than the limit", but Pause isn't offered then. P2 says "a pause before the check". With a 1 s limit, both runs can time out and still match.
  - Replace it with: "a Pause requested in `checking` returns 409 with the words, and the verdict equals the verdict of an unpaused run (limit not patched)".
- **Plan §3.5 contradicts §3.9.** §3.5 says requests "return the job at once" and "the runner does not add threads", yet work "runs in the runner's threads". Align it with N-I1.
- **"Readers: unlimited, one per kind per root"** contradicts itself (plan §3.4, P2 §B). Use "Readers: any number, at most one per kind per root".
- **Compress job granularity is open.**
  - The compress_video row says "`job_item` per file, fixed at the queue's start", but `/compress/jobs` can add to a running queue.
  - The plan doesn't say whether there is one activity job per queue run or one per `CompressJob`, or which job's `params` holds the pid. State it.
- **P2 wants a test for every kind.** It requires `test_accuracy_sequence_per_kind` for "one fixture job per kind" (26 kinds, ffmpeg included) inside a 180 s call, which is the I13 risk again. Allow `speech_model`, `dataset_refresh` and `probe` to be covered by a registry-level test.

## The fix pass's stated choices

- **Pause not offered during `checking`:** sound, and consistent with prompt §6.1 (the plan states per kind what Pause does). Needs the race fix in N-I6.
- **Stop sends SIGCONT, then SIGTERM, then SIGKILL:** sound. Apply it to `service.stop` too (N-I6).
- **Chunked 4 MiB copy so Pause stays within 2 s:** sound and consistent. Keep `.<name>.mm-partial`, `copystat` and the check before the rename in.
- **Whole-token 409:** sound for restore (prompt line 439, test at line 498) and for sorts. Not sound for imports: it fails the tests at lines 507 and 510 and the rule at line 471 (N-B1).
- **Compress queue paused after a restart in every mode:** sound. It matches prompt line 130 ("after a restart the queue comes back paused with reason `restart`") and line 206.
- **Sync answers until Part 5, with `?async=true`:** sound in intent, but stated wrongly for routes that are asynchronous today (N-I1).
- **F8 focuses the activity bar:** sound. It meets prompt line 307 ("one documented shortcut").

## First review: status

- B1: closed in plan §5.2, §5.3, §5.5 and §5.6, P3 §B and P4 §B. P4's Restore original order is wrong (N-I7).
- B2: claims and the locked swap are in the plan and in P2. Still open: claim details (N-I3), lock keys and paused jobs (N-I4), lock order (N-I5).
- B3: closed (plan §5.1, §5.3 and §6.5; P3 test `test_same_inode_reuse_is_not_a_merge`; P4 line 112).
- I1: partly open (N-I6, N-I2).
- I2: closed (P4 line 50).
- I3: closed in plan §5.3 and P4 §B (P4 line 45). The prefix query itself was not re-verified.
- I4: closed in plan §5.5 and P4 §C. Not re-checked line by line against `history.py`.
- I5: open for imports (N-B1). Closed for restore and sort.
- I6: open (N-B2). The `.mm-partial` name and the chunked copy are closed.
- I7: closed in plan §5.1 and P3 §B.
- I8: closed in plan §5.2, §5.4 and §6.5 (not re-verified in P4 §I).
- I9: closed (`wr:` and `lr:` keys; the `routing_rules` writer refuses non-root destinations).
- I10: partly open (N-I1). The `/libraries` old fields are kept.
- I11: closed by plan §11.1. Each route's shape in P3 and P4 was not re-verified.
- I12: closed in plan §9.4 (not re-verified in UI_SPEC).
- I13: closed in form (junit ids, `6a` and `6b`). Feasibility is not proven (see Minor).
- I14: closed (prune keeps unfinished jobs; purge re-checks; restart pause; sizes updated at `done`).
- I15: closed in plan §8.2 (P3 §F not re-read).
- I16: closed (plan §5.8 and §12; P4 test renamed).

## Not checked

- P3 and P4 in full: I grepped them for the B1, B3 and I2 to I5 wording only.
- P5, P6, the UI_SPEC v4 diff and `tools/check_phase10.sh`, beyond the migration names (0012, 0013 and 0014 agree across the prompts).
- Whether `history.token_of` can carry per-step tokens without changing the sort's token.
- How the speech and dataset downloads are removed today.
- The image queue's pause.
- I ran no tests or experiments. Everything here comes from reading the code at the cited lines.
