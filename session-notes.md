# session-notes.md — mediaMaster build

Read this first in every session. Update it before you stop.

## State

- Phase 3 is built (cloud, Claude Code). `tools/check_phase3.sh` in the cloud (2 CPUs): SUMMARY: 16 passed, 0 failed, 0 skipped in 36 s (accuracy: movies 505 cases, precision 100%, auto-match 99.8%; TV 316 cases, precision 100%, auto-match 100%). `check_phase0.sh` 17 passed, 1 deferred; `check_phase1.sh` 4 passed; `check_phase2.sh` 18 passed, 1 skipped (rest-of-suite step 26 s of its 60 s limit). Full pytest 270 passed, 3 skipped in about 40 s. Identify is proven only against the synthetic metadata world (`tests/fakeworld.py`), never against live TMDB / TVmaze.
- Next: Phase 4 (mapping datasets, local-dataset provider, title index, anime classification, numbering schemes, AniList + AniDB + Jikan + TVDB). Read SPEC 4.3, 5.3 – 5.5, 5.7, 4.8, 4.9, 6.2. Anime files currently stay Waiting with the reason "Anime is identified by a later version" (`organize/pipeline.py` `ANIME_WAIT`); Phase 4 replaces that branch. `naming.ANIME_SEASONS` / `ANIME_ENTRIES` and the `anime_layout` setting already exist.
- Phase 2 is built. The first native run on Jalon's PC failed: `test_budget.py` was flaky (rule 8 coalescing, rule 2 interactive lane) and one check run stalled past 180 s. Fixed in "phase 2: fix scheduler races found on the PC" (see Decisions). After the fix, 30 runs pinned to one CPU and 30 runs beside a 2-process CPU hog (each under `timeout -s INT 60`) had 0 failures and 0 hangs; before it, 9/30 and 11/30 failed (0 hangs reproduced in the cloud). (A first after-fix hog loop hung once in `flush()`; that second bug is fixed too and both loops were re-run from scratch: 30/30 and 30/30.) `tools/check_phase2.sh` now gives every step its own time limit; in the cloud (2 CPUs) it gives SUMMARY: 18 passed, 0 failed, 1 skipped in 49 s. `check_phase0.sh` 17 passed, 1 deferred; `check_phase1.sh` 4 passed. `tools/check_phase0.sh` (17 passed, 1 deferred) and `tools/check_phase1.sh` (4 passed) still pass there. All TMDB / TVmaze / Kitsu fixtures are hand-written and **synthetic, not live-verified** (hosts unreachable; no TMDB key).
- Next: Phase 3 (folder picker, identify, review queue, templates, plan / apply / journal / undo, tidy in place for movies and TV; rebuild the Phase 0 shell into the Browse and Settings screens; thumbnails, stills, playback). Read SPEC 4.4 – 4.9, 6, 11.2 and UI_SPEC.md. Identify must call providers only through `mediamaster.sources` (scheduler); use `registry.build_provider`.
- Phase 1 is built; `tools/check_phase1.sh` passes (148 golden cases).
- Phase 0 is built and its native check passes (`tools/check_phase0.sh`).
- Phase 1 was built by Claude Code (`claude -p`) in the cloud workspace and re-checked natively on Jalon's PC, the same way as Phase 0.
- Phase 2 (with the SPEC v0.5 edit first) was built the same way. The first PC check found flaky budget tests (scheduler races plus a rare `flush()` spin), and a second Claude Code pass fixed them in `28eab60`.
- `UI_SPEC.md` (UI spec v1, written 2026-11-28) and `design/Main.dc.html`, `design/Settings.dc.html` are committed. UI_SPEC.md is the UI source of truth and replaces SPEC §11 (only the §11.2 state mapping stays in SPEC). Its section 7 was applied to SPEC.md as v0.5 in commit "spec v0.5: apply UI_SPEC.md", before Phase 2.
- In this folder: `SPEC.md` (v0.5, source of truth), `UI_SPEC.md` (UI source of truth), `design/`, `CLAUDE_CODE_PROMPT.md`, `RUN_NEXT_PHASE.md`, this file, and the Phase 0 – 1 code below.
- Run the checks: `tools/check_phase2.sh` (needs uv, Node 22, npm; offline, about 60 s; `MEDIAMASTER_LIVE=1` adds the live smoke tests), `tools/check_phase0.sh` (needs uv, Node 22, npm, curl; builds from scratch, temp config dir, prints PASS/FAIL per item) and `tools/check_phase1.sh` (needs uv; ffmpeg/ffprobe optional; about 15 s).
- Fixtures: `python3 tools/make_fixtures.py OUT_DIR [--no-video] [--scale]` (stdlib only). OUT_DIR must be missing, empty, or made by the tool before; inside the repo only `testdata/` (gitignored) is allowed.
- Dev server: `uv sync && MEDIAMASTER_CONFIG_DIR=./devconfig .venv/bin/mediamaster` (port 8642) and `cd frontend && npm run dev` (Vite proxies /api to 8642).

### Files created in Phase 0

