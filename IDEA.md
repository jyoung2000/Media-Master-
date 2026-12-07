# mediaMaster: project briefing for AI assistants

Written 2026-11-30 for any AI agent (Hermes, Claude Code, a local Ollama model) that helps Jalon with mediaMaster. It explains what the project is, how it works, what state it is in, and the rules you must follow before touching it.

**How to trust this file**

| Mark | Meaning |
| --- | --- |
| **[spec]** | Designed in `SPEC.md` / `UI_SPEC.md`. The code is meant to match. |
| **[code]** | Seen in the code on 2026-11-28 at commit `f7d806a`. Re-check before relying on it. |
| **[planned]** | A phase prompt exists, but this briefing does not know whether it has been built. |

If this file and the repo disagree, the repo wins: `session-notes.md` for current state, `SPEC.md` for behavior, `UI_SPEC.md` for screens. The early placeholder name "tidyreel" may still appear in old text; it means mediaMaster.

---

## 0. The short version

- **What:** a self-hosted web app that identifies movie, TV and anime files, sorts them into a clean library layout, finds duplicates, and shows the user every change before it happens.
- **Where:** source code in `D:\mediaMaster` on Jalon's Windows 11 PC. It is built to run as one Docker container on his Unraid server.
- **Stack:** Python 3.12 + FastAPI + SQLite backend, React + Vite + TypeScript frontend, served from one image on port 8642.
- **State:** built in numbered phases (0 to 10) by Claude Code. Code for phases 0 to 6 was in place on 2026-11-28. Phases 7 to 10 were queued after that. The live status is the Phase log table in `session-notes.md`.
- **Five rules you may never break:** never touch real media; never overwrite a file; delete only through the single deleter; journal before every write; do not push to GitHub unless Jalon asks. Full list in section 14.

---

## 1. What mediaMaster is

Jalon wanted one program that combines two open-source organizers, CineSync and MediaMarshal. Those two share no stack (CineSync is Python + Go + React, MediaMarshal is Java + Vue) and neither does three things he wanted, so mediaMaster is a new app.

| Wanted | In CineSync / MediaMarshal? | In mediaMaster |
| --- | --- | --- |
| Pick the metadata source per category | No. Both identify through TMDB. | Ordered source list each for Movies, TV, Anime |
| Real anime sources | No | Offline anime dataset, Kitsu, TMDB, more opt-in |
| Find and remove duplicates | No | Duplicate scan, review, guarded delete |

**Clean-room rule:** mediaMaster borrows behavior, never code. MediaMarshal is GPL-3.0 and CineSync is MIT. Do not open, copy or paraphrase source from either repository.

**It does:** watch folders, identify files, sort them into Series / Season folders, move misplaced files to the right place, find duplicates, preview media (still frames for every file, in-browser playback when the browser supports the format), compress video, keep a history with undo.

**It does not:** download media, transcode for playback, or act as a media server. Plex, Jellyfin and Kodi do that, and the sorted library must stay readable by all three.

**Quality bar (binds every phase)** [spec]

| Requirement | Proven by |
| --- | --- |
| No metadata source is pushed past its rate limit | Budget tests against a fake source that counts requests |
| Handles hundreds of episodes and seasons per show | Scale fixture: 1,000 episodes in 20 seasons; 500-series library |
| Small footprint, no bloat | Footprint check (section 4.3) |
| Sorted versus left-to-sort is always visible | UI acceptance checklist |
| High accuracy; when unsure, ask the user | Accuracy corpus, at least 500 naming patterns in `tests/corpus/*.yaml` |
| Right series folder, right season, nothing misplaced | Messy-library fixture |

The guiding principle for identification: **a wrong sort is worse than a question.**

---

## 2. People, machines and paths

| Thing | Detail |
| --- | --- |
| Owner and only user | Jalon. Self-taught developer: Python, React/Vite, FastAPI, Docker, Unraid. |
| Dev machine | Windows 11 PC, PowerShell. Project folder `D:\mediaMaster`. |
| Deployment target | Docker container on his Unraid server (i7 CPU, Intel GPU). The same server runs Jellyfin. Media stays on its hard drives. |
| Real media library | The `jMedia` share on Unraid, mapped as `J:` on the PC. **Off limits** for development and tests. |
| Players to stay compatible with | Plex, Jellyfin, Kodi |
| GitHub | `jyoung2000/Media-Master-` (public). It had no commits when checked on 2026-11-30. The project's standing rule is commit locally, do not push. Ask Jalon before pushing. |
| Secrets | `D:\mediaMaster\.env`, for example `TMDB_API_KEY=`. Never print or commit it. On 2026-11-28 no TMDB key was set, so the TMDB client was marked "not live-verified". |

---

## 3. Current state and how to check it

### 3.1 Phases

