# Codex task: help the founder get the Shopify and n8n keys (read and write)

_Written 2026-12-08 by Claude at the founder's request ("give Codex the work"). Paste the "Task" block into Codex
on the founder's PC. Background and the founder's click-by-click steps: `docs/SHOPIFY_N8N_KEYS.md`. Updated
2026-12-08 16:45 UTC: founder's rule, read AND write everywhere, no read-only setups._

## Task (paste this into Codex)

```
Repository: Tressair/ai-company-os, live checkout on this PC. Read docs/SHOPIFY_N8N_KEYS.md first and follow it.

Goal: the founder ends up with ONE Shopify Dev Dashboard app with read AND write scopes installed on the TRESSAIR
store and an n8n API key with read AND write scopes, both written into the PC's .env, and both checks pass. Brand
is spelled TRESSAIR. Store changes then go through the founder's confirmed gates in the code (text/tags/images
auto; price <=10% and stock auto within a daily limit; everything else waits for the founder; payments refused).

Do:
1. Walk the founder through section A (Shopify app, scopes read_products, write_products, read_inventory,
   write_inventory, read_orders, write_orders) and section B (n8n API key with read and write scopes: all
   workflow:, execution: and tag: scopes, or full access if the plan has no scope choice). The founder clicks
   and logs in; you explain each screen. If the screen differs from the doc, tell the founder what to look for and
   note the difference in your report.
2. Section C: the founder pastes the five values into .env themselves. Then verify WITHOUT printing values, e.g. in
   PowerShell from the repo root:
     Select-String -Path .env -Pattern '^(SHOPIFY_SHOP|SHOPIFY_CLIENT_ID|SHOPIFY_CLIENT_SECRET|N8N_BASE_URL|N8N_API_KEY)=' |
       ForEach-Object { ($_.Line -split '=',2)[0] + ' set, length ' + ($_.Line -split '=',2)[1].Length }
   Each name must appear exactly once with a non-zero length. SHOPIFY_SHOP must not end in .myshopify.com;
   N8N_BASE_URL must start with https:// and have no trailing slash (these two are not secret, you may show them).
   If .env has a line STORE_WRITES_ENABLED=false from before, tell the founder to delete it (writes are on by
   default through the gates); SHOPIFY_WRITE_CLIENT_ID / SHOPIFY_WRITE_CLIENT_SECRET lines are no longer used.
3. Section D: in services\api run `uv run python -m app.shopify check` and `uv run python -m app.n8n check`.
   Both only look and change nothing. The Shopify check must say "read and write". Report their output. If one fails, use the table at the end of the doc and help the founder fix it.

Do NOT:
- Ask the founder to paste any secret into this chat, and never print, log, copy or commit a secret.
- Make any store change yourself, or publish / unpublish any n8n workflow (they all stay as they are).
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
can guide, verify and run the checks; the founder does the clicks and the paste.

## After Codex reports

The live-PC Claude session (section E of `docs/SHOPIFY_N8N_KEYS.md`): snapshots, restart API and worker one at a
time, `/ops` shows Shopify and n8n connected, brain-sync. Then the founder switches on `shopify-refresh`,
`n8n-refresh` and `tressair-weekly`.
