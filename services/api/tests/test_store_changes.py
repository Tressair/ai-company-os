"""Milestone 7.5: one gated door for store changes; gates confirmed by the founder on 2026-12-08."""
import json
from datetime import datetime, timezone

import httpx
import pytest
from pydantic import SecretStr

from app import store_changes as sc
from app.config import settings

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
P, V = "gid://shopify/Product/11", "gid://shopify/ProductVariant/22"
I, L = "gid://shopify/InventoryItem/33", "gid://shopify/Location/44"
WRITE_SECRET = "write-secret-value"
AI_TOKEN = "ai-proposal-token-value"


class Read:
    """Stand-in for the reading client: current price 20.00, stock 7, title 'Old'."""
    def query(self, doc, variables):
        assert "mutation" not in doc
        return {"product": {"title": "Old", "descriptionHtml": "<p>old</p>", "seo": {"title": None, "description": None},
                            "tags": ["a"]},
                "productVariant": {"price": "20.00", "product": {"id": P}},
                "inventoryItem": {"inventoryLevel": {"quantities": [{"quantity": 7}]}}}


class Shop:
    def __init__(self, errors=None):
        self.sent, self.errors = [], errors

    def __call__(self, request):
        if request.url.path.endswith("/access_token"):
            return httpx.Response(200, json={"access_token": "w", "scope": "write_products", "expires_in": 86399})
        body = json.loads(request.content)
        self.sent.append(body)
        field = ("productUpdate" if "productUpdate" in body["query"] else "productVariantsBulkUpdate"
                 if "productVariantsBulkUpdate" in body["query"] else "inventorySetQuantities")
        return httpx.Response(200, json={"data": {field: {"userErrors": self.errors or []}}})

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


@pytest.fixture()
def writes(monkeypatch):
    monkeypatch.setattr(settings, "shopify_shop", "demo")
    monkeypatch.setattr(settings, "store_writes_enabled", True)
    monkeypatch.setattr(settings, "shopify_client_id", "cid")   # the one app, read and write
    monkeypatch.setattr(settings, "shopify_client_secret", SecretStr(WRITE_SECRET))
    return settings


def submit(db, kind, change, shop=None, read=Read()):
    return sc.submit(db, settings, "ai:chatgpt", kind, change, read_client=read,
                     http=shop.client() if shop else None, now=NOW)


def test_gates_with_writes_off_nothing_is_sent(db):
    assert submit(db, "text", {"product_id": P, "title": "New"}).status == "held"   # would apply by itself
    assert submit(db, "price", {"product_id": P, "variant_id": V, "price": "21.50"}).gate == "auto"   # +7.5%
    big = submit(db, "price", {"product_id": P, "variant_id": V, "price": "25.00"})                   # +25%
    assert big.gate == "approval" and big.status == "pending" and "25.0%" in big.reason
    assert submit(db, "price", {"product_id": P, "variant_id": V, "price": "21"}, read=None).gate == "approval"
    assert submit(db, "other", {"description": "Publish the new product"}).gate == "approval"
    for kind, change in (("refund", {}), ("payment", {}), ("other", {"description": "Refund order 1001"})):
        assert submit(db, kind, change).status == "refused"


def test_daily_limit_sends_the_rest_to_the_founder(db, monkeypatch):
    monkeypatch.setattr(settings, "store_auto_daily_stock", 2)
    gates = [submit(db, "stock", {"inventory_item_id": I, "location_id": L, "quantity": q}).gate for q in (1, 2, 3)]
    assert gates == ["auto", "auto", "approval"]


def test_bad_proposals_are_rejected():
    for kind, change in (("text", {"product_id": "123", "title": "x"}), ("price", {"product_id": P, "variant_id": V,
                         "price": "-1"}), ("image", {"product_id": P, "url": "http://x"}), ("nope", {})):
        with pytest.raises(sc.ProposalError):
            sc.normalize(kind, change)


