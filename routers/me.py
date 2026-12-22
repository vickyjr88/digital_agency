"""The signed-in person's own things: what they have set up, and what they have bought."""

from datetime import timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from auth.dependencies import get_current_user
from core.minio_service import sign_url
from auth.utils import verify_password
from database.affiliate_models import BrandProfile, Order, Product, SavedProduct
from database.config import get_db
from database.marketplace_models import Campaign, InfluencerProfile, Notification, Wallet
from database.models import Brand, Transaction, Usage, User, UserRole
from services import mailer
from services import whatsapp_orders as rules

router = APIRouter(prefix="/api/me", tags=["My account"])

OPEN = ("pending", "contacted", "in_progress")


def _value(status) -> str:
    return str(getattr(status, "value", status) or "")


def _mine(user: User):
    """Orders placed while signed in, or with this account's confirmed email address."""
    theirs = Order.customer_user_id == user.id
    email = (user.email or "").strip()
    if not email or not user.email_verified_at:
        return theirs
    return or_(theirs, func.lower(Order.customer_email) == email.lower())


def utc(moment):
    """Times are stored in UTC without saying so; browsers need to be told."""
    return moment.replace(tzinfo=timezone.utc) if moment and not moment.tzinfo else moment


def _phone(number: str) -> str:
    """The last nine digits, so 0712…, 254712… and +254 712… are the same phone."""
    return "".join(c for c in (number or "") if c.isdigit())[-9:]


