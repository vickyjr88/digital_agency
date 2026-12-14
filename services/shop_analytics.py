"""What is happening in the shop: what shoppers do, what gets ordered, and what needs fixing.

Shopper actions come from `shop_events`, which the website fills. Everything else
is read from the orders and catalogue as they are.
"""

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import case, func, or_
from sqlalchemy.orm import joinedload

from database.affiliate_models import (
    AffiliateClick, AffiliateLink, BrandProfile, Order, Product, ShopEvent,
)
from database.marketplace_models import Bid, Campaign
from database.models import Content, Transaction, User
from database.social_models import SocialPost

NAIROBI = timedelta(hours=3)
COMPLETED = ("fulfilled", "shipped", "delivered")
KINDS = ("view", "whatsapp", "cart", "search", "wishlist", "share")
BUTTONS = ("order", "inquire", "ask", "store", "send_order", "chat")
SHARED_TO = ("device", "whatsapp", "facebook", "x", "telegram", "copy")


def today() -> date:
    return (datetime.utcnow() + NAIROBI).date()


def clean_term(text: str) -> str:
    """A search as it is kept: lower case, short, and with no emails or phone numbers."""
    term = re.sub(r"\S+@\S+", " ", (text or "").lower())
    term = re.sub(r"\+?\d[\d\s-]{6,}\d", " ", term)
    return " ".join(term.split())[:80]


def record(db, kind, product_id=None, brand_profile_id=None, detail=None, results=None) -> bool:
    """Keep one shopper action. Actions about things that do not exist are dropped."""
    product = None
    if product_id:
        product = db.query(Product.id, Product.brand_profile_id).filter(Product.id == product_id).first()
        if not product:
            return False
        brand_profile_id = product.brand_profile_id
    elif brand_profile_id and not db.query(BrandProfile.id).filter(BrandProfile.id == brand_profile_id).first():
        return False

    if kind in ("view", "cart", "wishlist", "share") and not product:
        return False
    if kind == "whatsapp":
        detail = detail if detail in BUTTONS else "chat"
    elif kind == "share":
        detail = detail if detail in SHARED_TO else "device"
    elif kind == "search":
        detail = clean_term(detail)
        if len(detail) < 2:
            return False
    else:
        detail = None

    db.add(ShopEvent(
        day=today(), kind=kind, product_id=product.id if product else None,
        brand_profile_id=brand_profile_id, detail=detail,
        results=results if kind == "search" else None,
    ))
    db.commit()
    return True


def _value(status) -> str:
    return str(getattr(status, "value", status) or "")


def _number(value) -> float:
    return float(value or Decimal("0"))


def _shoppers(db, start, previous_start, days):
    rows = (
        db.query(ShopEvent.day, ShopEvent.kind, func.count(ShopEvent.id))
        .filter(ShopEvent.day >= previous_start)
        .group_by(ShopEvent.day, ShopEvent.kind)
        .all()
    )
    totals, previous = Counter(), Counter()
    daily = {start + timedelta(days=n): Counter() for n in range(days)}
    for day, kind, count in rows:
        if day >= start:
            totals[kind] += count
            daily.setdefault(day, Counter())[kind] += count
        else:
            previous[kind] += count
    buttons = dict(
        db.query(ShopEvent.detail, func.count(ShopEvent.id))
        .filter(ShopEvent.day >= start, ShopEvent.kind == "whatsapp")
        .group_by(ShopEvent.detail)
        .all()
    )
    return (
        {k: totals[k] for k in KINDS},
        {k: previous[k] for k in KINDS},
        daily,
        buttons,
    )


def _searches(db, start):
    rows = (
        db.query(ShopEvent.detail, func.count(ShopEvent.id), func.max(ShopEvent.results))
        .filter(ShopEvent.day >= start, ShopEvent.kind == "search")
        .group_by(ShopEvent.detail)
        .order_by(func.count(ShopEvent.id).desc(), ShopEvent.detail)
        .all()
    )
    terms = [{"term": term, "count": count, "results": results} for term, count, results in rows]
    return {
        "top": terms[:10],
        "empty": [t for t in terms if t["results"] == 0][:10],
    }


