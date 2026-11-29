# Phase 10 plan review (Part 1), independent

Reviewed on 2026-11-29 by Opus 5.5 (independent review, read-only), at `63782d1`.
The review covers `docs/plans/phase10-plan.md`, the five part prompts, the UI_SPEC v4 diff and `tools/check_phase10.sh`, checked against `FILE_MANAGER_PROMPT.md`, the code and two small experiments.

Notation: "plan §x" is the plan; "prompt §x" is `FILE_MANAGER_PROMPT.md`; P2 to P6 are the part prompts. Code references are `backend/mediamaster/…` unless the path says otherwise.

---

## Blockers (fix before Part 2 starts)

### B1. The compress swap is modelled wrongly, so following a file through a compress breaks Phase 9

**Where:** plan §5.2 (row "compress swap", op `swap`), §5.3 step 1, §5.5; P4 §B (`chain()` follows `quarantine` and `swap`); P3 §B (identity only on "rows written by this part").

**What is wrong:**
- The code writes no `swap` row. A swap writes a `quarantine` row (original → trash) and then a `swap_in` row (`.part` → final): `compress/swap.py:231`, `:247`.
- A restore of a compress change also writes `aside` and `swap_out` rows (`history.py:43-47`), and a failure writes `rollback`.
- P4's chain would follow the file's uid into the compress batch's `quarantine` row ("the place becomes the quarantine path") and stop there, because no `swap` row exists. Two things then go wrong:
  - **Wrong file restored.** Restoring an older sort or rename of a file that was compressed since then would prove, and then move, the uncompressed original out of quarantine. The compressed file stays where it is, so both are on disk and Phase 9's state is broken.
  - **Phase 9 loses track of the original.** C3 would mark the compress rows `superseded`. Phase 9's `replacement_problem` (`swap.py:675-691`) requires the `swap_in` row to have status `done`. So the original would be held in quarantine for good, and the Restore original / purge bookkeeping would no longer find it.
- `swap._current_path` (`swap.py:659-672`) follows only `move` rows that are `done`, by path text. It does not see `movedir`, `restore` or `superseded` rows. After Phase 10's folder rename or a C3 restore, purge holds the original with the wrong words (`NEW_GONE`: "the compressed file is gone"), and Phase 9's Restore original treats the compressed file as gone. That is the "both files on disk" case prompt §9.1 says must be fixed.

**Correction:**
1. Model a compress as the code does.
   - The `swap_in` row carries the file's uid and the new size, mtime and fingerprint. For the file's chain it is "content replaced; the place is `swap_in.dst`".
   - The batch's `quarantine` row carries a separate identity: the original's own uid, or a flag such as `role=original`. The file's chain never enters it.
   - Add `aside`, `swap_out` and `rollback` to the chain rules and to the `recover_interrupted` list (plan §5.10).
2. Never mark rows of a `compress` change `superseded`. Restoring past a compress moves the compressed file. Only Phase 9's Restore original brings the original back.
3. Replace `_current_path` and `_in_place` with the uid chain of P4 §B (including `movedir`), and say so in P4. Add a test: compress, then rename the folder, then purge. The original must purge only when the compressed file is proven in place.
4. P3 §B writes identity on every writer that already exists, not only on new rows: the compress swap, duplicate quarantine, and copy, hardlink and symlink sorts.

### B2. "In use by a running job" has no mechanism that covers compress and optimize. Pause-by-SIGSTOP makes the exposure open-ended

**Where:** plan §3.4 ("A compress encode is a reader; its swap is a writer for the moment it takes"), §3.8 compress_video row ("a writer on the same root waits for the swap only"), §5.8 and §6.7 rows "In use by a running job"; P3 §F, line 69 ("in use by a running job (the runner's root lock)").

