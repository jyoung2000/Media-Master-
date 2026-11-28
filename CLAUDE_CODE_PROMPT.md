# mediaMaster — Claude Code prompts

Build the app in SPEC.md one phase per session.

**Setup**

1. Use the project folder `D:\mediaMaster`. Keep `session-notes.md` there and read it first in every session; its Build environment section overrides these prompts where they differ.
2. Put `SPEC.md` in it.
3. Create `.env` with the keys you have: `TMDB_API_KEY=`. Leave the rest for later phases.
4. Open Claude Code in that folder and paste the Phase 0 prompt.
5. For every later phase, start a **new session** and paste the phase prompt with the phase number filled in.

---

## Phase 0 prompt

```
You are building mediamaster, a self-hosted media organizer. SPEC.md in this folder is the source of truth.

Read session-notes.md first; its Build environment section overrides this prompt where they differ. Then read SPEC.md sections 1, 3, 11.1 to 11.3, 12 and 13, and the Phase 0 row of the table in section 15. Do not read the other sections yet.

Build Phase 0 only:
- Repo layout: backend/ (FastAPI app, Alembic), frontend/ (React + Vite + TypeScript), tools/, tests/, unraid/, docs/.
- One Dockerfile producing a single non-root image that serves the built frontend from FastAPI. Honor PUID, PGID, UMASK. Volumes /config and /data. Port 8642.
- docker-compose.yml for development with ./testdata mounted as /data and ./devconfig as /config.
- SQLite in WAL mode under /config, SQLAlchemy 2.x, first Alembic migration with setting, user and session tables.
- First-run setup endpoint that creates the single admin account (argon2), login/logout with an HttpOnly session cookie, X-Api-Key support.
- GET /api/v1/health and an SSE endpoint at /api/v1/events that emits a heartbeat.
- Frontend shell: login screen, setup wizard, the five destinations from SPEC section 11.1 as empty pages, the status words from 11.2, the progress header from 11.3 wired to a stub GET /api/v1/summary, and a visible preview (dry-run) banner driven by a setting that defaults to ON.
- .gitignore covering .env, devconfig/, testdata/, node_modules/, build output.

Rules for every phase:
- Clean-room. Do not open, fetch, copy or paraphrase source code from the CineSync or MediaMarshal repositories. Work from SPEC.md.
- Stay inside the phase. Do not build features from later phases. If the spec is ambiguous or wrong, pick the safer option, record it under "Open questions" in session-notes.md, and keep going.
- Never run against real media. All testing uses generated fixtures under ./testdata.
- No file deletion code before Phase 5.
- Read secrets from .env. Never print or commit them.
- The quality bar at the top of SPEC.md binds every phase. Stay inside the resource budget in section 3.1; a new runtime dependency needs a one-line justification in docs/dependencies.md.
- No code may call a metadata source except through the scheduler in SPEC section 5.7.
- Run tests on Linux so hard-link, symlink and inode behavior is the real one: inside the dev container when Docker is available, otherwise natively as session-notes.md describes.
- Follow the lean-session rules: search before reading, read only the ranges you need, cap shell output, one verification pass at the end.

Finish:
1. Run the Phase 0 check from SPEC section 15 and show only the result lines.
2. Write session-notes.md: decisions made, current state, files created, deviations from SPEC, open questions, next phase.
3. Commit with the message "phase 0: scaffold, auth, health".
4. Stop. Do not start Phase 1.
```

---

## Phase prompt (Phases 1 to 7)

Replace `N` with the phase number.

```
Continue building mediamaster. SPEC.md is the source of truth.

Read session-notes.md first. Then read only the Phase N row of the table in SPEC section 15 and the sections that row lists. Do not re-read sections from earlier phases unless a file you are editing depends on them.

Build Phase N only, following the same rules as Phase 0:
- Clean-room: no source from CineSync or MediaMarshal.
- Stay inside the phase; record ambiguities under "Open questions" and take the safer option.
- Fixtures only, never real media. Tests run on Linux (dev container, or natively as session-notes.md describes).
- Secrets from .env, never printed or committed.
- Quality bar at the top of SPEC.md applies: resource budget (section 3.1), all source calls through the scheduler (section 5.7), accuracy gates (section 4.8).
- Lean-session rules apply.

Finish:
1. Run the Phase N check from SPEC section 15 and show only the result lines.
2. Update session-notes.md (state, files touched, deviations, open questions, next phase).
3. Commit with the message "phase N: <one-line summary>".
4. Stop. Do not start the next phase.
```

---

## Extra instructions to append for specific phases

**Phase 2 and Phase 4 (source clients)** — append:

```
Before writing each source client, open that source's official API documentation and confirm authentication, rate limits and terms. Record what you found, with the date and URL, in docs/providers.md. Where the documentation differs from SPEC section 5.3, follow the documentation and note the deviation in session-notes.md.
Record real responses once into tests/fixtures/<source>/ for the replayed tests, then run all tests offline.
AniDB: never download the anime-titles dump more than once per day, never loop on errors, and keep host, port, client name and client version in settings.
Mapping datasets download into /config at runtime. Do not commit them.
```

**Phase 5 (duplicates and deletion)** — append:

```
Order of work is fixed:
1. Write one failing test per precondition in SPEC section 8.5, each proving that a violated precondition deletes nothing.
2. Implement the delete executor until those tests pass.
3. Only then build the scan, ranking and review screen.
There must be exactly one function in the codebase that removes media files. Add a test that greps the backend for os.remove, os.unlink, Path.unlink, shutil.rmtree and send2trash and fails if any appears outside the executor module.
The end-to-end check runs first with dry-run ON (assert nothing changed on disk), then with dry-run OFF on the fixture duplicates.
```

---

## After Phase 6

Deploy on Unraid with dry-run still on, point one watch rule at a small copy of real staging files, and read the plans before switching dry-run off. Enable "deletions allowed" on one library root at a time.
