"""Changes to the TRESSAIR store through one gated door (Milestone 7, phase 7.5).

Any integrated AI (Claude, Claude Code, ChatGPT, Codex, the company's own agents, later ones) SUBMITS a change
proposal here; nothing writes to the store any other way. The gates were confirmed by the founder on 2026-12-08:

| Kind | Gate |
|---|---|
| text (title, description, SEO), tags, image (add) | applies by itself, within a daily limit |
| price | by itself if the change is at most 10% and within the daily limit; otherwise the founder decides |
| stock (set a quantity at a location) | by itself within the daily limit |
| other (new product, publish / archive, discounts, theme, customer messages, ...) | the founder decides |
| payment, refund, payout, order or checkout changes | refused, always |

Over a daily limit, or when the current value cannot be read (so a price % cannot be checked), a change waits for
the founder instead. Every change keeps the value it replaces (`before`) so the founder can undo it, and every
step is in the audit log.

Master switch: STORE_WRITES_ENABLED (off by default). While off, proposals are still recorded and judged; one that
would apply by itself is kept as `held`, and approving one only records the decision. Writing also needs a
SEPARATE Shopify app with write scopes (SHOPIFY_WRITE_CLIENT_ID / _SECRET); the read-only key of phase 7.1 stays
read-only. The write client can send exactly three mutations: productUpdate, productVariantsBulkUpdate and
inventorySetQuantities. Kind `other` is never sent by this system: once approved, the founder does it in Shopify.
"""
from __future__ import annotations

import re
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from sqlalchemy import func, select, text

KINDS = ("text", "tags", "image", "price", "stock", "other")
REFUSED_KINDS = ("payment", "refund", "payout", "order", "checkout", "gift_card")
AUTO_KINDS = {"text": "content", "tags": "content", "image": "content", "price": "price", "stock": "stock"}
_GID = re.compile(r"^gid://shopify/(Product|ProductVariant|InventoryItem|Location)/\d{1,20}$")
_REFUSE_WORDS = re.compile(r"\b(payments?|refund(s|ed|ing)?|payouts?|charges?|chargebacks?|checkouts?|gift ?cards?|"
                           r"captures?|orders?|transactions?|bank)\b", re.IGNORECASE)


class ProposalError(ValueError):
    pass


# Kinds whose change replaces a value we must know first (for undo and for stock's changeFromQuantity).
NEEDS_BEFORE = ("text", "tags", "price", "stock")
# Statuses that use up a daily automatic slot: kept for later, being sent, sent, or sent with an error.
_SLOT_STATUSES = ("held", "sending", "applied", "failed", "undone")
_GATE_LOCK = threading.RLock()  # one store change at a time in this process
_PG_LOCK_ID = 7_507_001         # and across processes on PostgreSQL (advisory lock on its own connection)


@contextmanager
def _one_at_a_time(db):
    """Store changes run strictly one after another: read the current value, judge, record and send, with nothing
    in between. They are rare, so this costs nothing, and two proposals can never both pass a gate against the same
    old value (e.g. two 10% price steps that together are 17%)."""
    with _GATE_LOCK:
        conn = None
        if db.get_bind().dialect.name == "postgresql":
            conn = db.get_bind().connect()
            conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _PG_LOCK_ID})
        try:
            yield
        finally:
            if conn is not None:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _PG_LOCK_ID})
                conn.close()


def _gid(v: Any, kind: str) -> str:
    s = str(v or "")
    if not _GID.match(s) or f"/{kind}/" not in s:
        raise ProposalError(f"needs a Shopify {kind} id (gid://shopify/{kind}/<number>)")
    return s


def _money(v: Any) -> Decimal:
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        raise ProposalError("price must be a number") from None
    if d <= 0 or d > Decimal("100000"):
        raise ProposalError("price must be above 0")
    return d.quantize(Decimal("0.01"))


