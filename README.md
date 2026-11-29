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

## Compress (Phase 9)

The Compress screen makes files smaller. **Compress video (audio and subtitles untouched)** re-encodes only the picture to HEVC at near-transparent quality; audio, subtitles, attachments and chapters are copied bit for bit and each file is checked (track layout, chapter count, length, frame count, stream checksums) before it replaces the original. **Optimize images (lossless)** rewrites PNG and JPEG files smaller with identical pixels. Originals move to quarantine (`<data>/.mediamaster-trash`) and History restores them until they are purged (`compress_keep_originals_days`, default 7).

- Needs `ffmpeg` and `ffprobe` on PATH. The Docker image ships jellyfin-ffmpeg: pass the Intel GPU in with `--device /dev/dri:/dev/dri` (Unraid: the "Intel GPU" field) for Quick Sync; without it Compress runs in "CPU mode" (libx265, slow). `docker build --build-arg FFMPEG=static .` keeps the smaller static ffmpeg without Quick Sync.
- The media share (`/data`) must be mounted read-write.
- Image optimizing uses `pyoxipng`, `mozjpeg-lossless-optimization` and `Pillow` (default install; loaded only while images are optimized).
- HDR and Dolby Vision video, interlaced video, hard-linked files and files changed in the last 15 minutes are left alone.

## NFO files (optional)

Settings › NFO files writes a Kodi / Jellyfin / Plex `.nfo` beside each sorted file and a `tvshow.nfo` in each show folder. Off by default; nothing is written in preview mode; an existing NFO is never replaced; Undo removes the NFO it wrote unless you edited it.
