# mediaMaster — build spec

Named after the project folder `D:\mediaMaster`; identifiers use lowercase `mediamaster`. Spec version 0.8, written 2026-11-30. Version 0.4 adds user-chosen Movies / TV / Anime folders, the fixed Series → Season layout and tidy in place (§4.9). Version 0.5 applies `UI_SPEC.md` (UI spec v1): the UI moves to that file (§11), the app previews media (stills, browser playback) and ships ffmpeg, the image and `/config` targets grow to 400 MB and 800 MB, the staging folder is called "New files", and phases 2, 3, 5 and 6 build the new screens. Version 0.6 (Phase 8) adds the preview mode switch that covers every action that changes files, the History screen with the revert window, and quarantine on by default (§17, `UI_SPEC.md` v2). Version 0.7 (Phase 9) adds Compress: video re-encoded to HEVC at near-transparent quality with audio, subtitles, attachments and chapters copied bit for bit and checked per file, lossless PNG / JPEG optimization, originals in quarantine restorable from History, and an image that ships jellyfin-ffmpeg (§18; design in `docs/plans/phase9-plan.md`). Version 0.8 (Phase 10) makes the file manager the whole app: Files, History and Settings (§19); one activity model for every job, with live folder sizes (§20 and §3.1); a restore that follows the file when it was renamed or moved (§17.4); the organization backup (§17.5); Compress reached from Files (§18.7). The changes are those `UI_SPEC.md` v4 §7 lists, decided in `docs/plans/phase10-plan.md`. The revert window and superseded steps (C2, C3; §17.3) are built by default and wait for Jalon (plan §2).

Built differences from the plan, version 0.8 (the code is what was built):

- Requests answer with their job at once only with `?async=true` or `?wait=false`, or on the routes §10 names; the plan (§3.9) had `async` as the default from Part 5.
- Undo, revert and restore restart as `stopped`, not `paused` (plan §3.8): their bodies cannot be rebuilt after a restart.
- A restore of a copy, hard link or symlink that a sort made removes that copy and moves nothing (plan §5, case 13).
- Restore jobs have no `job_item` rows, so the bar shows no file counts for them (plan §3.1).
- Not built: the "Revert the newer changes first" link (plan §5.5); the Scan offer beside "can't find this file yet" (plan §5.8); the "Scan first" line and last-checked dates on the export confirmation (plan §6.3).
- Not in the tree: the Phase 10 browser checklist `tools/ui_files.cjs` (plan part 6a); its line in `tools/check_phase10.sh` is a stub.
- §9 no longer lists a `routing_rule` table: routing rules are the `routing_rules` setting (plan §6.2, I9).
- UI_SPEC v4 §7 cites a §3.2 of this file, which does not exist; its text is in §3.1.

A self-hosted media organizer that combines the behavior of MediaMarshal and CineSync in one new program, and adds three things neither has: selectable metadata sources per category, real anime database support, and duplicate detection with reviewed deletion.

**Locked decisions**

| Decision | Choice |
| --- | --- |
| Approach | New app. FastAPI backend, React + Vite frontend, one Docker image. |
| Sources | User picks and orders sources separately for Movies, TV and Anime. |
| Duplicates | Review, then delete. A scan never deletes anything. |
| Folders | The user picks a Movies, a TV and an Anime folder (§4.9). |
| Layout | Series folder → Season folders, with season data taken from the source (§4.9). |
| Code reuse | Clean-room. Behavior is borrowed, code is not (see §2). |

**Quality bar (binding on every phase)**

| Requirement | Specified in | Proven by (§14) |
| --- | --- | --- |
| No source is pushed past its limit | §5.7 | budget tests |
| Hundreds of episodes and seasons per show | §4.4, §5.7 | scale fixture: 1,000 episodes in 20 seasons |
| Small footprint, no bloat | §3.1 | footprint check |
| Sorted versus left to sort is always visible | §11 | UI acceptance checklist |
| High accuracy; when unsure, ask | §4.8 | accuracy corpus gates |
| Right series folder, right season, nothing misplaced | §4.9 | messy-library fixture |

---

## 1. Scope

**Does:** watches staging folders, identifies movies / TV episodes / anime, files them into library folders by naming template, reads audio and subtitle languages, finds duplicates, deletes duplicates after approval, previews media (stills for every file, playback where the browser supports the format).

**Does not (v1):** download, transcode or act as a media player, strip tracks, handle BDMV / VIDEO_TS disc folders, music, sports, multiple user roles.

---

## 2. Provenance

Both projects were inspected on 2026-11-28 (shallow clones of `media-marshal/media-marshal` and `sureshfizzy/CineSync`).

| Capability | Borrowed from | In mediamaster |
| --- | --- | --- |
| Watch rules, guessit filename parsing, low-confidence review queue | MediaMarshal | §4.1 – §4.4 |
| Move / copy / hard link / symlink, path templates, sidecars travel with the video | MediaMarshal | §4.5 – §4.7, §6 |
| Real-time monitoring plus full scans | CineSync | §4.1 |
| Separate roots for anime, kids, 4K; collections; skip extras | CineSync | §6.3 |
| MediaInfo-style naming tags, provider ID tags in folder names | CineSync | §6.1 |
| Media-server refresh, UI login | CineSync | §4.7, §3 |
| Per-category source selection | neither (both are TMDB-first) | §5 |
| Anime databases and ID mapping | neither (CineSync only applies AniDB-style absolute numbering to TMDB data) | §5.3 – §5.5 |
| Library-wide duplicate detection and deletion | neither (CineSync only skips when the destination exists) | §8 |

**Clean-room rule.** MediaMarshal is GPL-3.0, CineSync is MIT. Do not open, copy or paraphrase source from either repo while building. Reimplement behavior from this spec. That keeps the license of mediamaster your choice. `guessit` is used as a normal dependency (LGPL-3.0, verify at build).

---

## 3. Stack

| Layer | Choice | Notes |
| --- | --- | --- |
| Backend | Python 3.12, FastAPI, pydantic-settings | async throughout |
| Data | SQLite (WAL) via SQLAlchemy 2.x, Alembic migrations | lives in `/config` |
| HTTP | httpx async, one shared wrapper (§5.2) | |
| Watching | `watchfiles` + periodic rescan | events are best-effort; the rescan is the source of truth (network and FUSE mounts can drop events) |
| Parsing | `guessit` + small in-house anime pre-parser | add `anitopy` only if the in-house parser fails the fixtures |
| Media info | `ffprobe` JSON (ffmpeg and ffprobe in the image, static build) | one subprocess per file, cached; ffmpeg makes thumbnails and stills (`UI_SPEC.md` §3) |
| Jobs | in-process asyncio workers, SQLite `job` table | no Redis, no Celery |
| Frontend | React + Vite + TypeScript, TanStack Query, React Router | built to static files, served by FastAPI |
| Live updates | Server-Sent Events at `/api/v1/events` | |
| Auth | one admin account, argon2 hash, HttpOnly session cookie; `X-Api-Key` for automation | created in first-run wizard |
| Container | single image, non-root, `PUID` / `PGID` / `UMASK` | Unraid defaults 99 / 100 |

**Volumes**

- `/config` — database, provider cache, mapping datasets, logs, secret key.
- `/data` — one mount that contains staging **and** libraries. Hard links and instant moves need source and destination on the same filesystem; on Unraid that also means the same disk or pool.

**Port:** 8642 (configurable).

### 3.1 Resource budget

Targets, measured by the footprint check in §14. Missing one is a bug.

| Measure | Target |
| --- | --- |
| Image size | ≤ 400 MB (ffmpeg and ffprobe, static build; multi-stage build; no Node at runtime) |
| Processes | one Python process, one uvicorn worker; ffprobe as short-lived subprocesses; one ffmpeg encode subprocess while the Compress video queue runs (§18) |
| RAM idle | ≤ 150 MB |
| RAM during a 50,000-file scan | ≤ 400 MB |
| CPU idle | near zero: no polling loops, no busy timers |
| `/config` size | ≤ 800 MB with default retention, including the 300 MB thumbnail cache |
| Frontend first load | ≤ 300 KB gzipped JavaScript; routes code-split |

Rules that keep it there:

- **Do work once.** A file is parsed, probed and fingerprinted once, keyed on (device, inode, size, mtime). An unchanged file costs one `stat` on later scans.
- **Read little.** Fingerprints read 2 MiB per file. Full hashes run only for fingerprint collisions. ffprobe reads headers and never decodes.
- **Bounded concurrency.** Defaults: 2 ffprobe workers, 1 hashing worker, 4 file-operation workers. Probe and hash subprocesses run at low CPU and IO priority.
- **Streamed and batched.** Directory walks are generators. Database writes are batched (500 rows per transaction). Mapping datasets are stream-parsed into SQLite and the downloaded file is then deleted.
- **Bounded queues.** Discovery never creates one task per file; work is pulled in batches per series (§4.4).
- **Library disks stay asleep.** Staging is watched continuously. Library roots are rescanned only on a schedule (default weekly, off-peak) or on demand, never as a side effect.
- **No stored artwork by default.** Posters load from the source's image host on demand.
- **Retention.** Provider cache: TTL plus a 200 MB cap, oldest evicted first. Journal, change records and deletion audit are permanent. Finished jobs: 14 days. Logs: 10 MB × 5 files. One nightly maintenance task prunes and runs an incremental vacuum.
- **Dependency budget.** No Redis, Celery, Postgres or server-side Node. Every added runtime dependency gets one line of justification in `docs/dependencies.md`.
- **No telemetry.** The app calls only the sources the user enabled.
- **One activity runner.** Work that can take more than about two seconds runs as a job (§20), on the thread that already does that work or on one thread that ends with the job. The runner adds no timer or poll while idle: a waiting job sleeps on a condition. Progress is published at most once a second per job.

---

## 4. Pipeline

Per-file state machine, persisted on every transition, resumable and idempotent:

`discovered → parsed → classified → matched | needs_review → planned → applied | failed | skipped`

### 4.1 Discover

A **watch rule** has: path, category hint (`auto` / `movie` / `tv` / `anime`), recursive flag, target library, action mode, include extensions, ignore patterns (sample, trailer, extras, featurettes), minimum size, stability window (size unchanged for N seconds), rescan interval.

Files are grouped into **release units**: a video plus sidecars sharing its stem, or a folder holding one release. Disc folders are marked `skipped` with a reason.

### 4.2 Parse

