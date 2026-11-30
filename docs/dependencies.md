# Runtime dependencies

One line of justification per runtime dependency (SPEC §3.1). Dev-only tools are listed separately.

## Backend (Python)

| Package | Why |
| --- | --- |
| fastapi | HTTP API framework chosen in SPEC §3. |
| uvicorn | ASGI server; one process, one worker. Installed without extras to stay small. |
| pydantic-settings | Environment configuration (SPEC §3). |
| sqlalchemy | ORM / SQL toolkit for SQLite (SPEC §3). |
| alembic | Schema migrations (SPEC §3). |
| argon2-cffi | argon2id password hashing for the admin account (SPEC §3). |
| guessit | Release-name parser chosen in SPEC §3 / §4.2; pulls in rebulk, babelfish and python-dateutil (pure Python). Imported lazily so idle RAM does not pay for it. |
| httpx | Async HTTP client for metadata sources (SPEC §3 "httpx async, one shared wrapper"); used only inside the source scheduler. |
| cryptography | Fernet (AES-128-CBC + HMAC) to encrypt source credentials at rest with a key file in `/config` (SPEC §5.6); the stdlib has no authenticated cipher. |
| pyoxipng | Phase 9, Optimize images: lossless PNG recompression (oxipng, Rust) from memory; about 1.6 MB installed; the stdlib cannot re-deflate PNG better without changing pixels. Imported only by `compress/images.py`, on first use. |
| mozjpeg-lossless-optimization | Phase 9, Optimize images: lossless JPEG re-encoding (mozjpeg's optimized Huffman / progressive scans, same DCT coefficients) that keeps EXIF with `COPY_MARKERS.ALL`; about 0.6 MB installed. Imported on first use only. |
| Pillow | Phase 9: decodes the original and the optimized image to prove the pixels, PNG text chunks and JPEG EXIF are identical before the swap, and reads image sizes for the 50-megapixel limit; about 20 MB installed (6.6 MB wheel, bundled codecs). Imported on first use only; never loaded while idle (checked). |

## Frontend (shipped JavaScript)

| Package | Why |
| --- | --- |
| react, react-dom | UI library chosen in SPEC §3. |
| react-router-dom | Client routing and code-split routes (SPEC §3, §3.1). |
| @tanstack/react-query | Server-state cache; SSE events invalidate it instead of polling (SPEC §3, §11.3). |

## Image

| Component | Why |
| --- | --- |
| ffprobe (static build from `mwader/static-ffmpeg`) | Media info (SPEC §3); ffprobe only, not full ffmpeg (SPEC §3.1). Phase 9: still available with `--build-arg FFMPEG=static` (libx265 and libsvtav1, no Quick Sync). |
| jellyfin-ffmpeg (`jellyfin-ffmpeg7`, Jellyfin's Debian repo; default since Phase 9) | Compress needs `hevc_qsv` with Intel's media driver, `libx265` and `libsvtav1` (COMPRESS_PROMPT.md §7); Jellyfin already runs this build on the same box. Written, not built: the image size against the 400 MB target is an open question (session-notes.md). |

## Dev only (not in the image)

pytest, respx (replays recorded source responses), pyyaml (golden test tables), vite, @vitejs/plugin-react, typescript, @types/react, @types/react-dom, hatchling (build backend).

## Phase 3

- No new Python or npm runtime dependency. Title similarity uses the standard library (difflib)
  instead of rapidfuzz.
- The image now ships the static `ffmpeg` binary next to `ffprobe` (same `mwader/static-ffmpeg:7.1.1`
  stage): posters and stills for the preview pane (UI_SPEC §3). Image size target 400 MB (SPEC §3.1);
  the image has not been built.

## Phase 6

- No new runtime dependency. Media-server refresh and the webhook use httpx (already a dependency since Phase 2); language codes use a small built-in table, not babelfish at runtime. Playwright is used only by the UI acceptance check where it is pre-installed; it is not in package.json.

## Phase 7

- **Optional extra `speech`** (never in the default install or image): `numpy` (audio samples and the log-mel spectrogram) and `onnxruntime` (runs the Whisper tiny ONNX model on the CPU, one thread). Only needed for opt-in spoken-language detection (SPEC §7); imported only by `mediamaster/speech/engine.py`, on first use. Install with `uv sync --extra speech`, or build the image with `--build-arg MEDIAMASTER_EXTRAS=speech`.
- **Dev group `speech-test`**: `espeakng-loader` (espeak-ng library + voice data as a wheel) to synthesise the German / French / Italian speech samples for the Phase 7 check. English uses ffmpeg's `flite` filter. Never installed by default.
- The speech model (Whisper tiny, multilingual, ONNX int8 export by k2-fsa/sherpa-onnx, 116 MB archive, 103 MB kept) is downloaded at runtime into `/config/models` only after the user turns detection on; its sha256 is pinned in `speech/model.py`.
- No new dependency for NFO files (standard library) or OMDb (httpx, through the scheduler).

## Phase 9

- **`pyoxipng`, `mozjpeg-lossless-optimization`, `Pillow`** (default install, see the Backend table): Optimize images (lossless). All three are imported only inside `backend/mediamaster/compress/images.py`, on first use; `tests/test_compress_safety.py::test_no_heavy_imports_at_idle` and the live step of `tools/check_phase9.sh` check that none of them is loaded while the app is idle (SPEC §3.1, idle RAM ≤ 150 MB).
- No new npm dependency in step 2 (the backend step).
- The image's ffmpeg becomes jellyfin-ffmpeg (see the Image table); the static build stays as a build argument.

## Phase 10

- No new dependency, runtime or dev. The plan adds none, and the build added none: `pyproject.toml`, `uv.lock`, `frontend/package.json`, `frontend/package-lock.json`, `Dockerfile` and `docker-compose.yml` are unchanged since `da53364`.
- The organization backup and the file upload use only the standard library (gzip, json, hashlib) and the raw request body; python-multipart is not used, so it is not a dependency.