def normalize(kind: str, change: dict) -> tuple[str, dict, str]:
    """Checks the shape of a proposal. Returns (target, clean change, one-line summary)."""
    c = change or {}
    if kind == "text":
        pid = _gid(c.get("product_id"), "Product")
        fields = {k: str(c[k])[:20000] for k in ("title", "description_html", "seo_title", "seo_description")
                  if c.get(k) is not None}
        if not fields:
            raise ProposalError("text: give title, description_html, seo_title or seo_description")
        return pid, {"product_id": pid, **fields}, "Text: " + ", ".join(fields)
    if kind == "tags":
        pid = _gid(c.get("product_id"), "Product")
        tags = c.get("tags")
        if not isinstance(tags, list) or len(tags) > 250:
            raise ProposalError("tags: a list of up to 250 tags (it replaces the product's tags)")
        tags = [str(t).strip()[:255] for t in tags if str(t).strip()]
        return pid, {"product_id": pid, "tags": tags}, f"Tags: {', '.join(tags[:8])}"
    if kind == "image":
        pid = _gid(c.get("product_id"), "Product")
        url = str(c.get("url") or "")
        if not url.startswith("https://") or len(url) > 2000:
            raise ProposalError("image: an https url of the picture")
        return pid, {"product_id": pid, "url": url, "alt": str(c.get("alt") or "")[:512]}, "Add an image"
    if kind == "price":
        pid = _gid(c.get("product_id"), "Product")
        vid = _gid(c.get("variant_id"), "ProductVariant")
        price = _money(c.get("price"))
        return vid, {"product_id": pid, "variant_id": vid, "price": str(price)}, f"Price to {price}"
    if kind == "stock":
        iid = _gid(c.get("inventory_item_id"), "InventoryItem")
        lid = _gid(c.get("location_id"), "Location")
        raw = c.get("quantity")
        if isinstance(raw, bool) or not (isinstance(raw, int) or (isinstance(raw, str) and re.fullmatch(r"\d{1,6}", raw.strip()))):
            raise ProposalError("stock: quantity must be a whole number (no fractions)")
        qty = int(raw)
        if not 0 <= qty <= 100000:
            raise ProposalError("stock: quantity between 0 and 100000")
        return iid, {"inventory_item_id": iid, "location_id": lid, "quantity": qty}, f"Stock to {qty}"
    if kind == "other":
        what = str(c.get("description") or "").strip()
        if not what:
            raise ProposalError("other: describe the change in words")
        return str(c.get("target") or "")[:200], {"description": what[:4000]}, what[:200]
    raise ProposalError(f"unknown kind '{kind}' (one of: {', '.join(KINDS)})")


# ---------- reading the current value (for the price rule and for undo) ----------
BEFORE_QUERY = """
query Before($p: ID!, $v: ID!, $i: ID!, $l: ID!, $withP: Boolean!, $withV: Boolean!, $withI: Boolean!) {
  product(id: $p) @include(if: $withP) { title descriptionHtml seo { title description } tags }
  productVariant(id: $v) @include(if: $withV) { price product { id } }
  inventoryItem(id: $i) @include(if: $withI) {
    inventoryLevel(locationId: $l) { quantities(names: ["available"]) { quantity } }
  }
}
"""
_NONE = "gid://shopify/Product/0"


def read_before(read_client, kind: str, change: dict) -> dict | None:
    """The values the change would replace, read with the read-only key. None = unknown."""
    if read_client is None or kind in ("other", "image"):
        return {} if kind == "image" else None
    v = {"p": change.get("product_id", _NONE), "v": change.get("variant_id", "gid://shopify/ProductVariant/0"),
         "i": change.get("inventory_item_id", "gid://shopify/InventoryItem/0"),
         "l": change.get("location_id", "gid://shopify/Location/0"),
         "withP": kind in ("text", "tags"), "withV": kind == "price", "withI": kind == "stock"}
    data = read_client.query(BEFORE_QUERY, v)
    if kind in ("text", "tags"):
        p = data.get("product")
        if not p:
            return None
        if kind == "tags":
            return {"tags": p.get("tags") or []}
        seo = p.get("seo") or {}
        full = {"title": p.get("title"), "description_html": p.get("descriptionHtml"),
                "seo_title": seo.get("title"), "seo_description": seo.get("description")}
        return {k: full[k] for k in change if k in full}
    if kind == "price":
        pv = data.get("productVariant")
        if not pv or (pv.get("product") or {}).get("id") != change["product_id"]:
            return None
        return {"price": str(pv.get("price"))}
    if kind == "stock":
        lvl = (data.get("inventoryItem") or {}).get("inventoryLevel")
        if not lvl:
            return None
        q = (lvl.get("quantities") or [{}])[0].get("quantity")
        return None if q is None else {"quantity": int(q)}
    return None


