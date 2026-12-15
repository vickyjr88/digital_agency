"""Product feeds for catalog ads on Meta, TikTok and X.

One list of products, three CSV files. A platform reads its file on a schedule and then
fetches the pictures, which we serve ourselves so the addresses never expire and every
picture is a square JPEG the platforms accept.

Each store also has its own three files, so one store's goods can run on Meta and another's
on X. A store feed holds every product of that store that can be advertised, the copied-in
shops' too (they stay out of the shop-wide feeds). The same rules leave the same goods out.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from decimal import Decimal
from urllib.parse import quote, urlencode, urlsplit

from PIL import Image, ImageOps
from sqlalchemy.orm import joinedload

from database import store_slugs
from database.affiliate_models import BrandProfile, Product
from services.social.catalogue import DEFAULT_ORIGIN, image_urls, own_goods

PLATFORMS = {
    "meta": {"label": "Meta (Facebook and Instagram)", "id": "id", "source": "facebook"},
    "tiktok": {"label": "TikTok", "id": "sku_id", "source": "tiktok"},
    "x": {"label": "X", "id": "id", "source": "x"},
}
COLUMNS = (
    "id", "title", "description", "availability", "condition", "price", "sale_price",
    "link", "image_link", "additional_image_link", "brand", "product_type",
)
# The strictest of the three: X takes 150 characters of title and 5,000 of description.
TITLE_LIMIT = 150
DESCRIPTION_LIMIT = 5000
MAX_PICTURES = 5
PICTURE_SIDE = 1080  # All three ask for at least 500 x 500.

# Designer names on goods in this catalogue sell far below what the real thing costs. All three
# platforms ban counterfeit ads and can close the ad account, so these stay out of the feeds.
# Take a name off this list only for stock the shop can show is genuine.
HELD_BRANDS = re.compile(
    r"\b(adidas|air force|air max|balenciaga|bape|converse|dior|gucci|jordan|lacoste|louis vuitton|"
    r"naked wolfe|new balance|nike|puma|stan smith|timberland|tommy hilfiger|yeezy)\b",
    re.I,
)
# The maker is only claimed when the product's name starts with it, so an accessory "for Dell"
# is not listed as a Dell.
MAKERS = {
    name.lower(): name for name in (
        "Acer", "Alfa", "Apple", "ASUS", "Brother", "Canon", "Cisco", "D-Link", "Dahua", "Dell",
        "Epson", "Fanvil", "Grandstream", "Havit", "Hikvision", "HP", "Huawei", "Infinix", "JBL",
        "Kingston", "Kyocera", "LB-Link", "Lenovo", "Logitech", "Mercury", "MikroTik", "Modio",
        "Oraimo", "Samsung", "SanDisk", "Seagate", "Sony", "Tecno", "Tenda", "Toshiba", "TP-Link",
        "Transcend", "Ubiquiti", "Xiaomi", "Yeastar",
    )
}
MAKERS.update({"ipad": "Apple", "iphone": "Apple", "macbook": "Apple"})
SECOND_HAND = re.compile(r"refurb|\bex[\s-]?(uk|us|usa)\b|pre[\s-]?owned|second[\s-]?hand", re.I)

REASONS = {
    "digital": "Digital product",
    "no_price": "Price on request",
    "brand": "Designer brand held back",
    "no_photo": "No photo the server can use",
}


def _live(db):
    return (
        db.query(Product)
        .options(joinedload(Product.brand_profile).joinedload(BrandProfile.brand))
        .filter(Product.status == "active", Product.slug.isnot(None), Product.slug != "")
        .order_by(Product.id)
    )


def all_products(db):
    """What the shop-wide feeds list: Volt254's own goods."""
    return _live(db).filter(own_goods()).all()


def store_products(db, profile):
    """What one store's feeds list: all of that store's live goods."""
    return _live(db).filter(Product.brand_profile_id == profile.id).all()


def find_store(db, value: str):
    """The live store an address names, by slug or by id, or None."""
    query = (
        db.query(BrandProfile)
        .options(joinedload(BrandProfile.brand))
        .filter(BrandProfile.is_active.is_(True))
    )
    return store_slugs.find(query, BrandProfile, value).first()


def store_campaign(profile) -> str:
    return f"catalog-{store_slugs.key(profile)}"


def store_feed_url(origin: str, profile, platform: str) -> str:
    return f"{origin}/feeds/store/{quote(store_slugs.key(profile), safe='')}/{platform}.csv"


def left_out(product) -> str | None:
    """Why a live product is not advertised, or None when it is."""
    if product.is_digital:
        return "digital"
    if product.call_to_order or product.price is None or Decimal(product.price) <= 0:
        return "no_price"
    if HELD_BRANDS.search(product.name or ""):
        return "brand"
    if not image_urls(product):
        return "no_photo"
    return None