Run guessit on the filename and on the parent folder, then merge: the file wins for episode numbers, the folder wins for title and year when the filename is terse.

Anime pre-parser extracts: leading `[Group]`, trailing `[CRC32]`, absolute episode number, version suffix (`v2`), batch ranges.

Output `ParsedName`: title, year, season, episodes[], absolute_episode, episode_title, release_group, resolution, source, video_codec, audio_codec, hdr, edition, part, crc32, language hints.

### 4.3 Classify

First rule that fires wins:

1. Watch-rule hint other than `auto`.
2. Anime score ≥ threshold. Signals: leading group tag, CRC32 tag, absolute numbering without a season, title hit in the local anime title index (§5.5).
3. Season or episode present → `tv`.
4. Otherwise `movie`.

Classification can be changed in the review queue.

### 4.4 Identify

Identification is done **per series, not per file**. Files are grouped into a series group by (category, normalized title, year, parent folder chain). The group is resolved once, then every file in it is placed against the cached episode list with no further network calls. A 1,000-episode show costs the same number of searches as a 12-episode one.

For each group, run the category's ordered source list (§5.1). Primary first; fall through to the next source on no result, error, or low score. Accuracy rules are in §4.8.

**Score (0–100):** title similarity against main, original and alternate titles (normalized, token-set ratio); year within ±1; type match; the claimed episode exists in that source's episode list; runtime within ±10% of ffprobe duration when known.

**Thresholds (configurable):** score ≥ 85 and ≥ 10 points clear of the runner-up → auto-match. Anything else → review queue with the top 5 candidates.

**Memoization:** the group's decision is stored and reused for files that arrive later, so a new episode of a known show needs no search.

### 4.5 Plan

Resolve identity → render destination from the template (§6) → collision check → `Plan{ops[], sidecars[]}`. Dry-run mode stops here and shows the plan.

### 4.6 Apply

- Modes: move, copy, hard link, symlink.
- Same filesystem: atomic rename. Cross filesystem move: copy → verify size (optional hash) → delete source.
- Hard link across devices: configurable fallback (`copy` or `fail`).
- **Never overwrite.** If the destination exists, hand both files to the duplicate engine (§8) as a candidate pair.
- Every operation is journaled. Undo reverses an operation while the files are unchanged.
- Preview mode (§17.1): while it is on, `POST /plans/apply` (Sort this file, Sort all) answers with the exact operations it would run and changes nothing. It sorts only with `preview=false` and the preview's token. That is what "nothing moves until you say so" means from 0.6 on. The watcher never sorts on its own while preview mode is on.
- Every sort is recorded as one change in History (§17.2). Undo of a file removes the folders the sort made once they are empty.

### 4.7 Post

- Sidecars follow the video: subtitles (`.srt .ass .ssa .sub .idx .vtt`, language and `forced` / `sdh` suffixes preserved), `.nfo`, artwork, `.md5`.
- Media-server refresh for the target path: Plex, Jellyfin, Emby.
- Optional generic webhook on applied / needs_review / failed.

### 4.8 Accuracy

**Principle: a wrong sort is worse than a question.** Auto-apply only when the evidence is strong; everything else goes to "Needs you".

**Evidence, strongest first**

1. **Explicit IDs.** A provider ID in the file or folder name (`{tmdb-603}`, `[tvdbid-81189]`, `tt0133093`, `[anidb-69]`) or inside a sibling `.nfo`. Trusted outright; no search.
2. **User rules.** Pins and corrections from earlier reviews (below).
3. **Group consensus.** All files of a series group are judged together: the episode numbers present must exist in the candidate, the highest episode number must fit its episode count, and the group must not put two different files on one episode.
4. **Technical fit.** ffprobe runtime within ±10% of the episode or movie runtime. A file near twice the runtime suggests a double episode.
5. **Title and year.** Similarity against every known title of the candidate: main, original, alternates, and for anime the dataset's synonyms.

**Title normalization** before comparing: case and diacritic folding, punctuation removal, `&` = `and`, roman numerals = digits, release tags stripped, article movement ("Office, The"), and season words for anime entries ("2nd Season", "Season 2", "II", "Part 2", "Cour 2").

**Cases that must be handled explicitly**

| Case | Rule |
| --- | --- |
| Same title, different year (remakes) | Year from file, then folder. No year and more than one candidate → review. |
| Regional versions | A country tag in the name (`US`, `UK`, `JP`) selects the version. |
| Specials and OVAs | Map to season 0 or to their own entry, per the primary source's scheme. Never squeeze into a regular season. |
| Anime absolute numbers | Episode number above the entry's episode count → walk sequel entries (§5.5 relations and offsets) to find the right one. No clean landing → review. |
| Multi-episode files | `E01-E02`, `E01E02`, `01-02` → one file, several episodes. |
| Date-named episodes | `2026.11.27` → match on air date. |
| Title-only episodes | No number → fuzzy match against the series' episode titles; accept only a single clear winner. |
| Multi-part movies, editions | `cd1` / `part 2` are parts; "Director's Cut" is an edition, not a duplicate. |
| Extras, samples, trailers | Never identified as the main feature. |

**Gates before auto-apply.** A group auto-applies only if all hold: score and margin clear the §4.4 thresholds; every claimed episode exists; no collisions inside the group; category agrees with the candidate's type. If more than 5% of a group's files fail a gate, the whole group goes to review as one item.

**Second opinion in the gray zone.** For scores from 70 to 84, resolve the same group on the next enabled source. If external IDs link both answers to one title, auto-apply. If they disagree, review. This spends calls only on uncertain groups.

**Learning from corrections.** A review decision is stored as a `match_rule` (release title or folder → identity) and applied before any search from then on. Users can pin, edit and delete rules in Settings.

**Proof.** A corpus of at least 500 real-world naming patterns (names only, no media) covering movies, TV, anime and junk. The test run reports two numbers and fails below either gate:

- **Precision of auto-applied matches ≥ 99%.**
- **Auto-match rate on well-named files ≥ 90%.**

Names that carry no usable information cannot be identified by any tool; those land in review, which is the designed outcome.

### 4.9 Folders, layout and tidy in place

**Folders the user picks.** The wizard and Settings → Folders ask for:

| Folder | Required | Notes |
| --- | --- | --- |
| Movies | yes | one to start; more can be added |
| TV | yes | |
| Anime | yes | |
| New files | no | zero or more staging folders (watch rules, §4.1) |

- Each is chosen with a **folder browser** (folders only, limited to the browse roots: `/data` in Docker, `MEDIAMASTER_BROWSE_ROOTS` otherwise). Typing a path also works.
- Validation on save: exists, writable, not nested inside another chosen folder. Warn when two folders are on different filesystems (moves become copies and hard links are unavailable).
- Per folder: **Organize in place** (default on for Movies, TV and Anime) and **Deletions allowed** (default off, §8.5).
- **Several folders.** Each category may have any number of folders. At most one folder per category is marked **New titles go here**: a new title goes to the folder that already holds its series, else to the marked folder, else to the category's first folder. Settings refuses two marked folders in one category. The mark is `library_root.new_titles` (§9).

**Layout.** Templates (§6) control names; the nesting is fixed:

```
Movies/  Title (Year)/   Title (Year).ext
TV/      Series (Year)/  Season 01/  Series - S01E01 - Episode Title.ext
TV/      Series (Year)/  Specials/   Series - S00E01 - Episode Title.ext
Anime/   Series (Year)/  Season 01/  Series - S01E01 - Episode Title.ext
```

- Every episode sits in a series folder, inside a season folder. Nothing is left loose in a series folder.
- **Season data comes from the source's episode list, never from the old folder or file name alone.** A file sitting in "Season 2" that the source places in season 3 moves to `Season 03`. Where the name and the source disagree and the group gates (§4.8) do not settle it, the item goes to Needs you.
- The series page (§11.4) shows, per season: episodes expected, present and missing.
- **Anime uses the same Series → Season layout by default.** The entry is identified offline (local dataset), then converted to series, season and episode through the offline mapping (§5.5). The series folder name comes from the mapped series, fetched once and cached. An entry with no mapping is never guessed: it goes to Needs you with the option to keep it as its own series folder. The alternative setting "One folder per entry" follows the source's shape (§5.4).

**Tidy in place.** A folder with Organize in place switched on is both source and destination. A scan compares where each item is with where it belongs and plans the difference:

| Found | Planned action |
| --- | --- |
| Already in the right place with the right name | none; counted as Sorted |
| Right folder, wrong name | rename |
| Episode loose in the series folder or in the wrong season folder | move to the right `Season NN` |
| Episode of another series inside this series folder | move to that series' folder (created if needed) |
| Wrong category (a movie in TV, anime in TV, a series in Movies) | move to the right category folder |
| Same movie or episode twice | hand both to the duplicate engine (§8); nothing is deleted without review |
| Media that cannot be identified | stays where it is and appears in Needs you; an optional setting moves it to `_Unsorted/` in the same folder |
| Samples, extras, leftover non-media files | stay with their video when they share its stem; otherwise listed under Leftovers, never auto-deleted |
| Folders left empty by moves | removed (empty folders only) |

All of it goes through the same plan → preview → apply → journal → undo path (§4.5, §4.6), and preview is on by default (§11.7).

---

## 5. Sources

### 5.1 Selection model

Settings → Sources shows three independent lists: **Movies**, **TV**, **Anime**. Each list is ordered (drag to reorder) and each entry has an enable toggle, credential fields and a Test button.

- The **first enabled source is primary**. It decides the canonical title, the numbering scheme and the ID tag written into folder names.
- The remaining enabled sources are fallbacks for matching and contribute extra external IDs.
- **Anime layout is a separate setting** (§4.9). "Series with seasons" (default) converts entry-style matches to seasons through the offline mapping. "One folder per entry" follows the source's own shape.

### 5.2 Provider interface

```python
class Provider(Protocol):
    id: str                      # "tmdb", "anilist", ...
    categories: set[Category]    # movie / tv / anime
    scheme: NumberingScheme      # SEASONS or ENTRIES (§5.4)
    requires: list[CredentialField]
    attribution: Attribution     # text + link, shown in UI

    async def search(self, title: str, year: int | None, kind: Kind) -> list[Candidate]: ...
    async def details(self, ext_id: str) -> Details: ...
    async def episodes(self, ext_id: str) -> list[EpisodeRef]: ...   # season, episode, absolute, title, air_date
    async def external_ids(self, ext_id: str) -> dict[str, str]: ...
```

