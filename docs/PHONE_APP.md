# Phone app (Android)

_Written 2026-12-08. Status: **built, waiting for remote access to be switched on.**_

## What it is
The Command Center dashboard, installed on the founder's Android phone as an app: its own icon on the home screen,
opens full screen without the browser bar, with a bottom tab bar (Home, Approvals with the waiting count, Activity,
Tasks, More). It is the same code as the dashboard on the PC, so every change to the dashboard reaches the phone
by itself. No Play Store, no fee, nothing to update by hand.

Why not a native Android app: it would be a second program doing the same thing, to build, test and keep in step
forever, and the Play Store costs a one-off $25 developer fee. The installable web app gives the same day-to-day
use for free. A native wrapper (or push notifications) can be added later on top of this without starting over.

## How it is built
| Piece | File |
|---|---|
| App name, icons, full-screen mode, shortcuts (long-press the icon: Approvals, Activity) | `apps/web/app/manifest.ts`, `apps/web/public/icons/` |
| Friendly "can't reach your Command Center" page when the PC or Tailscale is off | `apps/web/public/offline.html`, `apps/web/public/sw.js` |
| Service worker registration (production build, https or localhost only) | `apps/web/components/pwa.tsx` |
| Bottom tab bar on phones (hidden on large screens) | `apps/web/components/shell.tsx` |

Safety: the service worker stores only the offline page and the icon. It never stores API answers or pages, so no
company data stays on the phone. Sign-in is the same two-step sign-in as remote access (founder token + 6-digit code).
Nothing new can be done from the phone that cannot be done on the PC.

## Steps to install (after remote access is switched on)
Remote access must be on first: see `docs/REMOTE_ACCESS.md` (it needs the founder's go; Tailscale's free plan is
for non-commercial use, so that choice is the founder's).

Local PC session:
1. `git pull` on main, then in `apps\web`: `npm ci`.
2. Restart the dashboard task (`install-tasks.ps1 -Dashboard` if it is not installed yet). The task now runs
   `npm run serve`: it builds the production version and serves it, so each start takes about a minute longer
   than the old `npm run dev`, and always serves the newest code.

Founder, on the Android phone:
1. Switch Tailscale on.
2. In Chrome open `https://<pc-name>.<tailnet>.ts.net` and sign in (token + 6-digit code).
3. Chrome menu (⋮) → **Install app** (or **Add to home screen → Install**).
4. Open "AI Company" from the home screen.

The install option only appears over https, which is why it needs the Tailscale address and not a plain `http://` one.
