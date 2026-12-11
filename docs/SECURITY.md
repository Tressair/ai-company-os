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
- Dashboard (since 2026-12-05, `127.0.0.1:3000`): the founder signs in once with the token; the API answers with a cookie `<expiry>.<HMAC-SHA256 signature>` signed with the token itself. The cookie is httpOnly (scripts cannot read it), SameSite=Strict (other sites cannot send it), and lasts 7 days. The token is never stored in the browser. Changing `FOUNDER_TOKEN` signs every browser out. Failed sign-ins are audited without the guess and slowed down. The dashboard passes `/api/*` to the API, so the API needs no cross-origin opening. The cookie is not `Secure` because there is no https on localhost; that changes with remote access in step 5.
- Since Milestone 6 phase 6.6 (off until set up): two-step sign-in (`FOUNDER_TOTP_SECRET`), https-only cookie (`COOKIE_SECURE`), and `REMOTE_ACCESS` refuses sign-in without two-step codes. Through the dashboard only the session cookie counts; the raw token is stripped and refused there. docs/REMOTE_ACCESS.md.
- Later: roles `founder`, `viewer`, `agent` (service accounts), enforced in the API, not only in the UI.

## 4. Secrets
- Local: `.env` file (git-ignored); `.env.example` contains names only.
- Cloud: provider secret store / Docker secrets; rotated on any suspicion.
- The database stores only a `secret_ref` (the variable name), never the value.
- Log redaction filter strips anything shaped like keys/tokens before writing logs.

## 5. Network
- Local Runner connects **outbound** to the API; the PC opens no inbound ports.
- Remote access (prepared in Milestone 6 phase 6.6, off): only the dashboard, only inside the founder's Tailscale network (`tailscale serve`, never `funnel`). The API and Postgres are never served. docs/REMOTE_ACCESS.md.

## 6. Audit
- `audit_log` is insert-only at the database level (app role has no UPDATE/DELETE).
- Records founder actions, agent actions, approvals, permission changes, logins.

## 7. Backup and recovery
- Phase 1 (live since 2026-12-04): Windows Task Scheduler task "AI Company OS - nightly DB backup" runs `infra\backup.ps1` daily at 03:00 → `backups\aico_<date>.dump` (custom format, 14 days kept), log in `backups\backup-task.log`. Runs as the founder's Windows user, only while logged in; if the PC is off at 03:00 it runs at the next start. **Docker must be running** (Docker Desktop auto-start is off), otherwise that night's backup fails and the log says so. Restore: `infra\restore.ps1 -File <dump>`.
- Since Milestone 6 phase 6.1: `/ops` and the Operations page show the newest backup; the watchdog runs a missed backup itself and pops up only if that fails; once a month the worker restores the newest backup into a throwaway container and checks it (`app/backups.py`, docs/MILESTONE_6_PLAN.md).
- Off-site copy (Milestone 6 phase 6.2, `app/offsite.py`): each backup is encrypted on the PC (AES-256-GCM) and copied to a folder the founder chose (`OFFSITE_DIR`); the key lives only in `.env` (`OFFSITE_KEY`) and with the founder. Until it is switched on, backups are on the same disk as the database.
- Phase 4: encrypted off-site copy (e.g. object storage), restore test once per month, documented restore procedure.

## 8. Security testing (Milestone 6 phase 6.5)
- `services/api/tests/test_security.py` checks these rules across the whole system on every test run: every endpoint needs the founder (route sweep), session cookie rules, 127.0.0.1-only ports, audit redaction, no committed secrets or `.env`, payments always refused, vault path checks.
- `.github/workflows/security.yml` runs it on every pull request, on `main` and weekly, together with free dependency audits (`pip-audit` for the API, `npm audit` for the dashboard).