# ---------- the gates ----------
def _today_auto(db, group: str, now: datetime) -> int:
    from .models import StoreChange
    kinds = [k for k, g in AUTO_KINDS.items() if g == group]
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(db.scalar(select(func.count()).select_from(StoreChange).where(
        StoreChange.kind.in_(kinds), StoreChange.gate == "auto", StoreChange.status.in_(_SLOT_STATUSES),
        StoreChange.created_at >= start)) or 0)


def judge(db, settings, kind: str, change: dict, before: dict | None, now: datetime) -> tuple[str, str]:
    """-> (gate, reason). gate: auto | approval | refused."""
    if kind in REFUSED_KINDS:
        return "refused", "Payments, refunds, payouts, orders and checkout are never changed by any AI."
    if kind == "other":
        if _REFUSE_WORDS.search(change.get("description", "")):
            return "refused", "It touches payments, refunds or checkout: never done by any AI."
        return "approval", "Not a text, tag, image, small price or stock change: the founder decides."
    group = AUTO_KINDS[kind]
    if kind in NEEDS_BEFORE and before is None:
        return "approval", "The current value could not be read, so the change could not be undone: the founder decides."
    if kind == "price":
        if not before or not before.get("price"):
            return "approval", "The current price could not be read, so the 10% rule cannot be checked."
        old, new = Decimal(before["price"]), Decimal(change["price"])
        pct = abs(new - old) / old * 100 if old > 0 else Decimal(100)
        if pct > Decimal(str(settings.store_auto_price_pct)):
            return "approval", f"Price change of {pct:.1f}% is over {settings.store_auto_price_pct:g}%."
    limit = {"content": settings.store_auto_daily_content, "price": settings.store_auto_daily_price,
             "stock": settings.store_auto_daily_stock}[group]
    if _today_auto(db, group, now) >= limit:
        return "approval", f"Today's limit of {limit} automatic {group} changes is reached."
    return "auto", "Within the confirmed rules."


# ---------- writing ----------
M_PRODUCT = """
mutation ProductUpdate($product: ProductUpdateInput!, $media: [CreateMediaInput!]) {
  productUpdate(product: $product, media: $media) { product { id } userErrors { field message } }
}
"""
M_PRICE = """
mutation Price($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants) { productVariants { id } userErrors { field message } }
}
"""
M_STOCK = """
mutation Stock($input: InventorySetQuantitiesInput!, $key: String!) {
  inventorySetQuantities(input: $input) @idempotent(key: $key) { inventoryAdjustmentGroup { id } userErrors { field message } }
}
"""