| Phase | Scope | Prompt file | Status known to this briefing |
| --- | --- | --- | --- |
| 0 | Scaffold: repo layout, single Docker image, SQLite + Alembic, admin account and login, health endpoint, SSE heartbeat, frontend shell | `CLAUDE_CODE_PROMPT.md` | Built 2026-11-28 |
| 1 to 6 | The core app: the sorting pipeline, sources, naming, duplicates, the UI. Known anchors: phases 2 and 4 build source clients; phase 3 builds the Browse and Settings screens with thumbnails and playback; phase 5 is duplicates and the delete executor (the first phase allowed to contain deletion code); phase 6 covers maintenance and its settings. The exact split is the table in `SPEC.md` section 15. The log also has a row `5b`. | `CLAUDE_CODE_PROMPT.md` | Code for all of them was present on 2026-11-28 [code] |
| 7 | Optional extras: speech-based language detection for untagged audio (opt-in), NFO writing, OMDb | `SPEC.md` section 15 | Started 2026-11-28 23:16 UTC. Result not known here. |
| 8 | Preview-mode switch in the header, History tab, revert of the last 10 changes, restore from quarantine | `HISTORY_PREVIEW_PROMPT.md` | [planned] |
| 9 | Compress feature | `COMPRESS_PROMPT.md` | [planned] |
| 10 | File manager: several folders per library, drag-to-select, right-click menu, lock, Quarantine page | `FILE_MANAGER_PROMPT.md` | [planned], added 2026-11-29 |

### 3.2 An automatic build may be running

A scheduled Claude task named **"mediaMaster build: next phase"** runs every hour at minute 19. It was still switched on at 2026-11-30 14:23 Central. Each run:

1. Reads `session-notes.md` and its Phase log.
2. Takes the first phase that is "not started" (or "in progress" for more than 3 hours) and marks it "in progress" with a timestamp.
3. Has Claude Code do the phase work on a copy of the project, then moves the result back through the `.transfer/` folder.
4. Runs that phase's check plus earlier checks, records "done" with the result line or "failed" with the reason.
5. Sends Jalon a progress report for phases 8, 9 and 10.
6. Turns itself off when every phase is "done" or one has "failed".

**Collision rule:** if any phase in the Phase log is "in progress" and started less than 3 hours ago, another run is active. Do not change anything in `D:\mediaMaster` until it finishes.

### 3.3 Check the live state before answering "what is done?"

Run these from `D:\mediaMaster` (Git Bash, WSL or any POSIX shell; cap the output):

```bash
grep -n "^## Phase log" -A 16 session-notes.md | cut -c1-160   # status of every phase
git log --oneline -10                                           # what landed last
ls tools | grep check_                                          # which phase checks exist
grep -n "^## Open questions" -A 20 session-notes.md | cut -c1-200
head -n 5 SPEC.md UI_SPEC.md | cut -c1-200                      # spec versions
```

Never report a phase as finished from this briefing alone. Quote the Phase log.

---

## 4. Architecture

### 4.1 Stack [spec, confirmed in code where marked]

| Layer | Choice |
| --- | --- |
| Backend | Python 3.12, FastAPI, pydantic-settings, async throughout. Package `backend/mediamaster` [code]. Dependencies managed with `uv` (`pyproject.toml`, `uv sync --frozen`) [code]. |
| Data | SQLite in WAL mode, SQLAlchemy 2.x, Alembic migrations. Lives in `/config`. |
| HTTP client | httpx async behind one shared wrapper that enforces each source's request budget |
| File watching | `watchfiles` plus a periodic rescan. The rescan is the source of truth because network and FUSE mounts drop events. |
| Name parsing | `guessit` plus a small in-house anime pre-parser |
| Media info | `ffprobe` JSON, one short subprocess per file, cached. The image also ships `ffmpeg` (static build) for thumbnails and stills, and for compression in phase 9. |
| Background jobs | In-process asyncio workers with a SQLite `job` table. No Redis, no Celery. |
| Frontend | React 19 + Vite + TypeScript, TanStack Query, React Router [code]. Built to static files and served by FastAPI. No Node at runtime. |
| Live updates | Server-Sent Events at `/api/v1/events`. The UI never polls. |
| Auth | One admin account made in the first-run wizard, argon2 hash, HttpOnly session cookie. `X-Api-Key` header for automation. |
| Container | One non-root image. Honors `PUID`, `PGID`, `UMASK` (Unraid defaults 99 / 100). |

### 4.2 Runtime layout

- **Port:** 8642 (configurable). API base path `/api/v1`. Health check: `GET /api/v1/health`.
- **`/config` volume:** database, source cache, anime mapping datasets, thumbnail cache (`/config/thumbs`), logs, secret key file.
- **`/data` volume:** one mount that contains both the new-files folder and the libraries. Hard links and instant moves need source and destination on the same filesystem. On Unraid that also means the same disk or pool.
- **Folder browser roots:** `/data` in Docker; the `MEDIAMASTER_BROWSE_ROOTS` variable otherwise.
- **Dev compose:** `./testdata` mounted as `/data`, `./devconfig` as `/config`. Both are git-ignored, as are `.env`, `node_modules/` and build output.

