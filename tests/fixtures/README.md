# Recorded source responses

**Synthetic, not live-verified.** api.themoviedb.org, api.tvmaze.com and kitsu.app were not
reachable from the build workspace on 2026-11-28, so every file here was written by hand
from the documented response shapes (see `docs/providers.md`). Lists are trimmed.

Each file is an envelope: `request` (method, path relative to the source's base URL,
query params without credentials), `status`, `headers` and `body`. `tests/sources_util.py`
replays them with respx; the default test run never touches the network.

To replace them with real recordings, run the live smoke tests with `MEDIAMASTER_LIVE=1`
(and `TMDB_API_KEY` for TMDB) and compare the shapes.
