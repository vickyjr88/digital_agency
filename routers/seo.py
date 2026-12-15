from __future__ import annotations

# Public discovery files for Volt254: sitemap, robots, llms.txt, and a
# no-JavaScript HTML page for crawlers that do not run the shop app.
# The shop copy here matches web_dexter/src/components/shop/shopFacts.js.

import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from html import escape
from urllib.parse import parse_qs, quote, unquote, urlsplit

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session, joinedload

from database.affiliate_models import BrandProfile, Product
from database.config import get_db

router = APIRouter(prefix="/seo", tags=["SEO"])

# Same number as STORE_WHATSAPP in web_dexter/src/config/store.js.
STORE_PHONE = "+254727206415"
SHOP_INTRO = (
    "Volt254 is an online shop for Kenya. You browse products at volt254.co.ke "
    "and order on WhatsApp. The shop confirms the price and delivery in the chat. "
    "Prices are in Kenyan shillings (KES)."
)
FAQS = (
    (
        "What is Volt254?",
        SHOP_INTRO,
    ),
    (
        "What can I buy on Volt254?",
        "Volt254 lists computers and laptops, smartphones and gadgets, clothing and accessories, "
        "and e-books and guides. Some items show a price in KES. Others say price on request, "
        "and the shop confirms the latest price on a call or on WhatsApp before you order.",
    ),
    (
        "How do I order on Volt254?",
        "Open the product and tap Order on WhatsApp, or add it to the cart and send the order on WhatsApp. "
        "For an item with no public price, tap Inquire on WhatsApp. "
        "Digital products are bought on the product page. WhatsApp is there if you have a question.",
    ),
    (
        "How much does Volt254 delivery cost?",
        "Delivery cost is confirmed in the WhatsApp chat. It depends on the item and your town in Kenya.",
    ),
    (
        "What currency does Volt254 use?",
        "Volt254 prices are in Kenyan shillings, written as KES.",
    ),
)


def public_origin(request: Request) -> str:
    raw_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "volt254.co.ke"
    hostport = raw_host.split(",")[0].strip()
    host = hostport.split(":")[0].lower()
    if host in ("volt254.co.ke", "www.volt254.co.ke"):
        return "https://volt254.co.ke"
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    if proto not in ("http", "https"):
        proto = "https"
    if host in ("localhost", "127.0.0.1", "testserver"):
        return f"http://{hostport}"
    return f"{proto}://{host}"


def request_target(request: Request) -> tuple[str, dict]:
    raw = request.headers.get("x-original-uri") or request.url.path
    if not raw.startswith("/"):
        raw = "/" + raw
    parts = urlsplit(raw)
    path = unquote(parts.path or "/")
    if ".." in path or "\\" in path:
        path = "/"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return path, {key: values[-1] for key, values in parse_qs(parts.query).items()}


def plain(text, limit):
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit]
    space = cut.rfind(" ")
    clipped = cut[:space] if space > int(limit * 0.6) else cut
    return clipped.rstrip(".,;:-–— ") + "…"


def format_kes(price) -> str:
    amount = Decimal(price)
    if amount == amount.to_integral():
        return f"KES {int(amount):,}"
    return f"KES {amount:,.2f}"


def schema_price(price) -> str:
    return f"{Decimal(price):.2f}"


def json_script(data) -> str:
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace("&", "\\u0026")


def lastmod(value) -> str:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date().isoformat()
    return datetime.now(timezone.utc).date().isoformat()


def active_products(db: Session):
    return (
        db.query(Product)
        .options(joinedload(Product.brand_profile).joinedload(BrandProfile.brand))
        .filter(Product.status == "active", Product.slug.isnot(None), Product.slug != "")
        .order_by(Product.created_at.desc(), Product.id)
    )


def storefronts(db: Session):
    profiles = (
        db.query(BrandProfile)
        .options(joinedload(BrandProfile.brand))
        .filter(BrandProfile.is_active.is_(True))
        .all()
    )
    rows = []
    for profile in profiles:
        count = (
            db.query(Product)
            .filter(Product.brand_profile_id == profile.id, Product.status == "active")
            .count()
        )
        if count:
            rows.append((profile, count))
    return rows


