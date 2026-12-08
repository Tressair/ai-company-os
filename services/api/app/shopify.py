"""TRESSAIR store on Shopify, read-only (Milestone 7, phase 7.1).

The system may LOOK at the store (products, stock, sales totals) and can never change it. Three locks:

1. The key. The founder makes a Shopify app that has only `read_*` scopes (docs/MILESTONE_7_PLAN.md).
   Every time a token is obtained, its scopes are checked: a token that carries any scope that is not
   `read_*` is refused and nothing is asked of the store with it.
2. The code. `query()` refuses any GraphQL document that contains a mutation or a subscription, and it
   only ever talks to one endpoint: https://<shop>.myshopify.com/admin/api/<version>/graphql.json.
3. The data. The snapshot asks for products, stock and order totals only: no customer names, e-mails or
   addresses are requested, so none are stored or shown.

Keys come from .env only (SHOPIFY_SHOP, SHOPIFY_CLIENT_ID + SHOPIFY_CLIENT_SECRET, or SHOPIFY_ACCESS_TOKEN)
and are never logged, stored in the database or returned by the API. The last snapshot is kept in the
settings row `shopify.snapshot` so the dashboard reads it without calling Shopify.

    uv run python -m app.shopify check       # is the key valid and read-only? (prints scopes, no secrets)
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
# A scope that only reads. Anything else (write_*, unauthenticated_write_*, ...) makes the key unusable here.
READ_SCOPE = re.compile(r"^(read_[a-z0-9_.]+|unauthenticated_read_[a-z0-9_.]+)$")
# A mutation or subscription anywhere in the document (comments and strings removed first).
_WRITE_OP = re.compile(r"\b(mutation|subscription)\b", re.IGNORECASE)
_STRINGS = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"')
_COMMENTS = re.compile(r"#[^\n]*")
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


def is_read_only(document: str) -> bool:
    cleaned = _COMMENTS.sub(" ", _STRINGS.sub('""', document))
    return _WRITE_OP.search(cleaned) is None


def write_scopes(scopes: list[str]) -> list[str]:
    return sorted(s for s in scopes if not READ_SCOPE.match(s))


class Client:
    """One store, read-only. `http` is an httpx.Client (tests pass one with a MockTransport)."""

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
        bad = write_scopes(self.scopes)
        if bad:
            self._token, self._expires = None, 0.0
            raise WriteRefused("The Shopify key can CHANGE the store (" + ", ".join(bad[:5])
                               + (", ..." if len(bad) > 5 else "") + "). It is refused: make an app with only "
                               "read_ scopes (docs/MILESTONE_7_PLAN.md, phase 7.1).")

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
        if not is_read_only(document):
            raise WriteRefused("Only read queries are allowed: this connection never changes the store.")
        return self._post({"query": document, "variables": variables or {}})


SNAPSHOT_QUERY = """
query Snapshot($since: String!, $low: String!) {
  shop { name currencyCode ianaTimezone }
  productsCount { count }
  active: productsCount(query: "status:active") { count }
  draft: productsCount(query: "status:draft") { count }
  products(first: 50, sortKey: UPDATED_AT, reverse: true) {
    nodes { title status totalInventory tracksInventory updatedAt
            priceRangeV2 { minVariantPrice { amount } maxVariantPrice { amount } } }
  }
  lowStock: productVariants(first: 50, query: $low) {
    nodes { sku title inventoryQuantity product { title status tracksInventory } }
  }
  orders30: orders(first: 100, query: $since, sortKey: CREATED_AT, reverse: true) {
    nodes { createdAt cancelledAt displayFinancialStatus currentTotalPriceSet { shopMoney { amount } } }
    pageInfo { hasNextPage }
  }
}
"""


def _money(v: Any) -> Decimal:
    try:
        return Decimal(str(v))
    except Exception:  # noqa: BLE001
        return Decimal(0)


def summarize(data: dict, now: datetime, low_stock: int) -> dict:
    """The store summary the dashboard shows. Only products, stock and order totals: no customer data."""
    shop = data.get("shop") or {}
    orders = [o for o in (data.get("orders30") or {}).get("nodes", []) if not o.get("cancelledAt")]
    day_ago, week_ago = now - timedelta(days=1), now - timedelta(days=7)

    def total(since: datetime) -> tuple[int, str]:
        rows = [o for o in orders if datetime.fromisoformat(o["createdAt"].replace("Z", "+00:00")) >= since]
        amount = sum((_money(o["currentTotalPriceSet"]["shopMoney"]["amount"]) for o in rows), Decimal(0))
        return len(rows), f"{amount:.2f}"

    n1, s1 = total(day_ago)
    n7, s7 = total(week_ago)
    n30, s30 = total(now - timedelta(days=30))
    low = [{"product": v["product"]["title"], "variant": v.get("title"), "sku": v.get("sku"),
            "quantity": v.get("inventoryQuantity")}
           for v in (data.get("lowStock") or {}).get("nodes", [])
           if v.get("product", {}).get("status") == "ACTIVE" and v["product"].get("tracksInventory")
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
        "low_stock": {"threshold": low_stock, "items": low},
        "sales": {"last_24h": {"orders": n1, "total": s1}, "last_7d": {"orders": n7, "total": s7},
                  "last_30d": {"orders": n30, "total": s30,
                               "partial": bool((data.get("orders30") or {}).get("pageInfo", {}).get("hasNextPage"))}},
        "fetched_at": now.isoformat(timespec="seconds"),
    }


def fetch_snapshot(client: Client, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    since = f"created_at:>='{(now - timedelta(days=30)).date().isoformat()}'"
    low = f"inventory_quantity:<={int(client.s.shopify_low_stock)}"
    data = client.query(SNAPSHOT_QUERY, {"since": since, "low": low})
    return summarize(data, now, int(client.s.shopify_low_stock))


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
        return {"status": "not_connected", "read_only": True}
    snap = stored(db)
    return {"status": "connected" if snap and not snap.get("error") else ("error" if snap else "connected"),
            "read_only": True, "snapshot": snap}


def check(settings, http: httpx.Client | None = None) -> tuple[bool | None, str]:
    """Integration health: the key works and is read-only. None = not connected (skipped)."""
    if not configured(settings):
        return None, "not connected"
    try:
        c = Client(settings, http=http)
        c.query("{ shop { name } }")
    except WriteRefused:
        return False, "key can change the store: refused (needs read-only scopes)"
    except ShopifyError as e:
        return False, str(e)
    return True, f"ok, read-only ({len(c.scopes)} read scopes)"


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
        print(f"ok: connected to '{name}', read-only. Scopes: {', '.join(sorted(c.scopes))}")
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