**What is wrong:**
- The only "in use" test the prompts define is the root writer lock, and an encode does not hold it. A rename, delete, sort, restore or import can therefore move or quarantine a file while it is being encoded, or while its encode is suspended for days.
- **Mostly safe today, but the encode is wasted.** Phase 9 catches most of this at swap time. `_swap_and_finish` compares the source's (dev, inode, size, mtime_ns, ctime_ns, fingerprint) signature (`compress/service.py:783`, `_signature` at `:498-507`). The encode is still thrown away, with the misleading words "The file changed while it was being compressed".
- **The check and the move are not atomic.** The signature check (`service.py:783`) and the rename of `src` into quarantine (`swap.py:236`) are not under any lock a Phase 10 writer takes. In between, `swap.swap()` reads two fingerprints and waits for `QUARANTINE_LOCK`, which a long purge job may hold. In that gap a Phase 10 job can move file X away and place file Y at `src`, for example a re-sort after a delete. `swap()` then quarantines Y as "the original" and records Y's fresh stat (`swap.py:209-211`). Phase 9's purge later deletes Y for good, because it checks only the compressed file (`replacement_problem`). This is a path to permanent loss of a file the gate never compared.

**Correction:**
1. Define a path-claim registry in Part 2's runner.
   - Every queued, running, pausing or paused job claims its `job_item` paths.
   - The compress and optimize queues claim `path`, `out_path` and `part_path` from queueing until the swap ends.
   - Every writer refuses a claimed path with the §5.8 words. This is what "in use by a running job" means. Say so in P2, P3 and P4.
2. Take the root writer lock from the signature check through `_swap_locked`'s last rename. Repeat the signature comparison inside the lock, against what the encode started on (not a fresh stat). Test it: a rename job that targets the file between the check and the swap must be refused or must wait.

### B3. Identity "proof" by device and inode moves files on a guess

**Where:** plan §5.1 rule 1; §5.3 step 3; §6.5 step 1; P3 §B (rebind, rule 1); P4 §B (identity search) and P4 §H (backup step 1).

**What is wrong:**
- **Rule 1 is not proof.** Rule 1 counts dev + inode + size, with the old path gone, as proof. §6.5 does the same for an import from the same install.
- **The search rule is unsafe and contradicts itself.** §5.3 step 3 and P4 accept "rows that are missing and match `dev`/`inode`, **or** size plus fingerprint, that exist on disk". That is dev and inode alone, with no size, and it reads backwards: a `gone_at` row is by definition not on disk. An implementer cannot follow it as written.
- **Experiment.** On this ext4 filesystem I created a file, read its inode, removed it, and created another file. The second file got the same inode number, 5 times out of 5 (`/tmp/inodeexp`). The prompt's §12 also notes that Unraid shares and network mounts renumber inodes.
- **Where it bites.** Sidecars (small .srt, .nfo and .jpg files) are backup records too (§6.2), and they often share sizes. With dev + inode + size, a new subtitle that reuses a deleted one's inode would be moved to the backup's name and place. That breaks §11: "A file is restored only when it is proven… A guess is never acted on."

**Correction:**
- Dev and inode only choose a candidate. Proof is always size equal **and** (mtime equal **or** fingerprint equal), the same as §5.3 step 2, in all three places.
- Rewrite step 3 as: "the uid's row has `gone_at` set → candidates are live rows (`gone_at` null), created or rebound after the file's last journaled place, inside the roots, matching by dev and inode (then proven) or by size and fingerprint. Exactly one proven candidate is proof; more than one is 'cannot be told apart'."
- Add a test: delete file A, create a file of the same size that reuses A's inode, scan. There must be no rebind and no restore.

---

## Important

### I1. SIGSTOP Pause conflicts with Phase 9's gate timer and with Stop
**Where:** plan §3.8 compress_video and compress_test rows; P2 §C, line 49.

**What is wrong:**
- **Pausing during the check fails the job.** During "checking", `_procs["video"]` is the comparison ffmpeg. Its wall-clock killer (`compress/quality.py:212`, 600 s + 4× the duration) keeps counting while the process is stopped. A Pause of more than a few minutes kills it, the kill counts as a verdict, and the job fails and is remembered. The gate is not bypassed, but Pause turns into "fail and remember".
- **Stop does not end a paused encode.** SIGTERM sent to a stopped process stays pending until SIGCONT, so Stop on a paused encode hangs.
- **Restart behaviour is not specified.** The plan does not say what happens to a suspended ffmpeg when the app dies: whether it is in the app's process group, has PDEATHSIG set, or is orphaned in the stopped state.

