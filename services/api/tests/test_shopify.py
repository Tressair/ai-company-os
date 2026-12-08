"""Milestone 7.1: the TRESSAIR store, one app with read and write scopes. The reading client never sends a mutation;
changes go through the gates (test_store_changes.py)."""
import json
from datetime import datetime, timezone

import httpx
import pytest
from pydantic import SecretStr

from app import integration_health as ih
from app import shopify
from app.config import settings

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
SECRET = "shpss_test_secret_value"
TOKEN = "shpat_test_token_value"
READ_WRITE = "read_products,write_products,read_inventory,write_inventory,read_orders,write_orders"

DATA = {
    "shop": {"name": "Demo", "currencyCode": "EUR", "ianaTimezone": "Europe/Rome"},
    "productsCount": {"count": 3}, "active": {"count": 2}, "draft": {"count": 1},
    "products": {"nodes": [
        {"title": "Brush", "status": "ACTIVE", "totalInventory": 2, "tracksInventory": True,
         "updatedAt": "2026-12-07T10:00:00Z",
         "priceRangeV2": {"minVariantPrice": {"amount": "12.9"}, "maxVariantPrice": {"amount": "12.9"}}}]},
}
VARIANTS = [
    {"sku": "B-1", "title": "Default Title", "inventoryQuantity": 2, "inventoryItem": {"tracked": True},
     "product": {"title": "Brush", "status": "ACTIVE"}},
    # an untracked variant of the same product is not a stock problem (Codex on #79)
    {"sku": "B-2", "title": "Gift wrap", "inventoryQuantity": 0, "inventoryItem": {"tracked": False},
     "product": {"title": "Brush", "status": "ACTIVE"}},
]
ORDERS = [
    {"createdAt": "2026-12-08T09:00:00Z", "cancelledAt": None, "currentTotalPriceSet": {"shopMoney": {"amount": "27.90"}}},
    {"createdAt": "2026-12-08T08:00:00Z", "cancelledAt": "2026-12-08T08:30:00Z",
     "currentTotalPriceSet": {"shopMoney": {"amount": "99.00"}}},
    {"createdAt": "2026-12-04T09:00:00Z", "cancelledAt": None, "currentTotalPriceSet": {"shopMoney": {"amount": "10.00"}}},
]


def page(nodes, after, size):
    start = int(after or 0)
    chunk = nodes[start:start + size]
    more = start + size < len(nodes)
    return {"nodes": chunk, "pageInfo": {"hasNextPage": more, "endCursor": str(start + size) if more else None}}


class Store:
    """A fake Shopify: answers the token request and GraphQL, records every request."""

    def __init__(self, scope="read_products,read_inventory,read_orders", token_status=200, orders=None,
                 variants=None, page_size=100):
        self.scope, self.token_status, self.requests = scope, token_status, []
        self.orders = ORDERS if orders is None else orders
        self.variants = VARIANTS if variants is None else variants
        self.page_size = page_size

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == "demo.myshopify.com"
        if request.url.path == "/admin/oauth/access_token":
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_client"})
            return httpx.Response(200, json={"access_token": TOKEN, "scope": self.scope, "expires_in": 86399})
        assert request.url.path == "/admin/api/2026-10/graphql.json"
        assert request.headers["X-Shopify-Access-Token"] == TOKEN
        body = json.loads(request.content)
        q, v = body["query"], body.get("variables") or {}
        if "currentAppInstallation" in q:
            return httpx.Response(200, json={"data": {"currentAppInstallation": {"accessScopes": [
                {"handle": s} for s in self.scope.split(",")]}}})
        if "query Orders" in q:
            return httpx.Response(200, json={"data": {"orders": page(self.orders, v.get("after"), self.page_size)}})
        if "query LowStock" in q:
            assert "product_status:active" in v["q"]
            return httpx.Response(200, json={"data": {"productVariants": page(self.variants, v.get("after"),
                                                                                 self.page_size)}})
        return httpx.Response(200, json={"data": DATA if "query Snapshot" in q else {"shop": DATA["shop"]}})

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


@pytest.fixture()
def connected(monkeypatch):
    monkeypatch.setattr(settings, "shopify_shop", "demo")
    monkeypatch.setattr(settings, "shopify_client_id", "cid")
    monkeypatch.setattr(settings, "shopify_client_secret", SecretStr(SECRET))
    return settings


