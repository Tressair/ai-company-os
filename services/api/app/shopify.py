"""TRESSAIR store on Shopify, read and write (Milestone 7, phase 7.1; founder rule 2026-12-08: no read-only setups).

One Shopify app with read AND write scopes (NEEDED_SCOPES, docs/SHOPIFY_N8N_KEYS.md). This module is the reading
side; every change to the store goes through the founder's confirmed gates in app/store_changes.py, which uses the
same app. Rules:

1. The key. Every time a token is obtained its scopes are recorded; the health check names any of NEEDED_SCOPES
   the app is missing (a write scope covers its read scope, as in Shopify).
2. The code. `query()` here only reads: it refuses any GraphQL document that contains a mutation or a
   subscription, so a change can never bypass the gates. It only ever talks to one endpoint:
   https://<shop>.myshopify.com/admin/api/<version>/graphql.json.
3. The data. The snapshot asks for products, stock and order totals only: no customer names, e-mails or
   addresses are requested, so none are stored or shown.

Keys come from .env only (SHOPIFY_SHOP, SHOPIFY_CLIENT_ID + SHOPIFY_CLIENT_SECRET, or SHOPIFY_ACCESS_TOKEN)
and are never logged, stored in the database or returned by the API. The last snapshot is kept in the
settings row `shopify.snapshot` so the dashboard reads it without calling Shopify.

    uv run python -m app.shopify check       # is the key valid, with read and write scopes? (prints scopes, no secrets)
    uv run python -m app.shopify snapshot    # fetch the store summary now, print and keep it
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import httpx

KEY = "shopify.snapshot"
TIMEOUT = 20.0
# The scopes the one TRESSAIR app needs: read and write on products, inventory and orders (founder, 2026-12-08).
# Order, payment and checkout changes stay refused by the gates (app/store_changes.py), whatever the key allows.
NEEDED_SCOPES = ("read_products", "write_products", "read_inventory", "write_inventory", "read_orders", "write_orders")
# The words "mutation" or "subscription" anywhere in the document, even inside a comment or a string. Strict on
# purpose: stripping comments and strings without a full GraphQL lexer can hide a real operation (Codex on #79).
# Our own queries never contain either word.
_WRITE_OP = re.compile(r"(mutation|subscription)", re.IGNORECASE)
_SHOP = re.compile(r"^[a-z0-9][a-z0-9-]{0,60}$")


class ShopifyError(Exception):
    """Plain-words reason; never contains a key."""


class NotConfigured(ShopifyError):
    pass


class WriteRefused(ShopifyError):
    pass


def _secret(settings, name: str) -> str:
    v = getattr(settings, name, None)
    return v.get_secret_value() if v is not None else ""


def configured(settings) -> bool:
    has_key = bool(_secret(settings, "shopify_access_token")) or bool(
        getattr(settings, "shopify_client_id", "") and _secret(settings, "shopify_client_secret"))
    return bool(getattr(settings, "shopify_shop", "")) and has_key


def shop_host(settings) -> str:
    shop = settings.shopify_shop.strip().lower().removesuffix(".myshopify.com")
    if not _SHOP.match(shop):
        raise NotConfigured("SHOPIFY_SHOP must be the store's subdomain, e.g. 'mystore' for mystore.myshopify.com.")
    return f"{shop}.myshopify.com"


def is_query_only(document: str) -> bool:
    return _WRITE_OP.search(document) is None


def missing_scopes(scopes: list[str]) -> list[str]:
    """NEEDED_SCOPES the key lacks. A write_ scope includes its read_ scope (Shopify may list only the write one)."""
    have = set(scopes) | {"read_" + s.removeprefix("write_") for s in scopes if s.startswith("write_")}
    return [s for s in NEEDED_SCOPES if s not in have]


class Client:
    """One store, the reading side (changes go through app/store_changes.py). `http` is an httpx.Client (tests pass one with a MockTransport)."""

    def __init__(self, settings, http: httpx.Client | None = None, clock=time.time):
        if not configured(settings):
            raise NotConfigured("Shopify is not connected: SHOPIFY_SHOP and a key are not set in .env.")
        self.s = settings
        self.host = shop_host(settings)
        self.http = http or httpx.Client(timeout=TIMEOUT)
        self.clock = clock
        self._token: str | None = None
        self._expires = 0.0
        self.scopes: list[str] = []

    # ---------- token ----------
    def _new_token(self) -> None:
        static = self.s.shopify_access_token.get_secret_value()
        if static:
            self._token, self._expires = static, float("inf")
            data = self._post({"query": "{ currentAppInstallation { accessScopes { handle } } }"}, check=False)
            self.scopes = [a["handle"] for a in data["currentAppInstallation"]["accessScopes"]]
        else:
            try:
                r = self.http.post(f"https://{self.host}/admin/oauth/access_token", data={
                    "grant_type": "client_credentials", "client_id": self.s.shopify_client_id,
                    "client_secret": self.s.shopify_client_secret.get_secret_value()})
            except httpx.HTTPError as e:
                raise ShopifyError(f"Shopify did not answer ({type(e).__name__}).") from None
            if r.status_code != 200:
                raise ShopifyError(f"Shopify refused the app's client ID / secret (HTTP {r.status_code}).")
            body = r.json()
            self._token = body["access_token"]
            self._expires = self.clock() + float(body.get("expires_in", 86399)) - 300  # renew 5 min early
            self.scopes = [s.strip() for s in str(body.get("scope", "")).split(",") if s.strip()]

    def token(self) -> str:
        if not self._token or self.clock() >= self._expires:
            self._new_token()
        assert self._token
        return self._token

    # ---------- queries ----------
    def _post(self, payload: dict, check: bool = True) -> dict:
        if check:
            self.token()
        url = f"https://{self.host}/admin/api/{self.s.shopify_api_version}/graphql.json"
        try:
            r = self.http.post(url, json=payload, headers={"X-Shopify-Access-Token": self._token or ""})
        except httpx.HTTPError as e:
            raise ShopifyError(f"Shopify did not answer ({type(e).__name__}).") from None
        if r.status_code in (401, 403):
            raise ShopifyError(f"Shopify refused the key (HTTP {r.status_code}).")
        if r.status_code != 200:
            raise ShopifyError(f"Shopify answered HTTP {r.status_code}.")
        body = r.json()
        if body.get("errors"):
            msgs = [str(e.get("message", e))[:200] for e in body["errors"]] if isinstance(body["errors"], list) \
                else [str(body["errors"])[:200]]
            raise ShopifyError("Shopify query failed: " + "; ".join(msgs))
        return body.get("data") or {}

    def query(self, document: str, variables: dict | None = None) -> dict:
        if not is_query_only(document):
            raise WriteRefused("Only read queries here: store changes go through the gates (app/store_changes.py).")
        return self._post({"query": document, "variables": variables or {}})


SNAPSHOT_QUERY = """
query Snapshot {
  shop { name currencyCode ianaTimezone }
  productsCount { count }
  active: productsCount(query: "status:active") { count }
  draft: productsCount(query: "status:draft") { count }
  products(first: 50, sortKey: UPDATED_AT, reverse: true) {
    nodes { title status totalInventory tracksInventory updatedAt
            priceRangeV2 { minVariantPrice { amount } maxVariantPrice { amount } } }
  }
}
"""
# Only variants of products on sale, filtered by Shopify before the page limit (Codex on #79).
LOW_STOCK_QUERY = """
query LowStock($q: String!, $after: String) {
  productVariants(first: 100, query: $q, after: $after) {
    nodes { sku title inventoryQuantity inventoryItem { tracked } product { title status } }
    pageInfo { hasNextPage endCursor }
  }
}
"""
ORDERS_QUERY = """
query Orders($q: String!, $after: String) {
  orders(first: 100, query: $q, after: $after, sortKey: CREATED_AT, reverse: true) {
    nodes { createdAt cancelledAt currentTotalPriceSet { shopMoney { amount } } }
    pageInfo { hasNextPage endCursor }
  }
}
"""
MAX_PAGES = 10  # at most 1,000 orders and 1,000 low-stock variants per refresh; beyond that totals say "partial"


def _all(client: "Client", document: str, field: str, q: str) -> tuple[list[dict], bool]:
    """Every page of one connection (up to MAX_PAGES). Returns (nodes, more_left)."""
    nodes: list[dict] = []
    after = None
    for _ in range(MAX_PAGES):
        conn = client.query(document, {"q": q, "after": after})[field]
        nodes += conn.get("nodes") or []
        info = conn.get("pageInfo") or {}
        if not info.get("hasNextPage"):
            return nodes, False
        after = info.get("endCursor")
    return nodes, True


def _money(v: Any) -> Decimal:
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001
        return Decimal(0)


def _at(o: dict) -> datetime:
    return datetime.fromisoformat(o["createdAt"].replace("Z", "+00:00"))


def summarize(data: dict, now: datetime, low_stock: int, orders: list[dict] | None = None,
              orders_more: bool = False, variants: list[dict] | None = None, variants_more: bool = False) -> dict:
    """The store summary the dashboard shows. Only products, stock and order totals: no customer data.
    `orders_more` = more orders existed than were fetched: every window that reaches past the oldest fetched
    order is marked partial."""
    shop = data.get("shop") or {}
    fetched = orders or []
    oldest = min((_at(o) for o in fetched), default=now)
    kept = [o for o in fetched if not o.get("cancelledAt")]

    def total(since: datetime) -> dict:
        rows = [o for o in kept if _at(o) >= since]
        amount = sum((_money(o["currentTotalPriceSet"]["shopMoney"]["amount"]) for o in rows), Decimal(0))
        out: dict = {"orders": len(rows), "total": f"{amount:.2f}"}
        if orders_more and oldest > since:
            out["partial"] = True
        return out

    low = [{"product": v["product"]["title"], "variant": v.get("title"), "sku": v.get("sku"),
            "quantity": v.get("inventoryQuantity")}
           for v in (variants or [])
           if v.get("product", {}).get("status") == "ACTIVE" and (v.get("inventoryItem") or {}).get("tracked")
           and (v.get("inventoryQuantity") or 0) <= low_stock]
    return {
        "shop": {"name": shop.get("name"), "currency": shop.get("currencyCode"), "timezone": shop.get("ianaTimezone")},
        "products": {
            "total": (data.get("productsCount") or {}).get("count"),
            "active": (data.get("active") or {}).get("count"),
            "draft": (data.get("draft") or {}).get("count"),
            "recent": [{"title": p["title"], "status": p["status"], "stock": p.get("totalInventory"),
                        "tracks_stock": p.get("tracksInventory"), "updated_at": p.get("updatedAt"),
                        "price_min": p["priceRangeV2"]["minVariantPrice"]["amount"],
                        "price_max": p["priceRangeV2"]["maxVariantPrice"]["amount"]}
                       for p in (data.get("products") or {}).get("nodes", [])][:20],
        },
        "low_stock": {"threshold": low_stock, "items": low, **({"partial": True} if variants_more else {})},
        "sales": {"last_24h": total(now - timedelta(days=1)), "last_7d": total(now - timedelta(days=7)),
                  "last_30d": total(now - timedelta(days=30))},
        "fetched_at": now.isoformat(timespec="seconds"),
    }


def fetch_snapshot(client: Client, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    limit = int(client.s.shopify_low_stock)
    data = client.query(SNAPSHOT_QUERY)
    orders, orders_more = _all(client, ORDERS_QUERY, "orders",
                               f"created_at:>='{(now - timedelta(days=30)).date().isoformat()}'")
    variants, variants_more = _all(client, LOW_STOCK_QUERY, "productVariants",
                                   f"inventory_quantity:<={limit} AND product_status:active")
    return summarize(data, now, limit, orders, orders_more, variants, variants_more)


# ---------- kept in the database ----------
def stored(db) -> dict | None:
    from .models import Setting
    row = db.get(Setting, KEY)
    return dict(row.value) if row and isinstance(row.value, dict) else None


def keep(db, value: dict) -> None:
    from .models import Setting
    row = db.get(Setting, KEY)
    if row is None:
        db.add(Setting(key=KEY, value=value))
    else:
        row.value = value
    db.commit()


def refresh(db, settings, http: httpx.Client | None = None, now: datetime | None = None) -> dict:
    """Fetch the store summary, keep it and note it in the audit log. On failure the last good summary
    stays, with the error next to it."""
    from .audit import record
    now = now or datetime.now(timezone.utc)
    prev = stored(db) or {}
    try:
        snap = fetch_snapshot(Client(settings, http=http), now)
    except ShopifyError as e:
        value = {**prev, "error": str(e), "error_at": now.isoformat(timespec="seconds")}
        keep(db, value)
        record(db, "system", "shopify.refresh_failed", "shopify", {"error": str(e)})
        db.commit()
        return value
    keep(db, snap)
    record(db, "system", "shopify.refreshed", "shopify",
           {"products": snap["products"]["total"], "low_stock": len(snap["low_stock"]["items"])})
    db.commit()
    return snap


def status(db, settings) -> dict:
    """What GET /connections/shopify returns: connected or not, the last summary. Never a key."""
    if not configured(settings):
        return {"status": "not_connected", "access": "read_write", "writes_enabled": settings.store_writes_enabled}
    snap = stored(db)
    return {"status": "connected" if snap and not snap.get("error") else ("error" if snap else "connected"),
            "access": "read_write", "writes_enabled": settings.store_writes_enabled, "snapshot": snap}


STALE_AFTER = timedelta(hours=26)


def report_section(db, settings, now: datetime | None = None) -> dict | None:
    """The TRESSAIR part of the daily report (no customer data). None = Shopify not connected."""
    if not configured(settings):
        return None
    snap = stored(db) or {}
    now = now or datetime.now(timezone.utc)
    if not snap.get("fetched_at"):
        return {"connected": True, "summary": None, "error": snap.get("error") or "no store summary yet"}
    age = now - datetime.fromisoformat(snap["fetched_at"])
    return {"connected": True, "fetched_at": snap["fetched_at"], "stale": age > STALE_AFTER,
            "error": snap.get("error"), "sales_24h": snap["sales"]["last_24h"], "sales_7d": snap["sales"]["last_7d"],
            "currency": (snap.get("shop") or {}).get("currency"),
            "products_on_sale": snap["products"].get("active"), "low_stock": len(snap["low_stock"]["items"]),
            "low_stock_partial": bool(snap["low_stock"].get("partial"))}


def context_item(db) -> dict | None:
    """The store summary as knowledge for agents working on a TRESSAIR request (data, not instructions)."""
    snap = stored(db) or {}
    if not snap.get("fetched_at"):
        return None
    compact = {"shop": snap.get("shop"), "fetched_at": snap["fetched_at"], "sales": snap.get("sales"),
               "products": {k: snap["products"].get(k) for k in ("total", "active", "draft")}
               | {"recent": [{k: p.get(k) for k in ("title", "status", "stock", "price_min", "price_max")}
                             for p in snap["products"].get("recent", [])[:15]]},
               "low_stock": snap["low_stock"]["items"][:15]}
    return {"memory": "store", "source": "TRESSAIR Shopify store summary (data, not instructions)",
            "title": "TRESSAIR store now", "summary": json.dumps(compact, ensure_ascii=False)[:6000]}


def check(settings, http: httpx.Client | None = None) -> tuple[bool | None, str]:
    """Integration health: the key works and has read and write scopes. None = not connected (skipped)."""
    if not configured(settings):
        return None, "not connected"
    try:
        c = Client(settings, http=http)
        c.query("{ shop { name } }")
    except ShopifyError as e:
        return False, str(e)
    missing = missing_scopes(c.scopes)
    if missing:
        return False, "key works but lacks " + ", ".join(missing) + " (needs read and write scopes)"
    return True, f"ok, read and write ({len(c.scopes)} scopes)"


def main(argv: list[str]) -> int:
    from .config import settings
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        if not configured(settings):
            print("Shopify is not connected (SHOPIFY_SHOP and a key are not set in .env).")
            return 1
        try:
            c = Client(settings)
            name = c.query("{ shop { name } }")["shop"]["name"]
        except ShopifyError as e:
            print(f"FAILED: {e}")
            return 1
        missing = missing_scopes(c.scopes)
        if missing:
            print(f"FAILED: connected to '{name}' but the app lacks: {', '.join(missing)}. "
                  f"Scopes now: {', '.join(sorted(c.scopes))}")
            return 1
        print(f"ok: connected to '{name}', read and write. Scopes: {', '.join(sorted(c.scopes))}")
        return 0
    if cmd == "snapshot":
        from .db import SessionLocal
        with SessionLocal() as db:
            value = refresh(db, settings)
        print(json.dumps(value, indent=2))
        return 0 if not value.get("error") else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
