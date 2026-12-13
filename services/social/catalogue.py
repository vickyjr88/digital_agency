"""Which Volt254 products can be posted, and the words each caption is built from."""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

from sqlalchemy import or_

from database.affiliate_models import Product
from services.social.rules import Candidate, Offer

# Same number and origin as the shop. An admin can change the saved copy.
DEFAULT_PHONE = "+254727206415"
DEFAULT_ORIGIN = "https://volt254.co.ke"

# Photos the Status kit and the poster cannot use. The supplier's image host answers this
# server with 403: take it off the list once they allow it, or once the photos are copied to
# our storage. AVIF is refused by Facebook, Instagram and Threads.
REFUSING_HOSTS = frozenset({"cdn.kypecomputers.com"})
UNUSABLE_TYPES = (".avif",)

# Other shops' catalogues, copied in so each has a store here. Their goods carry designer names we
# cannot vouch for and their orders go to their own numbers, so Volt254 does not advertise them.
OTHER_SHOPS = ("dripemporium", "dripwatches", "nairobigents")


def own_goods():
    return or_(Product.external_source.is_(None), Product.external_source.notin_(OTHER_SHOPS))


def live_products(db):
    return (
        db.query(Product)
        .filter(Product.status == "active", Product.in_stock.isnot(False), own_goods())
        .order_by(Product.id)
        .all()
    )


def image_urls(product) -> list[str]:
    raw = []
    if product.thumbnail:
        raw.append(product.thumbnail)
    images = product.images if isinstance(product.images, list) else []
    raw.extend(images)
    found = []
    for item in raw:
        url = _https(item)
        if url and url not in found:
            found.append(url)
    return found


def _https(value) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    # Some products store a whole temporary link to our own storage, which expires. Signing it
    # again gives a fresh one; addresses on other hosts come back unchanged.
    try:
        from core.minio_service import sign_url
        signed = sign_url(value)
    except Exception:
        signed = value
    if not isinstance(signed, str) or not signed.startswith("https://"):
        return None
    parts = urlsplit(signed)
    host = (parts.hostname or "").lower()
    if host in {"localhost", "127.0.0.1"} or host.endswith(".local") or host in REFUSING_HOSTS:
        return None
    if parts.path.lower().endswith(UNUSABLE_TYPES):
        return None
    return signed


def price_label(product) -> str:
    if product.price is None or product.call_to_order:
        return "Price on request"
    amount = int(Decimal(product.price))
    return "KES " + f"{amount:,}"


def product_url(origin: str, slug: str, source: str, campaign: str) -> str:
    query = urlencode({"utm_source": source, "utm_medium": "social", "utm_campaign": campaign})
    root = (origin or DEFAULT_ORIGIN).rstrip("/")
    return f"{root}/shop/p/{slug}?{query}"


def whatsapp_link(number: str) -> str:
    digits = re.sub(r"\D", "", number or "")
    return f"https://wa.me/{digits}" if digits else ""


def offer_for(product) -> Offer:
    return Offer(name=product.name, category=product.category or "", price_label=price_label(product))


def candidate_for(product, now: datetime | None = None) -> Candidate:
    created = product.created_at
    return Candidate(
        id=product.id,
        category=product.category or "",
        photo_count=len(image_urls(product)),
        created_at=created if isinstance(created, datetime) else None,
    )


def postable(db):
    """Active, in stock, and at least one https photo Meta can fetch."""
    return [product for product in live_products(db) if image_urls(product)]