### 4.3 Resource budget [spec]. Missing a target is a bug.

| Measure | Target |
| --- | --- |
| Image size | 400 MB or less |
| Processes | One Python process, one uvicorn worker; ffprobe/ffmpeg as short-lived subprocesses |
| RAM | 150 MB idle; 400 MB during a 50,000-file scan |
| CPU idle | Near zero. No polling loops. |
| `/config` size | 800 MB or less, including a 300 MB thumbnail cache |
| Frontend first load | 300 KB gzipped JavaScript or less, routes code-split |

Rules that keep it there:

- **Do work once.** A file is parsed, probed and fingerprinted once, keyed on (device, inode, size, mtime). An unchanged file costs one `stat` on later scans.
- **Read little.** A fingerprint reads 2 MiB per file (first and last 1 MiB). Full hashes run only on fingerprint collisions.
- **Bounded concurrency.** Defaults: 2 ffprobe workers, 1 hashing worker, 4 file-operation workers, all at low CPU and IO priority.
- **Batched.** Directory walks are generators. Database writes go 500 rows per transaction. Work is pulled per series, never one task per file.
- **Library disks stay asleep.** The new-files folder is watched continuously. Library folders are rescanned only on a schedule (default weekly) or on demand.

---

## 5. Repository map

Top-level folders confirmed on 2026-11-30: `backend`, `frontend`, `tests`, `tools`, `docs`, `design`, `unraid`, `install`, `Claude outputs`, `.transfer`, `.git`.

| Path | What it is |
| --- | --- |
| `SPEC.md` | Build spec and source of truth for behavior. Version history: 0.2 offline anime dataset by default; 0.3 quality bar; 0.4 folder picking, Series / Season layout, tidy in place; 0.5 UI replaced by `UI_SPEC.md`; 0.6 history (phase 8). |
| `UI_SPEC.md` | UI source of truth. Replaces `SPEC.md` section 11. v1 has two screens; v2 (phase 8) adds History. |
| `session-notes.md` | Live state: Phase log, "Build environment" (overrides other instructions where they differ), decisions, open questions, "Which model does what". **Read it first, every time.** |
| `CLAUDE_CODE_PROMPT.md` | Phase prompts for phases 0 to 6 |
| `HISTORY_PREVIEW_PROMPT.md`, `COMPRESS_PROMPT.md`, `FILE_MANAGER_PROMPT.md` | Phase prompts for phases 8, 9, 10 |
| `RUN_NEXT_PHASE.md` | How the phase runner works |
| `backend/mediamaster/models.py` | SQLAlchemy models, including `JournalOp` and `DeletionAudit` [code] |
| `backend/mediamaster/organize/apply.py` | Applies sort plans: `apply_plans`, `_apply_one`, `_journal`, and undo via `undo_file`, `undo_batch`, `_undo_step` [code] |
| `backend/mediamaster/organize/processor.py` | Pipeline processing and watcher auto-apply [code] |
| `backend/mediamaster/duplicates/executor.py` | Duplicate removal: `execute_group`, `execute_approved`, `_dispose`, `_remove_file` (the single deleter), `purge_trash` [code] |
| `backend/mediamaster/api/` | Routes: `routes.py` (settings, `SETTING_FIELDS`), `organize_routes.py` (`plans_apply`), `duplicate_routes.py` [code] |
| `frontend/src/` | `App.tsx` (routes), `components/SettingsCards.tsx`, `components/VirtualList.tsx` [code] |
| `tests/` | pytest suite, for example `test_executor.py`, `test_single_deleter.py`; fixtures and the accuracy corpus |
| `tools/` | `check_phase<N>.sh` scripts, each ending in a `SUMMARY` line; `tools/docker/smoke.py` |
| `docs/` | `providers.md`: what each source's official docs say about auth, limits and terms |
| `design/` | `Main.dc.html`, `Settings.dc.html`: reference markup for the two main screens |
| `unraid/` | Unraid container template |
| `.transfer/` | Hand-off area the build runs use to move work in and out. Not source. |

---

## 6. How sorting works

### 6.1 The pipeline [spec]

Every file moves through a state machine that is saved on each step, so work resumes after a restart and repeating a step is harmless:

```
discovered → parsed → classified → matched | needs_review → planned → applied | failed | skipped
```

