# AI Company OS

Central multi-agent operating system for the founder's AI company.
Start with [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md). Progress: [docs/DEVELOPMENT_ROADMAP.md](docs/DEVELOPMENT_ROADMAP.md).

**Status:** Phase 1 complete — core API, orchestrator and approvals working on PostgreSQL with a free mock model.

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

Run the tests (SQLite, fast):
```powershell
cd services\api; uv run pytest -q
```

Run the tests on PostgreSQL. Always use the separate `aico_test` database, because the tests drop all tables:
```powershell
cd services\api; $env:TEST_DATABASE_URL = ((Select-String ..\..\.env -Pattern '^DATABASE_URL=(.+)$').Matches[0].Groups[1].Value -replace '/aico$','/aico_test'); uv run pytest -q; Remove-Item Env:TEST_DATABASE_URL
```

Back up the database:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File infra\backup.ps1
```

## Try a request
`POST /requests` with `{"project_key": "os", "text": "Build and deploy a status page"}`.
The Director plans research → build → QA → deploy; the deploy step waits in `GET /approvals`
until you `POST /approvals/{id}/decision` with `{"decision": "approve"}` (or `"reject"`).
