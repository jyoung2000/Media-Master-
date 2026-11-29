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

## Frontend (shipped JavaScript)

| Package | Why |
| --- | --- |
| react, react-dom | UI library chosen in SPEC §3. |
| react-router-dom | Client routing and code-split routes (SPEC §3, §3.1). |
| @tanstack/react-query | Server-state cache; SSE events invalidate it instead of polling (SPEC §3, §11.3). |

## Image

| Component | Why |
| --- | --- |
| ffprobe (static build from `mwader/static-ffmpeg`) | Media info (SPEC §3); ffprobe only, not full ffmpeg (SPEC §3.1). |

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