- `pyproject.toml`, `uv.lock` — Python 3.12 project; console script `mediamaster`.
- `backend/mediamaster/` — `app.py` (factory, security headers, SPA serving, logging 10 MB × 5), `config.py` (env prefix `MEDIAMASTER_`), `db.py` (SQLite WAL, migrations at startup), `models.py` (setting, user, session), `auth.py` (cookie / X-Api-Key, login throttle), `security.py` (argon2id, tokens), `settings_store.py`, `events.py` (SSE bus), `api/routes.py`, `migrations/` (Alembic, `0001_initial` seeds `dry_run=true`).
- `backend/docker-entrypoint.sh` — PUID/PGID/UMASK, drops to non-root with `setpriv`.
- `frontend/` — React 19 + Vite 7 + TS, TanStack Query, React Router; login, 4-step wizard, five destinations, Settings subsections, status words, progress header, preview banner, SSE hook.
- `tests/` — pytest (`conftest.py`, `test_phase0.py`, 16 tests).
- `tools/check_phase0.sh` — Phase 0 check.
- `Dockerfile`, `.dockerignore`, `docker-compose.yml` (dev: ./testdata → /data, ./devconfig → /config), `unraid/mediamaster.xml`.
- `docs/dependencies.md`, `.gitignore`, `.env.example`.

### Files created or changed in Phase 1

- `backend/mediamaster/pipeline/` — `media_types.py` (extension tables, extras detector), `parse.py` (anime pre-parser, provider-ID extraction, guessit on file + up to two folders, merge, `ParsedName`), `classify.py` (§4.3 rules, anime score), `discover.py` (scandir generator, release units, disc folders, stability), `scan.py` (batched persistence, do-work-once key, gone marking).
- `backend/mediamaster/watcher.py` — per-rule rescan timers (asyncio sleep, no polling), manual and background scans, SSE `scan` events.
- `backend/mediamaster/api/pipeline_routes.py` — watch-rule CRUD + scan, `GET /files`, `GET /files/{id}`.
- `backend/mediamaster/models.py`, `migrations/versions/0002_discovery.py` — `watch_rule`, `media_file`, `parsed_name`.
- `backend/mediamaster/config.py` — `MEDIAMASTER_BROWSE_ROOTS`, `MEDIAMASTER_WATCH_ENABLED`, `MEDIAMASTER_ANIME_THRESHOLD`. `app.py` — starts and stops the watch service; mounts the new router before the /api 404 catch-all.
- `tools/make_fixtures.py`, `tools/check_phase1.sh`.
- `tests/golden/parse_{movies,tv,anime,junk}.yaml` (148 cases), `tests/test_golden_parse.py`, `test_discovery.py`, `test_scan.py`, `test_watch_rules_api.py`, `test_make_fixtures.py`; `conftest.py` (watch timers off, browse root = tmp_path, session-scoped fixture tree in a pytest temp dir).
- `pyproject.toml` / `uv.lock` (guessit; dev: pyyaml), `docs/dependencies.md`.

### Files created or changed in Phase 2

- `backend/mediamaster/sources/` — `base.py` (Provider protocol, Candidate / Details / EpisodeRef, plain-words errors), `catalogue.py` (§5.3 table: rates as (requests, seconds) windows, concurrency, daily caps, credentials, attribution, first-run order, AniDB defaults), `scheduler.py` (the one HTTP wrapper; the only module that imports httpx), `secrets.py` (Fernet key file `/config/secret.key`, log redaction filter), `config_store.py` (order / switches in the `setting` table, credentials encrypted in `source_credential`, AniDB host / port / client / clientver in setting `sources.anidb`), `tmdb.py`, `tvmaze.py`, `kitsu.py`, `registry.py` (build provider, Test action), `__init__.py` (process-wide scheduler).
- `backend/mediamaster/api/source_routes.py`; `app.py` (starts / closes the scheduler, redaction filter on the log handler, mounts the router); `config.py` (`TMDB_API_KEY` / `MEDIAMASTER_TMDB_API_KEY`, base URLs); `models.py` + `migrations/versions/0003_sources.py` (`provider_cache`, `source_state`, `source_credential`).
- `frontend/src/components/SourcesCards.tsx` (lazy chunk; Settings › Sources and wizard step 3), `lib/api.ts`, `pages/Settings.tsx`, `pages/Setup.tsx`, `styles.css` (`.mm-*` classes with UI_SPEC §6 tokens scoped to the cards).
- `tests/fixtures/{tmdb,tvmaze,kitsu}/*.json` (17 envelopes + README), `tests/sources_util.py` (FakeClock, replay), `test_provider_{tmdb,tvmaze,kitsu}.py`, `test_budget.py` (one `test_rule<N>_` group per §5.7 rule), `test_sources_api.py`, `test_live_sources.py` (opt-in).
- `tools/check_phase2.sh`, `docs/providers.md`, `docs/dependencies.md`, `pyproject.toml` / `uv.lock` (httpx and cryptography runtime; respx dev).

### Files created or changed in Phase 3