class WriteClient:
    """The ONLY code that can change the store. Separate app and key; three mutations, nothing else."""

    def __init__(self, settings, http: httpx.Client | None = None):
        from .shopify import ShopifyError, shop_host
        if not settings.store_writes_enabled:
            raise ShopifyError("Store writes are switched off (STORE_WRITES_ENABLED).")
        if not (settings.shopify_write_client_id and settings.shopify_write_client_secret.get_secret_value()):
            raise ShopifyError("The store write app is not set up (SHOPIFY_WRITE_CLIENT_ID / _SECRET).")
        self.s, self.host = settings, shop_host(settings)
        self.http = http or httpx.Client(timeout=30.0)
        self._token: str | None = None

    def _token_now(self) -> str:
        from .shopify import ShopifyError
        if self._token:
            return self._token
        r = self.http.post(f"https://{self.host}/admin/oauth/access_token", data={
            "grant_type": "client_credentials", "client_id": self.s.shopify_write_client_id,
            "client_secret": self.s.shopify_write_client_secret.get_secret_value()})
        if r.status_code != 200:
            raise ShopifyError(f"Shopify refused the write app (HTTP {r.status_code}).")
        self._token = r.json()["access_token"]
        return self._token

    def mutate(self, document: str, variables: dict) -> dict:
        from .shopify import ShopifyError
        top = {M_PRODUCT: "productUpdate", M_PRICE: "productVariantsBulkUpdate", M_STOCK: "inventorySetQuantities"}
        if document not in top:  # only the three fixed documents below, never text from a proposal
            raise ShopifyError("This mutation is not allowed through the store gates.")
        field = top[document]
        url = f"https://{self.host}/admin/api/{self.s.shopify_api_version}/graphql.json"
        try:
            r = self.http.post(url, json={"query": document, "variables": variables},
                               headers={"X-Shopify-Access-Token": self._token_now()})
        except httpx.HTTPError as e:
            raise ShopifyError(f"Shopify did not answer ({type(e).__name__}).") from None
        if r.status_code != 200:
            raise ShopifyError(f"Shopify answered HTTP {r.status_code}.")
        body = r.json()
        if body.get("errors"):
            raise ShopifyError("Shopify refused the change: " + str(body["errors"])[:300])
        data = (body.get("data") or {}).get(field) or {}
        if data.get("userErrors"):
            raise ShopifyError("Shopify refused the change: " + "; ".join(
                str(e.get("message")) for e in data["userErrors"])[:300])
        return data


def _send(client: WriteClient, kind: str, change: dict) -> None:
    if kind == "text":
        p: dict = {"id": change["product_id"]}
        if "title" in change:
            p["title"] = change["title"]
        if "description_html" in change:
            p["descriptionHtml"] = change["description_html"]
        seo = {k2: change[k] for k, k2 in (("seo_title", "title"), ("seo_description", "description")) if k in change}
        if seo:
            p["seo"] = seo
        client.mutate(M_PRODUCT, {"product": p})
    elif kind == "tags":
        client.mutate(M_PRODUCT, {"product": {"id": change["product_id"], "tags": change["tags"]}})
    elif kind == "image":
        client.mutate(M_PRODUCT, {"product": {"id": change["product_id"]}, "media": [
            {"originalSource": change["url"], "alt": change.get("alt", ""), "mediaContentType": "IMAGE"}]})
    elif kind == "price":
        client.mutate(M_PRICE, {"productId": change["product_id"],
                                "variants": [{"id": change["variant_id"], "price": change["price"]}]})
    elif kind == "stock":
        client.mutate(M_STOCK, {"key": str(uuid.uuid4()), "input": {
            "name": "available", "reason": "correction", "referenceDocumentUri": "aico://store-change",
            "quantities": [{"inventoryItemId": change["inventory_item_id"], "locationId": change["location_id"],
                            "quantity": change["quantity"], "changeFromQuantity": change.get("_from")}]}})
    else:
        raise ProposalError("This kind is done by the founder in Shopify, not by the system.")


def _apply(db, settings, row, actor: str, http=None) -> None:
    """Send one change. The row is committed as `sending` first, so a crash after Shopify accepted it still leaves
    a record (the founder checks the store; a `sending` row is never sent again by itself)."""
    from .audit import record
    from .shopify import ShopifyError
    row.status = "sending"
    record(db, actor, "store.change_sending", f"store_change:{row.id}", {"kind": row.kind, "target": row.target})
    db.commit()
    change = dict(row.change)
    if row.kind == "stock" and row.before and "quantity" in row.before:
        change["_from"] = row.before["quantity"]  # Shopify refuses if the stock moved in the meantime
    try:
        _send(WriteClient(settings, http=http), row.kind, change)
    except (ShopifyError, ProposalError) as e:
        row.status, row.error = "failed", str(e)[:1000]
        record(db, actor, "store.change_failed", f"store_change:{row.id}", {"kind": row.kind, "error": str(e)[:300]})
        db.commit()
        return
    row.status, row.applied_at, row.error = "applied", datetime.now(timezone.utc), ""
    record(db, actor, "store.change_applied", f"store_change:{row.id}",
           {"kind": row.kind, "target": row.target, "gate": row.gate, "source": row.source})
    db.commit()


def _paused(db) -> bool:
    from .control import is_paused
    return is_paused(db)


