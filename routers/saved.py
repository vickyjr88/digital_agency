"""A signed-in shopper's saved products, shared by the Volt254 app and the website."""

from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from auth.dependencies import get_current_user
from database.affiliate_models import Product, SavedProduct
from database.config import get_db
from database.models import User

router = APIRouter(prefix="/api/me/saved", tags=["My account"])

LIMIT = 200  # per person; the oldest go first past this


def _ids(db: Session, user_id: str) -> List[str]:
    rows = (db.query(SavedProduct.product_id).filter(SavedProduct.user_id == user_id)
            .order_by(SavedProduct.created_at.desc(), SavedProduct.id.desc()).all())
    return [r.product_id for r in rows]


def _trim(db: Session, user_id: str):
    extra = (db.query(SavedProduct.id).filter(SavedProduct.user_id == user_id)
             .order_by(SavedProduct.created_at.desc(), SavedProduct.id.desc()).offset(LIMIT).all())
    if extra:
        db.query(SavedProduct).filter(SavedProduct.id.in_([r.id for r in extra])).delete(synchronize_session=False)


def _add(db: Session, user_id: str, product_ids: List[str]) -> int:
    """Saves the products that exist and aren't saved yet. Returns how many were added."""
    wanted = list(dict.fromkeys(i for i in product_ids if i))
    if not wanted:
        return 0
    have = {r.product_id for r in db.query(SavedProduct.product_id).filter(
        SavedProduct.user_id == user_id, SavedProduct.product_id.in_(wanted))}
    real = {r.id for r in db.query(Product.id).filter(Product.id.in_(wanted))}
    added = 0
    # The list arrives newest first; add oldest first so the order survives.
    for pid in reversed(wanted):
        if pid in real and pid not in have:
            db.add(SavedProduct(user_id=user_id, product_id=pid))
            db.flush()
            added += 1
    return added


@router.get("")
def my_saved(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The ids of the saved products, newest first. Fetch the products with /api/products?ids=…"""
    return {"product_ids": _ids(db, user.id)}


class Merge(BaseModel):
    product_ids: List[str] = Field(..., max_length=LIMIT)


@router.post("")
def merge_saved(data: Merge, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Adds products saved on a phone before signing in. Returns the whole list."""
    try:
        _add(db, user.id, [i[:36] for i in data.product_ids])
        _trim(db, user.id)
        db.commit()
    except IntegrityError:  # the same product saved twice at once
        db.rollback()
    return {"product_ids": _ids(db, user.id)}


@router.put("/{product_id}")
def save(product_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not db.query(Product.id).filter(Product.id == product_id).first():
        raise HTTPException(status_code=404, detail="That product is no longer on Volt254.")
    try:
        _add(db, user.id, [product_id])
        _trim(db, user.id)
        db.commit()
    except IntegrityError:
        db.rollback()
    return {"saved": True}


@router.delete("/{product_id}")
def unsave(product_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    db.query(SavedProduct).filter(SavedProduct.user_id == user.id,
                                  SavedProduct.product_id == product_id).delete(synchronize_session=False)
    db.commit()
    return {"saved": False}
