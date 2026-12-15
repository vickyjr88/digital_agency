"""Crawler-facing Volt254 files: sitemap, robots, llms.txt, and HTML without JavaScript."""

import database.affiliate_models as am
from routers.seo import FAQS, SHOP_INTRO

SHOP = {"host": "volt254.co.ke", "x-forwarded-proto": "https"}


def test_sitemap_lists_active_products_on_the_shop_origin(env):
    body = env.client.get("/seo/sitemap.xml", headers=SHOP).text
    assert "https://volt254.co.ke/shop</loc>" in body
    assert "https://volt254.co.ke/shop/p/priced</loc>" in body
    assert "https://volt254.co.ke/shop/p/ebook</loc>" in body
    assert "https://volt254.co.ke/shop?cat=Computers</loc>" in body
    assert "https://volt254.co.ke/shop/store/store254</loc>" in body
    assert "/shop/store/bp1<" not in body
    assert "www.volt254.co.ke" not in body


def test_paused_products_stay_out_of_the_sitemap(env):
    session = env.db()
    session.add(am.Product(
        id="paused", brand_profile_id="bp1", name="Paused item", slug="paused-item",
        description="Hidden", category="Computers", price=10, status="paused",
        commission_type="percentage", commission_rate=10, in_stock=True,
    ))
    session.commit()
    session.close()
    body = env.client.get("/seo/sitemap.xml", headers=SHOP).text
    assert "paused-item" not in body


def test_llms_txt_answers_what_volt254_is(env):
    text = env.client.get("/seo/llms.txt", headers=SHOP).text
    assert text.startswith("# Volt254")
    assert SHOP_INTRO in text
    assert "priced item" in text
    assert "KES 15,000" in text
    assert "Price on request" in text
    assert "/llms-full.txt" in text
    for question, _answer in FAQS:
        assert question in text


def test_product_html_answers_the_price_and_escapes_text(env):
    session = env.db()
    session.add(am.Product(
        id="marked", brand_profile_id="bp1", name="Tom & <Jerry>", slug="tom-jerry",
        description="A <guide> & notes", category="Computers", price=800, status="active",
        commission_type="percentage", commission_rate=10, in_stock=True, is_digital=False,
    ))
    session.commit()
    session.close()

    response = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/p/tom-jerry"})
    assert response.status_code == 200
    page = response.text
    assert "Tom &amp; &lt;Jerry&gt;" in page
    assert "<Jerry>" not in page
    assert "KES 800" in page
    assert "Order it on WhatsApp" in page
    assert "https://volt254.co.ke/shop/p/tom-jerry" in page
    assert '"@type": "Product"' in page or '"@type":"Product"' in page
    assert "A &lt;guide&gt; &amp; notes" in page


def test_unpriced_product_does_not_invent_an_offer(env):
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/p/unpriced"}).text
    assert "price on request" in page
    assert '"@type": "Offer"' not in page and '"@type":"Offer"' not in page
    # No offer and no reviews means no Product markup at all: Google rejects a Product with none of the three.
    assert '"@type": "Product"' not in page and '"@type":"Product"' not in page
    assert "BreadcrumbList" in page


def test_shop_html_includes_the_faq(env):
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop"}).text
    assert "What is Volt254?" in page
    assert "priced item" in page
    assert "FAQPage" in page
    assert "max-snippet:-1" in page


def test_filtered_shop_is_not_indexed(env):
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop?q=mouse"}).text
    assert 'content="noindex, follow"' in page


def test_stores_page_lists_each_store(env):
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/stores"}).text
    assert "All stores | Volt254" in page
    assert 'href="https://volt254.co.ke/shop/store/store254"' in page
    sitemap = env.client.get("/seo/sitemap.xml", headers=SHOP).text
    assert "https://volt254.co.ke/shop/stores</loc>" in sitemap


def test_missing_product_is_gone(env):
    response = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/p/no-such-item"})
    assert response.status_code == 410
    assert "noindex" in response.text


def test_other_paths_fall_back_to_the_app(env):
    response = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/about"})
    assert response.status_code == 430


def test_robots_points_at_the_request_host(env):
    text = env.client.get("/seo/robots.txt", headers=SHOP).text
    assert "Sitemap: https://volt254.co.ke/sitemap.xml" in text
    assert "User-agent: GPTBot" in text
    assert "Disallow: /admin" in text
    assert "Allow: /llms-full.txt" in text


def test_a_referral_code_survives_in_the_share_address_only(env):
    page = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/p/priced?ref=ANNE2026"}).text
    assert 'property="og:url" content="https://volt254.co.ke/shop/p/priced?ref=ANNE2026"' in page
    assert 'rel="canonical" href="https://volt254.co.ke/shop/p/priced"' in page
    odd = env.client.get("/seo/html", headers={**SHOP, "x-original-uri": "/shop/p/priced?ref=%22%3Cx"}).text
    assert 'property="og:url" content="https://volt254.co.ke/shop/p/priced"' in odd