def _orders(db, start, previous_start, money):
    since = datetime.combine(previous_start, datetime.min.time()) - NAIROBI
    rows = db.query(
        Order.id, Order.order_group, Order.channel, Order.status, Order.total_amount,
        Order.created_at, Order.payment_reference, Order.product_id, Order.brand_profile_id, Order.quantity,
    ).filter(Order.created_at >= since).all()

    # One cart is one order, however many items are in it.
    now_keys, before_keys, completed_keys = set(), set(), set()
    channels, statuses = defaultdict(set), defaultdict(set)
    value = previous_value = 0.0
    daily = defaultdict(set)
    products, stores = Counter(), defaultdict(lambda: {"orders": set(), "sales": 0.0})
    for row in rows:
        key = row.order_group or row.id
        day = (row.created_at + NAIROBI).date()
        status = _value(row.status)
        done = status in COMPLETED
        if day < start:
            before_keys.add(key)
            if done:
                previous_value += _number(row.total_amount)
            continue
        channel = "whatsapp" if row.channel == "whatsapp" else "online" if row.payment_reference else "form"
        now_keys.add(key)
        channels[channel].add(key)
        statuses[status].add(key)
        daily[day].add(key)
        stores[row.brand_profile_id]["orders"].add(key)
        if status != "cancelled":
            products[row.product_id] += row.quantity or 0
        if done:
            completed_keys.add(key)
            value += _number(row.total_amount)
            stores[row.brand_profile_id]["sales"] += _number(row.total_amount)

    open_orders = db.query(
        Order.id, Order.order_group, Order.total_amount, Order.created_at, Order.channel,
    ).filter(Order.status == "pending").all()
    a_day_ago = datetime.utcnow() - timedelta(days=1)
    waiting = {r.order_group or r.id for r in open_orders if r.created_at and r.created_at < a_day_ago}
    unpriced = {r.order_group or r.id for r in open_orders if r.channel == "whatsapp" and not r.total_amount}

    ids = [pid for pid, _ in products.most_common(8)]
    names = dict(db.query(Product.id, Product.name).filter(Product.id.in_(ids))) if ids else {}
    summary = {
        "total": len(now_keys),
        "previous": len(before_keys),
        "completed": len(completed_keys),
        "by_channel": {c: len(channels[c]) for c in ("whatsapp", "online", "form")},
        "by_status": {s: len(keys) for s, keys in statuses.items()},
        "waiting": len(waiting),
        "awaiting_price": len(unpriced),
        "top": [{"name": names.get(pid, "Removed product"), "quantity": products[pid]} for pid in ids],
    }
    if money:
        summary["completed_value"] = value
        summary["previous_completed_value"] = previous_value
    return summary, daily, stores


def _catalogue(db, start):
    """Each store's products with their gaps, and what shoppers did there."""
    blank_photo = or_(Product.thumbnail.is_(None), Product.thumbnail == "")
    no_price = or_(Product.call_to_order.is_(True), Product.price.is_(None))

    def count_of(condition):
        return func.sum(case((condition, 1), else_=0))

    rows = (
        db.query(
            Product.brand_profile_id, func.count(Product.id), count_of(no_price),
            count_of(Product.in_stock.is_(False)), count_of(blank_photo), func.max(Product.updated_at),
        )
        .filter(Product.status == "active")
        .group_by(Product.brand_profile_id)
        .all()
    )
    stores = {
        row[0]: {
            "products": row[1], "price_on_request": int(row[2] or 0), "out_of_stock": int(row[3] or 0),
            "no_photo": int(row[4] or 0), "last_change": row[5],
        }
        for row in rows
    }
    sources = [
        {"source": source, "products": count, "last_change": changed}
        for source, count, changed in (
            db.query(Product.external_source, func.count(Product.id), func.max(Product.updated_at))
            .filter(Product.status == "active", Product.external_source.isnot(None), Product.external_source != "")
            .group_by(Product.external_source)
            .order_by(func.count(Product.id).desc())
        )
    ]
    seen = (
        db.query(ShopEvent.brand_profile_id, ShopEvent.kind, func.count(ShopEvent.id))
        .filter(ShopEvent.day >= start, ShopEvent.brand_profile_id.isnot(None))
        .group_by(ShopEvent.brand_profile_id, ShopEvent.kind)
        .all()
    )
    activity = defaultdict(Counter)
    for store, kind, count in seen:
        activity[store][kind] = count
    return stores, sources, activity


