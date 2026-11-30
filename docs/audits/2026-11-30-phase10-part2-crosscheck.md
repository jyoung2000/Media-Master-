# Phase 10, Part 2: cross-check of two other reviews against this code line

Reviewer: Opus 5.5, 2026-11-30, cloud copy (2 CPUs). Product code was not changed.
Code: this branch at `710ec2c`. It has this line's own Part 2 review (`2026-11-30-phase10-part2-review.md`,
ids P2-...), its fix pass (`613f7f8`, `e778e3e`, `d0bc083`, `13fd7f7`, `07f7955`, `390caab`, notes in
`28172fd`) and Part 3.
Reviews checked: review a (`2026-11-30-phase10-part2-review-a.md`, ids A-...) and review b
(`2026-11-30-phase10-part2-review-b.md`, ids B-...). Both were written on the same Part 2 starting point
(`1621d11`) by other sessions, whose code lines are not merged here.
Reproductions: `tests/test_p10_review_part2_x.py`. 19 tests, each `xfail(strict=True)` with the finding id
as its reason. All 19 xfail (about 20 s on 2 CPUs; `--runxfail` shows each failing on the defect, not on
set-up).

Verdicts:

- **holds**: the defect is in this code. A reproduction test is named.
- **fixed here**: this line already fixed it. The commit and the test are named.
- **not built yet**: belongs to a conversion another run is building now (copy sort, duplicates,
  quarantine clear and purge, NFO, images, speech, maintenance, probes, identify), or to undo / revert /
  restore as jobs (Part 4).
- **does not apply**: the finding was decided, or does not hold for this line's design.

## The four questions to settle first

1. **Writer queued behind a writer that pauses: holds (B-B1).** `checkpoint()` releases the keys
   (`runner.py:537-538`) and calls `_notify()`, but never `_dispatch()`. `_settled()` (`runner.py:376-391`)
   counts a queued job as settled only when a paused job is still in `self._queue`. A dispatched job is not
   in the queue. B stays `queued`, and `runner.wait(B)` (which `POST /plans/apply` calls with no timeout)
   does not return.
2. **Sizes of `delete` and `rollback` rows: holds (B-B2).** `sizes.py:273-278` treats every `rollback` as a
   restore out of quarantine and every `delete` as a removal from quarantine. With quarantine off,
   duplicates journal `delete` from the library (`duplicates/executor.py:790`). Undo journals `rollback`
   inside the library (`organize/apply.py:985`), and so does **Part 3's case-only rename**
   (`filemgr/rename.py:167`). In each case the folder total is wrong, and quarantine goes negative.
3. **Move done on disk while its journal row never becomes `done`: fixed here (B-B3).** `e778e3e` creates
   rows with `INSERT … ON CONFLICT DO NOTHING` (`sizes.py:79-81`) and changes figures in one SQL `UPDATE`.
   Review b's own test `test_two_writers_on_two_folders_with_no_rows_both_finish` passes on this code.
4. **Pause reports `paused` while an encoder runs: holds (B-I2, A-I5, B-I6).** `set_encoder`
   (`runner.py:1027-1034`) records a new pid without looking at the job's state. A Pause taken while no
   encoder is recorded persists `paused` at once (`runner.py:661-662`). Examples are a file being prepared,
   or the gap between two samples of a compress Test. The next encoder then runs at full speed.
   `_test` checks only `_test_stop` before each sample (`compress/service.py:1263`).

## Table