# ---------- the door ----------
def submit(db, settings, source: str, kind: str, change: dict, note: str = "", read_client=None, http=None,
           now: datetime | None = None):
    now = now or datetime.now(timezone.utc)
    kind = (kind or "").strip().lower()
    if kind in REFUSED_KINDS:
        target, clean, summary = "", {"description": str((change or {}).get("description", ""))[:500]}, kind
    else:
        target, clean, summary = normalize(kind, change)
    with _one_at_a_time(db):
        return _submit(db, settings, source, kind, target, clean, summary, note, read_client, http, now)


def _submit(db, settings, source, kind, target, clean, summary, note, read_client, http, now):
    from .audit import record
    from .models import StoreChange
    before = None
    if kind not in REFUSED_KINDS:
        try:
            before = read_before(read_client, kind, clean)
        except Exception:  # noqa: BLE001 - unknown current value: the gate then asks the founder
            before = None
    gate, reason = judge(db, settings, kind, clean, before, now)
    status = {"refused": "refused", "approval": "pending"}.get(gate, "held")
    paused = gate == "auto" and _paused(db)
    if paused:
        reason += " Held: the company is paused (emergency stop); approve it after resuming."
    row = StoreChange(created_at=now, source=source[:64], kind=kind, target=target,
                      summary=(note or summary)[:2000], change=clean, before=before, gate=gate, status=status,
                      reason=reason, error="")
    db.add(row)
    db.flush()
    record(db, source[:64], "store.change_proposed", f"store_change:{row.id}",
           {"kind": kind, "gate": gate, "target": target, "reason": reason})
    db.commit()  # recorded (and the slot taken) before anything is sent
    if gate == "auto" and settings.store_writes_enabled and not paused:
        _apply(db, settings, row, actor="system", http=http)
    return row


def decide(db, settings, change_id: int, approve: bool, actor: str = "founder", http=None, read_client=None):
    with _one_at_a_time(db):
        return _decide(db, settings, change_id, approve, actor, http, read_client)


def _claim(db, row) -> None:
    """Take a waiting change for sending, atomically: only one decision can ever send it."""
    from sqlalchemy import update

    from .models import StoreChange
    db.commit()  # no half-done work underneath the claim
    claimed = db.execute(update(StoreChange).where(StoreChange.id == row.id,
                                                   StoreChange.status.in_(("pending", "held")))
                         .values(status="sending")).rowcount
    db.commit()
    db.refresh(row)
    if claimed != 1:
        raise ProposalError(f"this change is {row.status}, not waiting")


def _decide(db, settings, change_id, approve, actor, http, read_client):
    from .audit import record
    from .models import StoreChange
    row = db.get(StoreChange, change_id)
    if row is None:
        raise LookupError("no such change")
    if row.status not in ("pending", "held"):
        raise ProposalError(f"this change is {row.status}, not waiting")
    row.decided_by = actor
    if not approve:
        row.status = "rejected"
        record(db, actor, "store.change_rejected", f"store_change:{row.id}", {"kind": row.kind})
    elif row.kind == "other":
        row.status = "approved"  # the founder (or a person) does it in Shopify; this system never sends it
        record(db, actor, "store.change_approved", f"store_change:{row.id}", {"kind": row.kind, "manual": True})
    elif not settings.store_writes_enabled:
        row.status = "approved"
        record(db, actor, "store.change_approved", f"store_change:{row.id}", {"kind": row.kind, "sent": False})
    elif _paused(db):
        raise ProposalError("the company is paused (emergency stop): resume it first")
    else:
        # The store may have changed while this waited: read what it replaces NOW, so undo puts back the right value.
        if row.kind in NEEDS_BEFORE:
            try:
                fresh = read_before(read_client, row.kind, row.change)
            except Exception:  # noqa: BLE001
                fresh = None
            if fresh is None:
                raise ProposalError("the current value could not be read from the store; try again")
        else:
            fresh = row.before
        _claim(db, row)
        row.before = fresh
        _apply(db, settings, row, actor=actor, http=http)
        return row
    db.commit()
    return row