| Step | What happens |
| --- | --- |
| **Discover** | Watch rules pick up files. A rule has a path, a category hint (`auto`, `movie`, `tv`, `anime`), include extensions, ignore patterns (sample, trailer, extras), a minimum size and a stability window (size unchanged for N seconds). Files are grouped into **release units**: a video plus sidecars that share its name, or a folder holding one release. |
| **Parse** | `guessit` runs on the file name and on the parent folder, then the two are merged: the file wins for episode numbers, the folder wins for title and year. The anime pre-parser pulls out a leading `[Group]`, a trailing `[CRC32]`, absolute episode numbers, `v2` suffixes and batch ranges. |
| **Classify** | First rule that fires wins: (1) the watch rule's hint; (2) anime score over the threshold (group tag, CRC tag, absolute numbering, hit in the local anime title index); (3) a season or episode number means TV; (4) otherwise movie. |
| **Identify** | Ask the category's sources in order (section 7) and score candidates. |
| **Plan** | Turn the identity into a destination path from the naming template, check for collisions, produce a plan of operations. Preview mode stops here and shows the plan. |
| **Apply** | Run the plan: move, copy, hard link or symlink. Same filesystem: atomic rename. Across filesystems: copy, verify, then remove the source. **Never overwrite**: if the destination exists, both files go to the duplicate engine. Every operation is journaled first. |
| **Post** | Sidecars follow the video (subtitles keep language and `forced` / `sdh` suffixes; `.nfo`, artwork). Optional refresh call to Plex, Jellyfin or Emby and an optional webhook. |

### 6.2 Identification and accuracy [spec]

**Score, 0 to 100:** title similarity against main, original and alternate titles; year within one; type match; the claimed episode exists in the source's episode list; runtime within 10% of the ffprobe duration.

| Result | Action |
| --- | --- |
| Score 85 or more and at least 10 points clear of the runner-up | Auto-match |
| Score 70 to 84 | Ask the next enabled source. If external IDs link both answers to one title, auto-match; if they disagree, review. |
| Anything else | "Needs you" with the top five candidates |

**Evidence, strongest first:** explicit IDs in the name or a sibling `.nfo` (`{tmdb-603}`, `[tvdbid-81189]`, `tt0133093`, `[anidb-69]`), trusted outright; the user's earlier corrections; group consensus (all files of a series judged together); runtime fit; title and year.

**Gates before auto-apply:** thresholds met, every claimed episode exists, no two files claim the same episode, category agrees with the candidate's type. If more than 5% of a group's files fail a gate, the whole group goes to review as one question.

**Other rules:**

- One decision per (normalized title, year, category), so a 24-episode season costs one search.
- A user's review answer is stored as a `match_rule` and applied before any search from then on.
- Title normalization folds case and accents, strips punctuation and release tags, treats `&` as `and`, roman numerals as digits, and handles anime season words ("2nd Season", "Part 2", "Cour 2").
- Special cases handled on purpose: remakes with the same title, regional versions (`US`, `UK`, `JP`), specials and OVAs (season 0, never squeezed into a regular season), anime absolute numbers that run past an entry's episode count, multi-episode files, date-named episodes, title-only episodes, multi-part movies and editions, extras and samples.
- A name that carries no usable information cannot be identified. It lands in review, and that is the intended outcome.

---

## 7. Metadata sources

### 7.1 Selection model [spec]

Settings has three independent ordered lists: Movies, TV, Anime. **The first switched-on source is primary**: it sets the canonical title, the episode numbering and the ID tag in folder names. The rest are fallbacks.

| Category | On by default, in order | Off until the user enables them |
| --- | --- | --- |
| Movies | TMDB | OMDb |
| TV | TMDB, TVmaze | TVDB |
| Anime | Local anime dataset, Kitsu, TMDB | AniList, AniDB, MyAnimeList |

