"""Rules for orders that arrive through WhatsApp (channel = "whatsapp")."""

import re
from decimal import Decimal

from fastapi import HTTPException

from database.affiliate_models import Product, ProductVariant

CHANNEL = "whatsapp"
COMPLETED = ("fulfilled", "shipped", "delivered")


def normalise_phone(value: str) -> str:
    """Accept 07…, 01…, 2547… or +… and return +<country><number>."""
    raw = (value or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        pass
    elif len(digits) == 10 and digits.startswith("0"):
        digits = "254" + digits[1:]
    elif len(digits) == 9 and digits[0] in "17":
        digits = "254" + digits
    if not 10 <= len(digits) <= 15 or digits.startswith("0"):
        raise ValueError("Enter a valid phone number, for example 0712 345 678")
    return "+" + digits


def wa_digits(number: str) -> str:
    try:
        return normalise_phone(number)[1:]
    except ValueError:
        return re.sub(r"\D", "", number or "")


def money(amount: Decimal, currency: str = "KES") -> str:
    amount = Decimal(amount)
    return f"{currency} {amount:,.0f}" if amount == amount.to_integral() else f"{currency} {amount:,.2f}"


def build_message(brand_name, reference, lines, customer_name, phone, delivery_area, notes) -> str:
    """`lines` is a list of (name, quantity, line_total or None)."""
    text = [f"Hi {brand_name}, I'd like to order (ref {reference}):", ""]
    total = Decimal("0")
    unpriced = 0
    for number, (name, quantity, line_total) in enumerate(lines, 1):
        if line_total is None:
            unpriced += 1
            text.append(f"{number}. {name} x{quantity} - price to be confirmed")
        else:
            total += line_total
            text.append(f"{number}. {name} x{quantity} - {money(line_total)}")
    text.append("")
    if unpriced == len(lines):
        text.append("Total: to be confirmed")
    elif unpriced:
        text.append(f"Total: {money(total)} plus the item(s) to be priced")
    else:
        text.append(f"Total: {money(total)}")
    text += ["", f"Name: {customer_name}", f"Phone: {phone}"]
    if delivery_area:
        text.append(f"Delivery: {delivery_area}")
    if notes:
        text.append(f"Notes: {notes}")
    return "\n".join(text)


def check_status_change(order, new_status) -> None:
    """A WhatsApp order cannot be completed before its price is agreed."""
    new_status = getattr(new_status, "value", new_status)
    if order.channel == CHANNEL and new_status in COMPLETED and not order.total_amount:
        raise HTTPException(status_code=400, detail="Set the agreed price before completing this order.")


def deduct_stock_on_completion(db, order, old_status, new_status) -> None:
    """Stock is taken when the store completes the sale, not when the chat starts."""
    old_status = getattr(old_status, "value", old_status)
    new_status = getattr(new_status, "value", new_status)
    if order.channel != CHANNEL or new_status not in COMPLETED or old_status in COMPLETED:
        return
    product = db.query(Product).filter(Product.id == order.product_id).first()
    if not product or not product.track_inventory:
        return
    variant = None
    if order.variant_id:
        variant = db.query(ProductVariant).filter(ProductVariant.id == order.variant_id).first()
    if variant and variant.stock_quantity is not None:
        variant.stock_quantity = max(variant.stock_quantity - order.quantity, 0)
        if variant.stock_quantity == 0:
            variant.status = "out_of_stock"
    elif product.stock_quantity is not None:
        product.stock_quantity = max(product.stock_quantity - order.quantity, 0)
        if product.stock_quantity == 0:
            product.in_stock = False
