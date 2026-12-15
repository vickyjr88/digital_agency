"""The ad feeds list only what can be advertised, in each platform's columns."""
from __future__ import annotations

import csv
import io

from PIL import Image

from database.affiliate_models import BrandProfile, Product
from database.models import User, UserRole
from services import feeds
from services.social import http


def _png(width, height):
    out = io.BytesIO()
    Image.new("RGBA", (width, height), (10, 20, 30, 255)).save(out, format="PNG")
    return out.getvalue()


def _set(env, pid, **values):
    session = env.db()
    product = session.get(Product, pid)
    for key, value in values.items():
        setattr(product, key, value)
    session.commit()
    session.close()


def _rows(env, platform):
    answer = env.client.get(f"/seo/feeds/{platform}.csv")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/csv")
    return {row.get("id") or row.get("sku_id"): row for row in csv.DictReader(io.StringIO(answer.text))}


def _sellable(env, **extra):
    values = dict(
        name="HP EliteBook 840", description="Core i5.\n\nEx-UK, 1 year warranty.", price=20000,
        compare_at_price=25000, thumbnail="https://cdn.example.com/a.png",
        images=["https://cdn.example.com/b.png", "https://cdn.kypecomputers.com/c.avif"],
    )
    values.update(extra)
    _set(env, "priced", **values)


def test_each_platform_gets_its_columns_and_a_sale_price(env):
    _sellable(env)
    meta = _rows(env, "meta")["priced"]
    assert meta["price"] == "25000.00 KES" and meta["sale_price"] == "20000.00 KES"
    assert meta["condition"] == "refurbished" and meta["brand"] == "HP"
    assert meta["availability"] == "in stock"
    assert meta["description"] == "Core i5. Ex-UK, 1 year warranty."
    assert meta["link"].startswith("https://volt254.co.ke/shop/p/") and "utm_source=facebook" in meta["link"]
    assert meta["image_link"].startswith("https://volt254.co.ke/feeds/img/priced/0-")
    assert meta["image_link"].endswith(".jpg")
    assert meta["additional_image_link"].count("https://") == 1
    tiktok = _rows(env, "tiktok")["priced"]
    assert tiktok["sku_id"] == "priced" and "id" not in tiktok
    assert "utm_source=x" in _rows(env, "x")["priced"]["link"]
    assert env.client.get("/seo/feeds/other.csv").status_code == 404
    assert env.client.head("/seo/feeds/meta.csv").status_code == 200


def test_what_cannot_be_advertised_is_left_out(env):
    _sellable(env)
    assert "priced" in _rows(env, "meta")
    assert "unpriced" not in _rows(env, "meta")
    for change, reason in (
        (dict(name="Air Force 1"), "brand"),
        (dict(is_digital=True), "digital"),
        (dict(thumbnail="https://cdn.kypecomputers.com/a.jpg", images=None), "no_photo"),
    ):
        _sellable(env, **{"is_digital": False, **change})
        assert "priced" not in _rows(env, "meta")
        session = env.db()
        assert feeds.left_out(session.get(Product, "priced")) == reason
        session.close()


def test_maker_is_only_claimed_from_the_start_of_the_name(env):
    _sellable(env, name="Charger for Dell laptops", description="New", compare_at_price=None)
    row = _rows(env, "meta")["priced"]
    assert row["brand"] != "Dell"
    assert row["condition"] == "new" and row["sale_price"] == "" and row["price"] == "20000.00 KES"


def test_pictures_are_square_jpegs_and_only_for_listed_products(env, monkeypatch):
    _sellable(env)
    fetched = []
    monkeypatch.setattr(http, "fetch_bytes", lambda url, limit=0, timeout=20: fetched.append(url) or _png(400, 200))
    link = _rows(env, "meta")["priced"]["image_link"]
    path = "/seo" + link.split("volt254.co.ke", 1)[1]
    answer = env.client.get(path)
    assert answer.status_code == 200 and answer.headers["content-type"] == "image/jpeg"
    picture = Image.open(io.BytesIO(answer.content))
    assert picture.size == (feeds.PICTURE_SIDE, feeds.PICTURE_SIDE)
    assert picture.getpixel((5, 5))[0] > 240  # white above a wide photo
    assert fetched == ["https://cdn.example.com/a.png"]
    assert env.client.get("/seo/feeds/img/priced/0-wrong.jpg").status_code == 404
    assert env.client.get("/seo/feeds/img/priced/9-wrong.jpg").status_code == 404
    _sellable(env, name="Jordan 4")
    assert env.client.get(path).status_code == 404


def test_only_staff_see_the_summary(env):
    _sellable(env)
    env.login("creator")
    assert env.client.get("/api/admin/feeds").status_code == 403
    session = env.db()
    session.get(User, "creator").role = UserRole.ADMIN
    session.commit()
    session.close()
    env.login("creator")
    body = env.client.get("/api/admin/feeds").json()
    assert [feed["url"] for feed in body["feeds"]][0] == "https://volt254.co.ke/feeds/meta.csv"
    assert body["listed"] >= 1 and body["total"] >= body["listed"]
    assert body["refurbished"] == 1
    assert any(group["reason"] == "no_price" for group in body["left_out"])


