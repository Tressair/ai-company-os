# Remote access (Milestone 6, phase 6.6)

_Status: **prepared and tested, switched off.** Nothing is reachable from outside this PC until the founder does the
steps below. Written 2026-12-08._

## What it gives
The Command Center (dashboard) on the founder's phone or laptop, wherever they are, over a **private network**:
only the founder's own signed-in devices can reach it. Nothing is opened to the public internet, no router port is
opened, and PostgreSQL and the API stay on 127.0.0.1.

## What is already built (off by default)
| Piece | Setting (`.env`) | What it does |
|---|---|---|
| Two-step sign-in | `FOUNDER_TOTP_SECRET` | The dashboard sign-in needs the founder token **and** a 6-digit code from an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password...). A code works once. Wrong codes are audited (without the code) and slowed down. `app/totp.py`, standard library only. |
| Secure cookie | `COOKIE_SECURE=true` | The session cookie is only ever sent over https (it stays httpOnly and SameSite=Strict). |
| Remote guard | `REMOTE_ACCESS=true` | Refuses every sign-in while two-step sign-in is not set up, so remote access cannot be switched on half-way. |
| No token through the dashboard | always on | The dashboard's proxy (`apps/web/proxy.ts`) removes any `Authorization` header and marks requests; the API refuses the raw token on that path. Only the signed cookie from the two-step sign-in works there. Scripts on the PC still call the API on 127.0.0.1:8010 with the token. |

Tested: `tests/test_remote_access.py` (RFC 6238 reference codes, time window, replay, sign-in with and without a code,
Secure cookie, remote guard, token refused through the dashboard path) and a real `next build` + `next start` check that
an `Authorization` header sent to `/api/...` never reaches the API.

## Recommended way in: Tailscale (private network)
Free plan facts (checked 2026-12-08 on tailscale.com/pricing): the **Personal** plan is $0 for up to 6 users with
unlimited devices, **for non-commercial use**. AI Company OS is the founder's business tooling, so the founder should
decide whether Personal fits or a paid plan is needed. That is a cost decision, so nothing is installed until the founder says so.
Free alternative: Cloudflare Tunnel with Cloudflare Access (the site gets a public address, but every visit must pass a
Cloudflare sign-in first). Tailscale stays the recommendation: nothing is public at all.

### Steps (only when the founder decides; about 15 minutes)
Founder:
1. Install Tailscale on the PC and on the phone (tailscale.com/download), and sign in with the same account on both.
2. In the Tailscale admin console: turn on **MagicDNS** and **HTTPS certificates** (DNS page).
3. On the phone, install an authenticator app if there is none.

Local PC session (not the founder):
1. `uv run python -m app.totp setup` in `services\api`; put `FOUNDER_TOTP_SECRET=...` in `.env`; the founder adds it to
   the authenticator app (type the setup key, or open the `otpauth://` link on the phone). Check: `uv run python -m app.totp now`
   shows the same code as the app.
2. Generate a separate server-only key with `python -c "import secrets; print(secrets.token_urlsafe(32))"` and put it in
   `SESSION_SIGNING_KEY` in `.env`. Keep it distinct from the founder token and authenticator secret.
   Enabling two-step sign-in or rotating any of these values invalidates existing dashboard sessions.
   In `.env`: `COOKIE_SECURE=true`, `REMOTE_ACCESS=true`, and a shorter session, for example `SESSION_DAYS=1`.
3. Restart the API task. Sign in once on the PC (`http://localhost:3000`) with token + code.
4. Start the dashboard task if it is not running (`install-tasks.ps1 -Dashboard`).
5. `tailscale serve --bg --https=443 localhost:3000` (private to the founder's network only; **never** `tailscale funnel`,
   which would make it public).
6. On the phone, with Tailscale on: open `https://<pc-name>.<tailnet>.ts.net`, sign in with token + code.

Phone app: once this works, the dashboard can be installed as an app on the phone, see `docs/PHONE_APP.md`.

Switching it off again: `tailscale serve --https=443 localhost:3000 off`, then `REMOTE_ACCESS=false` (two-step sign-in can stay on).

## Rules that do not change
- PostgreSQL (5433) and the API (8010) are never served, only the dashboard (3000).
- The API keeps refusing everything without the founder (route sweep in `tests/test_security.py`).
- Approvals, budget caps and the emergency stop work the same from the phone; nothing new can be done remotely that
  cannot be done on the PC.