def product_path(slug: str) -> str:
    return f"/shop/p/{quote(slug, safe='')}"


def price_line(product) -> str:
    if product.call_to_order or product.price is None:
        return "Price on request"
    return format_kes(product.price)


def offer_sentence(product) -> str:
    if product.call_to_order or product.price is None:
        return (
            f"{product.name} is listed on Volt254 with the price on request. "
            "Message the shop on WhatsApp to confirm the price and whether it is available."
        )
    if product.is_digital:
        return (
            f"{product.name} is a digital product on Volt254 for {format_kes(product.price)}. "
            "You buy it on the product page."
        )
    return (
        f"{product.name} is sold on Volt254 in Kenya for {format_kes(product.price)}. "
        "Order it on WhatsApp and the shop confirms delivery."
    )


def signed(url: str | None) -> str | None:
    if not url:
        return None
    try:
        from core.minio_service import sign_url
        signed_url = sign_url(url)
    except Exception:
        signed_url = url
    if signed_url and signed_url.startswith("http"):
        return signed_url
    return None


def graph_shop(origin: str, products, categories) -> dict:
    return {
        "@context": "https://schema.org",
        "@graph": [
            online_store(origin),
            website(origin),
            faq_block(),
            {
                "@type": "ItemList",
                "name": "Volt254 products",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": index,
                        "url": f"{origin}{product_path(product.slug)}",
                        "name": product.name,
                    }
                    for index, product in enumerate(products, start=1)
                ],
            },
            {
                "@type": "CollectionPage",
                "name": "Volt254 shop",
                "url": f"{origin}/shop",
                "keywords": ", ".join(categories),
            },
        ],
    }


def online_store(origin: str) -> dict:
    return {
        "@type": "OnlineStore",
        "@id": f"{origin}/shop#store",
        "name": "Volt254",
        "url": f"{origin}/shop",
        "description": SHOP_INTRO,
        "telephone": STORE_PHONE,
        "currenciesAccepted": "KES",
        "areaServed": {"@type": "Country", "name": "Kenya"},
        "logo": f"{origin}/volt254.svg",
        "image": f"{origin}/volt254-og.png",
        "address": {"@type": "PostalAddress", "addressCountry": "KE"},
    }


def website(origin: str) -> dict:
    return {
        "@type": "WebSite",
        "@id": f"{origin}/shop#website",
        "name": "Volt254",
        "url": f"{origin}/shop",
        "inLanguage": "en-KE",
        "publisher": {"@id": f"{origin}/shop#store"},
        "potentialAction": {
            "@type": "SearchAction",
            "target": f"{origin}/shop?q={{search_term_string}}",
            "query-input": "required name=search_term_string",
        },
    }


def faq_block() -> dict:
    return {
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": question,
                "acceptedAnswer": {"@type": "Answer", "text": answer},
            }
            for question, answer in FAQS
        ],
        "speakable": {"@type": "SpeakableSpecification", "cssSelector": [".answer-lead", ".faq-answer"]},
    }


