# Hosting options: running without the PC (Milestone 6, phase 6.7)

_Evaluation only, nothing bought or rented. Prices checked 2026-12-08 (sources at the end); they change, so check again
before buying. **Founder chose A (keep the PC) on 2026-12-08.** Directive v3 section 18: obtain approval for hosting costs and data placement; do not claim cloud
deployment exists._

## Today
Everything runs on the founder's Windows PC: PostgreSQL in Docker, API, worker, scheduler and watchdog as scheduled
tasks, the dashboard, Claude Code (Developer agent), the Docker test sandbox, Obsidian and local embeddings. Since
Milestone 6 the PC repairs itself (watchdog, Docker start), keeps an encrypted backup copy on Google Drive and checks it
monthly. **It stops when the PC is off, asleep or logged out.** Model spend is the same everywhere (caps $40 / $5 / $1).

## What could move, what must stay
| Part | Could run elsewhere? | Why |
|---|---|---|
| PostgreSQL, API, scheduler, maintenance jobs (brain sync, reports, restore test), watchdog | yes | plain Linux + Docker (`infra/milestone5/compose.yml` already exists) |
| Worker for agent requests (Director, Research, QA, Strategy) | yes | model calls over the internet, same caps |
| Developer agent (Claude Code + test sandbox) | **keep on the PC for now** | uses the founder's Claude subscription login and Docker; a cloud copy needs its own sandbox decision |
| Obsidian vault and editing | PC (the founder's notes) | a server would need a sync of the vault (Obsidian Sync is paid, or git) |
| Local embeddings | either | small model, CPU only |

So any option below is **hybrid**: the always-on part moves; Developer jobs and Obsidian stay on the PC and simply wait
while it is off (the worker can be told to take only the other job kinds with `WORKER_KINDS`).

## Options
| Option | One-off | Monthly | Data placement | Effort | Notes |
|---|---|---|---|---|---|
| **A. Keep the PC (today)** | 0 | electricity | at home | none | Simplest. Down when the PC is off. Make it stay on: no sleep, auto-login, Docker Desktop auto-start (the watchdog now starts it anyway). |
| **B. Always-on mini PC at home** (Intel N100/N150, 16 GB, 512 GB) | about $220–260 | electricity (this class typically idles at well under 15 W) | at home | medium (one-time setup, Linux + Docker) | Data never leaves the house. Same backups to Google Drive. Remote access through Tailscale (docs/REMOTE_ACCESS.md). |
| **C. Small cloud server** (Hetzner, EU: CX23 2 vCPU / 4 GB about €5.49, CX33 4 vCPU / 8 GB about €8.49 per month, excl. VAT) | 0 | about €6–11 incl. VAT, + 20% for provider snapshots if wanted | EU data centre (Germany/Finland) | medium | Up when the house has no power or internet. The database (requests, audit log, memory index) would live at the provider: a data-placement decision. Needs Tailscale for access; nothing public. |
| D. Larger managed platforms (managed Postgres, app hosting) | 0 | €30+ | provider | low–medium | More than this system needs today. Not recommended now. |

## Recommendation
1. **Now: stay on A** and make the PC truly always-on (power settings, auto-login). Milestone 6 already made it
   self-repairing and backed up off-site, which was the main gap. No cost.
2. **When the founder wants it up while the PC is off** (travel, power cuts) or Tressé (Milestone 7) needs it 24/7:
   **B, a mini PC at home**, about $250 once. Lowest running cost, data stays at home, same tools as today.
   A refurbished **Windows** mini PC (16 GB, 256 GB SSD, about €200–370, roughly 10–20 W) is the low-effort variant:
   it keeps today's Windows tasks, watchdog and Docker Desktop unchanged, so no Linux work (steps 3 and 6 below) is
   needed. Measure its wall power, restarts and model load before retiring the current PC. For comparison, the
   current PC at 25–60 W around the clock costs about €6–15/month at €0.35/kWh (fewer extra hours if it is on anyway).
3. Choose **C** only if the house's power or internet is unreliable, after agreeing that the database may live at an EU
   provider. Cheapest entry: Hetzner CX23 (about €5.49/month + VAT).

## If B or C is chosen: the steps (a later milestone, about two sessions)
1. Linux + Docker on the new machine; copy the repository and `.env` (never through GitHub).
2. Restore the newest backup into it (`infra/restore.ps1` / `pg_restore`; the monthly restore test proves the dump works).
3. `docker compose -f docker-compose.yml -f infra/milestone5/compose.yml up -d --build`; a systemd timer for the
   watchdog's checks (the Windows-only repairs, scheduled tasks and Docker Desktop start, become `restart: unless-stopped`).
4. **Developer jobs stay on the PC. This needs new work first.** Today every agent request is the same job kind
   (`request.run`), and the queue picks jobs by kind only, so `WORKER_KINDS` cannot keep Developer requests on the PC. A
   server worker would take them and fail, because it has no Claude Code or test runner. First add agent-aware
   routing: a separate job kind, or a capability filter on claims, for requests that need the Developer agent. Then the
   PC worker takes only those, over Tailscale. Obsidian: sync `Company-Brain` with git or a synced folder.
5. Backups and the off-site copy run on the new machine; the restore test runs there monthly.
6. **The dashboard needs a Linux service too.** Today it runs as a Windows scheduled task, and
   `infra/milestone5/compose.yml` starts only the API, worker and scheduler. Add a dashboard build and start service
   on port 3000, pointed at the API, before step 7.
7. Remote access: Tailscale on the new machine (docs/REMOTE_ACCESS.md), two-step sign-in on.

### Cutover and rollback (from Codex's draft #70)
- **Rehearse first** on the new machine with synthetic data: restore into a separate database, check the migration head,
  row and vector counts, sign-in, one job run, one scheduler occurrence (not two), restart recovery. Note how long the
  restore took. Review what the dump contains (requests, approvals, audit log, memory) before real data moves.
- **Cutover:** pause schedules and new requests on the PC, let running jobs finish, stop the PC's worker and scheduler,
  take and verify a final backup, restore it on the new machine, check it, then start there and resume only the
  approved schedules. Keep the PC stack stopped but intact for rollback.
- **Rollback:** if a check fails before the new machine accepted any writes, stop it and restart the PC stack. If it
  did accept writes, stop both, reconcile the new machine's data and anything it already did outside (messages, jobs)
  before reopening either. Only one host owns the queue and the schedules at any time.

## Founder decision (2026-12-08)
**A: keep the PC (free).** Nothing is bought or rented. Revisit B (mini PC) when the system must stay up while the PC is
off, for example for Tressé in Milestone 7.

## Sources
- Hetzner price adjustment (from 15 June 2026): https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/
- N100 mini PC prices (Tom's Hardware, 2026): https://www.tomshardware.com/raspberry-pi/raspberry-pi-and-mini-pc-home-lab-prices-hit-parity-as-dram-costs-skyrocket-price-hikes-force-hobbyists-to-weigh-up-performance-versus-power-consumption
- Tailscale plans: https://tailscale.com/pricing?plan=personal