def test_auto_change_is_applied_with_writes_on_and_can_be_undone(db, writes):
    shop = Shop()
    row = submit(db, "price", {"product_id": P, "variant_id": V, "price": "21.00"}, shop)
    assert row.status == "applied" and row.before == {"price": "20.00"}
    assert shop.sent[0]["variables"]["variants"] == [{"id": V, "price": "21.00"}]
    with pytest.raises(sc.ProposalError, match="changed since"):   # the store still shows 20.00, not 21.00
        sc.undo(db, settings, row.id, http=shop.client(), read_client=Read())

    class Now(Read):   # the store shows what the change set
        def query(self, doc, variables):
            out = super().query(doc, variables)
            out["productVariant"]["price"] = "21.00"
            out["inventoryItem"]["inventoryLevel"]["quantities"][0]["quantity"] = 9
            return out
    sent = len(shop.sent)
    with pytest.raises(sc.ProposalError, match="could not be read"):
        sc.undo(db, settings, row.id, http=shop.client())
    assert len(shop.sent) == sent and row.status == "applied"
    sc.undo(db, settings, row.id, http=shop.client(), read_client=Now())
    assert row.status == "undone" and shop.sent[-1]["variables"]["variants"] == [{"id": V, "price": "20.00"}]
    stock = submit(db, "stock", {"inventory_item_id": I, "location_id": L, "quantity": 9}, shop)
    q = shop.sent[-1]["variables"]["input"]["quantities"][0]
    assert stock.status == "applied" and q["changeFromQuantity"] == 7 and shop.sent[-1]["variables"]["key"]
    sc.undo(db, settings, stock.id, http=shop.client(), read_client=Now())
    q = shop.sent[-1]["variables"]["input"]["quantities"][0]
    assert q["quantity"] == 7 and q["changeFromQuantity"] == 9  # undo only if nothing moved the stock since


def test_pending_change_waits_for_the_founder(db, writes):
    shop = Shop()
    row = submit(db, "price", {"product_id": P, "variant_id": V, "price": "40.00"}, shop)
    assert row.status == "pending" and shop.sent == []
    with pytest.raises(sc.ProposalError, match="could not be read"):   # no current value: never sent blind
        sc.decide(db, settings, row.id, approve=True, http=shop.client())
    assert row.status == "pending" and shop.sent == []

    class Moved(Read):   # the price moved to 30.00 while the proposal waited
        def query(self, doc, variables):
            out = super().query(doc, variables)
            out["productVariant"]["price"] = "30.00"
            return out
    sc.decide(db, settings, row.id, approve=True, http=shop.client(), read_client=Moved())
    assert row.status == "applied" and len(shop.sent) == 1 and row.before == {"price": "30.00"}  # undo restores 30
    other = submit(db, "other", {"description": "Make a discount code"}, shop)
    sc.decide(db, settings, other.id, approve=True, http=shop.client(), read_client=Read())
    assert other.status == "approved" and len(shop.sent) == 1  # never sent by the system


def test_shopify_refusal_marks_failed(db, writes):
    row = submit(db, "tags", {"product_id": P, "tags": ["x"]}, Shop(errors=[{"message": "bad"}]))
    assert row.status == "failed" and "bad" in row.error


def test_write_client_sends_only_its_three_documents(writes):
    from app.shopify import ShopifyError
    c = sc.WriteClient(settings, http=Shop().client())
    with pytest.raises(ShopifyError):
        c.mutate("mutation { refundCreate(input: {}) { refund { id } } }", {})


def test_api_door(client, db, monkeypatch):
    monkeypatch.setattr(settings, "store_proposal_token", SecretStr(AI_TOKEN))
    r = client.post("/store/changes", json={"kind": "other", "change": {"description": "Publish it"},
                                            "source": "ChatGPT"}, headers={"Authorization": f"Bearer {AI_TOKEN}"})
    assert r.status_code == 200 and r.json()["source"] == "ai:chatgpt" and r.json()["status"] == "pending"
    # the proposal token cannot read the list or decide
    assert client.get("/store/changes", headers={"Authorization": f"Bearer {AI_TOKEN}"}).status_code == 401
    assert client.post(f"/store/changes/{r.json()['id']}/decision", json={"decision": "approve"},
                       headers={"Authorization": f"Bearer {AI_TOKEN}"}).status_code == 401
    listed = client.get("/store/changes").json()
    assert listed["rules"]["writes_enabled"] is False and listed["changes"][0]["id"] == r.json()["id"]
    d = client.post(f"/store/changes/{r.json()['id']}/decision", json={"decision": "reject"})
    assert d.json()["status"] == "rejected"
    assert client.post("/store/changes", json={"kind": "price", "change": {}}).status_code == 422
    assert WRITE_SECRET not in json.dumps(listed)


