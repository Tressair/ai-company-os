# AI Company OS

Central multi-agent operating system for the founder's AI company.
Start with [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md). Progress: [docs/DEVELOPMENT_ROADMAP.md](docs/DEVELOPMENT_ROADMAP.md).

**Status:** Phase 1 — core API, orchestrator and approvals working with a free mock model. PostgreSQL waits for a Docker fix.

## Run it (Windows PowerShell)

One-time: copy `.env.example` to `.env` and fill it in (already done on the founder's PC).

Start the database (needs Docker running):
```powershell
docker compose up -d
```

Create the tables and seed the agents:
```powershell
cd services\api; uv run alembic upgrade head; uv run python -m app.cli seed
```

Start the API on http://127.0.0.1:8100 (interactive docs at `/docs`; click **Authorize** and paste `FOUNDER_TOKEN` from `.env`):
```powershell
cd services\api; uv run uvicorn app.main:app --host 127.0.0.1 --port 8100
```

Run the tests:
```powershell
cd services\api; uv run pytest -q
```

Back up the database:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File infra\backup.ps1
```

## Try a request
`POST /requests` with `{"project_key": "os", "text": "Build and deploy a status page"}`.
The Director plans research → build → QA → deploy; the deploy step waits in `GET /approvals`
until you `POST /approvals/{id}/decision` with `{"decision": "approve"}` (or `"reject"`).
