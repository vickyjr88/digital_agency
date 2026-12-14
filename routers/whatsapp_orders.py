"""Cart checkout through WhatsApp: save the order, hand back the wa.me link."""

import secrets
import time
from collections import defaultdict, deque
from decimal import Decimal
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session, joinedload

from auth.dependencies import get_current_user, get_optional_current_user
from database.affiliate_models import (
    AffiliateCommission, AffiliateLink, BrandProfile, Order, Product, ProductVariant,
)
from database.config import get_db
from auth.staff import can
from database.models import User
from routers.orders import calculate_commission, generate_uuid
from services import whatsapp_orders as rules

router = APIRouter(prefix="/api/orders", tags=["WhatsApp Orders"])

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: read aloud on calls
ORDERS_PER_WINDOW, WINDOW_SECONDS = 10, 600
_recent: dict = defaultdict(deque)


class CartItem(BaseModel):
    product_id: str
    variant_id: Optional[str] = None
    quantity: int = Field(1, ge=1, le=99)
    affiliate_code: Optional[str] = Field(None, max_length=50)


class WhatsAppCheckout(BaseModel):
    customer_name: str = Field(..., min_length=2, max_length=120)
    customer_phone: str = Field(..., max_length=30)
    delivery_area: Optional[str] = Field(None, max_length=200)
    notes: Optional[str] = Field(None, max_length=500)
    items: List[CartItem] = Field(..., min_length=1, max_length=30)

    @field_validator("customer_name", "delivery_area", "notes")
    @classmethod
    def strip(cls, value):
        return value.strip() if value else value

    @field_validator("customer_phone")
    @classmethod
    def phone(cls, value):
        return rules.normalise_phone(value)


class PriceUpdate(BaseModel):
    unit_price: Decimal = Field(..., gt=0, le=Decimal("99999999"), decimal_places=2)


def _limit(request: Request) -> None:
    """Public endpoint that writes rows: slow down anyone hammering it."""
    who = (request.headers.get("cf-connecting-ip") or request.headers.get("x-real-ip")
           or (request.client.host if request.client else "unknown"))
    now = time.monotonic()
    seen = _recent[who]
    while seen and now - seen[0] > WINDOW_SECONDS:
        seen.popleft()
    if len(seen) >= ORDERS_PER_WINDOW:
        raise HTTPException(status_code=429, detail="Too many orders from here. Try again in a few minutes.")
    seen.append(now)


def _no_commission() -> dict:
    zero = Decimal("0")
    return {"commission_amount": zero, "platform_fee_amount": zero,
            "net_commission": zero, "brand_receives": zero}


def _commission_row(order: Order, info: dict) -> AffiliateCommission:
    return AffiliateCommission(
        id=generate_uuid(), order_id=order.id, influencer_id=order.attributed_influencer_id,
        product_id=order.product_id, gross_commission=info["commission_amount"],
        platform_fee=info["platform_fee_amount"], net_commission=info["net_commission"],
        status="pending", commission_type=info["commission_type"], commission_rate=info["commission_rate"],
    )


