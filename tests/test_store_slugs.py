"""Readable store addresses (/shop/store/<slug>), old id addresses, and link preview pictures."""

import io

from PIL import Image

import database.affiliate_models as am
from database.models import Brand
from database.store_slugs import slugify, unique_slug
from routers import seo

SHOP = {"host": "volt254.co.ke", "x-forwarded-proto": "https"}
UUID = "3f2c1a9e-5b7d-4c11-9a2e-0d8f6b4e7a10"


def add_store(env, store_id, name, slug=None, product=True):
    session = env.db()
    session.add(Brand(id=f"brand-{store_id}", user_id="owner", name=name))
    session.add(am.BrandProfile(id=store_id, user_id="owner", brand_id=f"brand-{store_id}", slug=slug,
                                whatsapp_number="+254700000009", business_location="Ronald Ngala Street, Nairobi",
                                preferred_contact_method="whatsapp", is_active=True))
    if product:
        session.add(am.Product(id=f"p-{store_id}", brand_profile_id=store_id, name=f"{name} sneaker",
                               slug=f"sneaker-{store_id}", description="Shoes", category="Sneakers", price=3500,
                               status="active", commission_type="percentage", commission_rate=10, in_stock=True))
    session.commit()
    session.close()


def test_slugify_makes_a_readable_address():
    assert slugify("Drip Emporium Store") == "drip-emporium-store"
    assert slugify("  Café & Co. ") == "cafe-co"
    assert slugify("!!!") == "store"
    assert slugify("Stores") == "store-stores"  # /shop/stores is a page of its own
    assert slugify(UUID) == f"store-{UUID}"  # a slug never looks like an id
    taken = {"drip-emporium", "drip-emporium-2"}
    assert unique_slug(lambda slug: slug in taken, "Drip Emporium") == "drip-emporium-3"


def test_new_stores_get_a_slug_and_the_same_name_gets_a_number(env):
    add_store(env, UUID, "Drip Emporium")
    add_store(env, "dup", "Drip Emporium")
    session = env.db()
    assert session.get(am.BrandProfile, UUID).slug == "drip-emporium"
    assert session.get(am.BrandProfile, "dup").slug == "drip-emporium-2"
    assert session.get(am.BrandProfile, "bp1").slug == "store254"
    session.close()


def test_renaming_the_brand_keeps_the_address(env):
    add_store(env, UUID, "Drip Emporium")
    session = env.db()
    session.get(Brand, f"brand-{UUID}").name = "Drip Emporium Kenya"
    profile = session.get(am.BrandProfile, UUID)
    profile.business_hours = "Mon-Sat"
    session.commit()
    assert session.get(am.BrandProfile, UUID).slug == "drip-emporium"
    session.close()


def test_storefront_opens_by_slug_and_by_old_id(env):
    add_store(env, UUID, "Drip Emporium")
    by_slug = env.client.get("/api/products/storefront/drip-emporium")
    by_id = env.client.get(f"/api/products/storefront/{UUID}")
    assert by_slug.status_code == by_id.status_code == 200
    assert by_slug.json()["brand_profile"]["id"] == by_id.json()["brand_profile"]["id"] == UUID
    assert by_slug.json()["brand_profile"]["slug"] == "drip-emporium"
    assert [p["slug"] for p in by_slug.json()["products"]] == [f"sneaker-{UUID}"]
    assert env.client.get("/api/products/storefront/no-such-store").status_code == 404


def test_store_links_carry_the_slug(env):
    add_store(env, UUID, "Drip Emporium")
    stores = env.client.get("/api/brand-profiles/storefronts/list").json()
    assert {s["id"]: s["slug"] for s in stores}[UUID] == "drip-emporium"
    product = env.client.get(f"/api/products/slug/sneaker-{UUID}").json()
    assert product["brand_profile_slug"] == "drip-emporium"
    listed = {p["id"]: p for p in env.client.get("/api/products/").json()}
    assert listed[f"p-{UUID}"]["brand_profile_slug"] == "drip-emporium"


def test_old_id_address_redirects_for_good_and_keeps_the_referral(env):
    add_store(env, UUID, "Drip Emporium")
    response = env.client.get(
        "/seo/html", headers={**SHOP, "x-original-uri": f"/shop/store/{UUID}?ref=ANNE2026"}, follow_redirects=False,
    )
    assert response.status_code == 301
    assert response.headers["location"] == "https://volt254.co.ke/shop/store/drip-emporium?ref=ANNE2026"


