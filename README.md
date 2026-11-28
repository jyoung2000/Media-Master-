# mediamaster

Self-hosted media organizer. `SPEC.md` is the source of truth; `session-notes.md` tracks build state.

- Backend: `backend/mediamaster` (FastAPI, SQLite WAL, Alembic). Run: `uv sync && MEDIAMASTER_CONFIG_DIR=./devconfig .venv/bin/mediamaster`.
- Frontend: `frontend/` (React + Vite + TypeScript). Dev: `cd frontend && npm ci && npm run dev`.
- Tests: `uv run pytest`. Phase 0 check: `tools/check_phase0.sh`.
- Container: `Dockerfile`, `docker-compose.yml` (development, fixtures only), `unraid/mediamaster.xml`.