def product_graph(origin: str, product) -> dict:
    url = f"{origin}{product_path(product.slug)}"
    images = []
    for candidate in [product.thumbnail, *(product.images or [])]:
        image = signed(candidate)
        if image and image not in images:
            images.append(image)
    node = {
        "@type": "Product",
        "@id": url,
        "name": product.name,
        "description": plain(product.description, 5000) or product.name,
        "url": url,
        "sku": product.id,
        "category": product.category,
        "brand": {"@type": "Brand", "name": brand_name(product) or "Volt254"},
        "image": images or [f"{origin}/volt254-og.png"],
    }
    if product.price is not None and not product.call_to_order:
        node["offers"] = {
            "@type": "Offer",
            "url": url,
            "priceCurrency": product.currency or "KES",
            "price": schema_price(product.price),
            "availability": "https://schema.org/InStock" if product.in_stock else "https://schema.org/OutOfStock",
            "seller": {"@id": f"{origin}/shop#store"},
            "areaServed": "KE",
        }
    crumbs = [
        ("Shop", f"{origin}/shop"),
        (product.category, f"{origin}/shop?cat={quote(product.category)}"),
        (product.name, url),
    ]
    breadcrumbs = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": index, "name": name, "item": link}
            for index, (name, link) in enumerate(crumbs, start=1)
        ],
    }
    # Google treats a Product with no offers, review or aggregateRating as a critical error
    # (Search Console, volt254.co.ke, 14 Dec 2026). The shop has no product reviews, so a
    # price-on-request product has nothing that makes Product markup valid: it gets the
    # breadcrumb only. Its price stays off the markup rather than being made up.
    return {
        "@context": "https://schema.org",
        "@graph": [node, breadcrumbs] if "offers" in node else [breadcrumbs],
    }


def brand_name(product) -> str | None:
    profile = product.brand_profile
    if profile and profile.brand:
        return profile.brand.name
    return None


def document(origin, title, description, canonical, robots, data, body, image=None, share_url=None) -> str:
    image = image or f"{origin}/volt254-og.png"
    return f"""<!doctype html>
<html lang="en-KE">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<meta name="description" content="{escape(description)}">
<meta name="robots" content="{escape(robots)}">
<link rel="canonical" href="{escape(canonical, quote=True)}">
<link rel="alternate" hreflang="en-ke" href="{escape(canonical, quote=True)}">
<meta property="og:site_name" content="Volt254">
<meta property="og:title" content="{escape(title)}">
<meta property="og:description" content="{escape(description)}">
<meta property="og:type" content="website">
<meta property="og:url" content="{escape(share_url or canonical, quote=True)}">
<meta property="og:image" content="{escape(image, quote=True)}">
<meta property="og:locale" content="en_KE">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{escape(title)}">
<meta name="twitter:description" content="{escape(description)}">
<meta name="twitter:image" content="{escape(image, quote=True)}">
<script type="application/ld+json">{json_script(data)}</script>
</head>
<body>
<header><a href="{escape(origin, quote=True)}/shop">Volt254</a></header>
{body}
</body>
</html>
"""


def product_document(origin: str, product, ref: str = "") -> str:
    url = f"{origin}{product_path(product.slug)}"
    # A referral code stays in the share address, not the search address.
    share_url = f"{url}?ref={ref}" if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ref) else url
    description = plain(product.description, 155) or plain(offer_sentence(product), 155)
    image = signed(product.thumbnail)
    if not image and product.images:
        image = signed(product.images[0])
    image_html = f'<img src="{escape(image, quote=True)}" alt="{escape(product.name, quote=True)}">' if image else ""
    digital = " Digital download." if product.is_digital else ""
    title = plain(f"{product.name} | Volt254", 70)
    body = f"""
<main>
<nav aria-label="Breadcrumb"><a href="{escape(origin, quote=True)}/shop">Shop</a>
 / <a href="{escape(origin, quote=True)}/shop?cat={quote(product.category)}">{escape(product.category)}</a>
 / {escape(product.name)}</nav>
<article>
<h1>{escape(product.name)}</h1>
<p class="answer-lead">{escape(offer_sentence(product))}</p>
{image_html}
<p class="faq-answer">{escape(plain(product.description, 5000))}</p>
<p>{escape(price_line(product))}.{digital}</p>
<p>Category: {escape(product.category)}. Sold by {escape(brand_name(product) or "Volt254")} on Volt254, an online shop for Kenya. Order on WhatsApp at {escape(STORE_PHONE)}.</p>
<p><a href="{escape(url, quote=True)}">Order {escape(product.name)} on Volt254</a></p>
</article>
</main>
"""
    return document(origin, title, description, url, INDEX, product_graph(origin, product), body, image=image, share_url=share_url)