Every provider call goes through one HTTP wrapper that provides: per-provider token bucket, `429` / `Retry-After` backoff, SQLite response cache with TTL, circuit breaker (N consecutive failures → degraded for M minutes), identifying User-Agent, key redaction in logs.

### 5.3 Source catalogue

"Checked" means access terms were confirmed on 2026-11-28. Re-confirm each from official docs before writing its client (§16).

| Source | Categories | Scheme | Access | mediamaster rate (§5.7) | Checked |
| --- | --- | --- | --- | --- | --- |
| TMDB | movie, tv, anime | seasons | Free key for non-commercial use, attribution required. Documented ceiling around 40 / s | 20 / s | yes |
| TVDB v4 | tv, anime | seasons | Project key: free with attribution under $50k revenue, or user-supported key plus subscriber PIN. No published rate limit found | 5 / s | yes |
| TVmaze | tv | seasons | No key. CC BY-SA 4.0, attribution required. Published limit: at least 20 per 10 s | 10 per 10 s | yes |
| OMDb | movie | — | Key required | per key tier | **no** |
| Local dataset | anime | entries | No API. anime-offline-database file in `/config` (§5.5) | none | yes |
| AniList | anime | entries | No key for public data. GraphQL. Currently capped at 30 / min | 15 / min | yes |
| AniDB | anime | entries | Registered HTTP client name + version. Lookup by ID only. About 1 per 2 s tolerated | 1 per 4 s, 200 / day | yes |
| MyAnimeList via Jikan v4 | anime | entries | No key. Unofficial scraper API. Reported limit 3 / s and 60 / min | 1 / s and 30 / min | partly |
| Kitsu | anime | entries | No key for reads. JSON:API with episodes and cross-source ID mappings. No published rate limit | 2 / s | partly |

Notes that change the implementation:

- **AniList.** Documented limit is 90 / min, but its docs flag a degraded state capped at 30 / min. Run at 15 and adapt from the `X-RateLimit-*` headers (§5.7).
- **AniDB.** The HTTP API fetches an anime by ID; it has no search. Title search is done offline against the anime-titles dump, which may be downloaded at most once per day. Repeat downloads or request flooding get the client banned. Cache everything, never retry in a loop, keep host and port configurable.
- **TVDB.** v4 keys are per project, not per user. Ship with no key; the user enters their own key and optional PIN.
- **Jikan.** It scrapes MyAnimeList, so treat outages and `429` as normal.
- **Local dataset.** Identifies anime with zero network calls, so it cannot be throttled or banned. It gives title, synonyms, type, episode count, season and year, and cross-IDs to AniList, MyAnimeList, AniDB and Kitsu. It has no episode titles: fetch those lazily by mapped ID from the next enabled online source, once per series, and cache them. An anime missing from the dataset falls through to the next source.
- **Kitsu.** Entry-style, no key, serves episode titles. The limit is unpublished, so keep the limiter conservative and back off on `429`.
- **Defaults on first run.** Movies: TMDB. TV: TMDB, then TVmaze. Anime: local dataset, then Kitsu, then TMDB. Everything else, including AniList, AniDB and Jikan, is off until the user enables it.

### 5.4 Numbering schemes

"Organize according to the selected source" means the library follows the primary source's shape.

| Scheme | Used by | Shape |
| --- | --- | --- |
| `SEASONS` | TMDB, TVDB, TVmaze | one show, numbered seasons, `S01E05` |
| `ENTRIES` | AniList, AniDB, MAL, Kitsu | each cour or season is its own entry with its own title; episodes run 1..N inside it |

Anime is laid out as `SEASONS` by default, whatever the source's own scheme (§4.9). If the user switches the anime layout to "One folder per entry", show a one-time warning: Plex, Jellyfin and Emby default scanners expect `SEASONS`, so an anime-aware agent or plugin is needed on the media-server side.

### 5.5 Anime ID mapping

Local SQLite tables built from datasets **downloaded at runtime into `/config`**. Never commit them to the repo.

| Dataset | Gives | Notes |
| --- | --- | --- |
| `manami-project/anime-offline-database` | Cross-references between MAL, AniDB, AniList, Kitsu; titles and synonyms | About 41,500 entries. Files are published as GitHub release assets. Current README states ODbL (older releases were AGPL-3.0). **The repo was archived read-only on 2026-07-04**, with week 27 of 2026 as the last listed update, so treat it as possibly frozen and confirm at build. |
| `Anime-Lists/anime-lists` | AniDB ↔ TVDB / TMDB / IMDb, with per-season episode offsets | Needed to convert between `ENTRIES` and `SEASONS`. |
| `Fribb/anime-lists` | Automatic merge of the two above as JSON | Simplest single download. Verify it carries the episode offsets; if not, also load Anime-Lists. |

Rules:

- Refresh weekly with a conditional GET; keep the previous copy if the refresh fails.
- Build `anime_title_index` from titles and synonyms. Use it for classification (§4.3) and as the first candidate lookup, before any API call.
- `translate(identity, episode, from_scheme, to_scheme)` returns a mapped episode or an explicit `Unmappable`. `Unmappable` goes to the review queue. Never guess an offset.

### 5.6 Attribution and secrets

- About page and footer list every enabled source with its required credit and link.
- Credentials are encrypted at rest with a key file in `/config`, redacted in API responses and logs.

### 5.7 Staying under every limit

**Goal:** a source never has a reason to throttle mediamaster, at any library size. One scheduler enforces this; every request passes through it and no client may call the network directly.

**What this guarantees and what it cannot.** Staying under published limits is guaranteed by construction. A source that changes its limits, or enforces unpublished ones, can still answer `429`. The scheduler then adapts on the first such response and does not repeat the burst.

**Rules**

1. **Half-rate ceiling.** Each source runs at no more than half its published limit (the "mediamaster rate" column in §5.3). Where no limit is published, start low.
2. **One queue per source**, with a token bucket, a concurrency cap (default 2) and two lanes: interactive (review searches) ahead of background (scans).
3. **Header-aware.** When a source reports remaining quota, stop sending while a 10% reserve remains and resume at the reset time.
4. **On `429` or `Retry-After`:** pause that source's queue for the stated time, halve its rate, then raise it by 10% per clean minute up to the ceiling. Waiting work is parked, not retried in a loop.
5. **Limiter state is persisted**, so a restart cannot produce a burst.
6. **Hard caps for strict sources.** AniDB: 200 lookups per day and one titles-dump download per 24 hours, both tracked in the database.
7. **Cache first.** Every response is stored. TTLs: search 7 days; ended series and their episode lists 90 days; airing series 24 hours; "not found" 24 hours. Use conditional requests where the source supports them.
8. **Coalescing.** Identical requests in flight share one call.
9. **Fewest-calls endpoints.** Fetch a whole series in as few requests as the source allows (table below).
10. **Offline first for anime.** The local dataset identifies anime with zero calls. With "episode titles in filenames" switched off, anime needs no network at all.

**Cost of one series, by source.** Endpoint details are assumptions to confirm at build (§16).

| Source | Strategy | Calls for 1,000 episodes in 20 seasons |
| --- | --- | --- |
| Local dataset | lookup in SQLite | 0 |
| TMDB | search, then details with seasons appended in batches | about 3 |
| TVmaze | search, then show with episodes embedded | 2 |
| TVDB | search, then episodes in large pages | about 4 |
| Kitsu | by mapped ID, episodes paged | about 51 |
| Jikan | episodes paged | about 11 |
| AniDB | one lookup returns the full episode list | 1 |
| AniList | one query can carry many IDs; episode titles are not taken from it | 1 per 50 series |

**Library-scale check.** A first scan of 500 series through TMDB at 20 requests per second is roughly 1,500 calls, about 75 seconds of request time, then near zero on later scans because of the cache.

**Visibility.** Settings → Sources shows, per source: current rate, calls in the last window against the ceiling, cache hit rate, daily-cap usage, and whether the queue is paused and until when.

---

## 6. Naming

### 6.1 Tokens

`{title} {original_title} {year} {id} {id_source} {season} {episode} {absolute} {episode_title} {resolution} {source} {video_codec} {audio_codec} {audio_channels} {hdr} {edition} {release_group} {audio_langs} {sub_langs} {part} {ext}`

- Format specs: `{season:02d}`.
- Optional segment: `<...>` is dropped when any token inside it is empty, e.g. `{title} ({year})< [{id_source}-{id}]>`.
- Multi-episode files render as `S01E01-E02`.

### 6.2 Presets

Ship presets for Plex, Jellyfin, Emby and Kodi (movies and TV), plus two anime presets:

```
# anime, SEASONS
{title} ({year})/Season {season:02d}/{title} - S{season:02d}E{episode:02d}< - {episode_title}>.{ext}

# anime, ENTRIES
{title} ({year})< [{id_source}-{id}]>/{title} - {episode:02d}< - {episode_title}>.{ext}
```

ID-tag syntax differs by server (Plex uses `{tmdb-123}`, Jellyfin `[tmdbid-123]`); confirm both at build.

The template editor shows a live preview against sample filenames.

### 6.3 Routing rules

Ordered predicates that pick a library root; first match wins. Predicates: category, is anime, certification is kids-rated, resolution ≥ 2160p, primary audio language in / not in list, movie belongs to a collection.

### 6.4 Sanitization

Illegal characters, configurable colon replacement, trailing dots and spaces, Unicode NFC, maximum path length, case-insensitive collision check.

---

## 7. Language

- ffprobe reads the language tag of every audio and subtitle stream; stored per file.
- Exposed as `{audio_langs}` / `{sub_langs}` tokens and as a routing predicate (§6.3).
- External subtitle language is read from the filename suffix (`.en.srt`, `.eng.forced.srt`).
- Tracks tagged `und` or untagged are flagged in the UI. v1 does not guess. Phase 7 optionally adds speech-based detection (faster-whisper) as an opt-in worker.

---

## 8. Duplicates — review, then delete

### 8.1 Definitions

| Kind | Rule |
| --- | --- |
| **Exact** | Same size and same content hash. Size bucket → fingerprint (size + first and last 1 MiB) → full hash only for fingerprint collisions. |
| **Identity** | Different files that resolve to the same identity key. Movie: `(id, edition)`. Episode: `(series id, season, episode)`. Anime: `(entry id, episode)`. Keys are unified across sources through external IDs and §5.5, so `tmdb:603` and `imdb:tt0133093` are one movie. |

