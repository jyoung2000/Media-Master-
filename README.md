# mediamaster

Self-hosted media organizer. `SPEC.md` is the source of truth; `session-notes.md` tracks build state.

- Backend: `backend/mediamaster` (FastAPI, SQLite WAL, Alembic). Run: `uv sync && MEDIAMASTER_CONFIG_DIR=./devconfig .venv/bin/mediamaster`.
- Frontend: `frontend/` (React + Vite + TypeScript). Dev: `cd frontend && npm ci && npm run dev`.
- Tests: `uv run pytest`. Phase 0 check: `tools/check_phase0.sh`.
- Container: `Dockerfile`, `docker-compose.yml` (development, fixtures only), `unraid/mediamaster.xml`.

## Spoken language (optional)

Settings › Spoken language listens to audio tracks that carry no language tag and notes the language it hears, shown as "detected" (a real tag always wins; files are never changed). It is off by default and its packages are not in the default install or image:

- From source: `uv sync --extra speech`.
- Docker: build with `--build-arg MEDIAMASTER_EXTRAS=speech` (about 90 MB more).

Turning it on downloads the Whisper tiny model once (116 MB download, 103 MB kept in `/config/models`) from GitHub releases. The engine is Whisper tiny as ONNX (onnxruntime); see session-notes.md for why it is not faster-whisper.

## Compression in Files

Open **Files** to compress videos or optimize pictures. **Compress video** re-encodes only the picture to HEVC or AV1. The conversion is lossy. The app copies audio, subtitles, attachments and chapters, then checks each file before replacement. It verifies track layout, chapter count, timing, frame count and picture quality. Copied audio and subtitle checksums are checked by default. **Optimize images (lossless)** rewrites PNG and JPEG files smaller with identical pixels. Originals move to quarantine (`<data>/.mediamaster-trash`) and History restores them until they are purged (`compress_keep_originals_days`, default 7).

- Needs `ffmpeg` and `ffprobe` on PATH. The Docker image ships jellyfin-ffmpeg: pass the Intel GPU in with `--device /dev/dri:/dev/dri` (Unraid: the "Intel GPU" field) for Quick Sync; without it Compress runs in "CPU mode" (libx265, slow). `docker build --build-arg FFMPEG=static .` keeps the smaller static ffmpeg without Quick Sync.
- Both Compose files default to `MEDIAMASTER_COMPRESS_SPEED=fast`. This uses x265 superfast with a one-step CRF reduction, Quick Sync veryfast, NVENC p2 or SVT-AV1 preset 10. The encoder probe, sample and full encode use the same speed. Hardware support depends on the host, driver and devices passed into Docker.
- Set `MEDIAMASTER_COMPRESS_SPEED=efficient` and recreate the container to use the earlier, slower encoder presets. Faster settings can produce larger files or fewer accepted results on some material. Try a sample first. Both modes keep the same quality and minimum savings checks.
- The media share (`/data`) must be mounted read-write.
- Image optimizing uses `pyoxipng`, `mozjpeg-lossless-optimization` and `Pillow` (default install; loaded only while images are optimized).
- HDR and Dolby Vision video, interlaced video, hard-linked files and files changed in the last 15 minutes are left alone.

## Metadata and performance checks

In **Settings**, TV and anime previews share the same TVmaze rate limit and cache. The movie preview uses the installed IMDb data. Run the IMDb update from Settings before using movie lookup on a new installation. Source order and enabled providers control automatic matching. Uncertain matches still go to review.

For a local comparison on generated data, run these commands from the repository root in PowerShell. The tools use temporary libraries and require no mounted media or provider credentials.

```powershell
docker build -t mediamaster:optimized .
docker run --rm --network none --no-healthcheck --user 1000:1000 --entrypoint python -v "${PWD}/tools:/tools:ro" mediamaster:optimized /tools/benchmark_library.py
docker run --rm --network none --no-healthcheck --user 1000:1000 --entrypoint python -v "${PWD}/tools:/tools:ro" mediamaster:optimized /tools/benchmark_compression.py
```

The library benchmark uses 10,000 synthetic rows and plans 1,000 episodes. The video benchmark times three jobs on the same eight-second 720p test pattern, including verification and replacement. The results depend on the storage, CPU, available encoders and footage.

## NFO files (optional)

Settings › NFO files writes a Kodi / Jellyfin / Plex `.nfo` beside each sorted file and a `tvshow.nfo` in each show folder. Off by default; nothing is written in preview mode; an existing NFO is never replaced; Undo removes the NFO it wrote unless you edited it.