def test_unknown_current_value_waits_for_the_founder(db):
    for kind, change in (("text", {"product_id": P, "title": "New"}), ("tags", {"product_id": P, "tags": ["x"]}),
                         ("stock", {"inventory_item_id": I, "location_id": L, "quantity": 3})):
        row = submit(db, kind, change, read=None)
        assert row.gate == "approval" and "could not be read" in row.reason
    assert submit(db, "image", {"product_id": P, "url": "https://x/y.jpg"}, read=None).gate == "auto"


def test_fractional_or_odd_stock_is_refused():
    for q in (1.9, -0.5, True, "2.5", "-1", None):
        with pytest.raises(sc.ProposalError):
            sc.normalize("stock", {"inventory_item_id": I, "location_id": L, "quantity": q})
    assert sc.normalize("stock", {"inventory_item_id": I, "location_id": L, "quantity": "12"})[1]["quantity"] == 12


def test_emergency_stop_holds_automatic_changes(db, writes):
    from app import control
    control.set_pause(db, True, "test", actor="founder")
    shop = Shop()
    row = submit(db, "tags", {"product_id": P, "tags": ["x"]}, shop)
    assert row.status == "held" and "paused" in row.reason and shop.sent == []
    with pytest.raises(sc.ProposalError, match="paused"):
        sc.decide(db, settings, row.id, approve=True, http=shop.client(), read_client=Read())
    control.set_pause(db, False, "", actor="founder")
    sc.decide(db, settings, row.id, approve=True, http=shop.client(), read_client=Read())
    assert row.status == "applied" and len(shop.sent) == 1


def test_change_is_recorded_before_it_is_sent(db, writes):
    from sqlalchemy import select

    from app.models import StoreChange
    seen = []

    class Watch(Shop):
        def __call__(self, request):
            if not request.url.path.endswith("/access_token"):
                unsaved = bool(db.new or db.dirty)  # committed = nothing left unsaved when Shopify is called
                seen.append((db.scalar(select(StoreChange.status).order_by(StoreChange.id.desc())), unsaved))
            return super().__call__(request)
    row = submit(db, "tags", {"product_id": P, "tags": ["x"]}, Watch())
    assert seen == [("sending", False)] and row.status == "applied"


def test_forbidden_words_in_other_are_refused(db):
    for d in ("Cancel order 1001", "Issue refunds for returned items", "Change payouts to the bank account",
              "Update payments settings", "Edit the checkouts"):
        assert submit(db, "other", {"description": d}).status == "refused", d


def test_a_waiting_change_is_sent_once_only(db, writes):
    shop = Shop()
    row = submit(db, "image", {"product_id": P, "url": "https://x/y.jpg"}, read=None)
    row.status, row.gate = "pending", "approval"   # an image the founder must approve
    db.commit()
    sc.decide(db, settings, row.id, approve=True, http=shop.client(), read_client=Read())
    with pytest.raises(sc.ProposalError, match="applied, not waiting"):
        sc.decide(db, settings, row.id, approve=True, http=shop.client(), read_client=Read())
    assert len(shop.sent) == 1


def test_waiting_changes_are_never_cut_off_the_list(db):
    first = submit(db, "other", {"description": "Publish the new product"})
    for _ in range(5):
        submit(db, "refund", {})                                    # finished (refused), and newer
    listed = sc.recent(db, limit=2)                                 # only 2 finished ones fit...
    assert listed[0]["id"] == first.id                              # ...but the waiting one is always there
    assert [c["status"] for c in listed] == ["pending", "refused", "refused"]


def test_undo_is_recorded_before_it_is_sent_and_an_unclear_answer_is_not_retried(db, writes):
    from sqlalchemy import select

    from app.models import StoreChange
    row = submit(db, "tags", {"product_id": P, "tags": ["x"]}, Shop())
    assert row.status == "applied"

    class Shows(Read):
        def query(self, doc, variables):
            out = super().query(doc, variables)
            out["product"]["tags"] = ["x"]
            return out

    class Drops(Shop):
        def __call__(self, request):
            if not request.url.path.endswith("/access_token"):
                assert db.scalar(select(StoreChange.status).where(StoreChange.id == row.id)) == "undoing"
                raise httpx.ReadTimeout("gone", request=request)
            return super().__call__(request)
    from app.shopify import ShopifyError
    with pytest.raises(ShopifyError):
        sc.undo(db, settings, row.id, http=Drops().client(), read_client=Shows())
    assert row.status == "undoing" and "Check the store" in row.error
    with pytest.raises(sc.ProposalError):   # not offered again by itself
        sc.undo(db, settings, row.id, http=Shop().client(), read_client=Shows())
