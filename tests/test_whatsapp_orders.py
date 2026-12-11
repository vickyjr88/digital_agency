from urllib.parse import unquote

import pytest

import database.affiliate_models as am
from services.whatsapp_orders import normalise_phone

CUSTOMER = {"customer_name": "Jane", "customer_phone": "0712 345 678", "delivery_area": "Westlands"}


def checkout(env, *items):
    return env.client.post("/api/orders/whatsapp", json={**CUSTOMER, "items": list(items)})


def item(product_id, quantity=1, **extra):
    return {"product_id": product_id, "quantity": quantity, **extra}


@pytest.mark.parametrize("given", ["0712345678", "712345678", "254712345678", "+254 712 345 678"])
def test_phone_forms(given):
    assert normalise_phone(given) == "+254712345678"


@pytest.mark.parametrize("given", ["", "12345", "abcdefghij"])
def test_bad_phone(given):
    with pytest.raises(ValueError):
        normalise_phone(given)


def test_cart_is_saved_and_written_out_per_store(env):
    response = checkout(env, item("priced", 2), item("unpriced"), item("second"))
    assert response.status_code == 201, response.text
    body = response.json()
    assert [s["brand_name"] for s in body["stores"]] == ["Store254", "Second Store"]
    first = body["stores"][0]
    assert first["whatsapp_url"].startswith("https://wa.me/254700000001?text=")
    message = unquote(first["whatsapp_url"].split("text=")[1])
    assert message == first["message"]
    assert body["reference"] in message
    assert "priced item x2 - KES 30,000" in message
    assert "unpriced item x1 - price to be confirmed" in message
    assert "Total: KES 30,000 plus the item(s) to be priced" in message
    assert "Phone: +254712345678" in message

    rows = env.db().query(am.Order).order_by(am.Order.order_number).all()
    assert [(r.product_id, int(r.total_amount), r.channel) for r in rows] == [
        ("priced", 30000, "whatsapp"), ("unpriced", 0, "whatsapp"), ("second", 500, "whatsapp")]
    assert {r.order_group for r in rows} == {body["reference"]}
    # Stock is not taken until the store completes the sale.
    assert env.db().get(am.Product, "priced").stock_quantity == 5


def test_nothing_is_saved_when_one_item_is_bad(env):
    assert checkout(env, item("priced"), item("missing")).status_code == 404
    assert checkout(env, item("ebook")).status_code == 400
    assert checkout(env, item("priced", 9)).status_code == 400
    assert env.db().query(am.Order).count() == 0


def test_rate_limit(env):
    codes = [checkout(env, item("second")).status_code for _ in range(11)]
    assert codes == [201] * 10 + [429]


def test_owner_sees_orders_of_every_store(env):
    checkout(env, item("priced"), item("second"))
    env.login("owner")
    orders = env.client.get("/api/orders/brand/orders")
    assert orders.status_code == 200, orders.text
    assert sorted(o["product_id"] for o in orders.json()) == ["priced", "second"]
    assert all(o["channel"] == "whatsapp" and o["order_group"] for o in orders.json())


def test_empty_email_lookup_returns_nothing(env):
    checkout(env, item("priced"))
    env.login("owner")
    assert env.client.get("/api/orders/my-orders", params={"email": ""}).json() == []


def test_unpriced_order_needs_a_price_before_completion(env):
    checkout(env, item("unpriced", 2, affiliate_code="C-unpriced"))
    order = env.db().query(am.Order).one()
    assert env.db().query(am.AffiliateCommission).count() == 0
    env.login("owner")
    done = env.client.put(f"/api/orders/{order.id}/status", json={"status": "fulfilled"})
    assert done.status_code == 400

    env.login("other")
    assert env.client.put(f"/api/orders/{order.id}/price", json={"unit_price": 100}).status_code == 403

    env.login("owner")
    priced = env.client.put(f"/api/orders/{order.id}/price", json={"unit_price": 1000})
    assert priced.status_code == 200, priced.text
    assert priced.json()["total_amount"] == 2000
    assert int(env.db().query(am.AffiliateCommission).one().gross_commission) == 200

    done = env.client.put(f"/api/orders/{order.id}/status", json={"status": "fulfilled"})
    assert done.status_code == 200, done.text
    assert env.client.put(f"/api/orders/{order.id}/price", json={"unit_price": 5}).status_code == 400


def test_stock_is_taken_once_on_completion(env):
    checkout(env, item("priced", 2))
    order = env.db().query(am.Order).one()
    env.login("owner")
    for _ in range(2):
        assert env.client.put(f"/api/orders/{order.id}/status", json={"status": "fulfilled"}).status_code == 200
    assert env.db().get(am.Product, "priced").stock_quantity == 3


@pytest.mark.parametrize("url", [
    "/api/products/", "/api/products/slug/unpriced", "/api/products/storefront/bp1",
    "/api/affiliate/storefront/inf", "/api/brand-profiles/storefronts/list",
])
def test_public_pages_cope_with_a_missing_price(env, url):
    assert env.client.get(url).status_code == 200


def test_product_list_reports_the_real_total(env):
    client = env.client
    first = client.get("/api/products/?page_size=2")
    assert len(first.json()) == 2
    assert first.headers["x-total-count"] == "4"
    last = client.get("/api/products/?page_size=2&page=2")
    assert len(last.json()) == 2
    assert {p["id"] for p in first.json()} | {p["id"] for p in last.json()} == {"priced", "unpriced", "second", "ebook"}


def test_product_list_total_follows_the_filters(env):
    client = env.client
    digital = client.get("/api/products/?is_digital=true")
    assert [p["id"] for p in digital.json()] == ["ebook"]
    assert digital.headers["x-total-count"] == "1"
    physical = client.get("/api/products/?is_digital=false&page_size=1")
    assert physical.headers["x-total-count"] == "3"
    assert client.get("/api/products/?search=nothing-matches").headers["x-total-count"] == "0"


def test_product_list_sorts_by_price_with_unpriced_last(env):
    client = env.client
    ids = lambda sort: [p["id"] for p in client.get(f"/api/products/?sort={sort}").json()]
    assert ids("price_asc") == ["ebook", "second", "priced", "unpriced"]
    assert ids("price_desc") == ["priced", "second", "ebook", "unpriced"]
    assert client.get("/api/products/?sort=nonsense").status_code == 422


@pytest.mark.parametrize("sort", ["newest", "price_asc", "price_desc"])
def test_paging_neither_repeats_nor_skips_products_created_together(env, sort):
    # Imports create many products in the same instant; their order must still be stable.
    s = env.db()
    stamp = s.get(am.Product, "priced").created_at
    for i in range(30):
        s.add(am.Product(id=f"imp{i:02d}", brand_profile_id="bp1", name=f"Imported {i}", slug=f"imp{i}",
                         description="x", category="Computers", price=100, status="active", is_digital=False,
                         commission_type="percentage", commission_rate=10, in_stock=True, created_at=stamp))
    s.commit()
    s.close()
    seen = []
    for page in range(1, 6):
        seen += [p["id"] for p in env.client.get(f"/api/products/?page_size=8&page={page}&sort={sort}").json()]
    assert len(seen) == len(set(seen)) == 34