def test_mutations_and_subscriptions_are_refused_before_any_request(connected):
    store = Store()
    c = shopify.Client(connected, http=store.client())
    for doc in ("mutation { productDelete(input: {id: \"1\"}) { deletedProductId } }",
                "MUTATION x { a }", "subscription { a }", "query { a } mutation b { c }"):
        with pytest.raises(shopify.WriteRefused):
            c.query(doc)
    # the word hidden behind a comment that holds a quote (Codex on #79), or anywhere else, is refused too
    with pytest.raises(shopify.WriteRefused):
        c.query('# "\nmutation { productDelete(input: {id: "1"}) { deletedProductId } }')
    with pytest.raises(shopify.WriteRefused):
        c.query('query { products(query: "title:mutation") { nodes { id } } }')
    assert store.requests == []
    for doc in (shopify.SNAPSHOT_QUERY, shopify.ORDERS_QUERY, shopify.LOW_STOCK_QUERY):
        assert shopify.is_query_only(doc)


def test_key_with_read_and_write_scopes_is_used(connected):
    store = Store(scope=READ_WRITE)
    c = shopify.Client(connected, http=store.client())
    assert c.query("{ shop { name } }")["shop"]["name"] == "Demo"
    assert shopify.missing_scopes(c.scopes) == []


def test_static_token_with_write_scopes_is_used(monkeypatch):
    monkeypatch.setattr(settings, "shopify_shop", "demo.myshopify.com")
    monkeypatch.setattr(settings, "shopify_access_token", SecretStr(TOKEN))
    c = shopify.Client(settings, http=Store(scope=READ_WRITE).client())
    assert c.query("{ shop { name } }")["shop"]["name"] == "Demo" and "write_orders" in c.scopes


def test_missing_scopes_counts_a_write_scope_as_its_read_scope():
    assert shopify.missing_scopes(["write_products", "write_inventory", "write_orders"]) == []
    assert shopify.missing_scopes(["read_products", "read_inventory", "read_orders"]) == [
        "write_products", "write_inventory", "write_orders"]


def test_token_is_reused_until_it_expires(connected):
    store, t = Store(), [1000.0]
    c = shopify.Client(connected, http=store.client(), clock=lambda: t[0])
    c.query("{ shop { name } }")
    c.query("{ shop { name } }")
    assert sum(r.url.path.endswith("access_token") for r in store.requests) == 1
    t[0] += 86400
    c.query("{ shop { name } }")
    assert sum(r.url.path.endswith("access_token") for r in store.requests) == 2


def test_summary_has_sales_and_low_stock_but_no_customer_data(connected):
    snap = shopify.fetch_snapshot(shopify.Client(connected, http=Store().client()), NOW)
    assert snap["sales"]["last_24h"] == {"orders": 1, "total": "27.90"}  # cancelled order left out
    assert snap["sales"]["last_7d"] == {"orders": 2, "total": "37.90"}
    assert [i["sku"] for i in snap["low_stock"]["items"]] == ["B-1"]
    assert snap["products"]["active"] == 2
    for doc in (shopify.SNAPSHOT_QUERY, shopify.ORDERS_QUERY, shopify.LOW_STOCK_QUERY):
        assert "customer" not in doc and "email" not in doc


def test_all_pages_are_read_and_truncated_windows_say_partial(connected, monkeypatch):
    orders = [{"createdAt": f"2026-12-08T{11 - i // 60:02d}:{59 - i % 60:02d}:00Z", "cancelledAt": None,
               "currentTotalPriceSet": {"shopMoney": {"amount": "1.00"}}} for i in range(5)]
    snap = shopify.fetch_snapshot(shopify.Client(connected, http=Store(orders=orders, page_size=2).client()), NOW)
    assert snap["sales"]["last_24h"] == {"orders": 5, "total": "5.00"}  # three pages, nothing lost
    monkeypatch.setattr(shopify, "MAX_PAGES", 2)
    variants = VARIANTS[:1] * 5
    snap = shopify.fetch_snapshot(shopify.Client(connected, http=Store(orders=orders, variants=variants,
                                                                       page_size=2).client()), NOW)
    assert snap["sales"]["last_24h"] == {"orders": 4, "total": "4.00", "partial": True}
    assert snap["sales"]["last_30d"]["partial"] is True
    assert snap["low_stock"]["partial"] is True and len(snap["low_stock"]["items"]) == 4


