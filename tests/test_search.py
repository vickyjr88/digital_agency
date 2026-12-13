"""Search that forgives typos, for the shop's box and its results."""

import pytest

import database.affiliate_models as am
from services.search import rank, Entry


@pytest.fixture()
def shop(env):
    session = env.db()
    for pid, name, category, store in (
        ("samba", "Adidas Samba White", "Clothing & Accessories", "bp2"),
        ("balance", "New Balance 530 Pink", "Clothing & Accessories", "bp2"),
        ("airmax", "Nike Air Max 90", "Clothing & Accessories", "bp2"),
        ("watch", "Haylou Solar Smartwatch", "Jewelry & Watches", "bp1"),
        ("chair", "Mesh Office Chair", "Computers", "bp1"),
    ):
        session.add(am.Product(
            id=pid, brand_profile_id=store, name=name, slug=pid, description="Good value",
            category=category, price=100, status="active", commission_type="percentage",
            commission_rate=10, in_stock=True,
        ))
    session.commit()
    session.close()
    return env


def names(env, q, **params):
    found = env.client.get("/api/search/suggest", params={"q": q, **params}).json()
    return [p["slug"] for p in found["products"]], found


@pytest.mark.parametrize("typed,expected", [
    ("addidas", "samba"), ("adidsa", "samba"), ("adi", "samba"), ("newbalance", "balance"),
    ("airmax", "airmax"), ("air max 90", "airmax"), ("watches", "watch"), ("smartwach", "watch"),
    ("samba shoes", "samba"),
])
def test_finds_what_was_meant(shop, typed, expected):
    assert names(shop, typed)[0][:1] == [expected]


def test_does_not_guess_when_the_word_is_right(shop):
    assert names(shop, "air")[0] == ["airmax"]          # not the chair
    assert names(shop, "nike 97")[0] == ["airmax"]      # half the words, nothing better
    assert names(shop, "zzzzzz")[0] == []
    assert names(shop, "a")[0] == []


def test_offers_stores_and_categories(shop):
    _, found = names(shop, "secnd")
    assert [s["brand_name"] for s in found["stores"]] == ["Second Store"]
    _, found = names(shop, "wach")
    assert found["categories"] == [{"name": "Jewelry & Watches", "count": 1}]
    _, found = names(shop, "jewelery")
    assert found["categories"] == [{"name": "Jewelry & Watches", "count": 1}]


def test_inside_a_store_only_its_products(shop):
    slugs, found = names(shop, "adidas", brand_profile_id="bp1")
    assert slugs == [] and found["stores"] == []


def test_the_results_page_forgives_typos_too(shop):
    listed = shop.client.get("/api/products/", params={"search": "addidas", "sort": "relevance"})
    assert [p["slug"] for p in listed.json()] == ["samba"]
    assert listed.headers["x-total-count"] == "1"
    store = shop.client.get("/api/products/storefront/bp2", params={"search": "balanse"}).json()
    assert [p["slug"] for p in store["products"]] == ["balance"] and store["total"] == 1


def test_a_new_product_is_searchable_at_once(shop):
    assert names(shop, "zebra")[0] == []
    session = shop.db()
    session.add(am.Product(
        id="zebra", brand_profile_id="bp1", name="Zebra printer", slug="zebra", description="x",
        category="Computers", price=1, status="active", commission_type="percentage",
        commission_rate=10, in_stock=True,
    ))
    session.commit()
    session.close()
    assert names(shop, "zebra")[0] == ["zebra"]


def test_a_word_in_a_description_is_not_read_as_a_typo():
    books = Entry("E-Books", "E-Books")
    assert rank([books], "boots", True, {"boots"}) == []
    assert rank([books], "bokos", True, {"boots"})


def test_exact_names_come_first():
    entries = [Entry(1, "Galaxy Tab case"), Entry(2, "Samsung Galaxy A15")]
    assert [e.key for _, e in rank(entries, "samsung galaxy")] == [2]
    assert [e.key for _, e in rank(entries, "galxy")] == [1, 2]
