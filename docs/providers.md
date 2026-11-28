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

## TVmaze (built) — synthetic, not live-verified

- Docs: https://www.tvmaze.com/api, https://www.tvmaze.com/api/plans.
- Authentication: none for the public API.
- Rate limits: "at least 20 calls every 10 seconds per IP address"; excess returns `429`, back
  off and retry after a short pause. Rate limiting happens on the backend, not the edge cache,
  so cached endpoints rarely hit it. Paid tiers: 40 or 80 calls per key. mediamaster runs at
  10 per 10 s, as in SPEC §5.3. No deviation.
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

## AniDB (settings only in Phase 2; client in Phase 4)

- Docs: https://wiki.anidb.net/HTTP_API_Definition, forum threads
  https://anidb.net/forum/thread/818569 (titles dump) and https://anidb.net/forum/thread/78853.
- Every request needs a registered `client`, `clientver` and `protover=1`. Do not request
  more than one page every two seconds; heavy local caching; requesting the same data more
  than once a day can get the client banned; do not try to "download" AniDB. The titles dump
  may be fetched at most once per day.
- Phase 2 stores host (default `api.anidb.net`), port (default 9001), client name and client
  version in settings (Settings → API keys → AniDB), and the scheduler enforces 1 request per
  4 s, concurrency 1, 200 lookups per day and one titles-dump claim per 24 h, all persisted.

## Not yet checked (later phases)

OMDb, AniList, Jikan, TVDB, anime-offline-database, Fribb/anime-lists, Plex/Jellyfin ID tags,
guessit license: SPEC §16 items for Phases 4, 6 and 7. The OMDb daily cap in the catalogue
(500) is a placeholder until its key tiers are checked.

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
