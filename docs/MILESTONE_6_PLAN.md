# Milestone 6: Operational readiness (plan and status)

_Written 2026-12-08 from docs/MASTER_DIRECTIVE_V3.md section 27 ("Proposed Milestone 6") and section 18 (hybrid
deployment), after Milestone 5 phases 5.3–5.8 were merged and live. The founder said go on 2026-12-08 and
pre-approved Claude's recommendations; one phase at a time, one PR each, Claude merges once CI is green._

## Goal

The system keeps running, protects its data and tells the truth about its own health, without the founder
having to watch it. When something breaks it repairs itself first and only asks the founder when the repair
fails (founder rule of 2026-12-07).

Directive list for Milestone 6: secure remote access, cloud deployment, backups and restoration, monitoring,
integration health, operational dashboards, extended security testing.

## Fixed boundaries (unchanged from Milestone 5)

- No secrets, personal data or Tressair data in the public repository.
- No purchases, paid services or new installs on the PC without the founder's approval. Budget caps
  $40 / $5 / $1 are not changed.
- Nothing listens beyond 127.0.0.1 until the founder approves remote access (phase 6.6).
- No Shopify or Tressair automation (Milestone 7).
- Cloud items are evaluated and costed here; nothing is rented or deployed without the founder's yes.

## Phases

Ordered by value and risk: protect the data first, then see problems, then repair them, then open access.

| # | Directive item | Gap today | Plan | Founder step |
|---|---|---|---|---|
| 6.1 | Backups and restoration | Nightly backup runs, but nobody notices if it fails (e.g. Docker was not running); the monthly restore test is a manual script | Backup status in `/ops` health (age, size, last result). The watchdog repairs a missed backup (starts Docker if needed, runs the backup) and pops up only if that fails. Monthly automatic restore test of the newest backup into a throwaway database (`restore-drill --from-backup`), result in `/ops` and the audit log | none |
| 6.2 | Backups and restoration (off-site) | Backups sit on the same disk as the database | Encrypted copy of each nightly backup to a folder the founder chooses (for example a cloud-synced folder the founder already has). Encryption key only in `.env`. Restore from the copy tested by 6.1's drill | pick the folder; keep a copy of the key somewhere safe |
| 6.3 | Integration health | `/ops` shows the core stack only | $0 checks of every connected integration (PostgreSQL, Docker, Obsidian vault, GitHub login, model provider keys, Ollama if installed): reachable, signed in, not expiring. Shown on Operations; repairable ones repaired (e.g. start Docker), others become one System alert | none |
| 6.4 | Monitoring and operational dashboards | No history: `/ops` shows only "now"; logs grow without limit | Health history (uptime per part, watchdog repairs, backup and drill results, disk space) on the Operations page; log rotation for `logs\*.log`; a short daily operations line in the daily report | none |
| 6.5 | Extended security testing | Security rules are tested piece by piece | One security test suite (sign-in, cookie, CSRF/origin, path checks on the vault and workspaces, secret redaction, 127.0.0.1 binding, agent permission bypass, payments always refused) plus free CI checks: secret scanning and dependency vulnerability audit on every PR | none |
| 6.6 | Secure remote access | Dashboard only on the PC | Prepare and test: two-step sign-in (TOTP) and `Secure` cookies behind https, a checked Tailscale-only setup guide (private network, nothing public). Switching it on is the founder's step | install Tailscale (free) and sign in, only when wanted |
| 6.7 | Cloud deployment | Runs only while the PC is on | Written evaluation with prices: keep the PC, always-on mini PC, or small cloud VM; what moves, what stays local (Claude Code, Obsidian, local embeddings); data placement; the exact steps. Close Milestone 6 | choose (costs money) |

Each phase ends with: tests green (SQLite locally, PostgreSQL in CI), docs updated (this file, CHANGELOG,
NEXT_SESSION_HANDOFF), the Obsidian Current Handoff updated, and a note for the local PC session when the live
stack needs a restart or a scheduled task change (project threads do not touch the live PC).

## Status

**Milestone 6 closed 2026-12-08.** Every phase is merged. Founder switches still open (all optional): the off-site copy
is being switched on by the local PC session (Google Drive chosen); remote access stays off until wanted; hosting stays
on the PC.


| # | State | PR |
|---|---|---|
| 6.1 | done (see CHANGELOG 2026-12-08); live after the local PC session restarts worker, API and watchdog | #63 |
| 6.2 | done, merged; founder chose Google Drive for desktop (2026-12-08); on once the founder has installed it and the PC session sets `OFFSITE_DIR` / `OFFSITE_KEY` | #64 |
| 6.3 | done, merged | #65 |
| 6.4 | done, merged | #67 |
| 6.5 | done, merged | #68 |
| 6.6 | done, merged, switched off (docs/REMOTE_ACCESS.md); switching on is the founder's call | #69 |
| 6.7 | done: docs/HOSTING_OPTIONS.md; founder chose to keep the PC (free), 2026-12-08 | this PR |

## Switching on the off-site copy (phase 6.2)

Founder:
1. Choose the place. Recommended: **Google Drive for desktop** (free app from Google; sign in with your Google account). It
   adds a drive such as `G:\My Drive`. Make a folder there, for example `AI Company OS backups`. (A USB disk that stays
   plugged in also works, but does not protect against theft or fire.)
2. Keep the key safe: the PC session shows it to you once. Save it in your password manager (or print it). Without it the
   copies cannot be opened; with it anyone holding the files could open them.

Local PC session (not the founder):
1. `uv sync --locked` in `services\api` (adds `cryptography`).
2. `uv run python -m app.offsite make-key`, then add to `.env`: `OFFSITE_DIR=G:\My Drive\AI Company OS backups` and
   `OFFSITE_KEY=<the key>`. Never commit `.env`.
3. `uv run python -m app.offsite sync` once, then `status` (state `ok`). Restart the API and worker tasks (the watchdog reads
   `.env` on its next run).
4. Optional: `uv run python -m app.backups restore-test` to prove the copy restores now instead of within the month.
