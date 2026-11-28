# session-notes.md — mediaMaster build

Read this first in every session. Update it before you stop.

## State

- Phase 1 is built; `tools/check_phase1.sh` passes in the cloud workspace (SUMMARY: 4 passed, 0 failed; 148 golden cases). `tools/check_phase0.sh` still passes there (17 passed, 1 deferred). Next: Phase 2 (HTTP wrapper, TMDB + TVmaze + Kitsu clients, Sources settings screen, budget tests; read SPEC 5.1 – 5.3, 5.6, 5.7, 16).
- Phase 0 is built and its native check passes (`tools/check_phase0.sh`).
- Phase 1 was built by Claude Code (`claude -p`) in the cloud workspace and re-checked natively on Jalon's PC, the same way as Phase 0.
- `UI_SPEC.md` (UI spec v1, written 2026-11-28) and `design/Main.dc.html`, `design/Settings.dc.html` are committed. UI_SPEC.md is the UI source of truth and replaces SPEC §11 (only the §11.2 state mapping stays in SPEC). Its section 7 was applied to SPEC.md as v0.5 in commit "spec v0.5: apply UI_SPEC.md", before Phase 2.
- In this folder: `SPEC.md` (v0.5, source of truth), `UI_SPEC.md` (UI source of truth), `design/`, `CLAUDE_CODE_PROMPT.md`, `RUN_NEXT_PHASE.md`, this file, and the Phase 0 – 1 code below.
- Run the checks: `tools/check_phase0.sh` (needs uv, Node 22, npm, curl; builds from scratch, temp config dir, prints PASS/FAIL per item) and `tools/check_phase1.sh` (needs uv; ffmpeg/ffprobe optional; about 15 s).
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

### API so far (all under /api/v1)

`GET health` · `GET/POST setup` · `POST auth/login` · `POST auth/logout` · `GET auth/me` · `POST auth/api-key` (rotate) · `GET/PATCH settings` (`dry_run`) · `GET summary` (stub, zeros) · `GET events` (SSE; heartbeat every 15 s, `MEDIAMASTER_SSE_HEARTBEAT_SECONDS`).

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

## Phase log

| Phase | Status | Started | Check result | Unverified |
| --- | --- | --- | --- | --- |
| 0 | done | 2026-11-28T07:20Z | `tools/check_phase0.sh` on Jalon's PC 2026-11-28T07:38Z: SUMMARY: 17 passed, 0 failed, 1 deferred (image size) | Docker image build and size (§3.1), `docker compose up`, PUID/PGID entrypoint, `mwader/static-ffmpeg:7.1.1` tag, Unraid template, container healthcheck |
| 1 | done | 2026-11-28T07:39Z | `tools/check_phase1.sh` on Jalon's PC 2026-11-28T08:01Z (ffmpeg 4.4): SUMMARY: 4 passed, 0 failed (148 golden cases); `tools/check_phase0.sh` still SUMMARY: 17 passed, 0 failed, 1 deferred | Live watching (`watchfiles` not wired, timer rescans only); 50,000-file first-scan time and RAM on the PC; golden tests check parse only, not destinations (Phase 3) |
| 2 | in progress | 2026-11-28T08:14Z | | |
| 3 | not started | | | |
| 4 | not started | | | |
| 5 | not started | | | |
| 6 | not started | | | |
| 7 | skipped (optional) | | | |

Docker image: unverified.

## Deviations from SPEC

- §3 "async throughout": database calls are sync SQLAlchemy in the threadpool (see Decisions).
- §3 `/config` "secret key": not created yet; nothing needs one (tokens are random and stored hashed). Add it when provider secrets need encrypting.
- §11.1 wizard: steps 2 – 4 (folders, sources, preview run) are placeholders with Next; only the account step works. The folder browser belongs to a later phase.
- §11.3 progress header links: "waiting" and "problems" go to `/activity?status=…`, "need you" to `/?filter=needs_you`; the filtered lists do not exist yet.
- §3 Watching with `watchfiles`: not wired in Phase 1. Rules are rescanned on their interval by sleeping asyncio timers and on demand. watchfiles' Rust loop wakes every `step` ms (default 50 ms) per watcher, which conflicts with "CPU idle near zero"; decide with the jobs work (Phase 3) whether to add it with a large `step`.
- §4.1 target library: stored as `target_library_id` without a foreign key until `library_root` exists (Phase 3).
- §14 golden tests: filename → expected parse and category only; "expected destination, per preset" is added in Phase 3 with templates. The messy-library fixture is Phase 3. The fixture generator has `--scale` (1,000 episodes in 20 seasons + 500 series, empty files) for Phase 2 budget tests.

## Open questions

- SPEC v0.5 left three cross-references to removed §11 subsections untouched (the task said to change nothing else): §0 quality-bar row "§11", §4.9 "series page (§11.4)", §4.9 "preview is on by default (§11.7)". Read them as pointing to UI_SPEC.md (Browse screen and preview pill). In the §15 table, the "Read these sections" cells for phases 2, 3, 5 and 6 now name UI_SPEC.md.
- The Dockerfile still ships ffprobe only (`mwader/static-ffmpeg`, ffprobe binary). SPEC v0.5 wants ffmpeg too (400 MB target); change the image when Phase 3 adds thumbnails.

- ffprobe in the image comes from `mwader/static-ffmpeg:7.1.1` (static binary, ffprobe only). Tag and size are unverified; check the image stays ≤ 300 MB when Jalon builds it. The uv stage uses `ghcr.io/astral-sh/uv:0.11`.
- Image size: deferred (no Docker). Healthcheck uses python + urllib (no curl in the slim image).
- Uvicorn trusts `X-Forwarded-For` only from 127.0.0.1. Behind a reverse proxy on another host, the login throttle counts the proxy's address. Make the trusted proxy list a setting later?
- Session cookie is not `Secure` by default because most Unraid installs are plain HTTP on the LAN; set `MEDIAMASTER_COOKIE_SECURE=true` behind HTTPS.
- Minimum password length chosen as 8 (SPEC is silent).
- Phase 1: first-scan cost is dominated by guessit, about 6 ms per name on the cloud CPU (5,000 files took about 60 s before folder results were cached, peak RSS 75 MB; a 50,000-file first scan is several minutes). Later scans cost one stat per file (5,000 unchanged files in 0.4 s). Acceptable, or add a parser worker (more RAM)?
- Phase 1: "Part Two" spelled out stays in the title ("Dune Part Two", "Dead Reckoning Part One"); numeric "Part 2" / "CD2" is `part`. "Deathly Hallows Part 1" therefore parses as part 1 and relies on identification (Phase 3) to pick the right title.
- Phase 1: default `min_size_bytes` is 0 so nothing is hidden silently; samples are caught by name and folder. Should the wizard suggest a minimum (for example 50 MB)?
- Phase 1: an ISO-looking date in the name overrides guessit's date (guessit read "2026-11-27 12-00-00" as 2012-11-27), and season = year without an explicit `S2017` token is dropped ("Blade Runner 2049 (2017)").