def undo(db, settings, change_id: int, actor: str = "founder", http=None, read_client=None):
    """Put back the value an applied change replaced (text, tags, price, stock). Images are removed in Shopify.
    Refused when the store no longer shows what this change set (a later edit would be overwritten)."""
    with _one_at_a_time(db):
        return _undo(db, settings, change_id, actor, http, read_client)


def _same(kind: str, current: dict, change: dict) -> bool:
    """Does the store still show exactly what this change set?"""
    if kind == "price":
        try:
            return Decimal(str(current.get("price"))) == Decimal(str(change["price"]))
        except (InvalidOperation, ValueError):
            return False
    if kind == "tags":
        return sorted(current.get("tags") or []) == sorted(change["tags"])
    if kind == "stock":
        return current.get("quantity") == change["quantity"]
    return all(current.get(k) == v for k, v in change.items() if not k.endswith("_id"))


def _undo(db, settings, change_id, actor, http, read_client):
    from .audit import record
    from .models import StoreChange
    from .shopify import ShopifyError
    row = db.get(StoreChange, change_id)
    if row is None:
        raise LookupError("no such change")
    if row.status != "applied" or not row.before or row.kind not in ("text", "tags", "price", "stock"):
        raise ProposalError("only an applied text, tag, price or stock change with a known old value can be undone")
    try:
        current = read_before(read_client, row.kind, row.change)
    except Exception:  # noqa: BLE001
        current = None
    if current is None:
        raise ProposalError("the current value could not be read from the store; try again")
    if not _same(row.kind, current, row.change):
        raise ProposalError("the store changed since this was applied; undoing it would overwrite the newer edit")
    back = {**{k: v for k, v in row.change.items() if k.endswith("_id")}, **row.before}
    if row.kind == "stock":
        back["_from"] = row.change["quantity"]  # Shopify also checks the stock is still what this change set
    row.status = "undoing"   # recorded before Shopify is contacted; an 'undoing' row is never resent by itself
    record(db, actor, "store.undo_sending", f"store_change:{row.id}", {"kind": row.kind})
    db.commit()
    try:
        _send(WriteClient(settings, http=http), row.kind, back)
    except ShopifyError as e:
        sure = "did not answer" not in str(e)   # a clear refusal changed nothing; no answer may have
        row.status = "applied" if sure else "undoing"
        row.error = f"Undo failed: {e}"[:1000] + ("" if sure else " Check the store before trying again.")
        record(db, actor, "store.undo_failed", f"store_change:{row.id}", {"error": str(e)[:300], "certain": sure})
        db.commit()
        raise
    row.status, row.error = "undone", ""
    record(db, actor, "store.change_undone", f"store_change:{row.id}", {"kind": row.kind})
    db.commit()
    return row


def as_dict(row) -> dict:
    return {"id": row.id, "created_at": row.created_at.isoformat(timespec="seconds") if row.created_at else None,
            "source": row.source, "kind": row.kind, "target": row.target, "summary": row.summary,
            "change": row.change, "before": row.before, "gate": row.gate, "status": row.status, "reason": row.reason,
            "decided_by": row.decided_by, "error": row.error,
            "applied_at": row.applied_at.isoformat(timespec="seconds") if row.applied_at else None}


WAITING = ("pending", "held", "sending", "undoing")


def recent(db, limit: int = 100) -> list[dict]:
    """Every change still waiting for the founder (never cut off), then the newest finished ones."""
    from .models import StoreChange
    waiting = db.scalars(select(StoreChange).where(StoreChange.status.in_(WAITING)).order_by(StoreChange.id.desc()))
    done = db.scalars(select(StoreChange).where(StoreChange.status.not_in(WAITING))
                      .order_by(StoreChange.id.desc()).limit(limit))
    return [as_dict(r) for r in waiting] + [as_dict(r) for r in done]


def rules(settings) -> dict:
    return {"writes_enabled": settings.store_writes_enabled,
            "write_app_set": bool(settings.shopify_write_client_id),
            "auto_price_pct": settings.store_auto_price_pct,
            "daily_limits": {"content": settings.store_auto_daily_content, "price": settings.store_auto_daily_price,
                             "stock": settings.store_auto_daily_stock}}

