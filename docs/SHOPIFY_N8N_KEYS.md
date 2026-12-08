# Getting the TRESSAIR Shopify and n8n keys (read-only)

_Written 2026-12-08. One page for the founder, with the Codex task in `docs/CODEX_TASK_SHOPIFY_N8N_KEYS.md`.
Milestone 7 code is merged (`main` `dc2d7b2`); these keys are what switches it on._

## Who does what

| Step | Who | Why |
|---|---|---|
| A. Make the read-only Shopify app and install it on the TRESSAIR store | **Founder only** | Needs the founder's Shopify login and an install approval. No AI can do this for you. |
| B. Make the n8n API key | **Founder only** | Needs the founder's n8n login. |
| C. Put the values into the PC's `.env` | **Founder** (typing into the file), or the PC session if the founder asks | Secrets go straight from the browser into `.env`. Never into a chat, a note or the repo. |
| D. Check the keys are valid and read-only | Codex or the PC session | Read-only commands; they change nothing. |
| E. Restart API and worker, turn on the schedules | PC session (restart); founder (schedules switch) | Only the PC session restarts live services. |

Codex's job (see the task file) is to walk the founder through A and B on screen, check C was done right without
ever printing a secret, and run D. Codex does **not** restart services, change other `.env` lines, flip switches or
commit anything.

## A. The Shopify app (about 5 minutes)

Since 1 January 2026 new "custom apps" can no longer be made inside the store admin. They are made in the free
**Dev Dashboard** and installed on your own store. The system gets its token with Shopify's *client credentials* grant,
which only works when the app and the store belong to the **same Shopify organization**, so sign in with the account
that owns the TRESSAIR store.

1. Open <https://dev.shopify.com/dashboard> and sign in with the TRESSAIR store owner account.
2. **Create app** → start from the Dev Dashboard → name: `AI Company OS (read-only)`.
3. In the app's **Versions** → new version → **Access / scopes**, tick only:
   - `read_products`
   - `read_inventory`
   - `read_orders`

   Nothing that starts with `write_`. (The system refuses a key with any write scope, on purpose.) **Release** the version.
4. **Install** the app on the TRESSAIR store and approve.
5. Open the app's **Settings**. You will need three values: the store subdomain (the part before `.myshopify.com`),
   the **Client ID** and the **Client secret**. Leave the tab open for step C.

If the check later says Shopify refused orders, give the app *Protected customer data* access, level 1, in the
Dev Dashboard. The system still never asks for names, e-mails or addresses.

## B. The n8n API key (about 2 minutes)

1. In n8n Cloud: **Settings → n8n API → Create an API key**, label `AI Company OS (read-only)`.
2. If your plan offers scopes, tick only `workflow:list`, `workflow:read`, `execution:list`, `execution:read`.
3. Copy the key (n8n shows it once). Your n8n address is `https://<name>.app.n8n.cloud`. Leave the tab open for step C.

Nothing here switches any TRESSAIR workflow on. They all stay off.

## C. Into the PC's `.env` (founder, about 2 minutes)

Open `.env` in the repository root of the live checkout on the PC with Notepad and add these lines at the end,
pasting each value straight from the browser:

```
SHOPIFY_SHOP=<subdomain only, without .myshopify.com>
SHOPIFY_CLIENT_ID=<Client ID>
SHOPIFY_CLIENT_SECRET=<Client secret>
N8N_BASE_URL=https://<name>.app.n8n.cloud
N8N_API_KEY=<the key>
```

Rules: no quotes, no spaces around `=`, no trailing `/` on the n8n address. Do **not** add or change
`STORE_WRITES_ENABLED` (stays off) and do not touch `LIVE_PROVIDERS`. Save and close. Never paste these values in a
chat with Claude, Codex or ChatGPT.

## D. Check (Codex or the PC session)

In `services\api` on the PC:

```
uv run python -m app.shopify check     # must print: ok: connected to '...', read-only. Scopes: read_inventory, read_orders, read_products
uv run python -m app.n8n check         # must print: ok: ok, read-only
```

Both only read. They print scopes and names, never secrets. If one fails, see "If something goes wrong" below.

## E. Switch on (PC session, then founder)

1. PC session: `uv run python -m app.shopify snapshot` and `uv run python -m app.n8n snapshot`, restart the API
   and the worker one at a time, check `/ops` shows Shopify and n8n connected, then brain-sync.
2. Founder: Operations → Schedules → switch on `shopify-refresh`, `n8n-refresh` and `tressair-weekly`.
3. The next daily report has a TRESSAIR section.

## If something goes wrong

| Message | Meaning | Fix |
|---|---|---|
| `not connected` | A line is missing or misspelled in `.env` | Compare the names above letter by letter |
| `FAILED: ...` naming write scopes | The app has a `write_` scope | Make a new app version with only the three `read_` scopes, release, approve the update on the store |
| Shopify `401` / `invalid_client` | Wrong Client ID or secret, or the app is not installed on this store | Copy both again from Settings; check step A4 |
| Shopify `400` on the token | App and store are in different Shopify organizations | Create the app while signed in as the store owner |
| n8n `401` | Wrong or expired key | Make a new key in n8n |
| n8n `403` | Key lacks a scope | Add the four scopes above |