def test_slug_address_serves_the_store_with_its_preview(env):
    add_store(env, UUID, "Drip Emporium")
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/store/drip-emporium"})
    assert page.status_code == 200
    assert 'rel="canonical" href="https://volt254.co.ke/shop/store/drip-emporium"' in page.text
    assert 'property="og:image" content="https://volt254.co.ke/og/store/drip-emporium.png?v=' in page.text
    assert 'property="og:image:width" content="1200"' in page.text
    sitemap = env.client.get("/seo/sitemap.xml", headers=SHOP).text
    assert "https://volt254.co.ke/shop/store/drip-emporium</loc>" in sitemap
    assert f"/shop/store/{UUID}" not in sitemap
    assert "/shop/store/drip-emporium)" in env.client.get("/seo/llms.txt", headers=SHOP).text


def test_unknown_store_still_falls_back_to_the_app(env):
    response = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/store/no-such-store"})
    assert response.status_code == 430


def _photo():
    buffer = io.BytesIO()
    Image.new("RGB", (600, 800), (200, 30, 40)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _picture(response):
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    return Image.open(io.BytesIO(response.content))


def test_preview_pictures_are_1200_by_630(env, monkeypatch):
    add_store(env, UUID, "Drip Emporium")
    monkeypatch.setattr(seo, "_fetch", lambda url: _photo())
    monkeypatch.setattr(seo, "signed", lambda url: "https://cdn.example.test/x.jpg" if url else None)
    seo._previews.clear()
    session = env.db()
    session.get(am.Product, f"p-{UUID}").thumbnail = "products/shoe.jpg"
    session.commit()
    session.close()
    for path in ("/seo/og/store/drip-emporium.png", f"/seo/og/store/{UUID}.png", "/seo/og/category/Sneakers.png",
                 f"/seo/og/product/sneaker-{UUID}.png", "/seo/og/stores.png"):
        assert _picture(env.client.get(path, headers=SHOP)).size == (1200, 630), path


def test_previews_draw_without_photos_and_missing_ones_are_404(env, monkeypatch):
    monkeypatch.setattr(seo, "_fetch", lambda url: None)
    seo._previews.clear()
    assert _picture(env.client.get("/seo/og/store/store254.png", headers=SHOP)).size == (1200, 630)
    assert _picture(env.client.get("/seo/og/product/unpriced.png", headers=SHOP)).size == (1200, 630)
    assert env.client.get("/seo/og/store/no-such-store.png", headers=SHOP).status_code == 404
    assert env.client.get("/seo/og/category/Nothing.png", headers=SHOP).status_code == 404


def test_category_and_store_list_pages_name_their_previews(env):
    category = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop?cat=Computers"}).text
    assert 'property="og:image" content="https://volt254.co.ke/og/category/Computers.png"' in category
    stores = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/stores"}).text
    assert 'property="og:image" content="https://volt254.co.ke/og/stores.png"' in stores
    product = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/p/priced"}).text
    assert 'property="og:image" content="https://volt254.co.ke/og/product/priced.png?v=' in product


def test_every_visit_to_an_old_id_address_is_redirected(env):
    add_store(env, UUID, "Drip Emporium")
    response = env.client.get(
        "/seo/store-redirect", headers={**SHOP, "x-original-uri": f"/shop/store/{UUID}?cat=Sneakers&ref=A1&x=1"},
        follow_redirects=False,
    )
    assert response.status_code == 301
    assert response.headers["location"] == "https://volt254.co.ke/shop/store/drip-emporium?ref=A1&cat=Sneakers"
    unknown = env.client.get(
        "/seo/store-redirect", headers={**SHOP, "x-original-uri": "/shop/store/9f2c1a9e-5b7d-4c11-9a2e-0d8f6b4e7a10"},
        follow_redirects=False,
    )
    assert unknown.status_code == 430


def test_deploy_fills_slugs_for_stores_saved_before_slugs(env):
    from sqlalchemy import text

    from database import store_slugs

    add_store(env, "a1", "Drip emporium", product=False)
    add_store(env, "b2", "Drip Emporium", product=False)
    add_store(env, "c3", "Volt254", product=False)
    session = env.db()
    session.execute(text("UPDATE brand_profiles SET slug = NULL WHERE id IN ('a1', 'b2')"))
    assert store_slugs.fill(session.connection()) == 2
    assert store_slugs.fill(session.connection()) == 0  # safe to run on every deploy
    slugs = dict(session.execute(text("SELECT id, slug FROM brand_profiles WHERE id IN ('a1', 'b2', 'c3')")).fetchall())
    session.commit()
    session.close()
    assert slugs == {"a1": "drip-emporium", "b2": "drip-emporium-2", "c3": "volt254"}