**Not duplicates:** hard links to one inode (same `st_dev` + `st_ino`; shown as "linked, no extra space"), a symlink and its target, parts of a multi-part movie, different editions (unless the user opts in), samples / trailers / extras.

### 8.2 Scan

Scopes are library roots, optionally staging. Runs on schedule, on demand, and incrementally whenever §4.6 hits an existing destination. A scan only writes `duplicate_group` rows.

### 8.3 Keeper ranking

Default order, weights configurable: resolution → source (Remux > BluRay > WEB-DL > WEBRip > HDTV > DVD) → HDR / Dolby Vision → preferred video codec → audio (lossless, channels) → has preferred audio language → has preferred subtitle language → bitrate → size. Proper / repack beats the original at the same tier. Ties keep the file that has been in the library longest. The UI shows why each file ranked where it did.

### 8.4 Review

Group status: `open → approved → executed`, or `dismissed` (stored as a permanent exception), or `stale`.

- List sorted by reclaimable space; filters for category, exact-only, resolution difference.
- Per group: side-by-side specs, change keeper, "keep both", approve.
- Bulk approve only for exact duplicates or an explicit filtered selection, behind a typed confirmation that shows file count and total bytes.
- There is no auto-delete setting in v1.

### 8.5 Delete executor

All deletion in the program goes through this one function. Preconditions are checked **at execution time**, not at approval time. Any failure aborts that group and marks it `stale`.

1. Real path is inside a library root that has "deletions allowed" switched on.
2. Size, mtime and fingerprint equal the values recorded by the scan.
3. The keeper still exists, passes the same check, and ffprobe reports a duration > 0.
4. At least one member of the group remains afterwards.
5. A symlink is removed as a link, never its target. For hard-linked files, report that space is freed only when the last link goes.
6. Sidecars: subtitles the keeper lacks are moved to the keeper's stem; the rest are removed; empty parent folders inside the root are pruned.

Then delete and write a `deletion_audit` row: time, path, size, hash, group, keeper path.

**Safety switches**

- Global **dry-run (preview mode) is ON at first install.** While it is on, the executor only lists what it would do (the exact operations, §17.1) and changes nothing, not even a group's status; it runs only with `preview=false` and the preview's token.
- **Quarantine, default on** (called trash mode before 0.6): a removed copy is moved to `<data>/.mediamaster-trash/<date>/<path>` instead of deleted, so History can restore it (§17.4). Every removal is journaled first as `quarantine` (or `delete` with quarantine off), with size, mtime and fingerprint. Switching quarantine off asks first; changes made that way are labelled "Deleted permanently, can't be restored".
- Retention is per file and driven by the journal: a quarantined file is purged only when its change is outside the revert window (§17.3) **and** older than `duplicate_trash_days` (30). The purge goes through the single deleter, is journaled as `delete` and recorded as a `cleanup` change; empty quarantine folders are removed afterwards. It runs nightly while preview mode is off, or from History ("Clear old files from quarantine").
- **Delete from Files** (§19.5) does not depend on the switch above: it always moves the file into quarantine, is journaled first as `remove` with the file's identity, and is one change that can be reverted (§17.3). Retention is unchanged: the rule above is the only way a file leaves quarantine for good.

---

## 9. Data model

SQLite tables:

- **Config:** `setting` (routing rules are the `routing_rules` setting, not a table), `provider_config`, `watch_rule`, `library_root` (category, path, organize_in_place, deletions_allowed, origin, new_titles; `origin` is `folders` for a folder the user picked and `routing` for one a routing rule created), `template`, `user`, `session`
- **Files:** `media_file` (path, dev, inode, size, mtime, fingerprint, full_hash, state, `uid` (32 hex, unique), `parent_uid`), `media_stream` (type, codec, language, channels), `parsed_name`, `lock` (path, kind `file` or `folder`, dev, inode, uid, created_at; a folder lock covers every path below it)
- **Identity:** `identity` (category, primary source + id, title, year, external_ids JSON), `episode_ref`, `match` (file → identity, score, method, decided_by), `review_item`, `series_group`, `match_rule`
- **Operations:** `plan`, `journal_op` (op `move|copy|hardlink|symlink|mkdir|rmdir|nfo|quarantine|delete|restore|uncopy|unhardlink|unsymlink|unnfo|rollback|swap_in|swap_out|aside`, and `movedir`, `setting`, `match`, `lock` (0.8); with `hash`, `undoes` and `unit`, the compress job a row belongs to, and the identity `uid`, `dev`, `inode`, `size`, `mtime`, `fingerprint` (§17.2) and `superseded_by` (0.8)), `change_set` (§17.2), `job` and `job_item` (§20), `size_total` (§20)
- **Compress (§18):** `compress_jobs` (kind video | image, path, out_path, part_path, status, encoder, preset, codec, src_codec, src / out bytes, progress, fps, eta, times, purged_at, error, batch, change_id, op_id), `compress_candidates` (one row per file the Compress scan saw: facts, verdict, state, reason_code and reason, the remembered outcome `last_*`, the Test result, gone)
- **Duplicates:** `duplicate_group`, `duplicate_member`, `duplicate_exception`, `deletion_audit`
- **Sources:** `provider_cache`, `provider_budget`, `anime_mapping`, `anime_episode_offset`, `anime_title_index`

---

## 10. API

REST under `/api/v1`, JSON, session cookie or `X-Api-Key`. Every list endpoint is paginated, filtered and sorted on the server; none returns an unbounded list.

| Group | Endpoints |
| --- | --- |
| System | `GET /health`, `GET /events` (SSE), `GET /summary` (counts per status), `GET /about` |
| Auth | `POST /auth/setup`, `POST /auth/login`, `POST /auth/logout` |
| Sources | `GET /sources`, `PUT /sources/{category}` (order + enabled), `PUT /sources/{id}/credentials`, `POST /sources/{id}/test`, `GET /sources/budget` |
| Watch rules | CRUD `/watch-rules`, `POST /watch-rules/{id}/scan` |
| Libraries | `GET /fs/browse` (folders only, inside the browse roots), CRUD `/libraries`, CRUD `/routing-rules`, CRUD `/templates`, `POST /templates/preview` |
| Files | `GET /files` (filter by state), `GET /files/{id}`, `POST /files/{id}/reprocess`, `GET /files/{id}/thumb`, `GET /files/{id}/frames/{n}`, `GET /files/{id}/stream` (HTTP Range, no transcoding) |
| Titles | `GET /titles` (one row per movie or series, with per-status counts), `GET /titles/{id}` (seasons, episodes, gaps) |
| Match rules | CRUD `/match-rules` |
| Review | `GET /review`, `POST /review/{id}/choose`, `POST /review/{id}/search`, `POST /review/{id}/skip` |
| Operations | `GET /plans`, `POST /plans/apply?preview=&preview_token=`, `GET /journal`, `POST /journal/{id}/undo?whole_batch=&preview=&preview_token=`, `POST /files/{id}/undo?preview=&preview_token=` |
| History | `GET /history?kind=&revertible=&q=&limit=&offset=`, `GET /history/{id}` (with its operations, paginated: `limit`, `offset`), `POST /history/{id}/revert?preview=&preview_token=&with_newer=`, `POST /history/ops/{op_id}/revert?preview=&preview_token=`, `GET /quarantine/summary`, `POST /quarantine/cleanup?preview=&preview_token=`; SSE event `history` whenever a change is created or updated |
| Duplicates | `POST /duplicates/scan`, `GET /duplicates`, `PUT /duplicates/{id}/keeper`, `POST /duplicates/{id}/approve`, `POST /duplicates/{id}/dismiss`, `POST /duplicates/execute?preview=&preview_token=`, `GET /duplicates/audit` |

Every endpoint that changes files takes `preview` (true / false; left out = follow the preview mode setting) and `preview_token`. A preview answers `{preview: true, ops: [{op, src, dst, size, will: "ok" | "refused", reason}], count, preview_token, …}` (§17.1). A real run while preview mode is on needs the token; a token that no longer matches the operations built now gets 409 "Something changed since the preview; preview again".
| Mapping | `GET /mapping/status`, `POST /mapping/refresh` |
| Compress (§18) | `GET /compress/capabilities`, `POST /compress/capabilities/redetect`, `POST /compress/scan` (202; `?wait=true` runs it), `GET /compress/candidates?kind=&state=&q=&sort=&dir=&limit=&offset=`, `POST /compress/test` (≤ 20 videos; `?wait=true`), `POST /compress/jobs?preview=&preview_token=` (`?wait=true` for tests and checks), `GET /compress/jobs?kind=&status=&limit=&offset=`, `POST /compress/pause`, `POST /compress/resume`, `POST /compress/cancel`, `GET /compress/status`, `POST /compress/purge?preview=&preview_token=`; restore through the History endpoints; SSE event `compress` (types capabilities, scan, job, queue, test, totals) |
| Activity (§20) | `GET /activity` (`epoch`, `seq`, `current`, `queued`, `running`, `finished_recent`, `sizes`), `GET /sizes`, `GET /jobs?status=&kind=&limit=&offset=`, `GET /jobs/{id}`, `GET /jobs/{id}/items?state=&outcome=&offset=&limit=`, `POST /jobs/{id}/pause`, `POST /jobs/{id}/resume`, `POST /jobs/{id}/stop` (body `confirm`; 409 `needs_confirm` with the question when the stop throws work away); SSE events `job`, `sizes`, `resync` (every event carries `seq` and `epoch`) |
| Files (§19) | `GET /browse/files`, `GET /browse/folder?path=`, `GET /browse/groups`, `POST /selection/summary`, `POST /items/lock`, `POST /items/rename`, `POST /items/rename_pattern`, `POST /items/delete`, `POST /items/sort`, `POST /items/scan`, `POST /items/duplicates`, `POST /items/check_compress`, `POST /items/test`, `POST /items/compress`, `POST /items/optimize`, `POST /items/restore`, `GET /quarantine`, `GET /prefs/files`, `PUT /prefs/files`, `GET /files/{id}/download` |
| Backup (§17.5) | `POST /backup/export` (202, `{job}`), `GET /backup/export/{job_id}/download`, `POST /backup/import` (the file as the raw body, `application/octet-stream`; 202 with the plan job), `POST /backup/import/{plan_job_id}/plan` (`{rules, folder_map, choices}`), `POST /backup/import/apply` (`{plan_job_id, preview_token, rules, folder_map, choices}`; 409 when the inputs changed since the preview) |
| Changed in 0.8 | `GET /libraries` and `PUT /libraries`: `movie`, `tv`, `anime` and `new` are lists of folders at the top level, and the old string fields are under `folders`; `GET /history` takes `file=<uid>` and `folder=<path>`; the revert routes (`POST /history/{id}/revert`, `POST /history/ops/{op_id}/revert`, the undo routes) no longer refuse an overlap, and `with_newer` is accepted and ignored (§17.3); restore routes `POST /history/{change_id}/restore`, `POST /history/ops/{op_id}/restore`, `POST /quarantine/restore` (§17.4) |

