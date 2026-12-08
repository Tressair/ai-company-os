"""Milestone 7.1: the TRESSAIR store is read-only. Keys with write scopes and mutations are refused."""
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

DATA = {
    "shop": {"name": "Demo", "currencyCode": "EUR", "ianaTimezone": "Europe/Rome"},
    "productsCount": {"count": 3}, "active": {"count": 2}, "draft": {"count": 1},
    "products": {"nodes": [
        {"title": "Brush", "status": "ACTIVE", "totalInventory": 2, "tracksInventory": True,
         "updatedAt": "2026-12-07T10:00:00Z",
         "priceRangeV2": {"minVariantPrice": {"amount": "12.9"}, "maxVariantPrice": {"amount": "12.9"}}}]},
    "lowStock": {"nodes": [
        {"sku": "B-1", "title": "Default Title", "inventoryQuantity": 2,
         "product": {"title": "Brush", "status": "ACTIVE", "tracksInventory": True}},
        {"sku": "A-1", "title": "Default Title", "inventoryQuantity": 0,  # archived: not a stock problem
         "product": {"title": "Old", "status": "ARCHIVED", "tracksInventory": True}}]},
    "orders30": {"nodes": [
        {"createdAt": "2026-12-08T09:00:00Z", "cancelledAt": None, "displayFinancialStatus": "PAID",
         "currentTotalPriceSet": {"shopMoney": {"amount": "27.90"}}},
        {"createdAt": "2026-12-04T09:00:00Z", "cancelledAt": None, "displayFinancialStatus": "PAID",
         "currentTotalPriceSet": {"shopMoney": {"amount": "10.00"}}},
        {"createdAt": "2026-12-08T08:00:00Z", "cancelledAt": "2026-12-08T08:30:00Z", "displayFinancialStatus": "VOIDED",
         "currentTotalPriceSet": {"shopMoney": {"amount": "99.00"}}}],
        "pageInfo": {"hasNextPage": False}},
}


class Store:
    """A fake Shopify: answers the token request and GraphQL, records every request."""

    def __init__(self, scope="read_products,read_inventory,read_orders", data=None, token_status=200):
        self.scope, self.data, self.token_status, self.requests = scope, data or DATA, token_status, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == "demo.myshopify.com"
        if request.url.path == "/admin/oauth/access_token":
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_client"})
            return httpx.Response(200, json={"access_token": TOKEN, "scope": self.scope, "expires_in": 86399})
        assert request.url.path == "/admin/api/2026-10/graphql.json"
        assert request.headers["X-Shopify-Access-Token"] == TOKEN
        q = json.loads(request.content)["query"]
        if "currentAppInstallation" in q:
            return httpx.Response(200, json={"data": {"currentAppInstallation": {"accessScopes": [
                {"handle": s} for s in self.scope.split(",")]}}})
        return httpx.Response(200, json={"data": self.data})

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
    assert store.requests == []
    # the word inside a string or a comment is not an operation
    assert shopify.is_read_only('query { products(query: "title:mutation") { nodes { id } } } # mutation')


def test_key_with_any_write_scope_is_refused(connected):
    store = Store(scope="read_products,write_products")
    c = shopify.Client(connected, http=store.client())
    with pytest.raises(shopify.WriteRefused) as e:
        c.query("{ shop { name } }")
    assert "write_products" in str(e.value) and SECRET not in str(e.value)
    assert [r.url.path for r in store.requests] == ["/admin/oauth/access_token"]  # no GraphQL call was made


def test_static_token_with_write_scope_is_refused(monkeypatch):
    monkeypatch.setattr(settings, "shopify_shop", "demo.myshopify.com")
    monkeypatch.setattr(settings, "shopify_access_token", SecretStr(TOKEN))
    with pytest.raises(shopify.WriteRefused):
        shopify.Client(settings, http=Store(scope="read_orders,write_orders").client()).query("{ shop { name } }")
    ok = shopify.Client(settings, http=Store(scope="read_orders").client())
    assert ok.query("{ shop { name } }")["shop"]["name"] == "Demo"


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
    assert "customer" not in shopify.SNAPSHOT_QUERY and "email" not in shopify.SNAPSHOT_QUERY


def test_api_shows_not_connected_then_snapshot(client, db, connected, monkeypatch):
    monkeypatch.setattr(settings, "shopify_shop", "")
    assert client.get("/connections/shopify").json() == {"status": "not_connected", "read_only": True}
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
    assert shopify.check(connected, http=Store().client())[0] is True
    ok, detail = shopify.check(connected, http=Store(scope="write_products").client())
    assert ok is False and "change the store" in detail
    assert "shopify" in ih.FIX