| Id | Finding (one line) | Verdict | Evidence | Expected fix |
| --- | --- | --- | --- | --- |
| A-B1 | Most writer kinds are not jobs, so writer exclusion and claims hold only for sort. The per-kind tests pass for kinds with no code. | **mixed**: not built yet for the kinds; **holds** for the compress queue and the check lines | Kinds: see the list below. Compress: `test_compress_does_not_offer_a_file_a_paused_sort_claims`; `compress/service.py` has no `claimed_by` call (queueing, `_precheck` :700, swap section :1023). Check: `tools/check_phase10.sh` prints no SKIP line for the 15 unconverted kinds. | Compress: refuse a claimed file when queueing, and check again inside the swap's locked section, with "In use by a running job: …". Check: a SKIP line per unconverted kind. Conversions: see the list below. |
| A-I1 | Stopping a job that a restart paused leaves its path claims | **holds** | `test_stop_of_a_job_paused_by_a_restart_releases_its_claims`. `_stop_without_thread` (`runner.py:761-777`) drops claims only through a `ctl`. A restart-paused job has none, but `rebuild_claims` gave it claims. | Drop every `_claims` entry that holds the job id, with or without a `ctl`. The same applies to a compress run paused by a restart. |
| A-I2 | The percentage goes back (99 → 45) on a compress run of two or more files | **holds** | `test_compress_run_of_two_files_never_goes_backwards`. Sequence `[0, 45, 94, 99, 99, 45, …]`. `_phase_share` (`runner.py:262`) is applied to the whole job. | Apply the phase shares inside the current item: `(done_bytes + size·(before + share·pos/size)/100) / total_bytes`. |
| A-I3 | A step cut off by a kill is never settled, and the job ends `done` with files left | **fixed here** | `613f7f8`: `recovery.py:103-109` puts running items back to pending. Tests: `test_item_running_at_a_crash_is_settled_after_resume` (`test_p10_review_part2.py:202`) and review b's `test_item_in_progress_at_a_restart_is_pending_again` (passes here). | — |
| A-I4 | Start-up recovery can SIGKILL another program's ffmpeg (sample recorded with no path) | **fixed here** | `613f7f8`: path required and start time compared (`recovery.py:69-76`). The sample records its path (`service.py:1278`). Test: `test_end_orphan_encoders_spares_an_ffmpeg_that_is_not_the_jobs` (`test_p10_review_part2.py:236`). | — |
| A-I5 | Pausing a compress Test does not stop the samples that follow | **holds** | `test_pause_between_samples_holds_the_next_sample`: a real sample encode with a generated 6 s fixture, and the Pause between samples. The result is `('paused', 'S')`. `service.py:1283` then `:1291` are two locked steps. | Use `end_encoder(owner, words)` (one step). Wait while `owner in _test_paused` before each sample. In `set_encoder`, suspend a new pid when the job is paused. |
| A-I6 | `POST /compress/pause` answers 409 during a check. With no kind, the image queue is not paused. | **holds** | `test_compress_pause_during_a_check_keeps_phase_9s_answer`. `service.py:1382-1391` lets `JobConflict` escape the loop before `image`. The route answers 409 (`compress_routes.py:294-297`). | Keep Phase 9's 200 on the old route: during a check, set the queue's pause (after this file). Pause the other kinds in every case. |
| A-I7 | `POST /compress/scan` and `/compress/test` carry the job only in `X-Job-Id` | **holds** (open question, not decided) | `test_compress_scan_202_carries_the_job_in_its_body`. `compress_routes.py:69`, `:137`, `:209`. The fix pass left it as open question (a) (`28172fd`). | The plan owner decides. If plan §3.9 stands, add `job` to these bodies. |
| A-I8 | Required tests assert less than their names; `test_p10_footprint.py` missing; `_terminate` starts a Timer | **holds** (test quality); Timer has a product test | Timer: `test_stop_of_an_encode_starts_no_timer` (`service.py:265`). The rest is evidence only (a test gap has no product reproduction). `tests/test_p10_footprint.py` does not exist. `test_idle_threads_and_memory_return` (`test_p10_activity.py:440`) measures no RSS. `test_reload_and_restart` (:371) has no killed step and no second run. `test_path_claims_refuse_writers` (:326) has no compress claim and no rebuild. `test_stop_asks_preview_tokens` (:300) has no preview and no token. `test_start_up_order` (:97) asserts the order it chose. | Wait for the stop without a Timer. Write the named tests on real kinds as each conversion lands. Create `tests/test_p10_footprint.py` with RSS. |
| A-I9 | The Part 2 tests break the earlier checks' time limits | **fixed here**, with a residual | `07f7955`: the Part 2 `test_p10_*` files are out of `check_phase0/1/2/4` (`check_phase0.sh:141`, `check_phase2.sh:111`). Residual: Part 3's `test_p10_*` files and this file (about 20 s, one real sample encode) are not in those lists, which name files rather than a glob. Not measured here. | Use `--ignore-glob='tests/test_p10_*'` in `check_phase0/1/2/4` (and keep them in `check_phase10.sh`). |
| A-M1 | `_wait_stopped` polls `/proc` for up to 1 s while it holds the runner lock | **holds** | `test_runner_lock_is_free_while_pause_waits_for_the_encoder`. `runner.py:653-655` runs under `_mu` from `pause()` (:619). | Send SIGSTOP under the lock. Wait outside it, then persist `paused`. |
| A-M2 | `compress_video` is registered as a reader; a filter on `spec.writer` misses the compress queue | **holds** | `test_compress_queue_is_visible_to_a_filter_on_kinds_that_change_files`. `kinds.py` (compress_video `writer=False`); special cases at `recovery.py:103`, `runner.py:1145`. | Add an explicit attribute (`claims` / `changes_files`), and use it in recovery and the claims code. |
| A-M3 | Speech is set back to `queued` with no control and no thread; `wait` blocks | **holds** | `test_speech_after_a_restart_is_not_left_queued`. `recovery.py:111-112`. | Until speech is converted, stop it with the restart reason. When it is converted, register a resumer and start it from recovery. |
| A-M4 | `runner.start` has no `wait=` parameter (prompt signature) | **holds** | `test_runner_start_takes_wait` (`runner.py:296`). | Add `wait=False` (block like `wait()`), or record the deviation in the plan. |
| B-B1 | A writer queued behind a writer that pauses never starts, and a waiting request hangs | **holds** | `test_queued_writer_starts_when_the_writer_ahead_of_it_pauses`. `runner.py:537-541`, `:376-391`. | After `_release_keys` in the pause branch, call `_dispatch(); _positions()`. Make `_settled` true for a queued job whose blocker is paused, wherever that blocker is. |
| B-B2 | The size hook reads `delete` and `rollback` rows as quarantine rows | **holds** | `test_delete_from_a_library_folder_takes_the_file_from_the_folder`, `test_rollback_inside_the_library_is_a_move_not_a_restore`. `sizes.py:273-278`; `recount_quarantine` :203-216 has the same rule. Also hit by Part 3: `filemgr/rename.py:167`. | Decide folder or quarantine from each path, as `history.py:741` does. A `delete` takes from the folder when src is in a folder, and from quarantine when src is in the trash. A `rollback` is a move between the places of its src and dst. Use the same rule in `recount_quarantine`. |
| B-B3 | Two writers create a `size_total` row at once; the commit that marks the journal row `done` fails | **fixed here** | `e778e3e` (`sizes.py:71-84`, `ON CONFLICT DO NOTHING`; `_set` one `UPDATE`). Review b's `test_two_writers_on_two_folders_with_no_rows_both_finish` passes here. | — |
| B-B4 | The earlier checks run the Part 2 tests and go over 180 s | **fixed here**, with a residual | Same as A-I9. | Same as A-I9. |
| B-I1 | Lost updates in the totals when two writers run at once | **fixed here** | `e778e3e`. Tests: `test_size_totals_keep_a_change_committed_between_read_and_write` (`test_p10_review_part2.py:111`) and review b's `test_rows_exist_increments_race_keeps_the_all_row` (passes here). | — |
| B-I2 | Pause during a compress file's preparation reports `paused`, then the encode runs | **holds** | `test_encoder_recorded_after_a_pause_is_suspended`: state `S`, expected `T`. `runner.py:1027-1034`, `:661-662`. | In `set_encoder`, SIGSTOP a new pid at once (and mark it suspended) when the job is paused or `pause_req` is set. Or keep `pausing` until an encoder exists, with a checkpoint before `_create_part`. |
| B-I3 | A second writer overwrites a paused writer's claim, so the claimed path is not refused | **fixed here** (the overwrite); **does not apply** (refusal in `start()`) | `613f7f8`: claims are `path → set(job ids)` (`runner.py:191`, `_drop_claims` :794). Test: `test_writer_job_is_refused_by_a_queued_compress_claim`. Here each writer refuses: sort per item (`apply.py:339`), Part 3 at plan time (`filemgr_actions.py:119/155/208/237`). Review b's test fails here only because its body has no check. The writer that still asks nothing is the compress queue (A-B1). | Compress: see A-B1. Optional: a runner helper that marks claimed items `refused` at start, for the conversions to share. |
| B-I4 | Required tests pass without testing their names; most of section C not built | **holds** (test quality); not built yet for the kinds | As A-I8 and A-B1. Also `test_accuracy_sequence_per_kind` and `test_pause_stop_per_writer_kind` (`test_p10_activity.py:136`, `:184`) run `_move_body` (:57) for every kind. `test_scripted_series_equals_fresh_walk` (`test_p10_sizes.py:73`) is still sort / undo / sort, with no quarantine walk. | As A-I8. A SKIP line per unconverted kind in `check_phase10.sh`. Extend the scripted series with rename, folder rename, quarantine, restore, swap, duplicate removal (quarantine off) and a rolled-back Undo, with no scan between steps. |
| B-I5 | A writer killed mid-item is left `running` and never retried | **fixed here** | As A-I3. | — |
| B-I6 | Pause of a compress Test between the encode and the check is accepted, then ignored | **holds** | As A-I5 (same test). | As A-I5. |
| B-M1 | The start-up order differs from the prompt's | **does not apply** (decided) | `28172fd`: Phase 9's order is kept, with log evidence. Recorded under Deviations. `recovery.py:143-144`. | The plan owner confirms. Plan §3.4 still says the other order. |
| B-M2 | The job object's `seq` is overwritten by the bus `seq` in `job` events | **holds** | `test_job_event_and_job_object_agree_on_seq` (job 0, event 23). `runner.py:257`; `events.py:53`. | Drop the job's own `seq` from the job object, or wrap bus fields in an envelope, before Part 5's client reads it. |
| B-M3 | A writer whose restart policy is `stopped`, or one without a resumer, comes back `paused` | **holds**, and it reaches Part 3 | `test_maintenance_after_a_restart_follows_its_restart_policy`; `test_delete_paused_by_a_restart_can_be_resumed_or_says_it_stopped`. Only sort and sort_auto register a resumer (`organize/apply.py:465`). Part 3's delete, rename and rename_pattern come back "The app restarted. Resume continues.", and Resume then says it cannot continue. `recovery.py:103`. | Follow `spec.restart` first. Pause a writer only when it has a resumer; otherwise stop it with `RESTART_STOP_REASON`. Better: give Part 3's writers a resumer. |
| B-M4 | The scan walks each folder a second time to reconcile sizes | **holds** | `test_scan_lists_its_folder_once` (listed 2 times). `pipeline/scan.py:273`, then `sizes.py:186`. | Collect `(path, size, tracked)` in the scan's walk, covering every regular file (hidden ones too, as review b found), and pass it to `sizes.reconcile`. |
| B-M5 | The speech restart policy leaves a `queued` row that nothing picks up | **holds** | As A-M3 (same test). | As A-M3. |