def _clip(text: str, limit: int) -> str:
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[: limit - 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit // 2 else cut).rstrip(".,;:- ") + "…"


def brand_for(product) -> str:
    words = (product.name or "").split()
    maker = MAKERS.get(words[0].strip(",.:()").lower()) if words else None
    if maker:
        return maker
    profile = product.brand_profile
    return profile.brand.name if profile and profile.brand else "Volt254"


def condition_for(product) -> str:
    text = f"{product.name or ''} {product.description or ''}"
    return "refurbished" if SECOND_HAND.search(text) else "new"


def _money(value) -> str:
    return f"{Decimal(value):.2f} KES"


def picture_version(source: str) -> str:
    """Changes when the photo changes, and not when a temporary link is signed again."""
    parts = urlsplit(source)
    return hashlib.sha1(f"{parts.netloc}{parts.path}".encode("utf-8")).hexdigest()[:10]


def picture_link(origin: str, product_id: str, index: int, source: str) -> str:
    return f"{origin}/feeds/img/{quote(product_id, safe='')}/{index}-{picture_version(source)}.jpg"


def row_for(product, platform: str, origin: str = DEFAULT_ORIGIN, campaign: str = "catalog") -> dict:
    spec = PLATFORMS[platform]
    was, now = product.compare_at_price, product.price
    reduced = was is not None and Decimal(was) > Decimal(now)
    query = urlencode({"utm_source": spec["source"], "utm_medium": "paid_social", "utm_campaign": campaign})
    pictures = [
        picture_link(origin, product.id, index, source)
        for index, source in enumerate(image_urls(product)[:MAX_PICTURES])
    ]
    title = _clip(product.name, TITLE_LIMIT)
    return {
        spec["id"]: product.id,
        "title": title,
        "description": _clip(product.description, DESCRIPTION_LIMIT) or title,
        "availability": "out of stock" if product.in_stock is False else "in stock",
        "condition": condition_for(product),
        "price": _money(was if reduced else now),
        "sale_price": _money(now) if reduced else "",
        "link": f"{origin}/shop/p/{quote(product.slug, safe='')}?{query}",
        "image_link": pictures[0],
        "additional_image_link": ",".join(pictures[1:]),
        "brand": _clip(brand_for(product), 100),
        "product_type": _clip(product.category, 200),
    }


def _csv(products, platform: str, origin: str, campaign: str) -> str:
    id_column = PLATFORMS[platform]["id"]
    columns = [id_column if name == "id" else name for name in COLUMNS]
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns)
    writer.writeheader()
    for product in products:
        if left_out(product) is None:
            writer.writerow(row_for(product, platform, origin, campaign))
    return out.getvalue()


def feed_csv(db, platform: str, origin: str = DEFAULT_ORIGIN) -> str:
    return _csv(all_products(db), platform, origin, "catalog")


def store_feed_csv(db, profile, platform: str, origin: str = DEFAULT_ORIGIN) -> str:
    return _csv(store_products(db, profile), platform, origin, store_campaign(profile))


def store_summaries(db, origin: str = DEFAULT_ORIGIN) -> list:
    """Each live store that has live goods, with how many are in its feeds and the feed addresses."""
    profiles = (
        db.query(BrandProfile)
        .options(joinedload(BrandProfile.brand))
        .filter(BrandProfile.is_active.is_(True))
        .all()
    )
    counts: dict = {}
    for product in _live(db).all():
        total, listed, brand = counts.get(product.brand_profile_id, (0, 0, 0))
        reason = left_out(product)
        counts[product.brand_profile_id] = (total + 1, listed + (reason is None), brand + (reason == "brand"))
    stores = []
    for profile in profiles:
        total, listed, brand = counts.get(profile.id, (0, 0, 0))
        if not total:
            continue
        stores.append({
            "key": store_slugs.key(profile),
            "name": profile.brand.name if profile.brand else store_slugs.key(profile),
            "total": total,
            "listed": listed,
            "held_brand": brand,
            "feeds": [
                {"platform": key, "label": spec["label"], "url": store_feed_url(origin, profile, key)}
                for key, spec in PLATFORMS.items()
            ],
        })
    return sorted(stores, key=lambda store: (-store["listed"], store["name"].lower()))


def summary(db, origin: str = DEFAULT_ORIGIN) -> dict:
    products = all_products(db)
    held: dict[str, list[str]] = {reason: [] for reason in REASONS}
    listed = refurbished = 0
    for product in products:
        reason = left_out(product)
        if reason:
            held[reason].append(product.name)
            continue
        listed += 1
        refurbished += condition_for(product) == "refurbished"
    return {
        "feeds": [
            {"platform": key, "label": spec["label"], "url": f"{origin}/feeds/{key}.csv"}
            for key, spec in PLATFORMS.items()
        ],
        "total": len(products),
        "listed": listed,
        "refurbished": refurbished,
        "left_out": [
            {"reason": reason, "label": label, "count": len(held[reason]), "names": sorted(held[reason])[:50]}
            for reason, label in REASONS.items() if held[reason]
        ],
        "stores": store_summaries(db, origin),
    }


def square_jpeg(data: bytes) -> bytes:
    """The whole photo on a white square, as a JPEG."""
    opened = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGBA")
    fitted = ImageOps.contain(opened, (PICTURE_SIDE, PICTURE_SIDE), method=Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (PICTURE_SIDE, PICTURE_SIDE), (255, 255, 255))
    canvas.paste(fitted, ((PICTURE_SIDE - fitted.width) // 2, (PICTURE_SIDE - fitted.height) // 2), fitted)
    out = io.BytesIO()
    canvas.save(out, format="JPEG", quality=85, optimize=True)
    return out.getvalue()