@router.post("/whatsapp", status_code=201)
async def whatsapp_checkout(
    data: WhatsAppCheckout, request: Request, db: Session = Depends(get_db),
    buyer: Optional[User] = Depends(get_optional_current_user),
):
    """
    Save a cart as one order line per item and return, for each store in the cart,
    the WhatsApp link with the order written out.
    """
    _limit(request)

    # Check every item before writing anything.
    checked = []
    for item in data.items:
        product = db.query(Product).options(joinedload(Product.brand_profile)).filter(
            Product.id == item.product_id, Product.status == "active"
        ).first()
        if not product or not product.brand_profile:
            raise HTTPException(status_code=404, detail="A product in your cart is no longer available. Remove it and try again.")
        if product.is_digital:
            raise HTTPException(status_code=400, detail=f"{product.name} is a digital product. Buy it from its product page.")
        if not rules.wa_digits(product.brand_profile.whatsapp_number):
            raise HTTPException(status_code=400, detail=f"The store selling {product.name} has no WhatsApp number.")
        variant = None
        if item.variant_id:
            variant = db.query(ProductVariant).filter(
                ProductVariant.id == item.variant_id, ProductVariant.product_id == product.id
            ).first()
            if not variant:
                raise HTTPException(status_code=404, detail=f"That option of {product.name} is not available.")
        if product.track_inventory:
            stock = variant.stock_quantity if variant else product.stock_quantity
            if stock is not None and stock < item.quantity:
                raise HTTPException(status_code=400, detail=f"Only {stock} of {product.name} in stock.")
        checked.append((item, product, variant))

    reference = "S254-" + "".join(secrets.choice(ALPHABET) for _ in range(6))
    notes = "\n".join(filter(None, [
        f"Delivery: {data.delivery_area}" if data.delivery_area else None, data.notes,
    ])) or None
    stores: dict = {}

    for number, (item, product, variant) in enumerate(checked, 1):
        price = None
        if not product.call_to_order:
            price = variant.price if (variant and variant.price) else product.price
        total = price * item.quantity if price is not None else None

        link = None
        if item.affiliate_code:
            link = db.query(AffiliateLink).filter(
                AffiliateLink.affiliate_code == item.affiliate_code,
                AffiliateLink.product_id == product.id,
            ).first()

        info = _no_commission()
        if total is not None:
            info = calculate_commission(product, total, db, link.influencer_id if link else None)

        order = Order(
            id=generate_uuid(), order_number=f"{reference}-{number}", order_group=reference,
            channel=rules.CHANNEL, product_id=product.id, variant_id=variant.id if variant else None,
            quantity=item.quantity, brand_profile_id=product.brand_profile_id,
            attributed_influencer_id=link.influencer_id if link else None,
            affiliate_code=link.affiliate_code if link else None,
            affiliate_link_id=link.id if link else None,
            customer_name=data.customer_name, customer_email="", customer_phone=data.customer_phone,
            customer_user_id=buyer.id if buyer else None,
            customer_notes=notes,
            # 0 means "price to be confirmed"; the store sets it with PUT /{id}/price.
            unit_price=price if price is not None else Decimal("0"),
            total_amount=total if total is not None else Decimal("0"),
            currency=product.currency or "KES", status="pending", **info,
        )
        db.add(order)
        if link:
            link.orders = (link.orders or 0) + 1
            if total is not None:
                db.add(_commission_row(order, info))
        product.total_orders = (product.total_orders or 0) + 1

        profile = product.brand_profile
        store = stores.setdefault(profile.id, {
            "brand_profile_id": profile.id,
            "brand_name": profile.brand.name if profile.brand else "there",
            "whatsapp_number": profile.whatsapp_number,
            "lines": [],
        })
        label = f"{product.name} ({variant.name})" if variant and getattr(variant, "name", None) else product.name
        store["lines"].append((label, item.quantity, total))

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="We could not save the order. Please try again.")

    for store in stores.values():
        message = rules.build_message(
            store["brand_name"], reference, store.pop("lines"), data.customer_name,
            data.customer_phone, data.delivery_area, data.notes,
        )
        store["message"] = message
        store["whatsapp_url"] = f"https://wa.me/{rules.wa_digits(store['whatsapp_number'])}?text={quote(message)}"

    return {"reference": reference, "stores": list(stores.values())}


@router.put("/{order_id}/price")
async def set_whatsapp_order_price(
    order_id: str,
    update: PriceUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The store (or an admin) records the price agreed in the chat."""
    order = db.query(Order).filter(Order.id == order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    owns = db.query(BrandProfile.id).filter(
        BrandProfile.id == order.brand_profile_id, BrandProfile.user_id == current_user.id
    ).first()
    if not owns and not can(current_user, "orders.manage"):
        raise HTTPException(status_code=403, detail="Not authorized to change this order")
    status = getattr(order.status, "value", order.status)
    if order.channel != rules.CHANNEL:
        raise HTTPException(status_code=400, detail="Only WhatsApp orders can be re-priced")
    if status in rules.COMPLETED or status == "cancelled":
        raise HTTPException(status_code=400, detail=f"This order is already {status}")

    product = db.query(Product).filter(Product.id == order.product_id).first()
    total = update.unit_price * order.quantity
    info = calculate_commission(product, total, db, order.attributed_influencer_id)
    order.unit_price = update.unit_price
    order.total_amount = total
    for key, value in info.items():
        setattr(order, key, value)

    if order.attributed_influencer_id:
        row = db.query(AffiliateCommission).filter(AffiliateCommission.order_id == order.id).first()
        if not row:
            db.add(_commission_row(order, info))
        elif getattr(row.status, "value", row.status) == "pending":
            row.gross_commission = info["commission_amount"]
            row.platform_fee = info["platform_fee_amount"]
            row.net_commission = info["net_commission"]
            row.commission_rate = info["commission_rate"]

    db.commit()
    return {"success": True, "unit_price": float(order.unit_price), "total_amount": float(order.total_amount)}
