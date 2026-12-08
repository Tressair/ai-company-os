# Milestone 6.7 hosting decision

Price snapshot for Germany, 2026-12-08. Keep the current Windows host for the next operating cycle. Measure its average wall power and verify one encrypted off-site restore. Revisit hosting if scheduled work regularly misses its window when the PC is off.

| Option | Cost | What changes |
|---|---|---|
| Current Windows PC | €0 new equipment. At €0.35/kWh, 25–60 W continuously costs about €6.40–€15.33/month. Count only extra hours if the PC already runs for other work. | Keep the existing Windows tasks, Docker Desktop, vault and local runners. Scheduled work still depends on power, sleep settings and the Windows session. |
| Refurbished Windows mini PC | For planning, budget €200–€370 for 16 GB RAM and a 256 GB class SSD. At an assumed 10–20 W, electricity is about €2.56–€5.11/month. | Dedicated home host, with the existing Windows operating model. Home power and internet remain dependencies. Measure representative restarts, model load and wall power before retiring the existing PC. |
| Hetzner Germany, Linux x86 VM | CX23 €5.49/month before VAT, €7.13 including German VAT and €0.50 pre-tax IPv4. CX33 €8.49/month before VAT, €10.70 with VAT and IPv4. Excludes off-host storage, model usage and private-access seats. Tailscale Standard lists US$8/user/month for commercial use if chosen. | Continuous core services independent of the PC. Linux host timers and a private runner connection need a separate implementation and rehearsal. Use the CX33 as the initial sizing candidate if approved, and confirm memory and disk under load. |

Power estimates use 730 hours per month and an illustrative tariff. Hardware examples and cloud availability can change. [German refurbished listings](https://www.idealo.de/preisvergleich/Liste/124421224/lenovo-thinkcentre-m720q-i5-16gb.html), [hardware price examples](https://refurbvergleich.de/desktops/lenovo/thinkcentre-m720q), [Hetzner Germany plan rates](https://docs.hetzner.com/general/infrastructure-and-availability/price-adjustment/), [primary IPv4 rate](https://docs.hetzner.com/cloud/servers/primary-ips/overview/), [Tailscale rates](https://tailscale.com/pricing).

## Data placement

If approved, move the API, dashboard, queue worker, scheduler and PostgreSQL with pgvector to the VM as a single unit. A database dump can include requests, approvals, audit records, memory and vectors. Review that inventory and approve its destination before transferring real data. Keep the Obsidian source vault, local embedding models and Claude Code on the PC. Give the VM only explicitly approved data. Pause vault-dependent, local-model and developer jobs until the supported outbound runner path works. Keep deployment credentials on their owning host and the off-site encryption key in the founder's password manager. Use encrypted off-host copies with an independently verified restore.

## Rehearsal and cutover

1. Record the selected host, monthly ceiling, data scope and acceptable downtime. Inventory the current release, PostgreSQL and pgvector versions, migration head, enabled schedules, pending approvals and queue state.
2. On an approved Linux test host, start PostgreSQL, API, worker and scheduler with the repository's Compose overlay and build the dashboard. Use synthetic data and a separate environment. Keep access private, database and API loopback-bound, and confirm private HTTPS and two-step sign-in on the dashboard before remote use. Configure host timers for backups, restore drills, health checks and log rotation. The Windows watchdog and scheduled tasks do not run on Linux.
3. Rehearse recovery into a separate database. Verify migrations, expected data and vector counts, append-only audit behavior, sign-in, job execution, a single scheduler occurrence, disk capacity and recovery after restart. Record elapsed restore time and the most recent recoverable backup.
4. When an approved production window opens, pause schedules and new submissions on the PC. Drain running jobs and stop the source worker and scheduler. Take and verify the final custom-format backup. Restore on the target, check migration head and data, then start the target processes and resume only approved schedules. Keep the source isolated and available for rollback.
5. If a check fails before any writes on the target, stop target processors and reopen the source. If the target accepted writes, freeze both sides and reconcile target data and external effects before reopening either. Record which host owns the queue and schedules.

Implementation, spending and production cutover require a founder decision. The evaluation can be completed while the current deployment remains on the PC.