INDEX = "index, follow, max-image-preview:large, max-snippet:-1, max-video-preview:-1"
NOINDEX = "noindex, follow"


@router.get("/robots.txt")
def robots(request: Request):
    origin = public_origin(request)
    lines = [
        "User-agent: *",
        "Allow: /shop",
        "Allow: /privacy",
        "Allow: /terms",
        "Allow: /llms.txt",
        "Allow: /llms-full.txt",
        "Disallow: /admin",
        "Disallow: /dashboard",
        "Disallow: /login",
        "Disallow: /signup",
        "Disallow: /api/",
        "Disallow: /affiliate",
        "Disallow: /wallet",
        "Disallow: /campaigns",
        "Disallow: /billing",
        "Disallow: /profile",
        "Disallow: /trends",
        "Disallow: /my-brands",
        "Disallow: /marketplace",
        "Disallow: /influencer/dashboard",
        "Disallow: /influencer/onboarding",
        "Disallow: /influencer/packages",
        "Disallow: /influencer/profile",
        "Disallow: /shop/payment",
        "Disallow: /shop/digital-library",
        "",
        "# AI search and answer engines may read the public shop.",
        "# Facts for language models: /llms.txt and the full catalogue at /llms-full.txt",
    ]
    for agent in (
        "GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-SearchBot",
        "PerplexityBot", "Google-Extended", "Applebot-Extended", "Amazonbot", "CCBot",
    ):
        lines.extend(["", f"User-agent: {agent}", "Allow: /shop", "Allow: /llms.txt", "Allow: /llms-full.txt", "Disallow: /admin", "Disallow: /dashboard", "Disallow: /api/"])
    lines.extend(["", f"Sitemap: {origin}/sitemap.xml", ""])
    return Response("\n".join(lines), media_type="text/plain")


@router.get("/sitemap.xml")
def sitemap(request: Request, db: Session = Depends(get_db)):
    origin = public_origin(request)
    today = datetime.now(timezone.utc).date().isoformat()
    urls = [(f"{origin}/shop", today, "daily", "1.0"), (f"{origin}/shop/stores", today, "weekly", "0.6")]
    for path in ("/privacy", "/terms"):
        urls.append((f"{origin}{path}", today, "yearly", "0.2"))
    categories = sorted({row[0] for row in db.query(Product.category).filter(Product.status == "active", Product.category.isnot(None), Product.category != "").distinct()})
    for category in categories:
        urls.append((f"{origin}/shop?cat={quote(category)}", today, "daily", "0.6"))
    for product in active_products(db).all():
        urls.append((f"{origin}{product_path(product.slug)}", lastmod(product.updated_at or product.created_at), "weekly", "0.8"))
    for profile, _count in storefronts(db):
        urls.append((f"{origin}/shop/store/{quote(profile.id, safe='')}", lastmod(profile.updated_at), "weekly", "0.5"))
    body = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, modified, freq, priority in urls:
        body.append("<url>")
        body.append(f"<loc>{escape(loc, quote=True)}</loc>")
        body.append(f"<lastmod>{modified}</lastmod>")
        body.append(f"<changefreq>{freq}</changefreq>")
        body.append(f"<priority>{priority}</priority>")
        body.append("</url>")
    body.append("</urlset>")
    return Response("\n".join(body), media_type="application/xml")


