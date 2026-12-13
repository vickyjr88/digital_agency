"""The ad feeds list only what can be advertised, in each platform's columns."""
from __future__ import annotations

import csv
import io

from PIL import Image

from database.affiliate_models import Product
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