**Which requests are jobs (0.8).** A request that changes files, or reads them for longer than about two seconds, starts a job of a kind in §20 and answers with `{job}`. `?async=true` (or `?wait=false`) answers at once (202); `?wait=true` waits for the job's end and returns the route's old fields with `job` added. As built, the default differs by route: `POST /compress/scan`, `POST /compress/test`, `POST /compress/jobs`, `POST /libraries/{id}/scan`, `POST /watch-rules/{id}/scan`, `POST /organize/run`, `POST /items/scan`, `POST /items/sort`, `POST /items/compress` and `POST /items/optimize` answer at once; `POST /items/rename`, `POST /items/rename_pattern`, `POST /items/delete`, `POST /items/duplicates` and `POST /items/test` wait for the job's end unless sent `?wait=false`; `POST /items/check_compress` waits for its scan; the history, undo, duplicates, quarantine, NFO and dataset routes wait unless sent `?async=true`. Automatic and nightly work shows in the bar with `who` set to `automatic` or `nightly`.

---

## 11. UI

The UI is specified in `UI_SPEC.md` (UI spec v1, 2026-11-28), which replaces the rest of this section. `design/Main.dc.html` and `design/Settings.dc.html` are its reference markup. The state mapping below is kept.

### 11.2 Status language

Internal states (§4) are never shown. The UI uses these words, each with its own icon and color, never color alone:

| Shown as | Meaning | Internal states |
| --- | --- | --- |
| **Waiting** | Found, not yet processed | discovered, parsed, classified |
| **Ready** | Matched; will be sorted (or would be, in preview) | matched, planned |
| **Needs you** | A question only the user can answer | needs_review |
| **Sorted** | In the library | applied |
| **Problem** / **Skipped** | Failed, or deliberately left alone, with the reason in plain words | failed, skipped |

---

## 12. Deployment

```yaml
services:
  mediamaster:
    image: mediamaster:latest
    ports: ["8642:8642"]
    environment:
      PUID: "99"
      PGID: "100"
      UMASK: "002"
      TZ: "America/Chicago"
    volumes:
      - /mnt/user/appdata/mediamaster:/config
      - /mnt/user/data:/data
    restart: unless-stopped
```

Also ship `unraid/mediamaster.xml` (Community Applications template) and a container healthcheck against `/api/v1/health`.

---

## 13. Safety rules

1. Never overwrite a file.
2. Never delete a file outside the executor in §8.5. Its entry points include Compress's `discard_compress_part` (only the `.mm-compress.part` file a job recorded and created itself) and `remove_compressed_output` (Restore: only while the new file is unchanged and the original is still whole in quarantine), and `purge_quarantined` for compress originals (§18). Removing a folder that a move left empty is the only other removal.
3. Never touch a path outside configured roots; resolve real paths before every write or delete.
4. Preview mode (dry-run) is on by default at first install. While it is on, every action that changes files (sorting, duplicate removal, undo, revert, restore, quarantine cleanup, Compress and Purge now) first shows the exact operations and runs only when the user applies that preview; the watcher never acts on its own, and no automatic purge runs.
5. Every write is journaled before it runs.
6. Development and tests run only on generated fixtures, never on a real library.
7. No source is called without its limiter, cache and User-Agent.
8. **Locks.** A file or folder with a lock (§19.3) is not moved, renamed, deleted, sorted, compressed, optimized or written by any planner or executor. The check runs when the plan is made and again when the step runs; a folder lock covers everything below it. A lock changes no file and is no History change.
9. **Pause and Stop never leave a partial file.** A rename is done or not. A copy is written under `.<name>.mm-partial` and renamed in only when complete and checked; Stop discards a copy in progress, and asks first. A compress encode writes its .part and swaps only after the check; Stop sends SIGCONT and then SIGTERM to the encoder and removes the .part through the one deleter. An optimized image exists only under its temporary name until it is swapped in. Pause takes effect between items, and within a few seconds inside a long read or copy; a suspended encode keeps its .part until Resume or Stop.

---

## 14. Testing

- **Fixture generator** (`tools/make_fixtures.py`): builds a staging tree of tiny files with realistic names for movies, TV, anime and junk. A few one-second real videos are made with ffmpeg `lavfi` so ffprobe and language tags can be tested.
- **Golden tests** (`tests/golden/*.yaml`): filename → expected parse → expected destination, per preset. Table-driven so cases are easy to add.
- **Provider tests:** recorded JSON responses replayed with `respx`. No live network in the default run. One opt-in live smoke test per source behind `MEDIAMASTER_LIVE=1`.
- **Executor tests:** one test per precondition in §8.5 proving that a violation deletes nothing. Write these before the executor.
- **History tests (0.6):** each file-changing action in preview mode changes nothing on disk and writes no journal or change row; applying with the token runs exactly the previewed operations; a stale token gets 409; each run is one change with correct counts; the revert window (11 changes: the oldest is refused); reverting a sort restores paths, bytes, folders and DB state; restore from quarantine with its refusals; superseded steps (0.8, in place of overlap and "Revert both"); purge only outside the window and past the day limit; migration backfill and downgrade (`tests/test_history.py`, `tests/test_preview_mode.py`, `tests/test_migration_0009.py`).
- Run tests inside the dev container so hard-link, symlink and inode behavior matches Linux.
- **Accuracy corpus** (`tests/corpus/*.yaml`): at least 500 naming patterns with expected identities. The run prints precision and auto-match rate and fails below the gates in §4.8.
- **Scale fixture:** one series with 1,000 episodes in 20 seasons, and a 500-series library, all as empty files.
- **Budget tests:** run the scale fixture against a fake source that counts and timestamps requests. Assert every rule in §5.7: rate never above the ceiling, one search per series, zero calls on a second scan, `429` pauses and halves.
- **Footprint check** (`tools/measure.sh`): image size, idle RAM, and peak RAM during the scale scan, compared with §3.1.
- **Phase 10 tests** (`tests/test_p10_*.py`, run by `tools/check_phase10.sh` as parts 1 to 5 and 6b): the migrations 0012 to 0014 with their downgrades; the job kinds and the runner's Pause, Stop and restart rules; locks and path claims; live sizes; file identity; locks, rename, delete to quarantine and the quarantine list; the list API and selection; the restore that follows the file; the organization backup; source links; events; the footprint; and static checks of the UI.
- **UI acceptance:** one browser-driven check per item in sections 2 to 5 of `UI_SPEC.md`, run on the scale fixture.
- **Messy-library fixture:** Movies, TV and Anime folders seeded with misplaced items: a movie in TV, anime in TV, an episode in another series' folder, episodes in the wrong season folder and loose in the series folder, wrong names, two copies of one episode, and an unidentifiable file. The expected end tree and the expected Needs-you and duplicate lists are stored beside it.

---

## 15. Build phases

One Claude Code session per phase. Each ends with a single proving check.

| Phase | Builds | Read these sections | Check |
| --- | --- | --- | --- |
| 0 | Repo scaffold, Docker image, settings, auth, health, empty UI shell | 1, 3, 11.1 – 11.3, 12, 13 | `docker compose up`; login works; `/api/v1/health` returns 200; image size within §3.1 |
| 1 | Watch rules, discovery, parsing, fixture generator | 4.1 – 4.3, 14 | golden parse tests pass |
| 2 | HTTP wrapper, TMDB + TVmaze + Kitsu clients, Sources and API keys cards in the `UI_SPEC.md` layout | 5.1 – 5.3, 5.6, 5.7, 16; `UI_SPEC.md` 4 – 6 | provider tests pass on recorded fixtures; budget tests pass |
| 3 | Folder picker, identify, review queue, templates, plan / apply / journal / undo, tidy in place for movies and TV; rebuild the Phase 0 shell into the Browse and Settings screens; thumbnails, stills and playback | 4.4 – 4.9, 6, 11.2; `UI_SPEC.md` | end-to-end on the fixture tree: dry-run plan equals expected tree, then apply, then undo; accuracy gates pass for movies and TV; Browse shows sorted versus left to sort; the messy-library fixture ends in the expected tree for movies and TV |
| 4 | Mapping datasets, local-dataset provider, title index, anime classification, numbering schemes, AniList + AniDB + Jikan + TVDB | 4.3, 5.3 – 5.5, 5.7, 4.8, 4.9, 6.2 | golden anime cases pass, including `ENTRIES ↔ SEASONS` conversion and `Unmappable`; accuracy gates pass for anime; the 1,000-episode scale fixture resolves from the local dataset with zero calls; anime in the messy-library fixture lands in Series → Season folders through the offline mapping |
| 5 | Duplicate scan, ranking, duplicate review in the preview pane's compare view, delete executor, audit | 8, 13; `UI_SPEC.md` 2 | executor precondition tests pass; end-to-end on fixture duplicates in dry-run and live |
| 6 | Language tokens, routing rules, media-server refresh, webhook, Unraid template; its settings as Settings cards | 3.1, 6.3, 7, 4.7, 12; `UI_SPEC.md` 4 – 6 | fixture run routes by language and by 4K; refresh call is mocked and asserted; footprint check within §3.1; UI acceptance checklist passes |
| 7 (optional) | Speech-based language detection, NFO writing, OMDb | 7 | detection test on generated speech samples |
| 8 | Preview mode switch covering every file-changing action, History screen, revert window, restore from quarantine, quarantine on by default | 4.6, 8.5, 10, 13, 17; `UI_SPEC.md` v2 §1, §2, §4, §8 | `tools/check_phase8.sh`: preview changes nothing and the token applies exactly the previewed ops; revert and restore tests; migration backfill; History UI checklist |
| 9 | Compress: video re-encoded to HEVC (AV1 opt-in) with audio, subtitles, attachments and chapters copied bit for bit and verified per file; lossless PNG / JPEG optimization; originals in quarantine, restore from History, retention and Purge now; jellyfin-ffmpeg in the image | 3.1, 13, 17, 18; `COMPRESS_PROMPT.md`; `docs/plans/phase9-plan.md` | `tools/check_phase9.sh`: every verify item holds after a job, restore is byte-identical, skips with reasons, kill / restart / crash mid-swap lose nothing, CPU-mode probe, preview changes nothing, legacy containers become .mkv, images keep pixels and metadata, revert window and retention, live flow over HTTP, footprint; Compress UI checklist |
| 10 | File manager on Files, History and Settings (every action in the Files menu, locks, Delete to quarantine, the Quarantine view, folder sizes); the activity model (jobs, Pause, Resume, Stop, live sizes); restore that follows the file; the organization backup; Compress reached from Files | 3.1, 4.9, 8.5, 9, 10, 13, 14, 17, 18, 19, 20; `UI_SPEC.md` v4 | `tools/check_phase10.sh`: parts 1 to 5 and 6b; the Phase 10 browser checklist of the Files screen (part 6a) is not in the tree |

