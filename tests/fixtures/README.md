# Recorded source responses

**Synthetic, not live-verified.** api.themoviedb.org, api.tvmaze.com, kitsu.app,
graphql.anilist.co, api.anidb.net, api.jikan.moe and api4.thetvdb.com were not reachable
from the build workspace on 2026-11-28, so every file here was written by hand from the
documented response shapes (see `docs/providers.md`). Lists are trimmed. No TVDB key was
available, so `tvdb/` has never been compared with a real answer.

| Directory | Source | Notes |
| --- | --- | --- |
| `tmdb/` | TMDB v3 | |
| `tvmaze/` | TVmaze | |
| `kitsu/` | Kitsu (JSON:API) | |
| `anilist/` | AniList (GraphQL) | `request.method` is `POST`; `request.json_variables` must equal the body's `variables` |
| `anidb/` | AniDB HTTP API | XML answer in `body_text`; errors (`<error>Banned</error>`) arrive with status 200 |
| `jikan/` | Jikan v4 (MyAnimeList) | |
| `tvdb/` | TVDB v4 | `login.json` answers `POST /login`; the token is fake |
| `omdb/` | OMDb | Hand-written 2026-11-28 from the commonly used response shape (the docs pages show no example answers; www.omdbapi.com not reachable). Errors arrive with status 200 and `{"Response": "False", "Error": …}`; `*_401.json` carry the same bodies with status 401 (from memory, not live-verified); error strings unverified. `path` is `/` (the API root) |

Each file is an envelope: `request` (method, path relative to the source's base URL,
query params without credentials), `status`, `headers` and `body` (or `body_text` for a
text answer). `tests/sources_util.py`
replays them with respx; the default test run never touches the network.

To replace them with real recordings, run the live smoke tests with `MEDIAMASTER_LIVE=1`
(and `TMDB_API_KEY` for TMDB, `TVDB_API_KEY` / `TVDB_PIN` for TVDB, `OMDB_API_KEY` for OMDb, `ANIDB_CLIENT` /
`ANIDB_CLIENTVER` for AniDB) and compare the shapes.

## `anime_datasets/` — real data, hand-trimmed (not synthetic)

Unlike the source envelopes above, these two files are **real data**, downloaded once on
2026-11-28 into a temporary directory and trimmed by hand to the entries the tests need
(64 anime / 53 mappings; picture, studio, tag and related-anime fields dropped, synonyms
limited to those with Latin letters or digits, at most 30 per entry). They are a test
fixture only; the app downloads the full files into `/config` at runtime and never commits
them.

| File | Source | Licence |
| --- | --- | --- |
| `anime-offline-database-sample.jsonl` | `https://github.com/manami-project/anime-offline-database/releases/latest/download/anime-offline-database.jsonl` (release dated `lastUpdate` 2026-07-04, "week 27 [2026]") | ODbL 1.0 + DbCL 1.0 (stated in the file's first line and the repo README) |
| `anime-list-sample.xml` | `https://raw.githubusercontent.com/Anime-Lists/anime-lists/master/anime-list-master.xml` (master on 2026-11-28) | see the Anime-Lists repository; community-maintained mapping data, attribution kept here |

`tests/golden/anime.yaml` and `tests/corpus/anime.yaml` take their expected identities
from these files (see `tests/corpus/build_anime_corpus.py`).
