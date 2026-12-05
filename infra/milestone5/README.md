# infra/milestone5

Deployment files for Milestone 5 (24/7 operations). Full guide: [docs/milestone-5-operations.md](../../docs/milestone-5-operations.md).

| File | What |
|---|---|
| `compose.yml` | Docker Compose overlay: api, worker, scheduler (+ on-demand `health`). Use with the root file: `docker compose -f docker-compose.yml -f infra/milestone5/compose.yml config` |
| `Dockerfile` | One image for all four, built from `services/api`; non-root, read-only at run time |
| `restore-drill.sh` / `restore-drill.ps1` | Scripted PostgreSQL backup/restore drill in a throwaway container (never the live database) |

Nothing here is started automatically. Every port stays on 127.0.0.1; secrets come from the git-ignored `.env`.