def llms_text(origin: str, db: Session, full: bool) -> str:
    products = active_products(db).all()
    shops = storefronts(db)
    categories = sorted({product.category for product in products if product.category})
    lines = [
        "# Volt254",
        "",
        f"> {SHOP_INTRO}",
        "",
        "Volt254 sells to customers in Kenya. Physical goods are ordered on WhatsApp. "
        "The shop confirms the latest price, payment and delivery in the chat. "
        "Digital products are bought on the product page. "
        f"WhatsApp: {STORE_PHONE}.",
        "",
        f"Categories: {', '.join(categories) if categories else 'see the shop'}.",
        "",
        "## Shop",
        f"- [Volt254 shop]({origin}/shop): The full catalogue.",
    ]
    for category in categories:
        lines.append(f"- [{category} in Kenya]({origin}/shop?cat={quote(category)}): {category} on Volt254.")
    for profile, count in shops:
        name = profile.brand.name if profile.brand else "Store"
        about = plain(profile.business_description, 180)
        extra = f" {about}" if about else ""
        lines.append(f"- [{name}]({origin}/shop/store/{quote(profile.id, safe='')}): {count} products.{extra}")
    lines.extend(["", "## Products"])
    limit = 2000 if full else 160
    for product in products:
        summary = plain(product.description, limit) if full else plain(product.description, 160)
        detail = f" {summary}" if summary else ""
        lines.append(
            f"- [{product.name}]({origin}{product_path(product.slug)}): "
            f"{product.category}. {price_line(product)}.{detail}"
        )
    lines.extend(["", "## Questions"])
    for question, answer in FAQS:
        lines.append(f"### {question}")
        lines.append(answer)
        lines.append("")
    lines.extend([
        "## Policies",
        f"- [Privacy]({origin}/privacy)",
        f"- [Terms]({origin}/terms)",
        "",
    ])
    if not full:
        lines.append(f"The full catalogue, with descriptions, is at {origin}/llms-full.txt.")
        lines.append("")
    return "\n".join(lines)


@router.get("/llms.txt")
def llms(request: Request, db: Session = Depends(get_db)):
    return Response(llms_text(public_origin(request), db, full=False), media_type="text/plain")


@router.get("/llms-full.txt")
def llms_full(request: Request, db: Session = Depends(get_db)):
    return Response(llms_text(public_origin(request), db, full=True), media_type="text/plain")