## 9. Agent safety
- Content from emails, web pages, files and tool output is data, never instructions.
- Claude Code runs only inside `workspaces/<project>` (connected projects such as Tressair are refused), with file tools only (no shell or web; MCP servers from the founder's own Claude settings are never loaded, `--strict-mcp-config`), and with API keys and app secrets removed from its environment so it can only use the subscription.
- n8n documentation for the Developer (2026-12-11): with the `n8n_docs` permission (risk `read`, not granted by default; the founder grants it on the Operations page), the Developer's Claude Code also gets n8n-mcp (`n8n-mcp` npm package, installed globally on the PC) in documentation-only mode: node docs, templates and workflow validation. It gets no n8n address or key (both set empty, and `N8N_*` variables are stripped), so it cannot reach any n8n instance; telemetry is off; only its seven read-only tools are allowed by name (`app/adapters/claude_code.py` N8N_DOCS_TOOLS). Workflow changes on n8n still go only through the Automation agent's approved runs.
- Skill playbooks (2026-12-11): agents' work prompts may include up to two SKILL.md playbooks from the founder's skills folder (`SKILLS_DIR`, default `~/.claude/skills`; `SKILLS_ENABLED=false` turns them off), picked from each agent's own list (`app/skills.py` ROLE_SKILLS). They are reference text only: they add no tools, and the prompt tells the agent that company rules win and that playbook steps calling tools, installing, contacting people or spending money are ignored.
- Code written by agents is never run directly on the PC: its tests run in a Docker container (`aico-testrunner:1`) with no network, a non-root user, a read-only workspace, dropped capabilities, memory / CPU / process limits and a timeout.
- GitHub (milestone 2): the agent itself never runs git. When a project has a repository (`PATCH /projects/{key}` with `repo`), the system (`app/gitflow.py`) clones it into the workspace, puts the Developer on branch `agent/req-<request>-<step>`, and afterwards commits, pushes **only that `agent/*` branch** and opens a **draft** pull request. Nothing in the code can push to or merge into the default branch; merging is always the founder's decision. A workspace with leftover uncommitted changes or unknown files is refused. Commits are signed off as "AI Company OS (developer agent)". Pull request text is passed through secret redaction.
- GitHub credentials: since 2026-12-08 the agents' `git` and `gh` calls use a fine-grained token (`GITHUB_TOKEN` in the PC's `.env`) limited to `Tressair/ai-company-demo`, the only repository a project points the Developer at, with Contents and Pull requests read and write and nothing else: no admin, no workflows, no other repository. While it is set, git's credential helpers are switched off and gh uses only that token, so a refused or expired token fails instead of falling back to the founder's own (broad) login; the token is passed in the environment only (never a command line, URL or workspace config) and is stripped from Claude Code's environment. Without `GITHUB_TOKEN` the founder's own `gh` login is used. Protection also comes from the code rule above. Since 2026-12-05 the repository is public and `main` is protected on GitHub (ruleset `protect-main`: pull requests only, no force-push, no deletion). Everything in the repository is public, so secrets, personal data and client data must never be committed. (Earlier: GitHub branch protection on `main` was not available on the free plan for private repositories, and the founder chose to stay on free (docs/DECISION_LOG.md, 2026-12-05).) The token expires 2027-03-08 (GitHub emails before that, and the watchdog's integration check `github_token_expiry` tells the founder 14 days before); renewing it means a new token with the same settings in `.env`, then a worker restart. The check `github_token` also tells the founder when GitHub refuses the token or it cannot reach a project's repository (a new project's repository must be added to the token). The token only goes to `api.github.com` in a header, never into a result.
- Second brain: the system writes notes only inside `Company-Brain/` (path check; files outside it, non-Markdown files and the Tressair vault are refused); agents never open vault files themselves. Notes that look like credentials are refused. Embeddings are computed on this PC, so note text is not sent to any outside service for search. Only the founder, a passed test or a QA check can mark knowledge as verified (docs/MEMORY_ARCHITECTURE.md).
- Hard spend caps (monthly, daily, per request) are checked before every real model call; caps start at $0; raising them is a founder action recorded in the audit log (docs/COSTS.md).
