"""TRESSAIR research workflows and the weekly store note (Milestone 7, phase 7.6).

Research templates are ready-made requests for the `tressair` project. Each one is filed with plan review on:
the Director plans it (one planning call) and the request then waits for the founder's Start, so nothing is
spent on the work until the founder says go. Agents read the store summary (phase 7.2) as context. They only
PROPOSE: a store change they suggest goes through the gated door (app/store_changes.py) or to the founder.

The weekly store note is written by the system into the Obsidian vault (Projects/), from the read-only store and
n8n summaries. No model call.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

RULES = ("\n\nRules for this request: use the TRESSAIR store summary in your context (read-only data) and say "
         "what you could not verify. PROPOSALS ONLY: do not change the store, do not contact customers or suppliers, "
         "do not spend money. List any store change you recommend as a proposal (product, field, old value, new "
         "value, why), so the founder or the gated store door can decide. The brand is spelled TRESSAIR.")

TEMPLATES: dict[str, dict[str, str]] = {
    "product-research": {
        "title": "Product research",
        "text": "TRESSAIR product research: which 3 to 5 beauty and hair-care products fit the store next, for whom, "
                "at what price range, and what risks (supplier, shipping, returns, rules) each has.",
    },
    "trend-scan": {
        "title": "Trend scan",
        "text": "TRESSAIR trend scan: what is trending this month in hair care and beauty tools in Italy and Europe, "
                "and which trends match the current products. Separate facts with sources from guesses.",
    },
    "stock-advice": {
        "title": "Stock advice",
        "text": "TRESSAIR stock advice: from the store summary (sales, low stock, products on sale), which products "
                "need restocking, which should be paused, and how many units to order, with the reasoning.",
    },
    "campaign-proposal": {
        "title": "Campaign proposal",
        "text": "TRESSAIR campaign proposal: one marketing campaign for the next 2 weeks (goal, audience, channel, "
                "message, budget range, how to measure). Nothing is booked or published.",
    },
    "support-drafts": {
        "title": "Customer-support drafts",
        "text": "TRESSAIR customer-support drafts: short reply templates (Italian and English) for the 6 most "
                "common questions (shipping times, returns, product use, order status, damaged item, pre-order). "
                "Drafts only: nothing is sent.",
    },
}


def templates() -> list[dict]:
    return [{"key": k, "title": v["title"], "text": v["text"]} for k, v in TEMPLATES.items()]


def file_request(db, orchestrator, key: str, actor: str = "founder", extra: str = ""):
    from sqlalchemy import select

    from .models import Project
    t = TEMPLATES.get(key)
    if t is None:
        raise KeyError(key)
    project = db.scalar(select(Project).where(Project.key == "tressair"))
    if project is None:
        raise LookupError("the tressair project is missing")
    text = t["text"] + (f"\n\nFounder's note: {extra.strip()[:2000]}" if extra.strip() else "") + RULES
    return orchestrator.submit_request(project, text, actor=actor, review_plan=True)


def weekly_note(db, settings, now: datetime | None = None) -> dict:
    """Write this week's TRESSAIR note into the vault (Projects/). Skipped with nothing to report."""
    from . import brain, n8n, shopify
    now = now or datetime.now(timezone.utc)
    day = now.date().isoformat()
    store, flows = shopify.stored(db) or {}, n8n.stored(db) or {}
    if not store.get("fetched_at") and not flows.get("generated_at"):
        return {"skipped": "no store or n8n summary yet"}
    lines = [f"# TRESSAIR week to {day}", ""]

    def when(ts: str) -> tuple[str, bool]:
        """The summary's own time as a source label, and whether it is too old to describe this week."""
        at = datetime.fromisoformat(ts)
        return f"[verified: TRESSAIR read-only summary of {at.strftime('%Y-%m-%d %H:%M')} UTC]", now - at > timedelta(days=2)

    if store.get("fetched_at"):
        src, old = when(store["fetched_at"])
        lines += ["## Store", ""]
        if store.get("error"):
            lines.append(f"- The last refresh failed: {store['error']}")
        if old:
            lines += [f"- The store summary is from {store['fetched_at'][:10]}, too old for this week: no sales figures. "
                      "Switch on `shopify-refresh` (Operations → Schedules) or check the Shopify key.", ""]
        else:
            cur = (store.get("shop") or {}).get("currency") or ""
            s7, s30 = store["sales"]["last_7d"], store["sales"]["last_30d"]
            p = store["products"]
            lines += [f"- Sales last 7 days: {s7['orders']} orders, {s7['total']} {cur}"
                      + (" (incomplete)" if s7.get("partial") else "") + f". {src}",
                      f"- Sales last 30 days: {s30['orders']} orders, {s30['total']} {cur}"
                      + (" (incomplete)" if s30.get("partial") else "") + f". {src}",
                      f"- Products: {p.get('active')} on sale, {p.get('draft')} draft, {p.get('total')} in total. {src}",
                      f"- Low stock: {len(store['low_stock']['items'])} variant(s) at or below "
                      f"{store['low_stock']['threshold']}"
                      + (" (first 1,000 only; there may be more)" if store["low_stock"].get("partial") else "")
                      + f". {src}", ""]
            for i in store["low_stock"]["items"][:10]:
                lines.append(f"  - {i['product']}: {i['quantity']}")
    if flows.get("generated_at"):
        src, _ = when(flows["generated_at"])
        stale = now - datetime.fromisoformat(flows["generated_at"]) > n8n.STALE_AFTER
        c = flows.get("counts") or {}
        lines += ["", "## Automations (n8n)", ""]
        if flows.get("error"):
            lines.append(f"- The last refresh failed: {flows['error']}")
        lines.append(f"- {c.get('on', 0)} of {c.get('workflows', 0)} TRESSAIR workflows switched on. {src}")
        if stale:
            lines.append("- No current failure count: the n8n summary is older than 2 hours. "
                         "Switch on `n8n-refresh` or check the n8n key.")
        else:
            shown = flows.get("failures_24h") or []
            total = flows.get("failures_24h_count")
            count = str(total) if total is not None else (f"at least {len(shown)}" if len(shown) >= 20 else str(len(shown)))
            lines.append(f"- Failed runs in the last 24 hours: {count}. {src}")
    src = f"[verified: AI Company OS records, {day}]"
    from sqlalchemy import func, select

    from . import store_changes
    from .models import StoreChange
    pending = int(db.scalar(select(func.count()).select_from(StoreChange).where(
        StoreChange.status.in_(store_changes.WAITING))) or 0)
    lines += ["", "## Store changes", "", f"- Waiting for the founder (or being sent): {pending}. {src}"]
    doc = brain.write_note(db, "project", f"TRESSAIR week {day}", "\n".join(lines), project="tressair",
                           tags=["tressair", "weekly"], actor="system")
    db.commit()
    return {"note": doc.source_path}