**Correction:**
- Pause during `checking`: either extend the deadline by the time spent suspended, or don't offer Pause and say "Checking the new file; Pause takes effect after the check (about N min)".
- Stop sends SIGCONT after SIGTERM, or SIGKILL.
- The plan states how the child dies with the app, and that `recover()` runs only after it is gone.
- Add a test: pause during checking for longer than the timeout, resume, and the verdict is unchanged.

### I2. Quarantine restore is weakened by the generic proof
**Where:** plan §5.3 step 2, §5.8 "changed" row, §8.4 ("Restore uses the restore step (§5.4)").

**What is wrong:**
- The plan proves a file by size and (mtime **or** fingerprint), and offers "Confirm" when it changed.
- Phase 8 proves a quarantine copy by size **and** mtime **and** fingerprint (`duplicates/executor.py:501-523`).
- Prompt §8.7 says a changed quarantine copy is "refused, no fix".

**Correction:** when the source of a move is in `.mediamaster-trash`, use `quarantine_copy_problem` unchanged and never offer Confirm.

### I3. The chain cannot find folder renames, and it follows copies
**Where:** plan §5.2, §5.3, §5.9; P4 §B.

**What is wrong:**
- **Folder renames are invisible to the chain.** `movedir` rows carry `uid = dir:<hash>`, so "the file's later done steps" read through the `(uid, id)` index never return them.
- **Folders have no identity.** "hash" of what is not said. A folder renamed twice cannot be followed, and "renaming a folder back" (prompt §9.1, Folders) has no chain.
- **Copies conflict.** P4's chain lists `copy`, `hardlink` and `symlink` as steps, while plan §5.2 gives those rows the new file's uid.
- **Legacy following can jump to a copy.** Legacy following by `media_file_id` reaches copy rows, because the media_file row stays at `src`. The chain would then end at the copy, and the restore would move the copy.

**Correction:**
- The chain runs two indexed queries per step: the uid's rows, and `movedir` rows with `id >` the current step whose `src` is a prefix of the expected place. Add index `journal_op(op, id)`.
- A folder identity is the directory's dev and inode at journal time, plus the `movedir` chain.
- Copy rows are never steps of the source file's chain.
- Each step must have `src == expected place`, or the chain stops with "cannot be found".

### I4. Superseding is under-specified and collides with existing History code
**Where:** plan §2 C2, §5.5; P4 §C.

**What is wrong:**
- **Which rows get superseded is too broad.** "Every later done row of its uid" would include `match`, `lock` and `setting` rows, compress rows (B1) and restore rows.
- **The restored change's own row is not covered.** Nothing says what happens to it for that file (today's revert sets it to `undoing`, then `undone`).
- **Existing code doesn't know `superseded`.**
  - `mark_reverted` (`history.py:427-437`) and `counts_of` (`:150`) don't know the status. A newer change whose rows are all superseded gets `reverted_at` set and loses its counts.
  - `REVERTIBLE_KINDS` (`history.py:39`) lacks `restore`, `rename`, `remove` and `import`.
  - `KINDS` (`:35`) lacks `rename`, `remove` and `import`, and `Change()` asserts on it (`:194`).
- **The window list contradicts itself.** Plan §2 C2 includes `restore`; §5.5 and P4 §C leave it out. Yet "a restore of a restore" and "reverting the restore" are required tests.

**Correction:**
- Supersede only file-place rows (`move`, `quarantine`, `restore`, `movedir` for that file, which needs a per-file marker), never compress rows.
- Set the restored change's own row to `undone` for that file.
- Teach `mark_reverted` and `counts_of` the new status.
- Add the new kinds to `KINDS` and `REVERTIBLE_KINDS` (restore included), and fix §5.5.

### I5. The preview-token semantics in the plan don't match the code
**Where:** plan §3.1 (`params`: "the preview token's id"), §3.8 sort row ("Resume re-checks each pending row (lock, token…)"), §6.7 ("preview_token stored in params, valid one day"), §6.9 (whole-import 409); prompt §9.2 (stale per file).

