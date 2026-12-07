# syntax=docker/dockerfile:1.7
# mediamaster: one non-root image. FastAPI serves the built frontend. No Node at runtime.
#
# Phase 9 (Compress): the default image ships jellyfin-ffmpeg (hevc_qsv with Intel's media
# driver, libx265, libsvtav1), so video is encoded on Intel Quick Sync when the host passes
# the GPU in (`--device /dev/dri:/dev/dri`) and on the processor (libx265, "CPU mode")
# otherwise. `--build-arg FFMPEG=static` keeps the earlier static ffmpeg (libx265 and
# libsvtav1, no Quick Sync) for a smaller image. WRITTEN, NOT BUILT: no Docker where it was
# written; the image size with jellyfin-ffmpeg against the 400 MB target is unknown.
ARG FFMPEG=jellyfin

# ---- frontend build -------------------------------------------------------
FROM node:22-alpine AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- python venv build ----------------------------------------------------
FROM python:3.12-slim-bookworm AS backend
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Phase 7: optional extras are never in the default image (SPEC §3.1, 400 MB target).
# Build with --build-arg MEDIAMASTER_EXTRAS=speech for spoken-language detection
# (numpy + onnxruntime, roughly +90 MB; the model itself downloads into /config when the
# user turns detection on).
ARG MEDIAMASTER_EXTRAS=""
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project ${MEDIAMASTER_EXTRAS:+--extra $MEDIAMASTER_EXTRAS}
COPY backend/ backend/
RUN uv sync --frozen --no-dev --no-editable ${MEDIAMASTER_EXTRAS:+--extra $MEDIAMASTER_EXTRAS}

# ---- ffmpeg + ffprobe, static build (SPEC §3, §3.1 v0.5; UI_SPEC §3 thumbnails) ----
FROM mwader/static-ffmpeg:7.1.1 AS ffmpeg

FROM python:3.12-slim-bookworm AS base-static
COPY --from=ffmpeg /ffprobe /usr/local/bin/ffprobe
COPY --from=ffmpeg /ffmpeg /usr/local/bin/ffmpeg

# ---- jellyfin-ffmpeg (default; Phase 9): Quick Sync + libx265 + libsvtav1 ------------
# The Jellyfin team's Debian package bundles its own libva and Intel iHD media driver under
# /usr/lib/jellyfin-ffmpeg; ffmpeg and ffprobe are linked onto PATH.
FROM python:3.12-slim-bookworm AS base-jellyfin
ARG JELLYFIN_FFMPEG_PKG=jellyfin-ffmpeg7
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
 && install -d -m 0755 /etc/apt/keyrings \
 && curl -fsSL https://repo.jellyfin.org/jellyfin_team.gpg.key | gpg --dearmor -o /etc/apt/keyrings/jellyfin.gpg \
 && echo "deb [signed-by=/etc/apt/keyrings/jellyfin.gpg] https://repo.jellyfin.org/debian bookworm main" \
      > /etc/apt/sources.list.d/jellyfin.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends "$JELLYFIN_FFMPEG_PKG" \
 && ln -s /usr/lib/jellyfin-ffmpeg/ffmpeg /usr/local/bin/ffmpeg \
 && ln -s /usr/lib/jellyfin-ffmpeg/ffprobe /usr/local/bin/ffprobe \
 && apt-get purge -y curl gnupg && apt-get autoremove -y \
 && rm -rf /var/lib/apt/lists/*

# ---- runtime --------------------------------------------------------------
FROM base-${FFMPEG}
ENV PUID=99 \
    PGID=100 \
    UMASK=002 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/app/.venv/bin:$PATH \
    MEDIAMASTER_CONFIG_DIR=/config \
    MEDIAMASTER_DATA_DIR=/data \
    MEDIAMASTER_FRONTEND_DIR=/app/frontend \
    MEDIAMASTER_PORT=8642
RUN groupadd -g 1000 mediamaster \
 && useradd -u 1000 -g mediamaster -d /config -M -s /usr/sbin/nologin mediamaster \
 && mkdir -p /config /data \
 && chown mediamaster:mediamaster /config
COPY --from=backend /app/.venv /app/.venv
COPY --from=frontend /src/frontend/dist /app/frontend
COPY --chmod=0755 backend/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# Share links: DejaVu fonts for the movie/show poster cards (about 1.5 MB).
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core  && rm -rf /var/lib/apt/lists/*
# /data must be mounted read-write: Compress writes the new file beside the original and
# moves the original to <data>/.mediamaster-trash (same drive, a rename).
VOLUME ["/config", "/data"]
# 8643: the public share-link pages (the only port a tunnel or proxy should expose).
EXPOSE 8642 8643
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/v1/health' % os.environ.get('MEDIAMASTER_PORT', '8642'), timeout=4)"]
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["mediamaster"]
