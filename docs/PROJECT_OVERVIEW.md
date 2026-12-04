# Project Overview — AI Company OS

**Founder / owner / final decision-maker:** the founder
**Status:** Phase 1 (Foundation) — architecture proposed, awaiting founder approval (2026-12-04)
**Working folder:** the project folder

## What we are building
One central operating system for an AI-run organization: a single dashboard and backend where several AI agents (Claude, ChatGPT, Claude Code, n8n automations and future models) receive work from a Central AI Director, hand tasks to each other, review each other's output, share project knowledge, and ask the founder for approval before anything sensitive happens.

It is a **platform for many businesses**, not a single business. Each business is a *project* inside the OS.

## Relationship to Tressair (important)
An AI company already exists on this PC and in n8n Cloud: **Tressair** (its own folder, n8n workflows, a conductor, an approvals/veto flow, an n8n-served dashboard, Claude Code chief agents). It works and is in an active phase.

Decision proposed: **the new OS does not rebuild or migrate Tressair.** Tressair becomes the first *connected project*. The OS reads its status through the n8n MCP connector / dashboard data (read-only at first) and shows it next to future projects. Tressair's own rules (CLAUDE.md, spending rules) stay in force for Tressair. See `INTEGRATIONS.md`.

## MVP definition (what "working first version" means)
1. Founder types a request in the Command Center.
2. The Director splits it into tasks and assigns them to agents (Research, Development, QA…).
3. Agents run (real models when API keys are approved; a free mock model until then), post structured reports, hand off, and review each other.
4. Any sensitive step creates an approval request and stops until the founder approves or rejects.
5. Everything is written to the task history and an append-only activity log.
6. The founder sees projects, tasks, agents, approvals and the log on a responsive web dashboard.

## Documents
| File | Purpose |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | Technical design, stack choices and reasons |
| [DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md) | Phases, task checklist, done / open |
| [AGENT_ROLES.md](AGENT_ROLES.md) | Each agent: role, model, permissions |
| [INTEGRATIONS.md](INTEGRATIONS.md) | Environment inventory, connectors, what is reused |
| [SECURITY.md](SECURITY.md) | Permissions, approvals, secrets, audit, backup |
| [CHANGELOG.md](CHANGELOG.md) | Dated record of changes |