- `backend/mediamaster/organize/` — `normalize.py` (title folding, token-set similarity on difflib), `naming.py` (tokens, `<…>` optional parts, presets plain/plex/jellyfin/emby/kodi, fixed nesting, Specials, sanitization), `identify.py` (Identifier: explicit IDs, search, scoring, title variants, remakes, regional tags, gates, second opinion, episode placement incl. absolute / air date / title-only, group consensus), `pipeline.py` (grouping, memo + match rules, persistence, link rows), `plan.py` (destination, collisions, duplicates, sidecars), `apply.py` (journaled apply, never overwrite, cross-fs move, hardlink fallback, empty-folder removal, undo per file / batch), `libraries.py` (roots, folder browser, validation, internal library watch rules), `views.py` (summary, status views, groups, folder view, row text), `processor.py` (event-driven identify → plan → auto-apply when preview is off).
- `backend/mediamaster/media.py` (ffprobe summary, poster / stills via ffmpeg, LRU cache 300 MB under /config/thumbs, playable check), `api/organize_routes.py`, `migrations/versions/0004_organize.py`; `models.py` (library_root, identity, episode_ref, series_group, match, review_item, match_rule, plan, journal_op, job; media_file.group_id / media_info / probe_key / duplicate_of; watch_rule.library_id); `api/routes.py` (real summary, settings hardlink_fallback / anime_layout); `api/pipeline_routes.py` (GET /files/{id} moved; library rules hidden from /watch-rules); `watcher.py` (`on_scanned` hook); `app.py`; `settings_store.py`; `pipeline/parse.py` (`alt_title`); `sources/base.py` (`countries`), `sources/tmdb.py` (`find`, origin_country).
- Frontend: `pages/Browse.tsx`, `components/{PreviewPane,VirtualList,Brand,FoldersCard,SettingsCards}.tsx`, `lib/{saveRegistry,format}.ts`; rewritten `App.tsx`, `pages/Settings.tsx`, `Status.tsx`, `events.ts`, `api.ts`, `styles.css` (UI_SPEC §6 tokens); `Setup.tsx` step 2 uses the Folders card; `SourcesCards.tsx` joins the page Save. Removed Home, Sorted, Duplicates, Activity, Layout, ProgressHeader, PreviewBanner.
- Tests: `tests/fakeworld.py`, `tests/organize_util.py`, `tests/corpus/{build_corpus.py,catalogue.json,movies,tv,junk.yaml}` (781 cases), `tests/e2e/fixture_tree.yaml`, `tests/messy/expected.yaml`, `test_accuracy.py`, `test_organize_e2e.py`, `test_naming_media.py`; `test_phase0.py` (summary / settings now have more fields). `tools/make_fixtures.py --messy`, `tools/check_phase3.sh`. `Dockerfile` ships ffmpeg + ffprobe. `docs/providers.md`, `docs/dependencies.md`.

Phase 3 API: `GET /fs/browse` · `GET/PUT /libraries` (Folders card), `PATCH/DELETE /libraries/{id}`, `POST /libraries/{id}/scan` · `GET/PUT /templates`, `POST /templates/preview` · `GET /browse/groups|files|folder` · `GET /files/{id}` (match, plan, facts, group, candidates; probes on demand), `/files/{id}/thumb`, `/frames/{0-3}`, `/stream` (Range), `POST /files/{id}/reprocess|undo|search|choose` · `POST /organize/run[?wait=true]` · `GET /plans`, `POST /plans/apply` · `GET /journal`, `POST /journal/{id}/undo[?whole_batch=true]` · `GET /titles`, `/titles/{id}` · `GET /review`, `POST /review/{id}/choose|search|skip` · `GET/PATCH/DELETE /match-rules` · `GET /about`. SSE event `files`.

### API so far (all under /api/v1)

`GET health` · `GET/POST setup` · `POST auth/login` · `POST auth/logout` · `GET auth/me` · `POST auth/api-key` (rotate) · `GET/PATCH settings` (`dry_run`) · `GET summary` (stub, zeros) · `GET events` (SSE; heartbeat every 15 s, `MEDIAMASTER_SSE_HEARTBEAT_SECONDS`).

Phase 2: `GET sources` (three ordered lists with role and note, key rows without values, credits) · `PUT sources/{category}` (order + enabled) · `PUT sources/{id}/credentials` (empty value clears; never echoed) · `POST sources/{id}/test` (through the scheduler, interactive lane, never waits out a pause; returns `{ok, result, message}` with result `ok`, `no_key`, `bad_key`, `not_reachable`, `paused`, `daily_cap`, `not_built`) · `GET sources/budget` (per source: rate, ceiling, calls in window, cache hit rate, daily cap use, paused / degraded until). SSE event `sources`.

Phase 1: `GET/POST watch-rules` · `GET/PATCH/DELETE watch-rules/{id}` · `POST watch-rules/{id}/scan` (202; `?wait=true` runs to completion and returns counts; 409 while scanning) · `GET files` (filters state, category, role [default video], watch_rule_id, include_gone; sort; limit ≤ 500, offset) · `GET files/{id}` (with parsed name). SSE event `scan` (started / finished with counts / failed).

## Build environment (overrides the prompts where they differ)