**What is wrong:**
- The token is a SHA-256 over the whole step list, recomputed at run time: `history.token_of` and `check_token` (`history.py:94-115`). It has no id and no storage, and it cannot be checked per row.
- The import plan says nothing about where the uploaded backup is kept between plan and apply, so "the run step built by the same code" (SPEC §17.1) cannot rebuild it.
- `rules`, `folder_map` and `choices` (and the restore's "pick a candidate" and "Confirm changed") are not inputs to `token_of`.

**Correction:**
- The token is checked once, when the job starts, against a plan rebuilt by the same code. After that, every item (including after Resume or a restart) re-checks its own facts at run time: identity at `src`, target free, lock.
- Keep the uploaded backup at `<data>/.mediamaster-tmp/import-<job>.mmbackup` until apply or one day.
- Make the rules, folder choices and candidate choices steps, or part of the token's input.
- Pick one staleness rule (whole-token 409, as the code does) and word the UI for it.

### I6. Temp files and the single deleter
**Where:** plan §3.4 and P2 §C (copy writes `<name>.mm-part`, "if the code writes directly today, change it"); §3.8 (compress_test "temporary samples removed", speech_model, dataset_refresh); §6.3 (export temp "removed when downloaded or after a day").

**What is wrong:**
- Copies already go to `.<name>.mm-partial` (`organize/apply.py:157-166`).
- `executor.discard_partial` refuses any other name (`executor.py:84-92`).
- `tests/test_single_deleter.py` allows exactly one unlink in the whole backend. The export, sample and download temp files have no removal path that is allowed.
- `shutil.copy2` has no 4 MiB point where a copy could pause.

**Correction:**
- Keep `.<name>.mm-partial`.
- Name each temp-file removal's executor entry point explicitly (extend `discard_partial`'s accepted patterns for the app's own temp directory; never add a second unlink).
- Either replace `copy2` with a chunked copy, or state that a copy pauses only between files.
- Journal the partial so that a restart can discard it.

### I7. Scan rebind contradicts how scan works
**Where:** plan §5.1; P3 §B.

**What is wrong:**
- The scan inserts and commits a row for the new path during the walk (`pipeline/scan.py:118,135`). It marks rows gone only afterwards, per watch rule (`:232`).
- `media_file.path` is unique (`models.py:92`).
- So "rebind instead of creating a row" means merging two rows, one of which may already carry parse or identify results.
- A file moved from another watch rule's folder is not marked gone in this scan, so it can never match.

**Correction:** specify the merge.
- After the walk, compare the rows created in this scan with the rows marked gone (across all rules).
- On proof (B3), move path, dev and inode onto the old row G (which keeps its uid, match, lock and history), then delete the new row N's database row. N has no journal rows, and no file is touched.
- Test: a file moved between two watched folders.

### I8. Sidecars have no defined identity, so restore and import move them twice
**Where:** plan §5.2, §5.4 ("sidecars follow by the same rules as today"), §6.2 (sidecars are separate backup records).

**What is wrong:**
- Sidecar journal rows carry the video's `media_file_id` (`apply.py:379`).
- The plan never says whose uid a sidecar row carries.
- An import moves the video's record, which drags its sidecars along by stem (§5.4). It then processes each sidecar's own record, which is no longer where it was expected. The result is refusals, or the wrong final names.

**Correction:**
- Sidecars are `media_file` rows and carry their own uid, plus a parent uid.
- A restore moves exactly the sidecars the change recorded, found by their own chains (not re-derived by stem).
- An import plans sidecar records only as followers of their video's move, taking their target names from their own records.

### I9. Rules import and the New files folder rely on structures that don't exist
**Where:** plan §4, §6.2, §6.8, §7; P4 §J.

**What is wrong:**
- **There is no `routing_rule` table.** Routing rules are the JSON setting `routing_rules` (`organize/routing.py:34,44`). `routing.save` creates `library_root` rows for destinations (`routing.py:135-143`), so putting rules back can add folders, which breaks "the import never adds… a library folder".
- **New files is a `WatchRule`, not a `library_root`** (`api/organize_routes.py:100`, `organize/views.py:130`). The `size_total` key "library_root id, New files included" and `GET /libraries`' `new: [{id, …}]` have nothing behind them.

**Correction:**
- The import writes `routing_rules` through a function that refuses destinations which are not configured roots.
- Define the size key and the list entries for New files (for example `folder:wr<id>`), or add New files rows to `library_root` in 0013, with a backfill.

### I10. API changes with no compatibility path between Parts 2 and 5
**Where:** plan §3.9, §7; P2 §C, P3 §D.

**What is wrong:**
- **`GET`/`PUT /libraries` change shape** with nothing kept for old callers. They are used by:
  - test helpers: `organize_util.py:71`, `dup_util.py:26`, `compress_util.py:327`;
  - tests: `test_phase6`, `test_phase7`, `test_executor` and others;
  - tools: `check_phase3.sh:175`, `check_phase6.sh:178`, `check_phase8.sh:151,227`, `measure.sh`, `check_phase9_live.py`, `docker/smoke.py`.
- **The current frontend breaks when endpoints answer 202.** It reads `{applied, failed}` (`Browse.tsx:200`) and `{groups}` (`DuplicatesBar.tsx:23`) from responses that become 202 `{job}` in Part 2. Parts 2 to 4 must keep checks 6, 8 and 9 green, and those drive this frontend.
- **`?wait=true` can hang.** On `/compress/jobs` it waits forever on the preview, disk_full and run-window self-pauses.
- **Two different `wait` shapes already exist** (`organize_routes.py:213`, `pipeline_routes.py:249`).

**Correction:**
- Part 2 changes the old frontend's calls to `?wait=true`, or keeps synchronous answers by default until Part 5 switches.
- `/libraries` keeps its old fields alongside the new lists until Part 6 updates the callers listed above.
- `wait` returns when the job reaches any terminal or paused state.
- Keep each existing `wait` shape.

### I11. Things a later part needs that no part builds
These come from the consistency pass; I checked each one in the prompts.
- **`/items/*` routes.** `POST /items/scan`, `/items/sort`, `/items/duplicates` and `/items/restore` are in plan §8.5, but P3 §E does not build them. P5 §E and P6 item 5 use them.
- **Restore route.** No route exposes P4's `plan_restore`, and no request fields exist for picking a candidate, confirming a changed file or "Restore as renamed".
- **`GET /history` filters.** No part adds `file` and `folder` filters, "Now at …" or a change-level Superseded marker to `GET /history`. Today it takes only `kind, revertible, q, limit, offset` (`api/history_routes.py:23`), and P5 §H depends on all of these.
- **Paging the import's outcomes.** `job_item.state` has 7 values (`pending` … `stopped`), not the 12 import outcomes. Add `job_item.outcome` in 0012, and use `?outcome=` on the items route.
- **Selection summary.** No part builds a server summary of a whole-view selection (total size, counts by status, number locked). The pane needs it, and P6 asserts it after Ctrl+A.
- **`GET /sizes`.** P5 cites it, but the plan puts sizes only inside `GET /activity`.
- **`is_locked` stub.** P2's stub (no module, returns bool) and P3's `filemgr/locks.py` (returns `LockInfo | None`) disagree. Put the stub in `filemgr/locks.py`, returning `None`.
- **URL parameter clash.** The `compress=` parameter means both the view (P5 §A) and the state filter (P3 §I). Use `kind=image|video` for the view.

### I12. The menu leaves out required items
**Where:** plan §9.4 and the UI_SPEC v4 draft; prompt §8.5 and §10.

**What is wrong:**
- The folder menu has no Rename (F2, folder rename, prompt §8.5) and no Delete (prompt §10: "Delete: files, a folder").
- No menu has "Remove the approved duplicates" (prompt §7.3).
- The Compress submenu has no "Restore original" (prompt §8.5).
- "A library folder: '…change it in Settings' for Remove" puts a Remove item in the menu that the prompt doesn't have. That reason text belongs on Rename and Delete of a library folder.

**Correction:** add these items, and order them as prompt §8.5 lists them.

### I13. The check script cannot meet 180 s
**Where:** plan §11; `tools/check_phase10.sh`; P2 to P4 and P6 check items.

**What is wrong:**
- One pytest start takes about 5 s here on 2 CPUs. P2 runs about 12 pytest calls, plus ffmpeg fixtures for 27 kinds and pause-timing waits. P4 runs about 17 calls, plus Part 2 and 3 files and the 5,000-file fixture.
- P6 runs `ui_acceptance` (its own timeout is 240 s, `check_phase6.sh:194`), `ui_history` (270 s, `check_phase8.sh:295`), `ui_compress` and `ui_files` in one part.
- The PC runs ffmpeg 4.4 and has about 4 GB of RAM (session-notes, Build environment). That makes it slower than this cloud box.
- P2 names its check items by `-k` substrings but tells the run that "test names are yours". A `-k` that matches nothing exits with code 5, which shows as FAIL.

**Correction:**
- One pytest call per part, with the items read from `--junitxml`.
- Split Part 6 into sub-arguments (`6a` ui_files, `6b` the updated earlier checklists, each under 180 s). Earlier checks keep running from their own scripts.
- Make the `-k` substrings required test names.

### I14. Smaller safety gaps in the per-kind table
- **Job retention drops paused work.** `maintenance.prune` deletes every job whose status isn't `running` and that is older than 14 days (`maintenance.py:47-48`). That includes `paused`, `queued`, `pausing` and `stopping`, so a writer job left paused at a restart disappears silently. Keep everything that hasn't finished.
- **Clearing is listed twice with different rules.** `quarantine_clear` covers nightly cleanup and is pausable, while `maintenance` (which also clears due quarantine) is "not pausable". `POST /compress/purge` must keep `replacement_problem`'s re-check at run time for each file (`compress/swap.py:765`, `recheck=`), not "rows fixed at start". State this in P2.
- **The restart rule for the compress queue is wrong.** "Comes back paused (as now)" is true only in preview mode (`compress/service.py:207-212`). Either make "paused at restart in every mode" a recorded change, or describe the code as it is.
- **Sizes are updated at the wrong moment.** "Update sizes in the same transaction as the journal row" (plan §4, P2 §D): `Change.journal` commits before the move (`history.py:209-220`). Update sizes in the transaction that marks the row `done`, and when recovery settles a row. Otherwise a failed move shifts the totals until the next scan, and the byte-exact test fails.

### I15. Rename edge cases the plan makes impossible
**Where:** plan §8.2; P3 §F.

**What is wrong:**
- `a.mkv → A.mkv` is refused by the plan's own case-insensitive clash rule, because the file matches itself.
- `rename_noreplace` with the same source and target gives EEXIST.
- Without renameat2, the fallback uses `os.link`, which cannot link a directory, so a folder rename fails with `NO_SAFE_MOVE`. The helper agent ran this experiment; I did not repeat it.

**Correction:**
- Leave the item itself out of the clash check.
- Do a case-only rename as two journaled `rename_noreplace` steps through a hidden temporary name.
- Make a folder rename require renameat2, and refuse in words otherwise.

### I16. A cross-filesystem test that cannot pass
**Where:** P4 tests ("Moved to another filesystem (new inode): found by size plus fingerprint… restored"), from prompt §10.

**What is wrong:** `rename_noreplace` raises EXDEV and `_do` refuses with `CROSS_DRIVE` (`organize/apply.py:135`). `tmp_path` is a single filesystem anyway.

**Correction:**
- Write the test as "copied and the old file removed outside the app, so the inode is new on the same filesystem: found by size plus fingerprint".
- Add a §5.8 row: "The file is now on another drive than its earlier place, so it can't be moved back safely."
- List the change in session-notes as a deviation from prompt §10.

---

## Minor

- **Op and kind names.**
  - Op `swap` → `swap_in` throughout (see B1).
  - P2 registers `copy-sort` and `probe`. The first is hyphenated and neither is in §3.1's kind list. Use `sort` for copies and add `probe`.
  - P2 registers kinds that P3 and P4 then add again.
- **Category name:** `movies` in plan §6.2; the code uses `movie`.
- **The plan's description of the code:**
  - `plan_revert` and `revert_ops` are in `organize/apply.py`, not `history.py`.
  - The tidy planner is in `organize/plan.py`.
  - `/nfo/run` and `/speech/*` are in `extras_routes.py`; `/quarantine/cleanup` is in `history_routes.py`.
  - The status list leaves out `undoing`, `refused`, `rolled_back`, `purged` and `kept`.
  - `hash` can be a whole-file hash on rows backfilled from the deletion audit (`executor.py:502-505`), so "read `hash` as `fingerprint`" needs the `full_hash_ok` path.
- **Not self-contained.**
  - P3 §J says "Templates in plan §8.8", but those templates are only in prompt §8.3 (lines 346-349).
  - P3 §H says "Refusals … of plan §8.4 and prompt §8.7"; plan §8.4 only points back to the prompt.
  - P6 cites prompt §13 but doesn't list it under Read first.
  - P2 doesn't restate the `GET /activity` shape or the `sizes` payload.
  - Per the 18:30Z model rule these prompts will be run by Haiku 5.5, not Opus, so every shape should be inline.
- **Plan bookkeeping.** Plan §11 says "four prompts"; there are five. `tests/test_p10_identity.py`, which P3 creates, is missing from §10.2 and §11.
- **Activity bar keys.** Alt+J, Alt+P and Alt+S (plan §9.3): the prompt asks for "one documented shortcut", and Alt+letter keys open browser menus on Linux and Windows. Use one shortcut that focuses the bar.
- **Revert of an import's `setting` rows** writes back the old value even if the user has changed the setting since. Revert a row only while the current value equals the row's `dst`; otherwise refuse that row.
- **Backup with more places than copies.** Two backup records with one identity, and one copy on disk: which place it goes to is unspecified. Make it "user picks".
- **Prompt file name.** `with_newer` "accepted and ignored" is fine. The Part 5 prompt's file name (`phase10-ui-part5.md`) isn't one of the names prompt §5 lists; harmless.
- **Bundle-size script.** First-load JS is about 104 KB gzipped today (session-notes, Phase 9), well inside 300 KB, and `check_phase9.sh` item 20 already measures it. Part 5's new `tools/bundle_size.cjs` repeats that: reuse the Phase 9 measurement.

## Checked and sound (one line each)

- `rename_noreplace` never overwrites (renameat2 NOREPLACE, else link plus `drop_old_name`; EXDEV raised). The plan doesn't change it.
- Migration numbers 0012, 0013 and 0014 follow 0011, with no collision. `test_compress_quality.py:145` downgrades to 0010, so new downgrades get exercised.
- `journal_op.op` String(10) and `change_set.kind` String(12): every new word fits. Widening `job.kind` to 24 is needed (`duplicates_remove`).
- Event names, the 100-event queue that drops silently, and `seq`/`epoch`/`resync` are described correctly.
- §2's settled decisions are kept: History is its own tab, the actions are in the menu only (C5), the bar has only Pause, Resume and Stop, the sub-header shows the sizes, and "backup" means the organization backup. C2 to C9 are recorded as defaults waiting for Jalon.
- Delete goes to quarantine through `rename_noreplace`, works with "Deletions allowed" off as prompt §8.5 orders, and is purged only by the single deleter.
- Backup validation (gzip JSONL, trailer hash, limits, every target rebuilt from a root plus a checked `rel`) meets prompt §9.2.
- Phase 9 compares the source signature before the swap (`service.py:783`), so a file replaced mid-encode is caught, apart from the gap in B2.

## Not checked

- I didn't read the UI_SPEC v4 diff line by line against prompt §7 (I spot-checked the menu and bar items through plan §9).
- P5 and P6 only in the consistency pass. Their test feasibility in Playwright was not checked.
- Phase 9's ffmpeg launch flags (process group, PDEATHSIG) and the image queue's pause.
- Speech worker and dataset refresh conversion details.
- The footprint test's feasibility (RSS back to idle within 2 s).
- Full `SPEC.md`.
- I didn't run any part of the existing test suite or check scripts. Timing figures come from a single pytest start (about 5 s) and from the scripts' own timeouts.
- The 50,000-file costs.
