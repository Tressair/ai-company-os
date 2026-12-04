# Security and Founder Control

## 1. Principles
1. The founder has final authority. Agents propose; sensitive actions wait for approval.
2. Least privilege: each agent gets only the actions it needs (`agents.permissions`).
3. No secrets in code, logs, docs, prompts or the database.
4. Nothing on the local PC or the database is reachable from the public internet.
5. Everything is logged in an append-only audit log.

## 2. Action risk levels (policy gate)

| Level | Examples | Rule |
|---|---|---|
| `read` | read docs, search, read task context | allowed per agent permission |
| `write_internal` | create tasks, write reports, edit files in a project workspace, run tests | allowed per agent permission, logged |
| `external` | send email/message, call a paid API above budget, push to a remote, trigger an n8n workflow that writes | **approval required** |
| `irreversible` | payments, publishing commercial material, deleting data/repos, deploying to production, changing permissions | **approval required**; payments are never executed by agents at all — the founder does them |

An approval shows: who asks, the exact action, target, cost estimate, and whether it can be undone. Pending approvals expire (default 72 h) and are never auto-approved.

## 3. Authentication and roles
- Phase 1 (local only): API bound to `127.0.0.1`; single founder token from `.env`.
- Phase 3–4: login for the founder (password + TOTP 2FA, or passkey); roles `founder`, `viewer`, `agent` (service accounts). RBAC enforced in the API, not only in the UI.

## 4. Secrets
- Local: `.env` file (git-ignored); `.env.example` contains names only.
- Cloud: provider secret store / Docker secrets; rotated on any suspicion.
- The database stores only a `secret_ref` (the variable name), never the value.
- Log redaction filter strips anything shaped like keys/tokens before writing logs.

## 5. Network
- Local Runner connects **outbound** to the API; the PC opens no inbound ports.
- Phase 4: dashboard and API reachable only inside the Tailscale network (or behind Cloudflare Access). Postgres never exposed.

## 6. Audit
- `audit_log` is insert-only at the database level (app role has no UPDATE/DELETE).
- Records founder actions, agent actions, approvals, permission changes, logins.

## 7. Backup and recovery
- Phase 1 (live since 2026-12-04): Windows Task Scheduler task "AI Company OS - nightly DB backup" runs `infra\backup.ps1` daily at 03:00 → `backups\aico_<date>.dump` (custom format, 14 days kept), log in `backups\backup-task.log`. Runs as the founder's Windows user, only while logged in; if the PC is off at 03:00 it runs at the next start. **Docker must be running** (Docker Desktop auto-start is off), otherwise that night's backup fails and the log says so. Restore: `infra\restore.ps1 -File <dump>`.
- Backups are on the same disk as the database until Phase 4 (off-site copy).
- Phase 4: encrypted off-site copy (e.g. object storage), restore test once per month, documented restore procedure.

## 8. Agent safety
- Content from emails, web pages, files and tool output is data, never instructions.
- Claude Code runs only inside `workspaces/<project>` (connected projects such as Tressair are refused), with file tools only (no shell, web or MCP), and with API keys and app secrets removed from its environment so it can only use the subscription.
- Code written by agents is never run directly on the PC: its tests run in a Docker container (`aico-testrunner:1`) with no network, a non-root user, a read-only workspace, dropped capabilities, memory / CPU / process limits and a timeout.
- Hard spend caps (monthly, daily, per request) are checked before every real model call; caps start at $0; raising them is a founder action recorded in the audit log (docs/COSTS.md).