@router.get("")
def summary(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """What this person has set up, so the screens can show the right things."""
    user = db.get(User, user.id)
    brands = db.query(Brand).filter(Brand.user_id == user.id).order_by(Brand.created_at).all()
    profiles = {p.brand_id: p for p in db.query(BrandProfile).filter(BrandProfile.user_id == user.id)}
    ids = [p.id for p in profiles.values()]
    products, waiting = {}, {}
    if ids:
        products = dict(db.query(Product.brand_profile_id, func.count(Product.id))
                        .filter(Product.brand_profile_id.in_(ids)).group_by(Product.brand_profile_id).all())
        for order in db.query(Order.brand_profile_id, Order.order_group, Order.id, Order.status).filter(
                Order.brand_profile_id.in_(ids)):
            if _value(order.status) in OPEN:
                waiting.setdefault(order.brand_profile_id, set()).add(order.order_group or order.id)

    creator = db.query(InfluencerProfile.id).filter(InfluencerProfile.user_id == user.id).scalar()
    bought = {(o.order_group or o.id) for o in db.query(Order.order_group, Order.id).filter(_mine(user))}
    shops = [{
        "id": profiles[b.id].id, "slug": profiles[b.id].slug or profiles[b.id].id, "brand_id": b.id, "name": b.name,
        "products": products.get(profiles[b.id].id, 0),
        "open_orders": len(waiting.get(profiles[b.id].id, ())),
        "whatsapp_number": profiles[b.id].whatsapp_number,
    } for b in brands if b.id in profiles]

    return {
        "shops": shops,
        "brands": [{"id": b.id, "name": b.name, "industry": b.industry, "description": b.description,
                    "has_shop": b.id in profiles} for b in brands],
        "creator": {"id": creator} if creator else None,
        "orders": len(bought),
        "email": {"address": user.email, "verified": bool(user.email_verified_at), "can_send": mailer.ready(db)},
        "details": {"phone": user.phone, "delivery_area": user.delivery_area, "onboarded": bool(user.onboarded_at)},
    }


class Details(BaseModel):
    phone: Optional[str] = Field(None, max_length=20)
    delivery_area: Optional[str] = Field(None, max_length=200)
    onboarded: Optional[bool] = None


@router.put("/details")
def save_details(data: Details, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """What checkout should fill in, and whether the welcome steps are done."""
    row = db.get(User, user.id)
    if data.phone is not None:
        row.phone = data.phone.strip() or None
    if data.delivery_area is not None:
        row.delivery_area = data.delivery_area.strip() or None
    if data.onboarded and not row.onboarded_at:
        row.onboarded_at = func.now()
    db.commit()
    return {"status": "saved"}


@router.get("/orders")
def my_orders(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """What this person bought, newest first. One entry per cart and store."""
    user = db.get(User, user.id)
    rows = (
        db.query(Order)
        .options(joinedload(Order.product), joinedload(Order.brand_profile).joinedload(BrandProfile.brand))
        .filter(_mine(user))
        .order_by(Order.created_at.desc(), Order.order_number)
        .limit(300)
        .all()
    )
    groups = {}
    for order in rows:
        reference = order.order_group or order.order_number
        profile, product = order.brand_profile, order.product
        entry = groups.get((reference, order.brand_profile_id))
        if not entry:
            name = profile.brand.name if profile and profile.brand else "the store"
            digits = rules.wa_digits(profile.whatsapp_number) if profile else ""
            entry = groups[(reference, order.brand_profile_id)] = {
                "reference": reference, "created_at": utc(order.created_at),
                "store": {"id": order.brand_profile_id, "name": name, "whatsapp": digits or None},
                "items": [], "total": 0.0, "to_be_confirmed": False, "currency": order.currency or "KES",
            }
        picture = (product.thumbnail or next(iter(product.images or []), None)) if product else None
        total = float(order.total_amount or 0)
        entry["items"].append({
            "id": order.id, "name": product.name if product else "Product",
            "slug": product.slug if product else None, "thumbnail": sign_url(picture) if picture else None,
            "quantity": order.quantity, "total": total or None, "status": _value(order.status),
            "digital": bool(product and product.is_digital),
        })
        entry["total"] += total
        entry["to_be_confirmed"] = entry["to_be_confirmed"] or not total

    for entry in groups.values():
        states = {i["status"] for i in entry["items"]}
        live = states - {"cancelled"}
        # The least advanced item speaks for the order.
        entry["status"] = next((s for s in OPEN if s in live), next(iter(live), "cancelled"))
    return list(groups.values())


class Claim(BaseModel):
    reference: str = Field(..., max_length=30)
    phone: str = Field(..., max_length=20)


class Claims(BaseModel):
    orders: List[Claim] = Field(..., max_length=30)


@router.post("/orders/claim")
def claim_orders(data: Claims, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Attach orders sent before signing in. The phone number must match the one on the order."""
    claimed = 0
    for claim in data.orders:
        wanted = _phone(claim.phone)
        if len(wanted) < 9:
            continue
        found = db.query(Order).filter(Order.order_group == claim.reference, Order.customer_user_id.is_(None)).all()
        for order in found:
            if _phone(order.customer_phone) == wanted:
                order.customer_user_id = user.id
                claimed += 1
    db.commit()
    return {"claimed": claimed}


class Closing(BaseModel):
    password: str = Field(..., max_length=200)


def _closes_by_itself(db: Session, user: User) -> bool:
    """Shopper accounts close here. Accounts that run a shop, a creator profile or money go through the team."""
    if _value(user.role) not in ("", UserRole.USER.value):
        return False
    if db.query(Brand.id).filter(Brand.user_id == user.id).first():
        return False
    if db.query(BrandProfile.id).filter(BrandProfile.user_id == user.id).first():
        return False
    if db.query(InfluencerProfile.id).filter(InfluencerProfile.user_id == user.id).first():
        return False
    if db.query(Campaign.id).filter(Campaign.brand_id == user.id).first():
        return False
    wallet = db.query(Wallet).filter(Wallet.user_id == user.id).first()
    if wallet and ((wallet.balance or 0) or (wallet.hold_balance or 0)):
        return False
    if db.query(Transaction.id).filter(Transaction.user_id == user.id, Transaction.status == "success").first():
        return False
    return True


@router.delete("")
def close_account(data: Closing, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Deletes this account, its saved products and its details, and takes its name and contact
    details off its orders. The items, prices, store and date of each order stay for the store's records."""
    user = db.get(User, user.id)
    if not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=403, detail="That password isn't right.")
    if not _closes_by_itself(db, user):
        raise HTTPException(status_code=409, detail=(
            "This account runs a shop, a creator profile or payments, so the Volt254 team closes it for you. "
            "Email info@vitaldigitalmedia.net from this account's email address."))
    for order in db.query(Order).filter(_mine(user)).all():
        order.customer_user_id = None
        order.customer_name = "Deleted account"
        order.customer_email = ""
        order.customer_phone = ""
        order.customer_notes = None
    for model in (SavedProduct, Notification, Usage, Wallet):
        db.query(model).filter(model.user_id == user.id).delete(synchronize_session=False)
    try:
        db.query(User).filter(User.id == user.id).delete(synchronize_session=False)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail=(
            "We couldn't close this account here. Email info@vitaldigitalmedia.net and the Volt254 team will close it."))
    return {"status": "deleted"}