Keys needed: TMDB (free key), TVDB (the user's own key), OMDb, AniDB (registered client name). No key: TVmaze, Kitsu, the local dataset, AniList, MyAnimeList. Credentials are encrypted at rest with a key file in `/config` and redacted in API responses and logs. An About card credits every enabled source.

### 7.2 Why anime starts with an offline dataset

Jalon asked for an anime source that cannot be throttled. A source you never call cannot throttle you, so the default is a downloaded dataset loaded into local SQLite.

| Dataset | Gives |
| --- | --- |
| `manami-project/anime-offline-database` | About 41,500 anime with titles, synonyms, type, episode count, season and year, cross-linked to AniList, MyAnimeList, AniDB and Kitsu. It has no episode titles. Its GitHub repo showed as read-only since July 2026 when checked on 2026-11-28, so newer anime may fall through to the next source. |
| `Anime-Lists/anime-lists` | AniDB to TVDB / TMDB mapping with per-season episode offsets |
| `Fribb/anime-lists` | A merged JSON of the two |

- Datasets download into `/config` at runtime, refresh weekly with a conditional GET, and are **never committed to the repo**.
- They build `anime_title_index`, used for classification and as the first candidate lookup before any API call.
- Episode titles need one cached online lookup per series (Kitsu, then TMDB).

### 7.3 Two numbering shapes

| Scheme | Used by | Shape |
| --- | --- | --- |
| `SEASONS` | TMDB, TVDB, TVmaze | One show with numbered seasons, `S01E05` |
| `ENTRIES` | AniList, AniDB, MyAnimeList, Kitsu | Each season or cour is its own entry; episodes run 1 to N inside it |

**Decision:** anime is laid out with seasons, like TV, using the offline mapping, because Plex, Jellyfin and Kodi expect that. `translate(identity, episode, from_scheme, to_scheme)` returns a mapped episode or an explicit `Unmappable`. `Unmappable` goes to review. **Never guess an offset.**

### 7.4 Request budgets [spec]

Every source has a budget enforced in the shared HTTP wrapper, and a source that hits its limit is paused, not hammered. Known settings: AniList defaults to 30 requests a minute and adapts from its rate-limit headers; Kitsu is paced at 5 a second; AniDB's title dump may be fetched at most once a day and errors are never retried in a loop (AniDB bans clients that flood it); MyAnimeList access goes through Jikan, an unofficial scraper API, so outages and HTTP 429 are normal.

---

## 8. Library layout and naming

### 8.1 Folders the user picks [spec]

| Folder | Required | Notes |
| --- | --- | --- |
| Movies | Yes | |
| TV | Yes | |
| Anime | Yes | |
| New files | No | Optional drop folder for unsorted files. Older text calls it "Inbox". |

- Chosen with a folder browser, or typed. Validated on save: exists, writable, not nested inside another chosen folder. A warning appears when two folders sit on different filesystems.
- Per folder: **Organize in place** (default on) and **Deletions allowed** (default off).
- Phase 10 adds several folders per library [planned].

### 8.2 Fixed nesting

```
Movies/  Title (Year)/   Title (Year).ext
TV/      Series (Year)/  Season 01/  Series - S01E01 - Episode Title.ext
TV/      Series (Year)/  Specials/   Series - S00E01 - Episode Title.ext
Anime/   Series (Year)/  Season 01/  Series - S01E01 - Episode Title.ext
```

- Every episode sits in a series folder, inside a season folder. Nothing is left loose.
- **Season data comes from the source's episode list, never from the old folder or file name alone.** A file sitting in "Season 2" that the source places in season 3 moves to `Season 03`.
- **Tidy in place:** media found in the wrong category, series or season folder is moved to where it belongs. Duplicates go to review. Unidentified files stay where they are and are listed for the user.

### 8.3 Naming templates

Tokens: `{title} {original_title} {year} {id} {id_source} {season} {episode} {absolute} {episode_title} {resolution} {source} {video_codec} {audio_codec} {audio_channels} {hdr} {edition} {release_group} {audio_langs} {sub_langs} {part} {ext}`.

- Format specs work: `{season:02d}`.
- `<...>` is an optional segment, dropped when any token inside is empty: `{title} ({year})< [{id_source}-{id}]>`.
- Presets ship for Plex, Jellyfin, Emby and Kodi. ID-tag syntax differs by server (Plex `{tmdb-123}`, Jellyfin `[tmdbid-123]`).
- Names are sanitized: illegal characters, trailing dots and spaces, Unicode NFC, path length, case-insensitive collisions.
- **Language:** ffprobe reads the language tag of every audio and subtitle stream. Tags feed the `{audio_langs}` / `{sub_langs}` tokens and a routing rule. External subtitle language comes from the file name suffix (`.en.srt`). Untagged tracks are flagged, not guessed; phase 7 adds opt-in speech detection.

---

## 9. Duplicates and deletion

### 9.1 What counts [spec]

| Kind | Rule |
| --- | --- |
| **Exact** | Same size and same content hash |
| **Identity** | Different files that resolve to the same movie (id + edition) or the same episode (series id + season + episode). IDs are unified across sources, so `tmdb:603` and `imdb:tt0133093` are one movie. |

**Not duplicates:** hard links to one inode, a symlink and its target, parts of a multi-part movie, different editions, samples, trailers, extras.

### 9.2 Review, then delete

- A scan only writes `duplicate_group` rows. **A scan never deletes anything.** There is no auto-delete setting.
- **Keeper ranking:** resolution, then source (Remux > BluRay > WEB-DL > WEBRip > HDTV > DVD), HDR, preferred codec, audio, preferred languages, bitrate, size. The UI shows why each file ranked where it did.
- Group status: `open → approved → executed`, or `dismissed` (remembered forever), or `stale`.
- The user compares copies side by side, can change the keeper or keep both, and approves.

### 9.3 The delete executor: six checks at delete time [spec, code]

All deletion in the program goes through one function, `_remove_file` in `duplicates/executor.py`. These are checked when the delete runs, not when it was approved. Any failure aborts that group and marks it `stale`.

1. The real path is inside a library folder with "Deletions allowed" switched on.
2. Size, mtime and fingerprint still equal what the scan recorded.
3. The keeper still exists, passes the same check, and ffprobe reports a duration above zero.
4. At least one member of the group remains afterwards.
5. A symlink is removed as a link, never its target.
6. Subtitles the keeper lacks move to the keeper; other sidecars are removed; empty parent folders inside the root are pruned.

Each removal writes a `deletion_audit` row. `tests/test_single_deleter.py` proves no other code path deletes.

---

## 10. Preview mode, journal, quarantine, History

| Concept | What it is |
| --- | --- |
| **Preview mode** | The `dry_run` setting. **On at first install.** The app shows what it would do and changes nothing. UI text: "Preview mode: nothing moves until you say so". |
| **Journal** | Table `JournalOp`: batch, op (`move`, `copy`, `hardlink`, `symlink`, `mkdir`, `rmdir`), src, dst, size, mtime, status, error. A row is written **before** each step runs. Undo reverses a step while the file is unchanged. [code] |
| **Quarantine** | Removed files go to `<library parent>/.mediamaster-trash/<YYYY-MM-DD>/<relative path>` instead of being deleted. Setting `duplicate_trash`, kept for `duplicate_trash_days` (30). The UI word is "Quarantine", never "trash". [code] |

**State on 2026-11-28, before phase 8** [code]: preview mode was honored by watcher auto-apply and by duplicate deletion, but not by `POST /plans/apply` or the undo routes. Quarantine was off by default. Duplicate removals were recorded in `DeletionAudit` but not in the journal.

**What phase 8 changes** [planned]:

- A "Preview mode" switch in the header of every screen. Every file-changing action returns the exact operations it would run. The user confirms with "Apply these N changes", which sends a `preview_token` (a hash of the operation list). If anything changed since the preview, the server answers 409.
- Preview and the real run are built by the same code, split into a plan step and an execute step, so they cannot drift apart.
- New table `change_set` (migration `0008_history.py`): one row per batch with kind (`sort`, `sort_auto`, `duplicates`, `undo`, `revert`, `restore`, `cleanup`), trigger (`user`, `watcher`, `maintenance`), a plain-words title, counts and status.
- New journal ops `quarantine`, `delete`, `restore`, so every removal is journaled.
- Quarantine on by default.
- Setting `history_keep` (default 10, range 1 to 50): the last N changes stay revertible and their quarantined files are never purged. Reverting puts sorted files back at their original paths and restores quarantined files, with one outcome per file. It refuses, touching nothing, when a file changed, the original path is occupied, the path is outside the configured folders, or the quarantine copy is gone.
- A third screen `/history`, plus `GET /history`, `GET /history/{id}`, `POST /history/{id}/revert`, `POST /history/ops/{op_id}/revert`, `GET /quarantine/summary`.

---

## 11. User interface [spec: `UI_SPEC.md`]

Jalon asked for a basic, easy-to-understand layout inspired by a file browser, with real media thumbnails instead of icons. He chose a clean neutral light look over his Airwave design system.

**Screens:** Browse (`/`), Settings (`/settings`), and History (`/history`) once phase 8 lands. Login and a first-run wizard also exist.

**Browse** has a header and three columns that stack on narrow screens:

- **Header:** app name; a progress sentence with a bar ("N of M sorted · X left to sort · Y need you"), live over SSE; search; the preview-mode indicator.
- **Sidebar:** status views with live counts (All files, Left to sort, Needs you, Sorted, Duplicates, Problems; default is Left to sort) and folders (New files, Movies, TV, Anime).
- **File list:** thumbnail, name with one explanatory line under it, status, size. Folder views browse like a file manager with breadcrumbs. Status views group files under one collapsible row per title ("Series name · 366 files · 340 sorted"). A "Sort all N ready files" button appears when files are Ready. Lists are virtualized and paginated on the server.
- **Preview pane:** 16:9 player area, four stills (start, 25%, 50%, 75%), matched title and episode, facts (quality, length, size, audio and subtitle languages, which source matched it and how confidently), "Where it is now" and "Where it will go", and actions that depend on status.

**Statuses** are always a word plus a color: Sorted, Ready, Waiting, Needs you, Duplicate, Problem. Roughly: Ready is a planned file, Sorted is an applied one, Needs you is `needs_review`, Problem covers failed and skipped. "Left to sort" means Ready plus Waiting.

**Thumbnails and playback:** the poster is one frame at 10% of the runtime, 320 px wide, made the first time a row is shown by a single low-priority ffmpeg worker and cached in `/config/thumbs` (300 MB cap, least recently used evicted). Never pre-generate for a whole library. Playback streams the original file with HTTP Range and no transcoding. Endpoints: `GET /files/{id}/thumb`, `GET /files/{id}/frames/{n}`, `GET /files/{id}/stream`.

**Settings** is one page of cards: Folders, Sources, API keys (each with a Test button calling `POST /sources/{id}/test`), Naming, Rules, Advanced (preview mode, deletions allowed, anime layout), Activity, About.

**Rules for every screen:** plain words over jargon; destructive actions say what will happen and to how many files; empty states say what to do next; every control is a real labeled button, link or input; text contrast at least 4.5:1; touch targets at least 44 px; works at phone width.

**Visual tokens:** Inter 14 px. Ground `#F6F7F9`, surface `#FFFFFF`, border `#DDE1E6`, text `#161A20`, muted `#5A626E`, accent `#1F5FD1`. Status chips (background / text): Sorted `#E3F3E8` / `#1B6337`; Ready `#E3EDFB` / `#17499C`; Waiting `#ECEEF1` / `#434A54`; Needs you `#FFEFD0` / `#734600`; Duplicate `#EFE6FA` / `#57279A`; Problem `#FCE5E2` / `#93190F`. Radius 8 to 10 px, rows 56 px, thumbnails 72 × 40 px.

Endpoint paths in this file are written without the `/api/v1` prefix. Confirm exact paths in `backend/mediamaster/api/`.

---

## 12. Compress feature (phase 9) [planned]

Jalon asked for "lossless" compression to save storage. **No lossless format makes already-compressed video smaller.** On a test clip, lossless FFV1 came out 6.7 times bigger than the H.264 original and lossless H.265 4.8 times bigger, while near-transparent H.265 was 34% smaller. So the design is:

- **Video is re-encoded at near-transparent quality** (HEVC 10-bit by default; AV1 is opt-in). **Audio, subtitles, attachments and chapters are copied bit-for-bit**, and that is proven per file by comparing stream hashes before the new file replaces the original.
- The UI must not call it "lossless". Label: "Compress video (audio and subtitles untouched)".
- **Speed on the i7:** the encoder is probed at startup. Order: Intel Quick Sync (`hevc_qsv`), then NVIDIA, then CPU `libx265` (the UI then says "CPU mode"). `GET /compress/capabilities` reports what was found.
- **Containers:** MKV, MP4, M4V and MOV keep their container and file name, so Plex, Kodi and Jellyfin keep their library match. AVI, WMV and FLV become `.mkv` with the same name. WebM with VP8 becomes `.mkv`; VP9 and AV1 files are skipped as already efficient. Files already in HEVC, and HDR-tagged files, are skipped with a reason.
- **Images** (PNG, JPG/JPEG, HEIC) are in scope by Jalon's request. Their rules are in `COMPRESS_PROMPT.md`.
- **Safety:** output is written to a `.part` file. If the saving is below the minimum, the output is discarded, the original is untouched and the file is marked `not_worth_it` so it is not retried. On success the original goes to quarantine and appears in History; restoring returns a byte-identical original. Space is freed only when quarantine is purged.
- **Test button:** encodes three short samples to show real speed and savings before a batch.
- **Not yet proven:** the Quick Sync path on real Intel hardware, and the quality preset numbers (starting values, not tuned).

---

## 13. File manager (phase 10) [planned]

Jalon's request, added 2026-11-29; details in `FILE_MANAGER_PROMPT.md`:

- Several folders per library (more than one Movies, TV or Anime folder).
- Explorer-style drag selection of files.
- A right-click menu: rename, lock, download, watch, delete to quarantine.
- A Quarantine page with restore.

---

## 14. Hard rules

**Files and data**

1. **Never read or touch real media during development or tests.** Not `J:`, not the jMedia share, not any real library. Use generated fixtures only, in pytest `tmp_path` on a Linux filesystem.
2. **Never overwrite a file.** Use `rename_noreplace` (Linux `renameat2`).
3. **One deleter.** Nothing deletes except `_remove_file` in the duplicate executor. Pruning empty folders is the only other removal.
4. **Journal before every write**, including restores and purges.
5. **Resolve the real path and check `inside_roots` before every write.**
6. **Preview mode stays on unless Jalon turns it off.** Never switch it off for him. "Deletions allowed" is per folder and off by default.
7. **A scan never deletes.** Deletion needs the user's review.
8. **Never guess.** Uncertain match goes to "Needs you". Unmappable anime episode goes to review.

**Code and repo**

9. **Clean-room.** No source from CineSync or MediaMarshal.
10. **Secrets** come from `.env` and are never printed or committed. Mapping datasets are never committed.
11. **Respect source limits.** Never loop on errors against a metadata source.
12. **Commit locally in logical steps. Do not push** unless Jalon asks.
13. **No new dependencies unless unavoidable.** Stay inside the resource budget. No Redis, no Celery, no Node at runtime.
14. **Stay inside the task.** If the spec is ambiguous or wrong, take the safer option and record it under "Open questions" in `session-notes.md`.
15. **Do not change any approval, permission or safety setting.** Never run Claude Code with `--dangerously-skip-permissions`.
16. **Check for an active build run first** (section 3.2).

---

## 15. How work gets done here

**The workflow Jalon uses**

1. A feature is designed and written up as a prompt file in the repo (`<FEATURE>_PROMPT.md`), grounded in the actual code, with tests listed first and a "Done when" section.
2. Claude Code carries it out, one phase per session:
   ```powershell
   cd D:\mediaMaster
   claude "Read HISTORY_PREVIEW_PROMPT.md and carry it out."
   ```
3. The phase ends by running its check script, updating `session-notes.md` (state, files touched, deviations, open questions, what is unverified) and committing as `phase N: <one-line summary>`.

Jalon wants Claude Code to do the phase work, not an orchestrating agent by hand. His model rule (in `session-notes.md`, "Which model does what"): Claude Code runs use `--model claude-opus-5-5 --effort xhigh` by default; `--model claude-fable-5-2` only for complex architecture, design, writing prompts for Opus, and UI/UX work. Headless runs allow tools for that one run only (`--permission-mode acceptEdits --allowedTools ...`).

**Where tests run**

The app targets Linux. `rename_noreplace` uses `renameat2`, and the tests rely on hard links and inodes. Run Python tests and `tools/check_*.sh` on Linux (WSL or a container), never natively on Windows:

```powershell
docker run --rm -v "${PWD}:/src" -w /src -e UV_PROJECT_ENVIRONMENT=/tmp/venv ghcr.io/astral-sh/uv:python3.12-bookworm sh -c "apt-get update -qq && apt-get install -y -qq ffmpeg >/dev/null && uv sync --frozen && uv run pytest -q"
```

Frontend commands run natively on Windows: `npm --prefix frontend run typecheck` and `npm --prefix frontend run build`.

**Working habits the project expects**

- Read `session-notes.md` first. Then search (`grep`) for the one spec section you need and read only that range. Do not read whole large files.
- Cap shell output (`| tail -n 40`). Run long jobs to a log file and read the tail.
- One verification pass at the end, using the smallest check that proves the change.
- After any change, update `session-notes.md` so the next session starts from the notes.

**If you are answering questions instead of changing code**

- Behavior questions: answer from sections 6 to 13, then confirm the detail in `SPEC.md` if it matters.
- Status questions: read the Phase log (section 3.3). Do not answer from memory.
- A running instance can be driven over HTTP with the `X-Api-Key` header. Keep preview mode on.

---

## 16. Unverified and open items

| Item | Detail |
| --- | --- |
| Phases 7 to 10 | Whether each is built and passing. Read the Phase log. |
| Docker image | The build environment had no Docker, so the image was written but not built or run there ("Docker image: unverified" in the Phase log until Jalon builds it). `docker-test.ps1` and `tools/docker/smoke.py` exist for a smoke test. |
| TMDB | No API key on 2026-11-28, so the client was built against documented responses and marked "not live-verified". |
| Unraid template | Written, not run on the server as far as this briefing knows. |
| Quick Sync | Compress hardware path unproven on the real i7. The CPU generation decides whether hardware HEVC (6th gen or newer) and 10-bit (7th gen or newer) are available. |
| Source terms | Kitsu's limits, the offline dataset's license and download location, Jikan's limits and TVDB's terms were flagged for confirmation from official docs; results belong in `docs/providers.md`. |
| Real-library run | Nothing has been run against the real jMedia library as far as this briefing knows. The first real run must be in preview mode. |

---

## 17. Glossary

| Term | Meaning |
| --- | --- |
| Category | Movie, TV or Anime |
| Release unit | A video plus its sidecar files, handled as one thing |
| Sidecar | A file that belongs to a video: subtitles, `.nfo`, artwork |
| Source | A metadata provider: TMDB, TVmaze, TVDB, OMDb, Kitsu, AniList, AniDB, MyAnimeList, or the local anime dataset |
| Primary source | The first enabled source in a category's list; it decides titles and numbering |
| Identity | The resolved answer to "what is this file?": a movie, or a series + season + episode |
| Plan | The list of file operations that would sort a file |
| Preview mode / dry-run | The app shows plans and changes nothing |
| Journal | The log of every file operation, written before the operation runs |
| Change set | One user-visible change (a batch of journal operations) shown in History |
| Quarantine | Holding folder `.mediamaster-trash` for removed files, restorable until purged |
| Keeper | The copy the duplicate engine proposes to keep |
| Tidy in place | Moving media that sits in the wrong folder inside a library to the right one |
| Needs you | The review queue: questions the app will not answer on its own |
| Phase log | The table in `session-notes.md` with the status of every build phase |
| Check script | `tools/check_phase<N>.sh`; prints a `SUMMARY` line that proves a phase works |