Review a's closing notes, checked as well:

- `activity/items.py` does not exist (this line's own review noted it too). It is a naming point, not a
  defect.
- Review a asked that Part 3's new journal ops be added to `_apply_row`. Rename uses `move` (counted).
  Delete uses `quarantine` (counted). A folder rename (`movedir`) stays inside one root, so no total
  changes. The `rollback` of a case-only rename is miscounted: see B-B2.

## Review b's tests that fail on this branch (11 of 14)

| Review b test | Why it fails here |
| --- | --- |
| `test_queued_writer_starts_when_a_writer_ahead_of_it_pauses` | defect (B-B1) |
| `test_delete_from_a_library_folder_takes_the_file_from_the_folder` | defect (B-B2) |
| `test_rollback_inside_the_library_is_a_move_not_a_restore` | defect (B-B2) |
| `test_encoder_started_after_a_pause_is_stopped_at_once` | defect (B-I2) |
| `test_second_writer_does_not_take_over_a_paused_writers_claim` | design: the refusal is in each writer here, not in `start()` (B-I3) |
| `test_writer_without_a_resumer_is_stopped_after_a_restart` | defect (B-M3) |
| `test_speech_without_a_resumer_is_not_left_queued` | defect (B-M5) |
| `test_job_object_carries_no_seq_that_a_bus_event_would_overwrite` | defect (B-M2) |
| `test_walk_sink_lists_every_regular_file_the_walk_stats` | helper missing (`walk_rule(sink=)`); the defect holds (B-M4) |
| `test_pause_between_samples_holds_the_next_sample` | helper missing (`_wait_test_resumed`); the defect holds (A-I5, B-I6) |
| `test_stop_of_an_encode_leaves_no_timer` | defect (Timer; A-I8, B-I4) |

## For the conversions run

These findings are "not built yet" here. Each conversion should meet them when it lands:

- **Every writer conversion** (copy sort, duplicates removal, quarantine clear and purge, NFO, optimize
  images, and Part 4's undo, revert and restore):
  - run as a runner job with writer keys from `activity.keys.keys_for`;
  - ask `runner.claimed_by(path, own_id)` per item when the item runs, not only at plan time;
  - register a resumer in `runner.resumers`, or B-M3 applies (paused after a restart, with no way to
    resume);
  - replace the stand-in body in `test_accuracy_sequence_per_kind` and `test_pause_stop_per_writer_kind`
    with the kind's real entry point, and compare the journal;
  - remove the kind's SKIP line from `check_phase10.sh` (A-B1, B-I4).
- **Duplicates removal** with quarantine off journals `delete` from the library. The size hook must count
  it from the folder (B-B2; it holds today on the live route).
- **Quarantine clear and purge, and the nightly clearing:** `delete` and `swap_out` rows from the trash
  must take from quarantine only. Check `recount_quarantine` against a walk of the trash (B-B2, B-I4).
- **Copy sort:** chunked copy with `.mm-partial` and checkpoints between chunks, so Stop asks for real
  (`test_stop_asks_preview_tokens` sets `discarding` by hand today; A-I8).
- **Speech:** a resumer started from `recover_on_boot`, or stop it after a restart (A-M3, B-M5).
- **Maintenance:** restart policy `stopped` must win over `writer` (B-M3).
- **Undo, revert, restore (Part 4):** a failed step's `rollback` rows inside the library must count as
  moves (B-B2). Stop of a job paused by a restart must release its claims (A-I1).
- **Probes, identify:** no finding beyond A-B1's "not built".

The fix pass for the "holds" rows above removes each `xfail` mark in `tests/test_p10_review_part2_x.py` as
it fixes the finding.

## Status of the Part 4 items (Phase 10 part 4 completion, 2026-11-30)

- Undo, revert and restore run as runner jobs with writer keys (`activity/writer.py`, `activity.keys.keys_for`), and the job checks claims per file when it plans and when it runs (`plan_revert`, `follow.plan` with the job id). Built.
- Resumer: the three kinds restart as `stopped` (no resumer exists for their closure bodies), so B-M3 does not apply to them. Built as a decision; see session-notes "Part 4 completion pass".
- Not done: the per-kind accuracy and pause tests in `tests/test_p10_kinds.py` (`REAL_KINDS`) do not yet include restore, revert or undo, and their jobs have no items, so the bar shows no counts.
- Not checked in this pass: B-B2 (a failed step's rollback rows counted as moves) and A-I1 (a stop of a job paused by a restart releases its claims), for these jobs.