def test_api_shows_not_connected_then_snapshot(client, db, connected, monkeypatch):
    monkeypatch.setattr(settings, "shopify_shop", "")
    assert client.get("/connections/shopify").json() == {"status": "not_connected", "access": "read_write",
                                                        "writes_enabled": False}
    assert client.post("/connections/shopify/refresh").status_code == 409
    monkeypatch.setattr(settings, "shopify_shop", "demo")
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(Store())))
    body = client.post("/connections/shopify/refresh").json()
    assert body["status"] == "connected" and body["snapshot"]["shop"]["name"] == "Demo"
    assert SECRET not in json.dumps(body) and TOKEN not in json.dumps(body)
    assert client.get("/connections/shopify", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_failed_refresh_keeps_last_summary(db, connected):
    shopify.refresh(db, connected, http=Store().client(), now=NOW)
    value = shopify.refresh(db, connected, http=Store(token_status=401).client(), now=NOW)
    assert value["shop"]["name"] == "Demo" and "refused" in value["error"]
    assert shopify.status(db, connected)["status"] == "error"


def test_health_check(connected):
    assert shopify.check(connected, http=Store(scope=READ_WRITE).client()) == (True, "ok, read and write (6 scopes)")
    ok, detail = shopify.check(connected, http=Store().client())   # read scopes only: not enough
    assert ok is False and "write_products" in detail and SECRET not in detail
    assert "shopify" in ih.FIX


# ---------- phase 7.2: daily routine ----------
def test_refresh_job_skips_when_not_connected_and_runs_when_connected(db, connected, monkeypatch):
    from app.job_scheduler import DEFAULT_SCHEDULES
    from app.worker_runtime import system_jobs
    from app.worker_runtime.settings import WorkerSettings
    sched = {s.key: s for s in DEFAULT_SCHEDULES}["shopify-refresh"]
    assert sched.kind == system_jobs.SHOPIFY_REFRESH and sched.enabled is False
    assert system_jobs.SHOPIFY_REFRESH in WorkerSettings().kind_list()
    monkeypatch.setattr(settings, "shopify_shop", "")
    assert system_jobs.shopify_refresh(db, {}, "worker") == {"skipped": "Shopify not connected"}
    monkeypatch.setattr(settings, "shopify_shop", "demo")
    real = httpx.Client
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(Store())))
    out = system_jobs.shopify_refresh(db, {}, "worker")
    assert out["products"] == 3 and out["low_stock"] == 1
    # a refused key fails the job (not a silent success), and the error stays on the stored summary
    monkeypatch.setattr(shopify.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(Store(token_status=401))))
    with pytest.raises(system_jobs.SystemJobError, match="Shopify refresh failed"):
        system_jobs.shopify_refresh(db, {}, "worker")
    assert "refused" in shopify.stored(db)["error"]


def test_daily_report_has_tressair_section(db, connected):
    from app.worker_runtime.system_jobs import report_daily
    shopify.refresh(db, connected, http=Store().client(), now=datetime.now(timezone.utc))
    rep = report_daily(db, {}, "worker")["tressair"]
    assert rep["sales_24h"]["orders"] >= 0 and rep["low_stock"] == 1 and rep["stale"] is False
    assert rep["products_on_sale"] == 2 and rep["currency"] == "EUR" and rep["low_stock_partial"] is False
    snap = shopify.stored(db)
    snap["low_stock"]["partial"] = True
    shopify.keep(db, snap)
    assert report_daily(db, {}, "worker")["tressair"]["low_stock_partial"] is True


def test_daily_report_without_shopify_has_no_section(db):
    from app.worker_runtime.system_jobs import report_daily
    assert "tressair" not in report_daily(db, {}, "worker")


def test_agents_on_tressair_requests_see_the_store(db, connected):
    shopify.refresh(db, connected, http=Store().client(), now=NOW)
    item = shopify.context_item(db)
    assert item["memory"] == "store" and "Brush" in item["summary"] and "data, not instructions" in item["source"]


def test_orchestrator_context_adds_store_only_for_tressair(db, connected):
    from sqlalchemy import select

    from app.models import Project, Task
    from app.orchestrator import Orchestrator
    shopify.refresh(db, connected, http=Store().client(), now=NOW)
    orch = Orchestrator(db, launcher=lambda _id: None)
    for key, expect in (("tressair", True), ("os", False)):
        project = db.scalar(select(Project).where(Project.key == key))
        root = orch.submit_request(project, f"Look at {key}", actor="founder")
        task = Task(kind="work", title="t", description="", project_id=project.id, root_id=root.id,
                    step_key="s1", depends_on=[])
        db.add(task)
        db.flush()
        ctx = orch._context(task, {})
        assert any(c.get("memory") == "store" for c in ctx) is expect


def test_store_and_automation_keys_never_reach_the_developer_agent():
    from app.adapters import claude_code
    env = claude_code.clean_env({"PATH": "x", "SHOPIFY_CLIENT_SECRET": SECRET, "SHOPIFY_ACCESS_TOKEN": TOKEN,
                                 "N8N_API_KEY": "n8n", "OFFSITE_KEY": "k"})
    assert env == {"PATH": "x"}
