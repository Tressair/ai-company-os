# Codex task: help the founder get the read-only Shopify and n8n keys

_Written 2026-12-08 by Claude at the founder's request ("give Codex the work"). Paste the "Task" block into Codex
on the founder's PC. Background and the founder's click-by-click steps: `docs/SHOPIFY_N8N_KEYS.md`._

## Task (paste this into Codex)

```
Repository: Tressair/ai-company-os, live checkout on this PC. Read docs/SHOPIFY_N8N_KEYS.md first and follow it.

Goal: the founder ends up with a read-only Shopify Dev Dashboard app installed on the TRESSAIR store and an n8n API
key, both written into the PC's .env, and both checks pass. Brand is spelled TRESSAIR.

Do:
1. Walk the founder through section A (Shopify app, scopes read_products, read_inventory, read_orders ONLY) and
   section B (n8n API key, scopes workflow:list, workflow:read, execution:list, execution:read). The founder clicks
   and logs in; you explain each screen. If the screen differs from the doc, tell the founder what to look for and
   note the difference in your report.
2. Section C: the founder pastes the five values into .env themselves. Then verify WITHOUT printing values, e.g. in
   PowerShell from the repo root:
     Select-String -Path .env -Pattern '^(SHOPIFY_SHOP|SHOPIFY_CLIENT_ID|SHOPIFY_CLIENT_SECRET|N8N_BASE_URL|N8N_API_KEY)=' |
       ForEach-Object { ($_.Line -split '=',2)[0] + ' set, length ' + ($_.Line -split '=',2)[1].Length }
   Each name must appear exactly once with a non-zero length. SHOPIFY_SHOP must not end in .myshopify.com;
   N8N_BASE_URL must start with https:// and have no trailing slash (these two are not secret, you may show them).
3. Section D: in services\api run `uv run python -m app.shopify check` and `uv run python -m app.n8n check`.
   Both only read. Report their output. If one fails, use the table at the end of the doc and help the founder fix it.

Do NOT:
- Ask the founder to paste any secret into this chat, and never print, log, copy or commit a secret.
- Add any write_ scope, create the separate write app, or set STORE_WRITES_ENABLED (it stays false/absent).
- Change LIVE_PROVIDERS or any other .env line, restart the API/worker/scheduler, switch schedules on, or
  switch any n8n workflow on. Those belong to the live-PC Claude session and the founder.
- Run `snapshot`, `alembic`, `git pull`, or edit/commit code. No pull request for this task.
- Use paid OpenAI services.

Report back (plain text, no secrets): which steps are done, the two check outputs, anything that differed from
the doc. The founder will forward it to the Claude "Run the PC rollout and live setup" thread, which then runs
section E (snapshots, restarts, /ops check, brain-sync).
```

## Why Codex cannot do it alone

Creating the app, installing it and creating the n8n key all need the founder's own logins and approvals. Codex
can guide, verify and run the read-only checks; the founder does the clicks and the paste.

## After Codex reports

The live-PC Claude session (section E of `docs/SHOPIFY_N8N_KEYS.md`): snapshots, restart API and worker one at a
time, `/ops` shows Shopify and n8n connected, brain-sync. Then the founder switches on `shopify-refresh`,
`n8n-refresh` and `tressair-weekly`.