def _interest(db, start):
    """The products shoppers looked at and asked about, and the same by category."""
    rows = (
        db.query(ShopEvent.product_id, ShopEvent.kind, func.count(ShopEvent.id))
        .filter(ShopEvent.day >= start, ShopEvent.product_id.isnot(None))
        .group_by(ShopEvent.product_id, ShopEvent.kind)
        .all()
    )
    seen = defaultdict(Counter)
    for product_id, kind, count in rows:
        seen[product_id][kind] += count
    products = {}
    ids = list(seen)
    for chunk in range(0, len(ids), 500):
        for p in (
            db.query(Product)
            .options(joinedload(Product.brand_profile).joinedload(BrandProfile.brand))
            .filter(Product.id.in_(ids[chunk:chunk + 500]))
        ):
            products[p.id] = p

    def line(product_id):
        p, counts = products[product_id], seen[product_id]
        profile = p.brand_profile
        return {
            "id": p.id, "name": p.name, "slug": p.slug,
            "store": profile.brand.name if profile and profile.brand else None,
            "views": counts["view"], "whatsapp": counts["whatsapp"], "cart": counts["cart"],
            "saved": counts["wishlist"], "shared": counts["share"],
        }

    ranked = sorted(
        (i for i in seen if i in products),
        key=lambda i: (-seen[i]["whatsapp"], -seen[i]["view"], -seen[i]["cart"], products[i].name),
    )
    by_category = defaultdict(Counter)
    for product_id, counts in seen.items():
        if product_id in products:
            by_category[products[product_id].category or ""].update(counts)
    top = [line(i) for i in ranked[:10]]
    ignored = [
        line(i) for i in sorted(ranked, key=lambda i: (-seen[i]["view"], products[i].name))
        if seen[i]["view"] >= 3 and not seen[i]["whatsapp"] and not seen[i]["cart"]
    ][:5]
    return top, ignored, by_category


def _platform(db, start, money):
    since = datetime.combine(start, datetime.min.time()) - NAIROBI
    by_type = {
        _value(kind): count
        for kind, count in db.query(User.user_type, func.count(User.id)).group_by(User.user_type)
    }
    result = {
        "users": sum(by_type.values()),
        "users_by_type": by_type,
        "new_users": db.query(User).filter(User.created_at >= since).count(),
        "affiliate_links": db.query(AffiliateLink).count(),
        "affiliate_clicks": db.query(AffiliateClick).filter(AffiliateClick.clicked_at >= since).count(),
        "content_generated": db.query(Content).filter(Content.generated_at >= since).count(),
        "campaigns": db.query(Campaign).count(),
        "bids": db.query(Bid).count(),
        "social_posts": dict(db.query(SocialPost.status, func.count(SocialPost.id)).group_by(SocialPost.status)),
    }
    if money:
        payments = {
            _value(status): {"count": count, "value": _number(total)}
            for status, count, total in db.query(
                Transaction.status, func.count(Transaction.id), func.sum(Transaction.amount)
            ).filter(Transaction.created_at >= since).group_by(Transaction.status)
        }
        nothing = {"count": 0, "value": 0.0}
        result["subscriptions"] = {
            "paid": payments.get("success", nothing),
            "not_completed": payments.get("pending", nothing),
        }
    return result