---

## 16. Verify at build

Confirm from official documentation before coding each item, record the result in `docs/providers.md`, and follow the documentation where it differs from this spec.

- OMDb: key tiers and daily limits (not checked).
- Kitsu: official rate limit and terms (none published that I found; the figure in §5.3 is a conservative choice).
- Jikan: current rate limits and terms (third-party figure only).
- AniList: whether the 30 / min degraded cap is still in force.
- TVDB: current licensing terms; they reserve the right to change them.
- TMDB: current rate-limit guidance.
- anime-offline-database: whether it still updates after the 2026-07-04 archive, whether a successor exists, the current license, and the release asset names.
- Fribb/anime-lists: whether it includes per-season episode offsets.
- Plex and Jellyfin ID-tag syntax for folder names.
- guessit license.
- Fewest-calls endpoints assumed in §5.7: seasons appended per TMDB request, TVmaze embedded episodes, page sizes for TVDB, Kitsu and Jikan, IDs per AniList query.

---

## 17. History

Added in 0.6 (Phase 8). The UI is `UI_SPEC.md` v2 §8.

### 17.1 Background checks for file changes

- Routine previews run in the background. The API keeps `dry_run` (default true) for safe preflight and unattended operations. Bulk confirmations and ambiguous restore choices remain interactive.
- Covered: Sort this file, Sort all, carrying out an approved duplicate deletion, Undo, Revert a change, Restore from quarantine, quarantine cleanup.
- Each action has a plan step and a run step built by the same code (the plan step is never a second implementation). In preview the plan's operations are returned as they are: `{op, src, dst, size, will, reason}`, with `op` one of move, copy, hardlink, symlink, quarantine, delete, restore, putback. Folders made or left empty are not listed. Nothing changes: no file, no journal row, no change row, no DB state.
- The token is a sha256 of the operation list. The UI sends the same request with `preview=false` and the token; the server rebuilds the list and refuses with 409 when it differs. Applying does not turn preview mode off.

### 17.2 Every change is recorded