- The build runs in the Linux workspace on Jalon's Windows PC. The project folder `D:\mediaMaster` is mounted in the device shell at `$HOME/mnt/mediaMaster`.
- Checked on 2026-11-28: `uv` (installs Python 3.12 with `uv python install 3.12`), Node 22, npm, git, ffprobe and ffmpeg 4.4 are present. PyPI, the npm registry and GitHub are reachable. 2 CPUs, about 4 GB RAM.
- **No Docker in this shell.** Write the Dockerfile, compose file and Unraid template, but never state that they were built or run. Keep the line "Docker image: unverified" in the Phase log until Jalon builds it.
- Phase checks that say `docker compose up` or "inside the dev container" run natively here instead: start the app with uvicorn, call it with curl, run pytest directly. Image-size checks from SPEC §3.1 are deferred; RAM checks run natively.
- **Work in scratch, mirror to the project folder.** `$HOME` outside `mnt/` is a normal Linux filesystem but is wiped when the session ends. At the start of a run copy the project folder to `$HOME/work/mediamaster` and work there (git, virtualenv, node_modules, builds). Before stopping, and after each passing check, mirror back to the project folder with `rsync -a --inplace`, excluding `.venv`, `node_modules`, caches and test scratch.
- **Deleting in the project folder needs approval.** Call the delete-permission tool for `D:\mediaMaster` once at the start. If it is granted, mirror with `--delete`. If nobody answers, mirror without `--delete` and list the stale files under Open questions; do not wait on it.
- Tests and fixtures live on the Linux filesystem (pytest `tmp_path` or `$HOME/scratch`), never in the mounted folder, so hard links, symlinks and inodes behave as on Linux.
- A shell call is capped at 180 seconds. Run long installs, builds and test suites in the background writing to a log file, then poll the log with `tail -n 40`.
- If a metadata source's host is not reachable from the shell, read its documentation with web fetch, build the client against the documented shapes, and mark its fixtures "synthetic, not live-verified".
- No TMDB key has been provided. Look for `.env` in the project folder; if `TMDB_API_KEY` is missing, treat TMDB as "not live-verified".
- Do not push to GitHub. Commit locally only.
- Checked on 2026-11-28: background processes started in the device shell (`nohup`, `setsid`) are killed when the shell call ends, so polling a background log does not work here. Run long steps in the foreground, split into calls under 180 seconds. With warm caches `uv python install 3.12`, `uv sync --frozen` and `npm ci` each take seconds, and `tools/check_phase0.sh` takes about 20 seconds.
- **Every phase is built by Claude Code** (Jalon asked for this on 2026-11-28; the scheduled task's prompt says the same). The `claude` CLI in the device shell is disabled ("claude is not enabled in this environment"). So Claude Code (`claude -p`, 2.1.332 on 2026-11-28) runs in the cloud session workspace on a copy of this folder. Phases 0 and 1 were built this way:
  1. In the device shell, tar this folder (including `.git`, excluding `.transfer`) into `D:\mediaMaster\.transfer\`. Stage the tarball into the cloud workspace, extract it, and `chown -R` it to the cloud user so git accepts it.
  2. From that copy, run `claude -p "<environment note>\n\n<phase prompt>" --permission-mode acceptEdits --allowedTools Bash Read Edit Write Glob Grep TodoWrite --output-format stream-json --verbose` in the background, logging to the session scratchpad. Poll the log every few minutes until the result line appears. The flags apply to that one run only. Never use `--dangerously-skip-permissions` and never edit saved settings.
  3. The environment note says:
     - Claude Code is running headless in a cloud copy of D:\mediaMaster. The orchestrator moves the work back and re-runs the check natively on Jalon's PC (uv 0.13, Python 3.12 via uv, Node 22, ffmpeg and ffprobe 4.4, no Docker).
     - Ignore the `$HOME/mnt`, rsync and delete-permission lines in this section.
     - Put the check in `tools/check_phaseN.sh`: self-contained, one PASS/FAIL line per item, and a final `SUMMARY:` line. Earlier checks must keep passing.
     - Leave the Phase log rows alone. Commit locally and never push. Keep the final message under 200 words.
  4. Tar the copy (excluding `.venv`, `node_modules`, `frontend/dist` and caches) and write it to `D:\mediaMaster\.transfer\` with the commit-files tool. Extract it into `$HOME/work/mediamaster` in the device shell. Run `uv sync --frozen` and `npm ci`, then every `tools/check_phase*.sh`, all in the foreground.
  5. Jalon adds files during runs (UI_SPEC.md and `design/` arrived mid-run on 2026-11-28). Mirror back to this folder without `--delete`, and remove only files the phase itself removed. Delete `.transfer/` afterwards.
- The repo lives on the Windows-mounted D: drive, which marks every file executable, so `core.fileMode` is false in `.git/config`.

## Decisions so far

- New app: FastAPI + React, one image, clean-room (no code from CineSync or MediaMarshal).
- Name: mediaMaster; identifiers `mediamaster`.
- Duplicates: review, then delete. Preview (dry-run) is on by default.
- Folders: the user picks Movies, TV and Anime folders. Layout is Series → Season. Tidy in place moves misplaced media.
- Anime: local dataset first, then Kitsu, then TMDB. Anime is laid out with seasons through the offline mapping.
- 2026-11-28: SPEC.md is now v0.5. UI_SPEC.md (with `design/`) is the UI source of truth and replaces SPEC §11 except the §11.2 state mapping. Image target 400 MB with ffmpeg + ffprobe; `/config` 800 MB incl. 300 MB thumbnail cache; staging folder is "New files"; Phase 2 builds the Sources and API keys cards, Phase 3 rebuilds the shell into Browse + Settings.
- Phases run back to back, one run per phase. Phase 7 is optional and is skipped unless Jalon asks for it.
- Phase 0: DB access is synchronous SQLAlchemy 2.x called from FastAPI's threadpool (plain `def` endpoints); no aiosqlite. The event loop stays free; SQLite has no real async driver anyway.
- Phase 0: migrations run automatically at startup (programmatic Alembic, no alembic.ini). Pragmas: WAL, synchronous=NORMAL, foreign_keys, busy_timeout 5 s.
- Phase 0: session cookie `mm_session` (HttpOnly, SameSite=Lax, 30 days, Secure via `MEDIAMASTER_COOKIE_SECURE=true`). Only sha256 of the token is stored; logout deletes the row.
- Phase 0: the API key is shown once (setup response, rotate endpoint); only its sha256 is stored.
- Phase 0: failed logins are limited to 5 per client per 5 minutes (429 + Retry-After), in memory.
- Phase 0: SSE uses a plain StreamingResponse and an in-process bus with bounded queues (no sse-starlette). The SSE auth check releases its DB connection before streaming.
- Phase 0: the preview banner is shown unless the server says `dry_run` is false (fail safe). Settings › Advanced holds the toggle; every other Settings section is empty.
- Phase 0: the container starts as root only to apply PUID/PGID, chowns `/config` (never `/data`), then drops privileges with `setpriv`; it refuses PUID=0.
- Phase 1: parsing is pure (no I/O). guessit is imported lazily (idle RSS unchanged, about 80 MB). The anime pre-parser runs on every name; when a leading `[Group]` or a CRC32 tag is present, the `Title - 12` dash split overrides guessit's title and episode (guessit breaks on titles with numbers, e.g. "Mob Psycho 100 II").
- Phase 1: `ParsedName` adds `air_date`, `version`, `country`, `external_ids`, `leading_group_tag`, `is_extra` and `guess_type` to the §4.2 field list. `absolute_episode` is set only when episode numbers exist with no season (from the name or a season folder) and no air date. Language hints are ISO 639-3 codes, subtitle languages prefixed `sub:`, plus `mul` and `dual-audio`.
- Phase 1: merge: the folder title (nearest non-generic of the two nearest folders) replaces the file title when the file title is missing, equal, a short lowercase scene abbreviation, or a substring of the folder title; the folder year fills a missing year; a `Season NN` folder fills a missing season; a `Specials` folder gives season 0.
- Phase 1: anime score weights: group tag 40, CRC32 35, absolute numbering without season 30, title-index hit 50 (Phase 4 hook, inactive); threshold 60 (`MEDIAMASTER_ANIME_THRESHOLD`). No single release-name signal reaches the threshold alone.
- Phase 1: discovery: hidden files are skipped (covers rsync temp files); symlinked directories are not followed. A folder (not the watch root) with exactly one main video is a folder release including attached subfolders (Sample, Subs, Extras …); otherwise each video is its own unit with the sidecars sharing its stem (`stem.` or `stem-`). Unclaimed files become `leftover` units (skipped, reason shown). Disc folders (`VIDEO_TS`, `BDMV`, `HVDVD_TS`) and disc images (`.iso` …) are skipped with a reason.
- Phase 1: ignore patterns: a plain word matches only in release-name positions (end of stem, `word-` at the start, after ` - `, or a whole folder name), so "Trailer Park Boys" and "Extra Ordinary" are not extras. Patterns with `*?[` are globs on the whole name.
- Phase 1: stability: a file is stable when max(mtime, ctime) is at least `stability_seconds` old. Writes bump mtime and renames / `cp -p` bump ctime, so this is "unchanged for N seconds" without stored observations. Unstable files stay `discovered` ("waiting for the file to finish copying") and the rule's next scan is brought forward to just after the window.
- Phase 1: persistence: only main videos are parsed and classified (`discovered → parsed → classified`, committed with their ~500-file batch; names the parser flags as extras go to `skipped`). Sidecars, extras and other files are rows with `role` and `parent_id`, state `discovered`, reason `attached`. Vanished files get `gone_at`; a scan never deletes rows or files. An unchanged file (same dev, inode, size, mtime) costs one stat and no DB write.
- Phase 1: watch-rule defaults: hint `auto`, recursive, action mode `hardlink` (keeps staging intact; nothing is applied before Phase 3), video extensions, ignore `sample, trailer, extras, featurettes`, min size 0, stability 60 s, rescan 60 min. Paths must be absolute, existing, inside the browse roots after resolving symlinks, and not nested in or containing another rule's folder. Deleting a rule removes only the rule row.

- Phase 2 fix (root cause of the PC failures): ordering depended on thread timing. `get_json` awaited a thread (`to_thread` for the queue's state load and the cache lookup) **before** it registered its coalescing slot and before it joined its lane. (a) Rule 8: two identical requests could both finish their cache lookups after the first one's in-flight entry was already gone, so both fetched. (b) Rule 2: an interactive request whose cache lookup thread was slow joined the queue after the dispatcher (on virtual or real time) had already granted the whole background backlog. Fix: everything up to the first `await` is synchronous: the in-flight slot is registered and a `_Ticket` (lane, arrival number) is pushed onto the lane heap at call time; the queue is created synchronously (one primary-key read per source per process). A ticket is "not ready" while its cache lookup runs, and the dispatcher never grants past a not-ready head (it waits on an `asyncio.Event`), so a request that arrived earlier or with higher priority can never be overtaken; a cache hit or error withdraws the ticket. The hang (reproduced in the cloud with a CPU hog, about once per 50 runs; a live stack dump showed it) was `Scheduler.flush()` spinning forever inside `close()`: it looped `while self._writes: await gather(...)` and relied on each writer task's done-callback to remove it from the set; a finished writer task stayed in the set, so `gather` returned at once, forever, at 100% CPU (which is also why SIGINT from `timeout` did not end the run). Now the writer task removes itself in its `finally`, and `flush()` drops finished tasks and `asyncio.wait`s only on unfinished ones, so it either returns or truly blocks. Also: all DB writes (cache rows, limiter state) go through one writer thread, removing SQLite write-lock contention; a granted slot whose caller is cancelled is released (it used to leak a semaphore permit, which could stall the queue forever); asyncio primitives are rebuilt if the event loop changes.
- Phase 2: the scheduler spaces request starts by the strictest window at the current rate (spacing = period / requests / factor, plus 1 µs), which guarantees no window is exceeded; no token-bucket bursts. One queue per source with a dispatcher task that exists only while requests wait (no idle loop), two lanes (interactive first), a semaphore for the concurrency cap (AniDB 1, others 2).
- Phase 2: on `429` the request that got it is not retried: the caller gets `SourcePaused`, the queue pauses for Retry-After (60 s when absent), the rate halves (floor 1/64), and recovers ×1.1 per clean minute after the pause. Background requests already waiting stay parked until the pause ends; interactive callers (Test) are told at once. Quota headers (`X-RateLimit-*` / `RateLimit-*`) pause without halving when ≤ 10% remains.
- Phase 2: circuit breaker: 5 consecutive failures (network error, 5xx, unexpected status) → the source is degraded for 10 minutes and calls fail fast with a plain-words reason.
- Phase 2: limiter state (`source_state`) is written by a per-source writer task, merged, never blocking the request; `last_request_at` at most once per second. After a restart a source that was used within its longest window waits out that window plus 1 s.
- Phase 2: cache key = sha256(source, URL, params without credentials). Cached: 200 bodies and 404 "not found" (24 h). TTLs from the response: search 7 d; TMDB / TVmaze / Kitsu details and episode lists 90 d when ended, 24 h otherwise. ETag / Last-Modified are stored and sent on refresh; 304 extends the entry. Cache cap 200 MB, oldest rows evicted every 200 writes (rows only, no files).
- Phase 2: credentials: Fernet with `/config/secret.key` (created 0600 on first use). API responses carry only "entered" / "from environment"; values are registered with the log redaction filter (also strips `api_key=`, `token=`, `Bearer …`). A key in Settings beats `TMDB_API_KEY` from the environment / `.env`.
- Phase 2: TMDB ext ids are `movie/<id>` and `tv/<id>`. Episodes: details (cached) for the season list, then seasons appended 20 per request: 1,000 episodes in 20 seasons = 3 calls including search, 4 with a specials season.
- Phase 2: UI: the Sources and API keys cards live on Settings › Sources (existing subnav kept for Phase 3 to rebuild) and in wizard step 3. One "Save changes" bar for both cards. Test checks the saved key; with unsaved typing it says "Save changes first; Test checks the saved key." AniDB host, port and client version sit in a "connection details" disclosure under the AniDB client name. The anime list also carries TVDB (off) because SPEC §5.3 lists TVDB for anime; the design drew it without. MyAnimeList's id is `jikan`.

- Phase 3: identify groups files by (category, normalized title, year, series folder; a `Season NN` / `Specials` parent counts as its parent). A decided group is reused by memo key (category, title, year) and by match rules (review answers) with no calls. Score = 60 × title similarity + year (20 exact, 15 ±1, 10 unknown, 0 otherwise) + 10 type + fit (movies: runtime ±10% 10, unknown 5; TV: share of claimed episodes that exist × 10); a regional tag that contradicts the candidate's country −25. Only the two best candidates get details / episode lists (calls); others are scored optimistically, which can only widen review, never auto-apply. A search with a year that finds nothing is retried once without the year.
- Phase 3: title variants: "Title - Subtitle" (guessit alternative title), "Title Part N" and "Title <country>" ("The Last of Us" parsed as country US) are used when a candidate is called exactly that; a title ending in "Part N" gets no `pt` suffix.
- Phase 3: two files on one movie (same part + edition) or one episode: the copy already at its destination (else first by path) is kept, the other is a second copy (state skipped, plan `duplicate`, UI "Duplicate") for Phase 5. An existing destination is never overwritten and makes the same pair.
- Phase 3: preview mode (dry run) stops auto-apply only. "Sort this file" / "Sort all N ready files" (`POST /plans/apply`) is the user saying so and works in preview. With preview off, the processor applies new plans after each scan. Undo puts a file back and holds its plan (`held`): it is not re-applied automatically.
- Phase 3: library roots with Organize in place get an internal watch rule (`library_id`, action move, rescan weekly, `/libraries/{id}/scan` on demand); hard-linked / copied library copies found by that scan become `role=link` rows so a file counts once.
- Phase 3: hard-link fallback default `fail` (safer; a copy uses disk space silently). Cross-filesystem move = copy to a hidden partial name, size check, `link` into place (cannot overwrite), unlink source.
- Phase 3: thumbnails come only from the endpoints on demand: one ffmpeg at a time, nice 10 + idle IO class (x86_64 only), poster 320 px at 10%, stills 480 px; cache evicted LRU every 50 writes. Fixture files (1 KB fake videos) show "No preview".
- Phase 3: Settings has one Save for Folders, Sources / API keys, Naming and Advanced (`lib/saveRegistry.ts`); Rules and Activity act at once with inline confirmation. Old routes redirect (/sorted → /?view=sorted, /activity → /settings#activity).

## Phase log

| Phase | Status | Started | Check result | Unverified |
| --- | --- | --- | --- | --- |
| 0 | done | 2026-11-28T07:20Z | `tools/check_phase0.sh` on Jalon's PC 2026-11-28T07:38Z: SUMMARY: 17 passed, 0 failed, 1 deferred (image size) | Docker image build and size (§3.1), `docker compose up`, PUID/PGID entrypoint, `mwader/static-ffmpeg:7.1.1` tag, Unraid template, container healthcheck |
| 1 | done | 2026-11-28T07:39Z | `tools/check_phase1.sh` on Jalon's PC 2026-11-28T08:01Z (ffmpeg 4.4): SUMMARY: 4 passed, 0 failed (148 golden cases); `tools/check_phase0.sh` still SUMMARY: 17 passed, 0 failed, 1 deferred | Live watching (`watchfiles` not wired, timer rescans only); 50,000-file first-scan time and RAM on the PC; golden tests check parse only, not destinations (Phase 3) |
| 2 | done | 2026-11-28T08:14Z | `tools/check_phase2.sh` on Jalon's PC 2026-11-28T10:11Z: SUMMARY: 18 passed, 0 failed, 1 skipped (live smoke tests); budget tests 24/24 clean runs on the PC after the race fix (2 of 6 failed before); checks 0 and 1 still pass | TMDB, TVmaze and Kitsu clients never hit the real services: hosts unreachable from both shells, fixtures hand-written from docs (synthetic, not live-verified), docs read through search results only; no TMDB key; TMDB attribution rules; Sources/API keys cards not checked in a browser |
| 3 | in progress | 2026-11-28T13:14Z | | taken over at 2026-11-28T13:14Z: the 10:20Z run left no changes for nearly 3 hours |
| 4 | not started | | | |
| 5 | not started | | | |
| 6 | not started | | | |
| 7 | skipped (optional) | | | |

Docker image: unverified.

## Deviations from SPEC

- §3 "async throughout": database calls are sync SQLAlchemy in the threadpool (see Decisions).
- §3 `/config` "secret key": not created yet; nothing needs one (tokens are random and stored hashed). Add it when provider secrets need encrypting.
- §11.1 wizard: steps 1 – 3 work (account, Folders card, Sources cards); step 4 (preview run) is text with Finish.
- §3 Watching with `watchfiles`: not wired in Phase 1. Rules are rescanned on their interval by sleeping asyncio timers and on demand. watchfiles' Rust loop wakes every `step` ms (default 50 ms) per watcher, which conflicts with "CPU idle near zero"; decide with the jobs work (Phase 3) whether to add it with a large `step`.
- §4.1 target library: stored as `target_library_id` without a foreign key until `library_root` exists (Phase 3).
- §14 golden tests: filename → expected parse and category only; "expected destination, per preset" is added in Phase 3 with templates. The messy-library fixture is Phase 3. The fixture generator has `--scale` (1,000 episodes in 20 seasons + 500 series, empty files) for Phase 2 budget tests.

- §5.3 Kitsu host: kitsu.app (Kitsu moved from kitsu.io), configurable. Documentation found no published rate limit, as SPEC says.
- §5.7 rule 10 (offline first for anime) belongs to the local dataset (Phase 4); not tested in Phase 2. §5.7 rule 1 "one search per series" is shown on the scale fixture through cache + coalescing; Phase 3's identify must still group per series (§4.4).
- §5.7 cost table: TMDB costs search + details + one call per 20 seasons: 3 calls for 20 seasons, 4 when a specials season makes 21 (SPEC: "about 3"); the budget test asserts ≤ 4.
- §5.6 "About page and footer list every enabled source": `GET /sources` returns the credits; the About card is Phase 3 (UI_SPEC §4 "About (source credits)").
- §14 "recorded JSON responses": hand-written from the docs, not recorded (hosts unreachable). Marked synthetic in every file's `_provenance` field and in `tests/fixtures/README.md`.

## Open questions

- Phase 3: Plex / Jellyfin / Emby ID-tag syntax in the presets is from memory (web search was not permitted); confirm against the official docs (SPEC §16). The default preset adds no tag.
- Phase 3: identify accuracy is proven on a synthetic catalogue and a corpus the same session wrote (`tests/corpus/build_corpus.py`); keyword search in the fake is simpler than TMDB's. Re-run against live TMDB when a key and network exist, and add hand-collected hard names.
- Phase 3: a multi-episode file (S01E01-E02) next to single files for E01 and E02 is not flagged as a duplicate (different items); Phase 5 may want overlap detection.
- Phase 3: undo of a copy / hard link / symlink removes the file this app made (only while unchanged). SPEC §13.2 lists only executor deletions and empty folders; treated as reversing our own write. Confirm.
- Phase 3: the group gate counts two files on one episode as a duplicate pair, not as a gate failure (else every second copy would block its whole series). Confirm.
- Phase 3: anime stays Waiting until Phase 4; "anime in TV" in the messy fixture is Phase 4.
- Phase 3: templates live in the `setting` table (`naming`), not a `template` table; `/templates` is GET/PUT + preview rather than full CRUD.
- Phase 3: `job` table exists but the processor does not write rows yet (one in-process pass at a time, coalesced).

- Phase 2: all three clients and their fixtures are synthetic, not live-verified. Jalon: run `MEDIAMASTER_LIVE=1 TMDB_API_KEY=… uv run pytest tests/test_live_sources.py -v` from a machine that can reach the hosts (TMDB, TVmaze, Kitsu), then replace the fixtures with real recordings if shapes differ.
- Phase 2: TMDB attribution / logo requirements were not visible in search results; the credit text is SPEC's. Confirm on developer.themoviedb.org before release.
- Phase 2: OMDb daily cap 500 in the catalogue is a placeholder (OMDb not checked; Phase 7).
- Phase 2: idle RSS rose from about 80 MB to 88 MB (httpx and cryptography imported at startup). Within §3.1 (≤ 150 MB).
- Phase 2: SPEC §0 / §4.9 still cite removed §11 subsections (§11, §11.4, §11.7); see the v0.5 note below.

- SPEC v0.5 left three cross-references to removed §11 subsections untouched (the task said to change nothing else): §0 quality-bar row "§11", §4.9 "series page (§11.4)", §4.9 "preview is on by default (§11.7)". Read them as pointing to UI_SPEC.md (Browse screen and preview pill). In the §15 table, the "Read these sections" cells for phases 2, 3, 5 and 6 now name UI_SPEC.md.
- Done in Phase 3: the Dockerfile ships ffmpeg and ffprobe from `mwader/static-ffmpeg:7.1.1` (400 MB target). Image still not built.

- ffprobe in the image comes from `mwader/static-ffmpeg:7.1.1` (static binary, ffprobe only). Tag and size are unverified; check the image stays ≤ 300 MB when Jalon builds it. The uv stage uses `ghcr.io/astral-sh/uv:0.11`.
- Image size: deferred (no Docker). Healthcheck uses python + urllib (no curl in the slim image).
- Uvicorn trusts `X-Forwarded-For` only from 127.0.0.1. Behind a reverse proxy on another host, the login throttle counts the proxy's address. Make the trusted proxy list a setting later?
- Session cookie is not `Secure` by default because most Unraid installs are plain HTTP on the LAN; set `MEDIAMASTER_COOKIE_SECURE=true` behind HTTPS.
- Minimum password length chosen as 8 (SPEC is silent).
- Phase 1: first-scan cost is dominated by guessit, about 6 ms per name on the cloud CPU (5,000 files took about 60 s before folder results were cached, peak RSS 75 MB; a 50,000-file first scan is several minutes). Later scans cost one stat per file (5,000 unchanged files in 0.4 s). Acceptable, or add a parser worker (more RAM)?
- Phase 1: "Part Two" spelled out stays in the title ("Dune Part Two", "Dead Reckoning Part One"); numeric "Part 2" / "CD2" is `part`. "Deathly Hallows Part 1" therefore parses as part 1 and relies on identification (Phase 3) to pick the right title.
- Phase 1: default `min_size_bytes` is 0 so nothing is hidden silently; samples are caught by name and folder. Should the wizard suggest a minimum (for example 50 MB)?
- Phase 1: an ISO-looking date in the name overrides guessit's date (guessit read "2026-11-27 12-00-00" as 2012-11-27), and season = year without an explicit `S2017` token is dropped ("Blade Runner 2049 (2017)").