def report(db, days: int, money: bool) -> dict:
    end = today()
    start = end - timedelta(days=days - 1)
    previous_start = start - timedelta(days=days)

    totals, previous, daily_events, buttons = _shoppers(db, start, previous_start, days)
    orders, daily_orders, order_stores = _orders(db, start, previous_start, money)
    store_stats, sources, activity = _catalogue(db, start)
    top, ignored, by_category = _interest(db, start)

    stores = []
    profiles = db.query(BrandProfile).options(joinedload(BrandProfile.brand)).all()
    for profile in profiles:
        stats = store_stats.get(profile.id)
        sold = order_stores.get(profile.id)
        if not stats and not sold and profile.id not in activity:
            continue
        line = {
            "id": profile.id,
            "name": profile.brand.name if profile.brand else "Unnamed store",
            **(stats or {"products": 0, "price_on_request": 0, "out_of_stock": 0, "no_photo": 0, "last_change": None}),
            "views": activity[profile.id]["view"],
            "whatsapp": activity[profile.id]["whatsapp"],
            "orders": len(sold["orders"]) if sold else 0,
        }
        if money:
            line["sales"] = sold["sales"] if sold else 0.0
        stores.append(line)
    stores.sort(key=lambda s: -s["products"])

    categories = [
        {
            "name": name or "No category", "products": count,
            "views": by_category[name or ""]["view"], "whatsapp": by_category[name or ""]["whatsapp"],
        }
        for name, count in db.query(Product.category, func.count(Product.id))
        .filter(Product.status == "active").group_by(Product.category)
        .order_by(func.count(Product.id).desc())
    ]

    first = db.query(func.min(ShopEvent.day)).scalar()
    return {
        "range": {"days": days, "from": start, "to": end},
        "counting_since": first,
        "money": money,
        "shoppers": {
            "totals": totals,
            "previous": previous,
            # Comparing with a period before counting began would show growth that is not there.
            "comparable": bool(first and first <= previous_start),
            "whatsapp_by_button": buttons,
        },
        "daily": [
            {
                "date": day,
                "views": daily_events[day]["view"],
                "whatsapp": daily_events[day]["whatsapp"],
                "orders": len(daily_orders.get(day, ())),
            }
            for day in (start + timedelta(days=n) for n in range(days))
        ],
        "top_products": top,
        "viewed_not_asked": ignored,
        "searches": _searches(db, start),
        "orders": orders,
        "stores": stores,
        "categories": categories,
        "sources": sources,
        "platform": _platform(db, start, money),
    }


def overview(db, orders: bool) -> dict:
    """The admin's front page. Buyers' names are included only for those who may see orders."""
    week = datetime.utcnow() - timedelta(days=7)
    waiting, this_week, needs_price, latest = set(), set(), 0, {}
    rows = (
        db.query(Order)
        .options(joinedload(Order.brand_profile).joinedload(BrandProfile.brand))
        .order_by(Order.created_at.desc(), Order.order_number)
        .all()
    )
    for order in rows:
        status = str(getattr(order.status, "value", order.status))
        reference = order.order_group or order.order_number
        if order.created_at and order.created_at >= week:
            this_week.add(reference)
        if status in ("pending", "contacted", "in_progress"):
            waiting.add((reference, order.brand_profile_id))
            needs_price += 0 if order.total_amount else 1
        key = (reference, order.brand_profile_id)
        if key in latest:
            latest[key]["items"] += 1
            latest[key]["total"] += float(order.total_amount or 0)
        elif len(latest) < 8:
            profile = order.brand_profile
            latest[key] = {
                "reference": reference, "created_at": order.created_at.isoformat() + "Z" if order.created_at else None,
                "customer": order.customer_name,
                "store": profile.brand.name if profile and profile.brand else None,
                "status": status, "items": 1, "total": float(order.total_amount or 0),
            }

    live = db.query(Product).filter(Product.status == "active")
    stocked = {shop for (shop,) in db.query(Product.brand_profile_id).filter(Product.status == "active").distinct()}
    shops = db.query(BrandProfile).options(joinedload(BrandProfile.brand)).filter(BrandProfile.is_active.is_(True)).all()
    return {
        "orders_waiting": len(waiting),
        "items_without_price": needs_price,
        "orders_this_week": len(this_week),
        "products_live": live.count(),
        "products_without_price": live.filter(or_(Product.price.is_(None), Product.price == 0)).count(),
        "shops": len(shops),
        "empty_shops": [{"id": s.id, "name": s.brand.name if s.brand else "Shop"} for s in shops if s.id not in stocked],
        "new_accounts_this_week": db.query(func.count(User.id)).filter(User.created_at >= week).scalar() or 0,
        "latest_orders": list(latest.values()) if orders else [],
    }