- `change_set`: id, batch (unique, = `journal_op.batch`), kind (`sort | sort_auto | duplicates | undo | revert | restore | cleanup | compress | rename | remove | import | settings | locks | connection | external`; `rename` is one or several names or a folder, `remove` a Files Delete to quarantine, `import` a backup's import, §17.5), trigger (`user | watcher | maintenance`), title in plain words, counts (JSON: moved, copied, linked, quarantined, deleted, restored, put_back, folders_made, folders_removed, failed, refused; `compressed` for compress changes), status (`done | partial | failed`), created_at, finished_at, reverted_at, reverted_by (→ change_set.id), backfilled.
- Every batch the app runs creates exactly one row, before its first journal row, and finishes it after its last. While a change is running, its counts in the API are read from its rows (what is done so far).
- Every time the API sends is UTC with `Z` (`2026-11-29T15:27:37.159Z`); before 0.7's second review, times read from the database were sent without a zone and a browser read them as local time.
- The duplicate executor journals every removal (`quarantine` / `delete`, with size, mtime and fingerprint) before it runs, and every folder it prunes. Restores, reversals (`move` back, `uncopy`, `unhardlink`, `unsymlink`, `unnfo`), folders made again and purges are journaled too; a reversal row points at the row it reverses (`undoes`).
- Migration 0009 backfills one change per existing batch (`dup-…` = duplicates, else sort) and per deletion-audit group without journal rows, and adds journal rows for past deletions (`quarantine` when the trashed file is still at its computed path, else `delete`). Backfilled changes are never revertible ("Recorded before history existed").
- Phase 10 (migrations 0012 to 0014) records the identity of each file step: a journal row that moves, copies, removes or quarantines a file records `uid`, `dev`, `inode`, `size`, `mtime` and `fingerprint` before it runs (a copy records the new file's identity). A folder move is a `movedir` row whose `uid` is `dir:<dev>-<inode>`; a compress original's `uid` is `orig-<uid>`. A row without a `uid` is a legacy row, followed by its path and proved by size and mtime. `superseded_by` marks the steps of a file that a later restore moved past (§17.3).

### 17.3 Revert window

- Each completed or partially completed change has a seven-day UTC rollback window from completion. An older row without a completion time uses its creation time. The legacy `history_keep` setting no longer limits the window. `GET /history` returns `rollback_days` and each eligible entry includes `rollback_until`. Both History and its detail view page through the permanent journal.
- Sorts, automatic sorts, duplicate removal, undo, rename, remove, import, compression, move-only restores, public media settings, naming templates and item locks support rollback. The server checks eligibility when planning and again when a queued operation starts. Settings are restored only if they still match the recorded value.
- Older records, backfilled records, permanent deletions, reverts, cleanup, quarantine restores and accepted external requests remain visible for audit. A later move, rename or re-sort can be followed by file identity.
- Running changes protect originals until completion. Quarantine cleanup and manual permanent deletion require an expired seven-day hold. A retained original can still be recovered through Quarantine after expiry. Older clients that request permanent removal of suspicious files now send them to quarantine.
- The overlap refusal ("a newer change touched these files", with "Revert both") is replaced in 0.8 by the window and superseded steps (plan §5.5; built by default, C2 and C3, waiting for Jalon). A restore of a file to an earlier place goes straight from where the file is now to that place, as one change. The file's newer steps become `superseded`, and the other files of those changes are not touched. Reverting that restore makes the steps live again. `with_newer` is accepted and ignored.

### 17.4 Reverting

- A revert runs as a new `revert` change (`restore` for duplicates and compress), newest operation first, file by file. One refused file never stops the others; the change is then `partial` and lists each refused file with its reason. Refused files can be tried again ("Put this file back" / "Restore this file") while the change is in the window. When every file is refused nothing runs and the answer is 409 with the reasons.
- move → moved back with `rename_noreplace`; copy, hard link, symlink → the app's own copy removed through the executor, only while the original is in place; quarantine → size, mtime and fingerprint checked, then moved back, missing parent folders made again inside the roots, sidecars and the subtitles moved to the keeper come back too; delete → refused ("deleted permanently").
- Refused, touching nothing, when the file changed since the change, something already sits at the original path, the path is outside the configured roots, or the quarantine copy is gone.
- Compress (0.7): a file's rows are grouped by `journal_op.unit` (the compress job). Newest first, `swap_in` is reversed by setting the compressed file aside in quarantine (`aside`: a rename beside the original's quarantine copy, only while it is unchanged and the original is still whole in quarantine), then `quarantine` as `restore` (the original back at its path, extension included), and last the file set aside is removed through the executor (`swap_out`), only while the original is whole at its path; when the original cannot come back, the compressed file is renamed back to its place. Refused when the compressed file changed: "The compressed file was changed after mediaMaster made it, so it was left alone. The original stays in quarantine." Each file's Restore holds the one quarantine lock (§18.4) and starts only while its rows are still as planned, so a second Restore of the same file, or a purge, cannot run in its middle.
- Quarantine retention (0.7): Phase 8's cleanup never takes compress originals; they follow `compress_keep_originals_days` (§18).
- Folders the original change made are removed once empty (also for Undo of one file at a time).
- DB state follows: a reverted sort puts the file back in its pre-sort state (held, as Undo does); a reverted Undo makes it sorted again and its sort revertible again; a restored duplicate is live again and its group goes back to `open` for review (members still gone leave the group).
- **Restore follows the file (0.8).** A restore (`POST /history/{change_id}/restore`, `POST /history/ops/{op_id}/restore`, `POST /quarantine/restore`, `POST /items/restore`) runs as one `restore` change, as a job. It finds each file in four steps, and the first step that proves the file stops the search: (1) the journal's chain: the file's `uid` rows and the `movedir` rows of its folders, in id order, give the place the app last left the file; (2) proof there: the file exists, its size is the recorded size, and its mtime or its fingerprint is the recorded value; (3) identity among the live rows scanned after that place, by size and fingerprint, when exactly one matches; (4) otherwise not found. A refused file changes nothing. The refusals and their words:

| Case | Words |
| --- | --- |
| Not where it was left, and no scanned file matches it | mediaMaster can't find this file. It is not where it was left and no scanned file matches it. |
| Moved outside the app, and its folder was not scanned since | mediaMaster can't find this file yet. Scan {folder}, then try again. |
| Two or more files match | More than one file matches this one: {list}. Choose which to restore. |
| Size or mtime changed, and no fingerprint proves the file | This file was changed after that change. Confirm that this is the file to restore its name and place. (Confirm restores it.) |
| The copy in quarantine is missing or changed | The copy in quarantine is missing or changed, so it can't be restored. |
| Deleted permanently | This was deleted permanently and can't be restored. |
| Something sits at the original place | Something else is at the original place, so this file is not restored. |
| The original folder is not one of the folders | The original folder is not one of your folders. Restore to… |
| Locked (the file or its original place) | Locked: unlock it first. |
| In use by a running job | In use by a running job: {title}. Wait or stop it. |
| Now on another drive than its earlier place | The file is now on another drive than its earlier place, so it can't be moved back safely. |
| Already at the place the restore would put it | It is already at this name and place. Nothing to do. |
| Original gone, so the sorted file is the only copy | The original is gone, so the sorted file is the only copy; it was left in place. |
| Legacy row that cannot be proved | This change was made before mediaMaster recorded file identities. It can be restored only while the file is still where the change left it. |
| A compressed file's original, through the quarantine restore | Restore original is the way back for this compressed file. |
| Compressed file changed since mediaMaster made it | The compressed file was changed after mediaMaster made it, so it was left alone. The original stays in quarantine. |
| A change with a `restore` row, asked to be reverted | Files brought back from quarantine can't be taken back as one change. To send them to quarantine again, delete them. To put a file back where it was before, use 'Restore this name and place' on an earlier change of that file. |

- A restore of a copy, hard link or symlink that a sort made removes that copy and moves nothing. A file in quarantine is never reversed by a revert; it needs a restore. Restore jobs carry no per-file items.

---

### 17.5 The organization backup

Added in 0.8 (Phase 10). The screen is the History tab (`UI_SPEC.md` v4 §8); the code is `backend/mediamaster/backup/`.

- **File.** One file, `mediamaster-backup-<date>.mmbackup`: gzip-compressed JSON Lines, UTF-8, no media. Its lines are a header (`format` `mediamaster-backup`, `version` 1, `created_at`, `install_id`, the counts and the library folders with their flags), one line per file, one per rule, and a trailer with the SHA-256 of the lines before it. A version this build does not know is refused: "This backup was made by a newer mediaMaster. Update mediaMaster to import it." Limits, refused whole: 512 MiB uncompressed, 64 KiB per line, 4 KiB per string, 4,096 bytes per path.
- **What it holds.** For each file (videos and the sidecars that travel with them; not files in quarantine): `uid`, `parent_uid`, name, category, root and the path below it, status, the match (source, IDs, title, year, season, episode), size, mtime and fingerprint. Rules: the naming pattern and preset (`naming`), the routing rules (`routing_rules`), the Files filters and column order (`files_prefs`), the folder locks (`folder_locks`), and each library folder's flags (`root:<id>:<flag>` for `new_titles`, `organize_in_place` and `deletions_allowed`). Never: media, thumbnails, stills, passwords, API keys, source credentials, sessions, the History list, the journal, or the install's private settings. An import never changes a folder path.
- **Export** (`backup_export`, a reader) writes the file under a temporary name and offers it for download (`GET /backup/export/{job_id}/download`). It changes no file and no setting and is not a History change. The upload is the raw request body, not multipart.
- **Plan** (`backup_plan`, a reader) checks the upload and decides each record's outcome, with its words: already as in the backup; will be moved; match will be put back; not found; in Quarantine now (an import does not take files out of quarantine); several files match (the user picks); something at the target (never overwritten); locked; in use by a running job; another filesystem; not in the backup (left as it is); folder not checked since the backup (scan first). The thirteen outcome keys (`already`, `move`, `match`, `not_found`, `in_quarantine`, `ambiguous`, `refused_target`, `refused_locked`, `refused_busy`, `refused_fs`, `not_in_backup`, `unchecked`, `stale`) are each `job_item`'s `outcome`, paged by `GET /jobs/{id}/items?outcome=`. The preview token covers the file, the rules, the folder map and the choices; an apply that no longer matches is refused: "Something changed since the preview. Preview again."
- **Apply** (`backup_import`, a writer) writes the rules ticked in the preview first, each as its own step (a setting, a library flag, a lock), then puts each file back through the restore step (§17.4), journaled. A routing rule can never add a library folder. It is one change of kind `import`, listing every step. A file that changed since the preview is refused alone as `stale`. Stop between files leaves the files already placed (in History) and the rest untouched; the change is `partial`. The upload is kept for a day or until its apply.
- **Revert of an import** (§17.3) puts every file, match and rule back. A setting changed since the import is left as it is: "This setting was changed after the import, so it is left as it is."

---

## 18. Compress

Added in 0.7 (Phase 9). Design and API contract: `docs/plans/phase9-plan.md` (§5 is the API the UI builds against). Never call the video part "lossless": the labels are "Compress video (audio and subtitles untouched)" and "Optimize images (lossless)".

**The guarantee (Jalon, 2026-11-29T17:35Z: "Ensure compression doesnt lose fps or video quality"; it replaces COMPRESS_PROMPT's 1 % tolerances and its "Smaller" preset that accepted small losses).** A compressed video replaces its original only when the check proves it: every frame is kept with its timing (the same number of decoded frames, every frame at its own time, variable frame rate included, the frame rate fields the same), the picture keeps its format (size, pixel shape, field order, 4:2:0 chroma, no fewer bits, colour primaries / transfer / matrix / range, rotation), and a measured comparison of every frame with the original, in one ffmpeg run that decodes both once, clears **SSIM 0.91 on average and 0.89 on the worst frame, and PSNR 35 dB on average and 33 dB on the worst frame** (thresholds chosen by measurement, plan §6.6; VMAF is reported when ffmpeg has libvmaf but does not decide). Whatever the encoder or preset, a result that fails is discarded and the original is left as it was ("The picture would change visibly (average SSIM 0.865, needed 0.91); the original was left as it was."); what the encoder cannot keep (4:2:2 / 4:4:4, transparency, more than 10 bits, 10-bit with only an 8-bit encoder, closed captions inside the picture) is skipped at scan with the reason.

### 18.1 What it does

- **Video**: only the picture is re-encoded, to HEVC (10-bit Main10 where the encoder can; AV1 opt-in, only when the probe finds a working AV1 encoder; MOV output is always HEVC). Audio, subtitles, attachments and chapters are stream-copied. `.mkv`, `.mp4`, `.m4v` and `.mov` keep their container and name (the extension's case included: `Movie.MKV` stays `Movie.MKV`); `.avi`, `.wmv`, `.flv` and VP8 `.webm` become `.mkv` with the same name. Quality-based rate control only, never a bitrate target. Presets transparent (default) / balanced / smaller only say how hard the encoder tries to save space; none accepts a visible change, every result must pass the same measured check (above), and on grainy video "smaller" is refused more often.
- **Images**: PNG through oxipng (level 4, metadata kept) and JPEG through mozjpeg's lossless optimization (`COPY_MARKERS.ALL`, EXIF kept); same name, same format.
- **Skipped with the reason shown**: already HEVC / AV1 / VP9, HDR or Dolby Vision (always: there is no switch in this version), interlaced, cover art or a second video track (the encode keeps the main picture only, so they would be lost), chroma other than 4:2:0 (4:2:2, 4:4:4, RGB), a transparent layer, more than 10 bits, 10-bit when only an 8-bit encoder works, closed captions carried inside the video stream, no real video track, unreadable, symlinks, hard links, changed in the last 15 minutes, a `.mkv` name already taken, unsupported extensions, `.heic` / `.heif`, animated PNG, 16-bit colour PNG, more than 50 megapixels, and files whose earlier result was "not worth it", failed or restored, until they change (size or mtime).

### 18.2 Encoders

At startup (a background thread; never blocks startup) and on Re-detect, each compiled-in encoder is tried with a real 1-second encode of a test pattern; the first that exits 0 wins: Intel Quick Sync 10-bit, 8-bit, constant QP, NVIDIA, libx265 10-bit, libx265 8-bit. libx265 is "CPU mode: slow". ffmpeg's error text is never used to decide anything. The command forms work in ffmpeg 4.4 and 6.1: `-map 0:V:0` (never `-map 0`), explicit `-disposition` per audio and subtitle stream, `-default_mode passthrough` for Matroska, `-tag:v hvc1` for HEVC in MP4 / MOV, `-fflags +genpts` for legacy containers, libsvtav1 `-crf` or `-rc cqp -qp` from its help text, `-vsync passthrough` (`-fps_mode passthrough` where `ffmpeg -h long` lists it) with `-enc_time_base:v -1` so no frame is added or dropped and timestamps keep the input's time base, `-noautorotate` (the stored picture and its rotation tag are kept), explicit `-color_primaries` / `-color_trc` / `-colorspace` / `-color_range` from the source, and for full-range video `scale=in_range=pc:out_range=pc` so the levels are not squeezed.

### 18.3 The job

Free space ≥ source size or the queue pauses ("disk_full"); the source must still match the scan (size, mtime), and right before the swap it must be exactly as the job started on it (device, inode, size, mtime, ctime, fingerprint), so a rewrite that keeps the size and puts the mtime back is caught; the `.part` (`<final name>.mm-compress.part`, beside the source) is recorded in `compress_jobs.part_path` before it is created with O_EXCL; ffmpeg runs at low CPU and IO priority, one at a time. Verification, all must pass: the output is the codec asked for; same ordered audio / subtitle / attachment layout (type, codec, channels, language, default, forced, attachment name); the same number of video streams, cover art included; same chapter count; the picture format as in the guarantee above and `r_frame_rate` equal; at least `compress_min_saving` % smaller; then the comparison run: the same number of decoded frames (not packets), the video track's length within one frame interval, every frame within half the shortest frame interval of its original time, `avg_frame_rate` within rounding (one frame's duration), SSIM and PSNR above the thresholds (the scores are kept on the job, `quality` in `GET /compress/jobs`); audio and subtitle stream hashes equal (setting, default on; nothing to hash when the source has no audio and no subtitles) (default 10; images `compress_image_min_saving`, default 3; images also pixel-identical with the same text chunks / EXIF). A failed or not-worth-it result discards the `.part` through the executor and leaves the original untouched; it is not tried again until the file changes. Test encodes up to three samples into the config folder (never beside the media), reports their SSIM and PSNR with the size estimate, and removes them.

### 18.4 The swap and History

1. journal `quarantine` → the original is renamed (never copied, never overwriting) into `<data>/.mediamaster-trash/<date>/…`; 2. journal `swap_in` (size, mtime, fingerprint of the new file) → the `.part` is renamed to the final name. The size, mtime and fingerprint of both files are read before step 1. If step 2 fails the original is put back (journaled `rollback`); any other error after step 1 is settled from the disk at once, the same way as at startup (put back, or finished, or, when unclear, nothing more touched; never a deletion). At startup a job left mid-swap is settled from the disk before Phase 8's recovery, and after it a done job whose compressed file is, by its rows, no longer in place (a Restore stopped partway) becomes failed in plain words; jobs left running go back to the queue and only their recorded `.part` is removed (folders are never swept). One `compress` change per uninterrupted queue run ("Compressed 12 videos, saved 4.2 GB"), outside the revert window (§17.3); per-file and whole-run restore through the History endpoints (§17.4); when the compressed file is already gone, Restore still brings the original back. **The purge rule:** an original leaves quarantine for good only when the compressed file that replaces it is provably in place (its `swap_in` row done, the file there, followed through later moves, unchanged since the swap) and the job is done; this holds for the nightly purge, keep = 0 and "Purge now". Every other original stays in quarantine and History can restore it. **One lock:** every code path that removes an original from quarantine or removes a compressed file (the purges, the end of a Restore, a job's `.part`) takes one per-process lock and checks its precondition again under it, immediately before the removal; the swap, its settling and each file's Restore hold the same lock, so a purge and a Restore of the same file cannot interleave (the list of callers is plan §2.1). At startup a settled swap whose rollback had run but whose rows had not is "put back" (not unclear), and a Restore stopped right after the original's rename is finished (the job becomes restored; the compressed file set aside is removed).

### 18.5 Queues, retention, settings

One video worker thread (Tests run on it between jobs), an image pool of two threads, a manual scan (at most 2 ffprobe at a time); idle cost three sleeping threads, the image libraries are not imported until used. Pause lets the file in progress finish; Cancel stops it. A run window (`compress_window`, default always) delays new files. While preview mode is on, a queued file starts and is swapped only with the user's say-so (queued by the preview's Apply, or already queued when the user pressed Resume while preview mode was on); other queued files wait, and the queue says so (`paused_reason: "preview"`). Switching preview mode on ends every earlier say-so. One file has at most one active job; the preview token also covers the preset, the codec and the keep-originals days. `compress_keep_originals_days` (default 7): nightly maintenance purges originals older than N days (minimum 7), -1 only through "Purge now" once the seven-day hold expires; while preview mode is on no automatic purge runs. Settings: `compress_codec`, `compress_preset`, `compress_min_saving`, `compress_window`, `compress_verify_hashes`, `compress_keep_originals_days`, `compress_images`, `compress_image_min_saving`.

