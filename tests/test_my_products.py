"""The seller's own product list, used by the web products page and the Volt254 app."""

from datetime import datetime

import database.affiliate_models as am


def test_a_seller_with_two_shops_sees_both_shops_products(env):
    env.login("owner")
    r = env.client.get("/api/products/my-products")
    assert r.status_code == 200, r.text
    assert {p["id"] for p in r.json()} == {"priced", "unpriced", "second", "ebook"}


def test_newest_product_comes_first(env):
    s = env.db()
    for i, pid in enumerate(("priced", "unpriced", "second", "ebook")):
        s.get(am.Product, pid).created_at = datetime(2026, 1, 1 + i)
    s.commit()
    env.login("owner")
    assert [p["id"] for p in env.client.get("/api/products/my-products").json()] == ["ebook", "second", "unpriced", "priced"]


def test_someone_without_a_shop_sees_none(env):
    env.login("other")
    r = env.client.get("/api/products/my-products")
    assert r.status_code == 200
    assert r.json() == []
