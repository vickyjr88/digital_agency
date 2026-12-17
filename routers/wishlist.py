"""A signed-in shopper's wishlist. Shoppers who are not signed in keep theirs in the browser,
and hand it over with /merge when they sign in."""

from datetime import timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from auth.dependencies import get_current_user
from database.affiliate_models import Product, WishlistItem
from database.config import get_db
from database.models import User

router = APIRouter(prefix="/api/me/wishlist", tags=["My account"])

LIMIT = 100  # the same as the browser wishlist


class Save(BaseModel):
    affiliate_code: Optional[str] = Field(None, max_length=50)


class Saved(BaseModel):
    product_id: str = Field(..., max_length=36)
    affiliate_code: Optional[str] = Field(None, max_length=50)


class Merge(BaseModel):
    items: List[Saved] = Field(default_factory=list, max_length=LIMIT)


def _utc(moment):
    return moment.replace(tzinfo=timezone.utc) if moment and not moment.tzinfo else moment


def _listing(db: Session, user: User) -> list:
    rows = (
        db.query(WishlistItem, Product.name)
        .join(Product, Product.id == WishlistItem.product_id)
        .filter(WishlistItem.user_id == user.id)
        .order_by(WishlistItem.created_at.desc(), WishlistItem.id.desc())
        .all()
    )
    return [
        {"product_id": item.product_id, "affiliate_code": item.affiliate_code,
         "name": name, "saved_at": _utc(item.created_at)}
        for item, name in rows
    ]


def _count(db: Session, user: User) -> int:
    return db.query(WishlistItem).filter(WishlistItem.user_id == user.id).count()


@router.get("")
def my_wishlist(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Newest first."""
    return _listing(db, current_user)


@router.put("/{product_id}")
def save(product_id: str, data: Optional[Save] = None, db: Session = Depends(get_db),
         current_user: User = Depends(get_current_user)):
    """Saving a product that is already saved changes nothing."""
    if not db.query(Product.id).filter(Product.id == product_id).first():
        raise HTTPException(status_code=404, detail="Product not found")
    exists = db.query(WishlistItem).filter_by(user_id=current_user.id, product_id=product_id).first()
    if exists:
        return {"saved": True}
    if _count(db, current_user) >= LIMIT:
        raise HTTPException(status_code=409, detail=f"Your wishlist is full ({LIMIT} products). Remove one to save another.")
    db.add(WishlistItem(user_id=current_user.id, product_id=product_id,
                        affiliate_code=(data.affiliate_code if data else None) or None))
    try:
        db.commit()
    except IntegrityError:  # saved twice at once, from two tabs
        db.rollback()
    return {"saved": True}


@router.delete("/{product_id}", status_code=204)
def remove(product_id: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    db.query(WishlistItem).filter_by(user_id=current_user.id, product_id=product_id).delete()
    db.commit()
    return Response(status_code=204)


@router.post("/merge")
def merge(data: Merge, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Adds what the shopper saved in the browser before signing in. Products that are no longer
    listed, and any beyond the limit, are skipped. Returns the whole wishlist."""
    wanted = {}
    for item in data.items:  # the browser lists newest first; keep the first of any repeat
        wanted.setdefault(item.product_id, item.affiliate_code)
    if wanted:
        known = {pid for (pid,) in db.query(Product.id).filter(Product.id.in_(list(wanted)))}
        have = {pid for (pid,) in db.query(WishlistItem.product_id).filter(WishlistItem.user_id == current_user.id)}
        room = LIMIT - len(have)
        # Add oldest first so the newest browser item ends up at the top.
        for pid in reversed([p for p in wanted if p in known and p not in have][:max(room, 0)]):
            db.add(WishlistItem(user_id=current_user.id, product_id=pid, affiliate_code=wanted[pid] or None))
            db.flush()
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
    return _listing(db, current_user)