### 18.6 Deployment

The image ships jellyfin-ffmpeg (`hevc_qsv` with Intel's media driver, libx265, libsvtav1); pass the GPU with `--device /dev/dri:/dev/dri` (the entrypoint adds the render device's group to the app's user) and mount the media read-write. `--build-arg FFMPEG=static` keeps the static ffmpeg without Quick Sync. The tested local Linux image was 720 MB on disk, above the 400 MB target. Its saved Docker archive was 177 MB. The default fast profile and the optional efficient profile are documented in README.md.

### 18.7 Reached from Files (0.8)

- The Compress actions are in the Files menu: Check what can be made smaller, Test compression, Compress video (audio and subtitles untouched), Optimize images (lossless), and Restore original. The candidates are the compress views of Files (`/?view=compress&kind=video`, `kind=image`); `/compress` redirects there. The queue and each run are jobs in the activity bar (§20). Purge now is on Settings › Compress and runs as a `quarantine_clear` job (`POST /compress/purge`).
- Restore original follows the file (§17.4): the compressed file and its original are found by the journal's chain, so a rename or a folder move made after the swap does not stop it. A compressed original is restored only by Restore original, not by the quarantine restore.

---

## 19. Files

Added in 0.8 (Phase 10). The screen is `UI_SPEC.md` v4 §2. Every action is in the Files menu.

### 19.1 Layout and the menu

- The header links are Files, History and Settings, and nothing else. The sub-header on every tab shows TV, Movies, Anime, New files (only when a New files folder is set) and Quarantine, each with its live size (`GET /sizes`); each figure opens its view. The activity bar sits under it on every tab (§20).
- The sidebar lists the folders with their counts and sizes. The list has one row per file with its status, and the pane shows one file.
- Every action is in the right-click menu. It also opens with Shift+F10, from "More actions" on a row, and from "Actions" in the list header and the pane. Items that do not apply are shown disabled with the reason.
- The list order (name, size, changed, status, saving) and the filters (status, locked, library, folder) are applied by the server (`GET /browse/files`, `GET /browse/folder`, `GET /browse/groups`).

### 19.2 Rename

- **Rename** (F2, one file) and **Rename to the naming pattern** (several files, or a folder, with a preview) are jobs of kind `rename` and `rename_pattern`.
- A name is never overwritten (`rename_noreplace`). Each rename is journaled before it runs, with the file's identity, in one change of kind `rename` (§17.2) that can be reverted (§17.3).
- A case-only rename runs in two steps through a hidden name in the same folder. A folder rename moves its rows and locks in one transaction and needs `renameat2`; without it the rename is refused.
- A locked file is skipped with "Locked: unlock it first."

### 19.3 Lock

- **Lock** and **Unlock** (`POST /items/lock`) apply to files and to folders. A folder lock covers everything below it, including files added later.
- A lock changes no file and is no History change, so it needs no preview. Every planner and executor checks it (§13, rule 8).

### 19.4 Download

- **Download** (one file) is `GET /files/{file_id}/download`: the original file as an attachment, with HTTP Range. Only files the database knows, whose real path is inside a configured folder. No archives. Folders cannot be downloaded.

### 19.5 Delete and the Quarantine view

- **Delete** (Del; a job of kind `delete`) moves each file into the quarantine folder of its own library or New files folder, through `rename_noreplace`, journaled first (§8.5). A menu Delete never removes a file for good; only the retention rule in §8.5 does. It is one change of kind `remove`, revertible (§17.3).
- The Quarantine view is `/?view=quarantine` (`/quarantine` redirects there). It lists what quarantine holds (`GET /quarantine`): recorded files from the journal, and files in `.mediamaster-trash` folders with no journal row, which are read-only with the words "No record of where this came from". Its menu offers Restore and Restore to… (a folder), both through the restore that follows the file (§17.4). Clearing old files is in Settings.

### 19.6 Show history

- **Show history** opens History filtered to the file (`GET /history?file=<uid>`).

### 19.7 Optional Sonarr and Radarr connections

- The authenticated administration API under `/api/v1/arr` tests and stores each manager's base URL and encrypted key. The browser receives the URL and connection state. A change of address requires the key again.
- The details pane and Files menu compare the matched title with Sonarr episodes or a Radarr collection. A missing entry is grey and clickable. It has no file ID and cannot participate in file selections or bulk actions. Adding an untracked collection member requires an explicit choice of Radarr preset and root folder and leaves monitoring and automatic search off.
- A search compares one episode or movie using a quality profile, audio language and optional subtitle label. An upgrade must rank higher in quality or improve the custom format score at the same quality rank. Results disallowed by the manager or upgrade settings can be shown for comparison only.
- Confirmation consumes one short-lived search ticket. The server checks the connection, identity, file, locks, queue and preset again before sending the selected release to the manager. Download and import are managed externally and cannot be undone by Media Master.

---

## 20. Activity

Added in 0.8 (Phase 10). The code is `backend/mediamaster/activity/` (the registry `kinds.py`, the runner, the recovery) and `sizes.py`. The bar is `UI_SPEC.md` v4 §2.2.

### 20.1 The model

- Every piece of work that can take more than about two seconds is a **job**, whoever started it (`you`, `automatic` or `nightly`). A `job` row is one job; a `job_item` row is one unit of its plan (a file to move, a file to encode, a folder to remove, a rule to put back). A job's `status` is `queued`, `counting`, `running`, `pausing`, `paused`, `stopping`, `done`, `stopped` or `failed`. `100 %` appears only with `done`.
- The registry holds 26 kinds. Each is a **writer** (it changes files: it takes the folder locks of its keys, `lr:<library root id>` and `wr:<watch rule id>`, in sorted order, and claims its paths until it ends) or a **reader** (it reads files or writes rows only; at most one per kind per key). The compress queue changes files without a folder lock and claims its own paths.
- Pause and Stop act at the next boundary: a reader between files and during long reads, a writer between items, a copy between 4 MiB chunks. A compress encode is paused by suspending its recorded encoder (SIGSTOP on POSIX) and continued by Resume (SIGCONT). Pause is not offered while a compress file is checked. Stop asks first when it throws work away (a copy in progress, an encode with progress, an image in progress). Pause and Resume never ask.
- The bar shows the current job, the queued jobs and the recently finished ones (`GET /activity`); each waiting or running job has Pause, Resume and Stop. Stop on a queued job removes it from the queue. Nothing in the bar starts work. A page reload shows the same job and numbers.
- Restart: at start-up the orphan encoders are ended first, then compress recovery, history recovery and job recovery. A writer that was running comes back `paused` with "The app restarted. Resume continues." A reader comes back `stopped`. Undo, revert and restore come back `stopped` ("start it again"). Speech detection continues by itself when its setting is on.
- Events: the `job` event carries the whole job, at most once a second per job. Every event carries `seq` and `epoch`. A subscriber whose queue overflows receives `resync` and reloads `GET /activity`.

### 20.2 Kinds in brief

| Kinds | Writer or reader | Pause | Stop | After a restart |
| --- | --- | --- | --- | --- |
| `scan`, `identify`, `duplicates_scan`, `compress_scan`, `speech`, `backup_plan`, `backup_export` | reader | yes, between files or records, or during a hash | yes; what was done is kept (an export's temporary file is removed) | `stopped` (`speech` continues when its setting is on) |
| `sort`, `sort_auto` | writer | yes, after the file being moved | yes, after the file being moved; a copy in progress asks first | `paused` |
| `undo`, `revert`, `restore` | writer | yes, between steps | yes, after the step in progress | `stopped` |
| `rename`, `rename_pattern`, `delete`, `duplicates_remove`, `quarantine_clear`, `nfo`, `optimize_images`, `backup_import` | writer | yes, between files | yes, after the file in progress | `paused` |
| `compress_video` | reader while encoding; writer for the swap | yes: suspends the encoder; not during a check | yes; the unfinished file is discarded and the original is not touched; asks first | `paused` |
| `compress_test` | reader | yes, the sample encode; not during the check | yes; the samples are removed | `stopped` |
| `speech_model`, `dataset_refresh` | reader (downloads) | no | no | `stopped` |
| `maintenance`, `probe` | writer (rows only), reader | no | no | `stopped` |

### 20.3 Sizes

- `size_total` holds the figures by `scope` (`folder`, `library`, `quarantine`, `all`) and `key`: `files`, `bytes`, `other_files`, `other_bytes` and `checked_at`.
- A folder's figures are running sums. A journal row that becomes `done` adds or removes its bytes in the same transaction; a row written but not yet done changes nothing. A scan sets a folder's figures from what its walk saw (tracked files, and untracked files as "other") and sets `checked_at`. `library` and `all` are sums of the folder rows. A `quarantine` row that is `done` counts in quarantine; a `restore` or `delete` row that is `done` takes it out.
- Reading sizes lists no directory. `GET /sizes` and the `sizes` part of `GET /activity` read the table only. The sub-header and the sidebar show these figures, and a `sizes` event updates them without a reload.
