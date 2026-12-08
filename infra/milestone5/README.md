# infra/milestone5

Deployment files for Milestone 5 (24/7 operations). Full guide: [docs/milestone-5-operations.md](../../docs/milestone-5-operations.md).

| File | What |
|---|---|
| `compose.yml` | Docker Compose overlay: api, worker, scheduler (+ on-demand `health`). Use with the root file: `docker compose -f docker-compose.yml -f infra/milestone5/compose.yml config` |
| `Dockerfile` | One image for all four, built from `services/api`; non-root, read-only at run time |
| `install-tasks.ps1` | Registers API, worker, scheduler (at log-on, restart on crash) and the 5-minute watchdog as Windows scheduled tasks; `-Uninstall` removes them |
| `run-service.ps1` | What each task runs: one process, output in `logs\<name>.log` (written and rolled over at 20 MB by `app/log_writer.py`) |
| `restore-drill.sh` / `restore-drill.ps1` | Scripted PostgreSQL backup/restore drill in a throwaway container (never the live database) |

Nothing here starts until `install-tasks.ps1` is run. Every port stays on 127.0.0.1; secrets come from the git-ignored `.env`.
