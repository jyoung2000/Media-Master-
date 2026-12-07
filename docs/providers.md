# Metadata sources: what the documentation says

Checked 2026-11-28 for Phase 2 (SPEC §16). **How it was checked:** api.themoviedb.org,
api.tvmaze.com, kitsu.app and kitsu.io are refused by the build workspace's egress proxy,
and direct page fetching is refused too. The official pages below were therefore **read
through web-search results** (titles, snippets and quoted passages), not fetched. Every
entry and every replay fixture in `tests/fixtures/` is **synthetic, not live-verified**.
Run `MEDIAMASTER_LIVE=1 TMDB_API_KEY=… uv run pytest tests/test_live_sources.py -v` on a
machine that can reach the hosts to verify the shapes.

## TMDB (built) — synthetic, not live-verified

- Docs: https://developer.themoviedb.org/docs/getting-started,
  https://developer.themoviedb.org/docs/rate-limiting (listed in results, text not shown),
  https://developer.themoviedb.org/reference/movie-details (append_to_response),
  staff answers on https://www.themoviedb.org/talk/6558fa627f054018d5168d91 and
  https://www.themoviedb.org/talk/5300a7e0c3a36840062dd1e4.
- Authentication: free API key (v3 `api_key` query parameter) or v4 read access token
  (`Authorization: Bearer`). The client supports both; a value starting `eyJ` is sent as a
  bearer token. No `TMDB_API_KEY` was available in this build, so TMDB is not live-verified.
- Rate limits: the old 40 requests / 10 s limit was removed on 2019-12-16. Staff describe the
  current upper limit as "around 50 per second" in one answer and "approx. 40 requests per
  second by IP address" in a later one, and say it can change; respect `429`. No daily cap.
  mediamaster runs at 20 / s (half of the lower figure), as in SPEC §5.3. No deviation.
- `append_to_response`: at most 20 items per request (reference page). Seasons are appended
  as `season/N`, 20 per request. Appended items do not count extra toward the limit (2014
  staff answer; may be outdated).
