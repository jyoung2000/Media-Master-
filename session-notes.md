# session-notes.md — mediaMaster build

Read this first in every session. Update it before you stop.

## State

- Phase 0 is built and its native check passes (`tools/check_phase0.sh`). Next: Phase 1 (watch rules, discovery, parsing, fixture generator; read SPEC 4.1 – 4.3 and 14).
- In this folder: `SPEC.md` (v0.4, source of truth), `CLAUDE_CODE_PROMPT.md`, `RUN_NEXT_PHASE.md`, this file, and the Phase 0 code below.
- Run the check: `tools/check_phase0.sh` (needs uv, Node 22, npm, curl; builds from scratch, temp config dir, prints PASS/FAIL per item).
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

### API so far (all under /api/v1)

`GET health` · `GET/POST setup` · `POST auth/login` · `POST auth/logout` · `GET auth/me` · `POST auth/api-key` (rotate) · `GET/PATCH settings` (`dry_run`) · `GET summary` (stub, zeros) · `GET events` (SSE; heartbeat every 15 s, `MEDIAMASTER_SSE_HEARTBEAT_SECONDS`).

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
- The `claude` CLI in the device shell is disabled ("claude is not enabled in this environment"). Phase 0 was built by Claude Code 2.1.332 (`claude -p` with the Phase 0 prompt, tools allowed per run by command-line flags, no saved settings changed) in the cloud session workspace on a copy of this folder, then moved here and checked natively on this PC.

## Decisions so far

- New app: FastAPI + React, one image, clean-room (no code from CineSync or MediaMarshal).
- Name: mediaMaster; identifiers `mediamaster`.
- Duplicates: review, then delete. Preview (dry-run) is on by default.
- Folders: the user picks Movies, TV and Anime folders. Layout is Series → Season. Tidy in place moves misplaced media.
- Anime: local dataset first, then Kitsu, then TMDB. Anime is laid out with seasons through the offline mapping.
- Phases run back to back, one run per phase. Phase 7 is optional and is skipped unless Jalon asks for it.
- Phase 0: DB access is synchronous SQLAlchemy 2.x called from FastAPI's threadpool (plain `def` endpoints); no aiosqlite. The event loop stays free; SQLite has no real async driver anyway.
- Phase 0: migrations run automatically at startup (programmatic Alembic, no alembic.ini). Pragmas: WAL, synchronous=NORMAL, foreign_keys, busy_timeout 5 s.
- Phase 0: session cookie `mm_session` (HttpOnly, SameSite=Lax, 30 days, Secure via `MEDIAMASTER_COOKIE_SECURE=true`). Only sha256 of the token is stored; logout deletes the row.
- Phase 0: the API key is shown once (setup response, rotate endpoint); only its sha256 is stored.
- Phase 0: failed logins are limited to 5 per client per 5 minutes (429 + Retry-After), in memory.
- Phase 0: SSE uses a plain StreamingResponse and an in-process bus with bounded queues (no sse-starlette). The SSE auth check releases its DB connection before streaming.
- Phase 0: the preview banner is shown unless the server says `dry_run` is false (fail safe). Settings › Advanced holds the toggle; every other Settings section is empty.
- Phase 0: the container starts as root only to apply PUID/PGID, chowns `/config` (never `/data`), then drops privileges with `setpriv`; it refuses PUID=0.

## Phase log

| Phase | Status | Started | Check result | Unverified |
| --- | --- | --- | --- | --- |
| 0 | done | 2026-11-28T07:20Z | `tools/check_phase0.sh` on Jalon's PC 2026-11-28T07:38Z: SUMMARY: 17 passed, 0 failed, 1 deferred (image size) | Docker image build and size (§3.1), `docker compose up`, PUID/PGID entrypoint, `mwader/static-ffmpeg:7.1.1` tag, Unraid template, container healthcheck |
| 1 | not started | | | |
| 2 | not started | | | |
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

## Open questions

- ffprobe in the image comes from `mwader/static-ffmpeg:7.1.1` (static binary, ffprobe only). Tag and size are unverified; check the image stays ≤ 300 MB when Jalon builds it. The uv stage uses `ghcr.io/astral-sh/uv:0.11`.
- Image size: deferred (no Docker). Healthcheck uses python + urllib (no curl in the slim image).
- Uvicorn trusts `X-Forwarded-For` only from 127.0.0.1. Behind a reverse proxy on another host, the login throttle counts the proxy's address. Make the trusted proxy list a setting later?
- Session cookie is not `Secure` by default because most Unraid installs are plain HTTP on the LAN; set `MEDIAMASTER_COOKIE_SECURE=true` behind HTTPS.
- Minimum password length chosen as 8 (SPEC is silent).