def test_other_shops_copied_in_are_not_advertised(env):
    from services.social.catalogue import OTHER_SHOPS, live_products

    _sellable(env)
    assert "priced" in _rows(env, "meta")
    for source in OTHER_SHOPS:
        _set(env, "priced", external_source=source, external_id="1")
        assert "priced" not in _rows(env, "meta")
        session = env.db()
        assert "priced" not in [product.id for product in live_products(session)]
        session.close()
    _set(env, "priced", external_source="kype")
    assert "priced" in _rows(env, "meta")


def _store_rows(env, store, platform):
    answer = env.client.get(f"/seo/feeds/store/{store}/{platform}.csv")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/csv")
    return {row.get("id") or row.get("sku_id"): row for row in csv.DictReader(io.StringIO(answer.text))}


def test_each_store_has_its_own_feeds(env):
    _sellable(env)
    _set(env, "second", thumbnail="https://cdn.example.com/s.png")
    first = _store_rows(env, "store254", "meta")
    second = _store_rows(env, "second-store", "x")
    assert list(first) == ["priced"] and list(second) == ["second"]
    # Same rows as the shop-wide feed, so pixel events match, with the store in the campaign.
    shop = _rows(env, "meta")["priced"]
    row = first["priced"]
    assert {key: value for key, value in row.items() if key != "link"} == {key: value for key, value in shop.items() if key != "link"}
    assert "utm_source=facebook" in row["link"] and "utm_campaign=catalog-store254" in row["link"]
    assert "utm_source=x" in second["second"]["link"] and "utm_campaign=catalog-second-store" in second["second"]["link"]
    assert "sku_id" in _store_rows(env, "store254", "tiktok")["priced"]
    # The id address works too, and the shop-wide feeds are unchanged.
    assert list(_store_rows(env, "bp1", "meta")) == ["priced"]
    assert set(_rows(env, "meta")) == {"priced", "second"}
    assert env.client.head("/seo/feeds/store/store254/meta.csv").status_code == 200
    assert env.client.get("/seo/feeds/store/store254/other.csv").status_code == 404
    assert env.client.get("/seo/feeds/store/no-such-store/meta.csv").status_code == 404


def test_store_feeds_hold_the_same_goods_back(env):
    _sellable(env, name="Jordan 4 Retro")
    assert _store_rows(env, "store254", "meta") == {}
    session = env.db()
    session.get(BrandProfile, "bp2").is_active = False
    session.commit()
    session.close()
    assert env.client.get("/seo/feeds/store/second-store/meta.csv").status_code == 404


def test_copied_in_shops_get_store_feeds_but_stay_out_of_the_shop_wide_ones(env, monkeypatch):
    _sellable(env)
    _set(env, "priced", external_source="dripemporium", external_id="1")
    assert "priced" not in _rows(env, "meta")
    row = _store_rows(env, "store254", "meta")["priced"]
    assert row["link"].startswith("https://volt254.co.ke/shop/p/priced?")
    # Its pictures are served, since a store feed lists it.
    monkeypatch.setattr(http, "fetch_bytes", lambda url, limit=0, timeout=20: _png(300, 300))
    path = "/seo" + row["image_link"].split("volt254.co.ke", 1)[1]
    assert env.client.get(path).status_code == 200


def test_the_summary_lists_each_stores_feeds(env):
    _sellable(env)
    _set(env, "second", name="Nike Air Max 90", thumbnail="https://cdn.example.com/s.png")
    session = env.db()
    session.get(User, "creator").role = UserRole.ADMIN
    session.commit()
    session.close()
    env.login("creator")
    stores = {store["key"]: store for store in env.client.get("/api/admin/feeds").json()["stores"]}
    assert stores["store254"]["name"] == "Store254"
    assert stores["store254"]["listed"] == 1 and stores["store254"]["total"] == 3
    assert stores["store254"]["feeds"][0]["url"] == "https://volt254.co.ke/feeds/store/store254/meta.csv"
    assert [feed["platform"] for feed in stores["second-store"]["feeds"]] == ["meta", "tiktok", "x"]
    assert stores["second-store"]["listed"] == 0 and stores["second-store"]["held_brand"] == 1


def test_store_feed_rows_have_what_meta_and_x_require(env):
    _sellable(env)
    required = ("id", "title", "description", "availability", "condition", "price", "link", "image_link", "brand")
    for platform in ("meta", "x"):
        row = _store_rows(env, "store254", platform)["priced"]
        assert all(row[column] for column in required), platform
        assert row["availability"] in {"in stock", "out of stock"}
        assert row["condition"] in {"new", "refurbished", "used"}
        assert row["price"].endswith(" KES") and len(row["title"]) <= 150
        assert row["link"].startswith("https://") and row["image_link"].startswith("https://")
