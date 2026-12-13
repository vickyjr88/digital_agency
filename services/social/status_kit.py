"""The daily WhatsApp Status kit.

WhatsApp has no Status API. The kit prepares a 9:16 picture and a caption.
A person shares them by hand. Nothing here posts to WhatsApp.
"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

from sqlalchemy.exc import IntegrityError

from database.affiliate_models import Product
from database.social_models import SocialPost
from services.social import http
from services.social.card import render
from services.social.catalogue import image_urls, live_products, price_label, product_url
from services.social.rules import as_utc, naive_utc
from services.social.store import settings

MAX_PICKS = 8


def _nairobi_day(now: datetime) -> str:
    from services.social.rules import NAIROBI
    return as_utc(now).astimezone(NAIROBI).date().isoformat()


def picks(products, day, count: int) -> list:
    # A card without a photo is no use, unless nothing on sale has one.
    with_photo = [product for product in products if image_urls(product)]
    ordered = sorted(with_photo or products, key=lambda product: product.id)
    if not ordered:
        return []
    count = max(1, min(int(count or 3), MAX_PICKS, len(ordered)))
    start = (_julian(day) * count) % len(ordered)
    return [ordered[(start + index) % len(ordered)] for index in range(count)]


def _julian(day: str) -> int:
    year, month, day_number = (int(part) for part in day.split("-"))
    return datetime(year, month, day_number, tzinfo=timezone.utc).toordinal()


def ensure_kit(db, now: datetime | None = None) -> list[SocialPost]:
    moment = now or datetime.now(timezone.utc)
    row = settings(db)
    day = _nairobi_day(moment)
    existing = (
        db.query(SocialPost)
        .filter(SocialPost.channel == "status", SocialPost.slot_key.like(f"{day}#%"))
        .order_by(SocialPost.slot_key)
        .all()
    )
    if existing:
        return existing
    chosen = picks(live_products(db), day, row.status_count or 3)
    created = []
    for index, product in enumerate(chosen, start=1):
        post = SocialPost(
            channel="status",
            slot_key=f"{day}#{index}",
            product_id=product.id,
            caption=caption(product, row),
            status="ready",
            scheduled_for=naive_utc(moment),
            triggered_by="status-kit",
            created_at=naive_utc(moment),
            updated_at=naive_utc(moment),
        )
        db.add(post)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        else:
            created.append(post)
    if created and len(created) == len(chosen):
        return created
    return (
        db.query(SocialPost)
        .filter(SocialPost.channel == "status", SocialPost.slot_key.like(f"{day}#%"))
        .order_by(SocialPost.slot_key)
        .all()
    )


def caption(product, row) -> str:
    url = product_url(row.origin, product.slug, "whatsapp", "status")
    lines = [product.name, price_label(product), "Reply to this status to order.", f"Order: {url}"]
    if row.whatsapp_number:
        lines.append(f"WhatsApp: {row.whatsapp_number}")
    return "\n".join(lines)


def short_text(product, row, limit: int = 270) -> str:
    url = product_url(row.origin, product.slug, "whatsapp", "status")
    head = f"{product.name}. {price_label(product)}.\n{url}"
    number = f"WhatsApp: {row.whatsapp_number}" if row.whatsapp_number else ""
    full = "\n".join(part for part in (head, number) if part)
    return full if len(full) <= limit else head


def share_targets(product, row) -> list[dict]:
    targets = []
    for channel, label in (
        ("whatsapp", "WhatsApp"),
        ("x", "X"),
        ("threads", "Threads"),
        ("facebook", "Facebook"),
        ("telegram", "Telegram"),
    ):
        text = short_text(product, row) if channel in {"x", "threads"} else caption(product, row)
        url = product_url(row.origin, product.slug, channel, "status")
        targets.append({
            "channel": channel,
            "label": label,
            "text": text,
            "url": url,
            "intent": intent_url(channel, text, url),
        })
    return targets


def intent_url(channel: str, text: str, url: str) -> str | None:
    if channel == "whatsapp":
        return "https://wa.me/?text=" + quote(text)
    if channel == "facebook":
        return "https://www.facebook.com/sharer/sharer.php?u=" + quote(url)
    if channel == "x":
        return "https://x.com/intent/post?text=" + quote(text)
    if channel == "threads":
        return "https://www.threads.com/intent/post?text=" + quote(text)
    if channel == "telegram":
        remainder = text.replace("\n" + url, "")
        return "https://t.me/share/url?url=" + quote(url) + "&text=" + quote(remainder)
    return None


def card_for(db, product_id: str) -> bytes:
    row = settings(db)
    product = db.get(Product, product_id)
    status_value = getattr(getattr(product, "status", None), "value", getattr(product, "status", None))
    if product is None or status_value != "active" or product.in_stock is False:
        raise LookupError("This product is no longer on sale.")
    photo = None
    urls = image_urls(product)
    if urls:
        photo = http.fetch_bytes(urls[0], limit=20_000_000)
    return render(row.wordmark, product.name, price_label(product), row.whatsapp_number, photo, product.category or "")


def view(db, post: SocialPost) -> dict:
    row = settings(db)
    product = db.get(Product, post.product_id) if post.product_id else None
    unavailable = product is None or getattr(product.status, "value", product.status) != "active" or product.in_stock is False
    return {
        "id": post.id,
        "slot_key": post.slot_key,
        "status": post.status,
        "product_id": post.product_id,
        "name": product.name if product else "",
        "unavailable": unavailable,
        "caption": caption(product, row) if product and not unavailable else (post.caption or ""),
        "shares": share_targets(product, row) if product and not unavailable else [],
    }


def mark_posted(db, post: SocialPost, now: datetime | None = None) -> SocialPost:
    if post.channel != "status":
        raise ValueError("That is not a status card.")
    post.status = "posted"
    post.posted_at = naive_utc(now or datetime.now(timezone.utc))
    db.commit()
    db.refresh(post)
    return post


def swap(db, post: SocialPost, now: datetime | None = None) -> SocialPost:
    if post.channel != "status" or post.status == "posted":
        raise ValueError("A card that was marked as posted stays as it is.")
    row = settings(db)
    moment = now or datetime.now(timezone.utc)
    day = _nairobi_day(moment)
    taken = {
        item.product_id
        for item in db.query(SocialPost).filter(SocialPost.channel == "status", SocialPost.slot_key.like(f"{day}#%")).all()
    }
    replacement = next((product for product in live_products(db) if product.id not in taken and image_urls(product)), None)
    if replacement is None:
        raise LookupError("Every live product is already in today's kit.")
    post.product_id = replacement.id
    post.caption = caption(replacement, row)
    db.commit()
    db.refresh(post)
    return post