- Terms: non-commercial use with attribution ("This product uses the TMDB API but is not
  endorsed or certified by TMDB."). The attribution and logo requirement was **not** shown in
  the search results; the text used is the one SPEC §5.3 assumes. Confirm on the live site.

## TVmaze (built) — public API verified for the anime and TV preview paths

- Docs: https://www.tvmaze.com/api, https://www.tvmaze.com/api/plans.
- Authentication: none for the public API.
- Rate limits: "at least 20 calls every 10 seconds per IP address"; excess returns `429`, back
  off and retry after a short pause. Rate limiting happens on the backend, not the edge cache,
  so cached endpoints rarely hit it. Paid tiers: 40 or 80 calls per key. TV and anime
  share one scheduler queue: one request at a time, at most 5 per 10 seconds (one every
  two seconds), with persistent cache, coalescing, and a persisted cooldown after `429`.
  The provider explicitly allows temporarily stricter limits: no client can promise
  never to receive `429`, particularly behind a shared IP. The scheduler respects
  `Retry-After`, reduces its own pace on `429`, and never evades an upstream limit.
- Terms: data licensed CC BY-SA; any use (commercial included) with credit linking back to
  TVmaze and ShareAlike compliance.
- Endpoints used: `/search/shows?q=`, `/shows/{id}?embed=episodes` (one call for a whole
  series; embedded episodes exclude specials, which need `/shows/{id}/episodes?specials=1`).

## Kitsu (built) — synthetic, not live-verified

- Docs: https://hummingbird-me.github.io/api-docs/ (OpenAPI, being converted from the legacy
  Apiary docs at https://kitsu.docs.apiary.io/), https://github.com/hummingbird-me/api-docs.
- Authentication: none for reads; OAuth only for writes.
- Rate limits: **none published** (only third-party wrappers' self-imposed caps of about
  10 / s and reports of throttling on aggressive clients). mediamaster keeps SPEC's
  conservative 2 / s and backs off on `429`. No deviation.
- Terms: no API terms found in the results. Attribution shown as "Anime data from Kitsu."
- Shape: JSON:API (`Accept: application/vnd.api+json`), `filter[text]` search,
  `page[limit]` / `page[offset]` paging with `links.next` and `meta.count`; episodes at
  `/anime/{id}/episodes` (20 per page); cross-IDs at `/anime/{id}?include=mappings`
  (`externalSite`, `externalId`).
- **Base URL deviation:** SPEC does not name a host. Kitsu moved from kitsu.io to kitsu.app;
  the default is `https://kitsu.app/api/edge` and can be changed with
  `MEDIAMASTER_KITSU_BASE_URL`. Not verified live.

## Not yet checked (later phases)

Plex/Jellyfin ID tags, guessit license: SPEC §16 items for later phases (AniList,
AniDB, Jikan, TVDB, anime-offline-database and the anime mapping lists: see Phase 4 below;
OMDb: see its own section at the end).

## Phase 3 (2026-11-28)

- **Media-server ID tags in folder names** (SPEC §6.2, §16): presets use Plex `{tmdb-603}`,
  Jellyfin `[tmdbid-603]`, Emby `[tmdbid=603]`, Kodi none. Written from memory: web search was
  not permitted in the build session. **Not verified against the official docs.** Confirm before
  release; the default preset "Plain" adds no tag.
- **TMDB `/find/{external_id}?external_source=imdb_id|tvdb_id`** is used for IMDb / TVDB IDs found
  in names (SPEC §4.8 evidence 1). Shape is from memory, served by the synthetic test world
  (`tests/fakeworld.py`); not live-verified.
- Identify tests run the real TMDB and TVmaze clients on the real scheduler against a synthetic
  catalogue (`tests/corpus/catalogue.json`): real titles and years; IDs (except a few well-known
  TMDB ones), episode counts and episode titles are made up.

## Phase 4 sources (2026-11-28)

**How it was checked:** graphql.anilist.co, anidb.net / api.anidb.net, api.jikan.moe and
api4.thetvdb.com are not reachable from the build workspace, and page fetching is refused.
The official pages below were **read through web-search results** (titles, snippets and
quoted passages) on 2026-11-28, **not fetched**. Every entry and every fixture under
`tests/fixtures/{anilist,anidb,jikan,tvdb}/` is **synthetic, not live-verified**. Run the
opt-in smoke tests (`tests/test_live_sources.py`, `MEDIAMASTER_LIVE=1`) to verify.

### AniList (built) — synthetic, not live-verified

- Docs: https://docs.anilist.co/guide/rate-limiting, https://docs.anilist.co/guide/terms-of-use,
  https://docs.anilist.co/reference/query, https://docs.anilist.co/guide/graphql/pagination,
  https://docs.anilist.co/guide/graphql/queries/media.
- Authentication: none for public media data (OAuth only for user data).
- Rate limits: 90 requests / min normally; the same page says the API is **currently in a
  degraded state limited to 30 / min** (still shown on 2026-11-28, so SPEC §16's question is
  answered "yes, as far as the cached page shows"). Responses carry `X-RateLimit-Limit` and
  `X-RateLimit-Remaining`; going over gives a 1-minute timeout with `429`, `Retry-After`
  (seconds) and `X-RateLimit-Reset` (Unix time). A separate burst limiter exists. AniList may
  lower limits further during outages. mediamaster: 15 / min (half of 30) and the scheduler's
  header reserve and `Retry-After` handling. No deviation.
- Terms: free (no permission needed) for apps earning under $150 / month; above that a
  commercial license. No backup / data-storage use, no hoarding or mass collection, no use in
  competing list / tracker services. mediamaster caches only what a library needs.
- Batching: root `Page(perPage:)` maximum is 50; `id_in` accepts many ids. `details_many()`
  sends at most 50 ids per query, so SPEC §5.7's "1 per 50 series" holds.
- Shape: POST `{"query", "variables"}` to `https://graphql.anilist.co`
  (`MEDIAMASTER_ANILIST_BASE_URL`); `Page.media(search:, type: ANIME)`, `Media(id:)`
  (`404` with `errors[]` when missing). AniList has no episode titles; `episodes()` returns
  numbered entries only. Cross-IDs: AniList id and `idMal`.

### AniDB (built) — synthetic, not live-verified

- Docs: https://wiki.anidb.net/HTTP_API_Definition, https://wiki.anidb.net/API (data dumps),
  forum threads https://anidb.net/forum/thread/818569 (titles dump),
  https://anidb.net/forum/thread/78853 (pacing), https://anidb.net/forum/thread/48863
  ("Client Values Missing or Invalid"), https://anidb.net/post488014 (ban decay).
- Authentication: every request needs a registered `client`, `clientver` and `protover=1`
  (`http://api.anidb.net:9001/httpapi?request=anime&aid=…`). Host and port are settings.
- Rate limits: heavy local caching required; requesting the same dataset several times a day
  or flooding gets the client banned; at most one page every two seconds. Bans have no fixed
  length: they decay, typically after about 24 hours without access, and further requests
  extend them. mediamaster: 1 per 4 s, concurrency 1, 200 lookups / day, all responses
  cached (90 days ended, 24 h airing). No deviation.
- Errors: the HTTP API does **not** use HTTP status codes; an error is an XML body with one
  tag, e.g. `<error>Banned</error>`. mediamaster gives such a body a TTL of 0 (never served
  from the cache), never retries it, and pauses the AniDB queue: 24 hours on "banned", 1 hour
  otherwise ("Client Values Missing or Invalid" is shown as a bad client name). An
  `<error>Anime not found</error>` body (wording **not** confirmed in the docs) is cached
  for 24 hours as "not found" without a pause.
- Answers are gzip-compressed XML (decompressed by the HTTP layer). DOCTYPE / ENTITY
  declarations are refused before parsing.
- Title search: AniDB has none. The daily anime-titles dump
  (`http://anidb.net/api/anime-titles.dat.gz`, gzip text, `aid|type|lang|title`, `#`
  comment lines; type 1 primary, 2 synonym, 3 short, 4 official) may be fetched **at most
  once per day**. `fetch_titles_dump()` records the 24-hour claim before downloading, so a
  failed download is not retried until the next day; `parse_titles_dump()` reads it for the
  offline title index. A forum user reports a bare `wget` getting `403` while a
  browser-like request worked: not confirmed; watch for it in the live test.
- Test button: answers from the cache when anime 1 was looked up in the last 24 hours, so
  pressing Test repeatedly cannot get the client banned.
- Resource types used for cross-IDs (2 MyAnimeList, 43 IMDb, 44 TMDB) are from memory,
  **not confirmed** in the search results.

### MyAnimeList via Jikan v4 (built) — synthetic, not live-verified

- Docs: https://docs.api.jikan.moe/, https://jikan.moe/.
- Authentication: none; read-only GET requests. Unofficial, open source, not affiliated with
  MyAnimeList; it scrapes public MyAnimeList pages.
- Rate limits: documented as 3 / s and 60 / min, no daily limit; `429` covers both Jikan's
  limit and MyAnimeList limiting Jikan. Jikan caches every request for 24 hours (`Expires`,
  `Last-Modified`). mediamaster: 1 / s and 30 / min (SPEC said "reported"; the official docs
  now confirm the figures). No deviation.
- Terms: the docs say use means agreeing to Jikan's terms of use; the policy text itself did
  not appear in the results. **Not confirmed**; check https://jikan.moe/ before release.
- Endpoints: `/anime?q=&limit=10`, `/anime/{id}/full` (includes `external` links, used for
  the AniDB / AniList / Kitsu / IMDb cross-IDs so no separate `/anime/{id}/external` call is
  needed), `/anime/{id}/episodes?page=N` (100 per page per a secondary report;
  `pagination.has_next_page`), where an episode's `mal_id` is its number.

### TVDB v4 (built) — synthetic, not live-verified; no key available

- Docs: https://thetvdb.github.io/v4-api/ and its spec
  https://github.com/thetvdb/v4-api/blob/main/docs/swagger.yml,
  https://www.thetvdb.com/api-information, https://thetvdb.com/api-information/signup,
  https://support.thetvdb.com/kb/faq.php?id=62 (licensed vs user-supported keys),
  https://support.thetvdb.com/kb/faq.php?id=81, https://www.thetvdb.com/tos.
- Authentication: `POST /login` with `{"apikey"}` plus `"pin"` only for a user-supported
  key; returns `data.token`, a bearer token documented as valid for one month. mediamaster
  keeps it in memory, never in the cache, and logs in again once when a call is refused.
- Rate limits: **none published** (none in any result). mediamaster keeps SPEC's 5 / s.
- Licensing: keys are per project, not per user; every key needs either a commercial license
  or subscriptions enabled for end users. The sign-up page lists a free tier with
  attribution and paid tiers of $1,000 and $10,000 a year; companies over $1M revenue
  contact TVDB; the user subscription (PIN) is $11.99 / year. **SPEC's "$50k revenue"
  threshold did not appear in any result.** Attribution with a direct link is required:
  "TV information and images are provided by TheTVDB.com, but we are not endorsed or
  certified by TheTVDB.com or its affiliates." (now the catalogue's attribution text). TVDB
  may change interfaces, fees or terms without notice.
- Endpoints: `/search?query=&type=series`, `/series/{id}/extended`,
  `/series/{id}/episodes/default?page=N` (pages start at 0; followed until `links.next` is
  empty). Page size not found in the results (SPEC §16 item stays open).


## Offline anime datasets (Phase 4, 2026-11-28) — real data, checked by download

These hosts **are** reachable from the build workspace (github.com release assets and
raw.githubusercontent.com). The files were downloaded once into a temporary directory to
learn their real format; only a hand-trimmed sample is committed
(`tests/fixtures/anime_datasets/`, see `tests/fixtures/README.md`). The GitHub REST API was
refused for this session, so repository metadata (archive flag, latest release tag) was
read from the README and the downloaded files, not from the API.

### anime-offline-database (manami-project) — used

- URL used at runtime: `https://github.com/manami-project/anime-offline-database/releases/latest/download/anime-offline-database.jsonl`
  (`MEDIAMASTER_ANIME_OFFLINE_DB_URL`). The README (2026-11-28) says dataset files moved
  from the repo to releases after 2025-25, with a **latest** release that always holds the
  newest files plus weekly named releases. Assets: `anime-offline-database.jsonl` (first
  line metadata, then one anime per line), `-minified.json`, `.zst` variants and schemas.
  mediamaster uses the plain `.jsonl` (about 62 MB; streamed line by line; `.zst` would
  need a new dependency).
- Still updated? The README badge and the file both say **week 27 [2026]**, `lastUpdate`
  2026-07-04, and nothing newer existed on 2026-11-28: consistent with the archive SPEC
  §5.5 mentions. Treat it as frozen; no successor was named in the README. The weekly
  conditional refresh costs one `304` when nothing changed.
- Licence: **ODbL 1.0 + DbCL 1.0** (file metadata and README). Attribution is shown in the
  source credits.
- Shape used: `sources` (provider URLs → AniDB / AniList / MyAnimeList / Kitsu ids),
  `title`, `synonyms`, `type` (TV, MOVIE, OVA, ONA, SPECIAL, UNKNOWN), `episodes`,
  `status`, `animeSeason.year`, `duration`. About 41,500 entries. Some entries carry none of
  the four ids (only anime-planet, simkl, …); they are ignored for identification.

### Anime-Lists/anime-lists — used

- URL: `https://raw.githubusercontent.com/Anime-Lists/anime-lists/master/anime-list-master.xml`
  (`MEDIAMASTER_ANIME_LISTS_URL`), about 3.5 MB.
- Shape: `<anime anidbid tvdbid defaulttvdbseason episodeoffset tmdbtv tmdbseason
  tmdboffset tmdbid imdbid>` with `<name>` and an optional `<mapping-list>` of
  `<mapping anidbseason tvdbseason|tmdbseason [start end offset]>;a-b;c-d;</mapping>`.
  `tvdbid` can be a word (`movie`, `OVA`, `hentai`, …) for entries with no series;
  `defaulttvdbseason="a"` (75 entries) means "numbered from the start of the show" at TVDB,
  usually with range mappings per season (One Piece, Naruto); TMDB has its own
  `tmdbseason` / `tmdboffset` and ranges, and the two sometimes disagree (Re:Zero season 2
  is TVDB season 2 but TMDB season 1 from episode 27).

### Fribb/anime-lists — checked, not used

- `anime-list-full.json` (about 7.5 MB, 39,846 entries) merges the ids and carries
  `season: {tvdb, tmdb}` and `episode_offset: {tvdb, tmdb}` (695 entries), so it **does**
  carry the per-entry offsets SPEC §16 asks about. It does **not** carry the
  `<mapping-list>` exceptions (explicit episode pairs, per-season ranges for "a" shows)
  and has no titles. mediamaster therefore loads manami (titles, cross-ids) + Anime-Lists
  (mapping) instead: two downloads, nothing guessed. Recorded as a deviation from SPEC §5.5's
  "simplest single download" in session-notes.md.

### Local dataset (built) — offline, real data

- No network at identification time (SPEC §5.7 rule 10). Downloads go through the scheduler
  as source `local` (one queue, circuit breaker, no retry loop), weekly, conditional on
  ETag / Last-Modified; a failed refresh keeps the previous tables and waits a day. The
  downloaded file is removed from `/config/datasets` after it is parsed (the only file
  removal in this code, limited to `*.download` files the app wrote there).
- Tables: `anime_entry`, `anime_title` (title index; keys normalized with season words as
  digits; keys without any Latin letter or digit are not stored), `anime_map`.

## OMDb (built, 2026-11-28) — synthetic, not live-verified

**How it was checked:** the orchestrator read https://www.omdbapi.com/ and
https://www.omdbapi.com/apikey.aspx through web fetch on 2026-11-28. The API host is not
reachable from either build machine, so **nothing was live-verified**, and no key was
available.

What the pages say (digest):

- Data requests: `http://www.omdbapi.com/?apikey=[yourkey]&` (HTTPS works; mediamaster
  uses `https://www.omdbapi.com/`, `MEDIAMASTER_OMDB_BASE_URL`). Poster API
  `http://img.omdbapi.com/?apikey=[yourkey]&` is "only available to patrons": not used.
- By ID or title: `i` (IMDb ID) or `t` (title), one required; `type` movie | series |
  episode; `y` year; `plot` short | full (default short); `r` json | xml; `callback`;
  `v` (default 1, reserved).
- By search: `s` required; `type`, `y`, `r`, `page` (1–100), `callback`, `v`.
- Change log: root-level `totalResults` for paging; `totalSeasons` for series; `Season` /
  `Episode` parameters with `t` or `i`.
- Limits: "FREE! (1,000 daily limit)". Paid tier limits are not stated. No per-second
  limit is published.
- Licence: "All content licensed under CC BY-NC 4.0". "This site is not endorsed by or
  affiliated with IMDb.com." The credit shown in mediamaster: "Movie data from the OMDb API,
  licensed CC BY-NC 4.0. Not endorsed by or affiliated with IMDb.com." linking to
  https://www.omdbapi.com/.

What the client uses (`backend/mediamaster/sources/omdb.py`):

- Movies only. Search: `s=<title>&type=movie[&y=<year>]`, first page only (10 results).
  Details: `i=<IMDb id>&plot=short` (one call; `details()`, `info()` and `external_ids()`
  share it through the cache). `episodes()` is empty. Key: `apikey` query parameter, read
  from the stored credentials (no environment fallback); no key gives "OMDb needs a key.
  Add it under API keys." with no request.
- ext_id: `imdb/<tt id>` (e.g. `imdb/tt1285016`); `external_ids` is `{"imdb": "tt…"}`, so
  folder ID tags and the second-opinion check (shared IMDb id with TMDB) work unchanged.
- Cache: search 7 days; details 90 days once the `Released` date is past, else 24 hours;
  "not found" 24 hours; any other error body is never cached.
- Rate: 1 / s and a daily cap of **500** (half the free tier's 1,000, SPEC §5.7 rule 1),
  enforced and persisted by the scheduler like AniDB's. A paid key does not raise it; change
  the catalogue if needed.
- Off by default and stays off until the user switches it on. Switching it on without a key
  is allowed (as for TVDB): the row says "Needs a key, add it below", identification skips
  it, and Test answers `no_key`.

**Unverified, from memory (not stated on the pages):** the response field names (`Title`,
`Year`, `imdbID`, `Type`, `Runtime` as "148 min", `Plot`, `Language`, `Country`, `Genre`,
`Rated`, `Released`, `Ratings` as `[{Source, Value}]`, `imdbRating`, `Search`,
`Response`), "N/A" for missing values, the year-range form "2010–2013", and the error
strings ("Movie not found!", "Incorrect IMDb ID.", "Invalid API key!", "Request limit
reached!") with `{"Response": "False", "Error": …}` at HTTP 200.

**HTTP 401 shapes (from memory, not live-verified):** OMDb is remembered to answer an
exhausted daily quota with HTTP 401 and `{"Response":"False","Error":"Request limit
reached!"}`, and a bad key with HTTP 401 and `"Invalid API key!"`. The client gives the same
outcome for HTTP 200 and 401 carrying these bodies: "Request limit reached!" marks the
scheduler's daily cap as used for the day (UTC, persisted), so no further request goes out
until midnight UTC, it is never reported as a bad key and never retried; "Invalid API key!"
is reported as "OMDb did not accept the key." (Test answers `bad_key`). The scheduler hands
the 401 body (never cached) to the client for this. Fixtures `limit_reached_401.json` and
`invalid_key_401.json` are synthetic. The fixtures under `tests/fixtures/omdb/` are
hand-written from the same memory. Run
`MEDIAMASTER_LIVE=1 OMDB_API_KEY=… uv run pytest tests/test_live_sources.py -k omdb -v`
to check.

## Anime scraper (TVmaze)

The **Anime metadata scraper** card in Settings searches and retrieves series, numbered seasons, episode titles and air dates from TVmaze’s public API. It accepts only shows tagged both `Animation` and `Anime`, so a same-name live-action adaptation is not an anime match. Downloads are demand-driven, not a crawl of every show. It needs no API key and uses the existing TVmaze rate-limit queue and persistent response cache, shared with ordinary TV lookups. TVmaze data is attributed under CC BY-SA 4.0. Official API: https://www.tvmaze.com/api.

Choose **Use for anime matching** to explicitly make the scraper the first anime source. Other enabled sources stay enabled as fallbacks. If it is not selected first, the established local-first anime mapping behavior stays unchanged. The scraper uses TVmaze-native season numbering, not a conversion claiming it matches TMDB or TheTVDB. Episode-list gaps, duplicates, and missing seasons are refused rather than shifting absolute episode numbers. Unnumbered specials are not assigned invented numbers; missing titles or dates stay missing. Numbered ordinary episodes feed the existing identity, episode, placement, and naming models. Previewing metadata never moves library files.

Jikan/MyAnimeList and Anime-Lists remain available for entry-based anime and alternate numbering. Jikan was unreachable from both the Windows host and Unraid container during implementation; it is not presented as live-verified. The TVmaze integration was chosen after the official API returned anime series/episodes on both machines. Tests use explicitly synthetic responses for failure cases, separate from the real-provider smoke check.

## Keyless TV and movie previews

**Settings → TV metadata scraper** searches TVmaze's public structured API. Selecting a
series previews native season and episode numbers, titles, and air dates. One embedded
show request retrieves the episode list and shares the anime scraper's TVmaze cache
and paced queue. Unnumbered specials are omitted rather than invented; duplicate or
invalid regular episode numbers are refused in the preview. **Use for TV matching**
moves the existing `tvmaze` source to the front without switching off the others;
the ordinary TV matching and naming pipeline uses the same provider.

**Settings → Movie metadata (local IMDb)** searches the *already installed* official
IMDb index. This is an offline dataset lookup, **not HTML scraping or a live IMDb API**;
there are no per-movie network requests to rate-limit. It includes titles, original
titles, years and runtime, but no plots, cast, or artwork. If the dataset is not
installed, the card points users to the IMDb installation card instead of enabling a
broken primary source. **Use for movie matching** moves existing `imdb` to the front;
other enabled movie sources remain fallbacks. IMDb's free datasets are for personal,
non-commercial use. Previewing either source never changes media files or dataset files.

Both preview routes require authentication, accept bounded searches and fixed-format
IDs, and never take a user-supplied host/URL. They use the existing provider pipeline
and do not create new provider identities or a second upstream request allowance.

## More metadata sources and credential storage

- **Settings → Sources** has official setup or documentation links. Trakt uses your app’s Client ID, not a Client Secret. MovieMeter uses a key from its developer registration form and currently supports movie lookups in mediaMaster. New sources start off so upgrades do not change your lookup order.
- **IMDb (local dataset)** requires no key for lookups. Open **Settings → IMDb dataset** for installation, storage, and refresh controls. The default is `/config/datasets/imdb`, with a daily check at 02:00 in the container timezone. Choose a dedicated, writable folder on a persistent mount outside all library and watch folders. Save changes and choose **Download and install** or **Update now**. Each successful index becomes active as one unit; a failed update leaves the prior index in use. The updater retains the previous generation, so allow room for multiple copies during a refresh. Enable IMDb in Sources for Movies or TV to use it. The official files are for personal, non-commercial use and supply title and episode metadata, not artwork or plots.
- Keys saved in Settings are encrypted in `/config/mediamaster.db`. Keep the same `/config` mount when stopping, upgrading, or recreating the container. Back up both `mediamaster.db` and `secret.key` together. Losing either can make the saved keys unrecoverable. Do not share the backup.
- tinyMediaManager can use its own registered app key for TMDB; that does not make TMDB keyless for other apps. TVmaze has a public API that needs no key. MPDB.TV is a private scraper and is not integrated. Universal is tinyMediaManager’s field-by-field combination of other scrapers, not a metadata feed; mediaMaster offers ordered fallbacks, not Universal’s field-by-field merge.

## NFO files (Phase 7)

Read by the orchestrator through web fetch on 2026-11-28 (this build could not open the pages itself):
Kodi wiki https://kodi.wiki/view/NFO_files/Movies, https://kodi.wiki/view/NFO_files/TV_shows, https://kodi.wiki/view/NFO_files/Episodes;
Jellyfin https://jellyfin.org/docs/general/server/metadata/nfo; Plex https://support.plex.tv/articles/using-nfo-metadata-files-with-plex/.

- Declaration in the examples: `<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>`; files are UTF-8.
- Movies: `<VideoFileName>.nfo` next to the video (Kodi's recommendation; Jellyfin and Plex read it too; `movie.nfo` is the alternative). Root `<movie>`, only `<title>` required. `<year>` is deprecated in favour of `<premiered>` (yyyy-mm-dd). Also `<originaltitle>`, `<plot>`. IDs: `<uniqueid type="tmdb" default="true">…</uniqueid>`, `<uniqueid type="imdb">…</uniqueid>`; types imdb, tmdb, tvdb; exactly one `default="true"`.
- TV shows: `tvshow.nfo` in the show's root folder, root `<tvshow>`, `<title>` required, same uniqueid syntax.
- Episodes: `<VideoFileName>.nfo` beside each episode, root `<episodedetails>`: `<title>`, `<season>`, `<episode>`, `<aired>` (yyyy-mm-dd), `<uniqueid>`. Multi-episode files: Kodi 21 and below and Plex read stacked `<episodedetails>` blocks in one NFO; Kodi 22+ no longer supports stacked blocks and wants one NFO per episode.
- Jellyfin reads `<uniqueid type="…">` and `<imdbid>` / `<tmdbid>` / `<tvdbid>`, also `season.nfo`; NFO data takes priority over its remote providers. Plex needs PMS 1.43.1+ with the "Plex NFO Movie" / "Plex NFO Series" agent, prefers `<uniqueid>`, falls back to `<id>`.

What mediaMaster writes (`organize/nfo.py`): the declaration, a marker comment, `<movie>` (title, originaltitle when different, **year** — only the year is known, no full date is invented for `<premiered>` — runtime, mpaa = US certification, set = TMDB collection, uniqueids), `<tvshow>` (title, originaltitle, year, mpaa, uniqueids) and one `<episodedetails>` per file (title, showtitle, season, episode, aired, runtime) — for a multi-episode file only its first episode (valid in every reader; see session-notes Open questions). The uniqueid default is the identity's own source. Not live-verified against a running Kodi, Jellyfin or Plex.

## Speech model (Phase 7)

- Whisper tiny, multilingual, exported to ONNX (with int8 weights) by k2-fsa/sherpa-onnx: https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-whisper-tiny.tar.bz2 (116,204,861 bytes, sha256 c46116994e539aa165266d96b325252728429c12535eb9d8b6a2b10f129e66b1, downloaded 2026-11-28). Only `tiny-encoder.int8.onnx` and `tiny-decoder.int8.onnx` are kept; their sha256 are pinned in `speech/model.py`. The model metadata (language tokens, `sot`, `no_speech`) is read from the encoder file.
- The model is used for Whisper's own language identification step only (first decoder step after the start token); no transcription.
- faster-whisper (named in SPEC §7) loads CTranslate2 models from huggingface.co, which neither build machine can reach, so it was not used (see session-notes, Deviations).

## Source links (Phase 10 part 3, `filemgr/links.py`)

The file page's links to each source (plan §8.8, SPEC 0.8 §19). Each template is built on the server from one stored ID of the file's match, only as `https`; an ID is checked against a pattern (digits of at most 12 places; `tt` plus digits for IMDb) before it goes into a URL, and a value read from a response or a file is never passed through. The templates are in `backend/mediamaster/filemgr/links.py`; `tests/test_p10_download_links.py` checks the strings only.

**Status of every template: not live-verified.** The Part 3 build made no request to any of these sites; the check is that the strings are the ones written here, not that the sites accept them.

| Source | Template | ID check | Status |
| --- | --- | --- | --- |
| TMDB movie | `https://www.themoviedb.org/movie/{id}` | digits | not live-verified |
| TMDB series | `https://www.themoviedb.org/tv/{id}` | digits | not live-verified |
| TMDB episode | `https://www.themoviedb.org/tv/{id}/season/{season}/episode/{episode}` | digits; season and episode are integers of 0 or more | not live-verified |
| TVmaze series | `https://www.tvmaze.com/shows/{id}` | digits | not live-verified |
| TVmaze episode | `https://www.tvmaze.com/episodes/{id}` | digits | not live-verified |
| TVDB series | `https://thetvdb.com/dereferrer/series/{id}` | digits | not live-verified |
| IMDb title | `https://www.imdb.com/title/{tt-id}/` | `tt` plus digits | not live-verified |
| AniList anime | `https://anilist.co/anime/{id}` | digits | not live-verified |
| AniDB anime | `https://anidb.net/anime/{id}` | digits | not live-verified |
| MyAnimeList anime | `https://myanimelist.net/anime/{id}` | digits | not live-verified |
| Kitsu anime | `https://kitsu.app/anime/{id}` | digits | not live-verified |

Eleven templates; eleven "not live-verified".