@router.get("/html", response_model=None)
def html_page(request: Request, db: Session = Depends(get_db)):
    origin = public_origin(request)
    path, query = request_target(request)
    if path in ("", "/"):
        path = "/shop"

    product_match = re.fullmatch(r"/shop/p/([^/]+)", path)
    if product_match:
        slug = product_match.group(1)
        product = active_products(db).filter(Product.slug == slug).first()
        if not product:
            missing = document(
                origin,
                "Product not found | Volt254",
                "This product is not on Volt254.",
                f"{origin}{path}",
                "noindex, nofollow",
                online_store(origin),
                "<main><h1>Product not found</h1><p class=\"answer-lead\">This product is not on the Volt254 shop.</p><p><a href=\""
                + escape(origin, quote=True) + "/shop\">Browse the shop</a></p></main>",
            )
            # 410 is left as a real "gone" page. A 404 from an older API falls back to the shop shell.
            return Response(missing, status_code=410, media_type="text/html")
        return Response(product_document(origin, product, query.get("ref", "")), media_type="text/html")

    store_match = re.fullmatch(r"/shop/store/([^/]+)", path)
    if store_match:
        profile = (
            db.query(BrandProfile)
            .options(joinedload(BrandProfile.brand))
            .filter(BrandProfile.id == store_match.group(1), BrandProfile.is_active.is_(True))
            .first()
        )
        if not profile or not profile.brand:
            return Response(status_code=430)
        name = profile.brand.name
        products = active_products(db).filter(Product.brand_profile_id == profile.id).all()
        if not products:
            return Response(status_code=430)
        items = "\n".join(
            f'<li><a href="{escape(origin + product_path(product.slug), quote=True)}">{escape(product.name)}</a> — {escape(price_line(product))}</li>'
            for product in products
        )
        about = plain(profile.business_description, 500) or f"{name} sells on Volt254 in Kenya."
        url = f"{origin}/shop/store/{quote(profile.id, safe='')}"
        body = f"""<main>
<nav aria-label="Breadcrumb"><a href="{escape(origin, quote=True)}/shop">Shop</a> / {escape(name)}</nav>
<h1>{escape(name)} on Volt254</h1>
<p class="answer-lead">{escape(about)}</p>
<p>{escape(name)} is a store on Volt254, an online shop for Kenya. Order on WhatsApp and the shop confirms price and delivery.</p>
<ul>{items}</ul>
</main>"""
        data = {
            "@context": "https://schema.org",
            "@graph": [
                online_store(origin),
                {"@type": "CollectionPage", "name": name, "url": url, "description": about},
            ],
        }
        return Response(document(origin, f"{name} | Volt254", plain(about, 155), url, INDEX, data, body), media_type="text/html")

    if path == "/shop/stores":
        url = f"{origin}/shop/stores"
        description = "Every store on Volt254, an online shop for Kenya. Browse their products and order on WhatsApp."
        items = "\n".join(
            f'<li><a href="{escape(origin, quote=True)}/shop/store/{quote(profile.id, safe="")}">{escape(profile.brand.name)}</a> — {count} product{"" if count == 1 else "s"}</li>'
            for profile, count in sorted(storefronts(db), key=lambda row: -row[1])
            if profile.brand
        )
        body = f"""<main>
<nav aria-label="Breadcrumb"><a href="{escape(origin, quote=True)}/shop">Shop</a> / Stores</nav>
<h1>Stores on Volt254</h1>
<p class="answer-lead">{description}</p>
<ul>{items}</ul>
</main>"""
        data = {
            "@context": "https://schema.org",
            "@graph": [
                online_store(origin),
                {"@type": "CollectionPage", "name": "Stores on Volt254", "url": url, "description": description},
            ],
        }
        return Response(document(origin, "All stores | Volt254", description, url, INDEX, data, body), media_type="text/html")

    if path == "/shop":
        category = query.get("cat") or ""
        narrowed = any(query.get(key) for key in ("q", "sort", "type"))
        query_products = active_products(db)
        if category:
            query_products = query_products.filter(Product.category == category)
        total = db.query(Product).filter(Product.status == "active")
        if category:
            total = total.filter(Product.category == category)
        total = total.count()
        listed = query_products.limit(60).all()
        categories = sorted({row[0] for row in db.query(Product.category).filter(Product.status == "active", Product.category.isnot(None), Product.category != "").distinct()})
        title = f"{category} in Kenya | Volt254" if category else "Volt254 — computers, phones and more in Kenya"
        description = (
            f"Browse {category.lower()} on Volt254 in Kenya. Order on WhatsApp. Prices in KES."
            if category
            else "Order computers, phones, gadgets and e-books from Volt254 in Kenya. Prices in KES. Order on WhatsApp and the shop confirms delivery."
        )
        robots = NOINDEX if narrowed else INDEX
        canonical = f"{origin}/shop" + (f"?cat={quote(category)}" if category and not narrowed else "")
        cat_links = " ".join(
            f'<a href="{escape(origin, quote=True)}/shop?cat={quote(item)}">{escape(item)}</a>'
            for item in categories
        )
        items = "\n".join(
            f'<li><a href="{escape(origin + product_path(product.slug), quote=True)}">{escape(product.name)}</a> — {escape(product.category)}. {escape(price_line(product))}.</li>'
            for product in listed
        )
        faqs = "\n".join(
            f'<details {"open" if index == 0 else ""}><summary>{escape(question)}</summary><p class="faq-answer">{escape(answer)}</p></details>'
            for index, (question, answer) in enumerate(FAQS)
        )
        more = f"<p>Showing {len(listed)} of {total} products. The shop lists the rest.</p>" if total > len(listed) else ""
        body = f"""<main>
<h1>{escape(title)}</h1>
<p class="answer-lead">{escape(SHOP_INTRO)}</p>
<nav aria-label="Product categories">{cat_links}</nav>
<ul>{items}</ul>
{more}
<section>
<h2>Questions about Volt254</h2>
{faqs}
</section>
</main>"""
        return Response(
            document(origin, title, plain(description, 155), canonical, robots, graph_shop(origin, listed, categories), body),
            media_type="text/html",
        )

    # Anything else stays on the JavaScript app. 430 tells nginx to serve that shell.
    return Response(status_code=430)
