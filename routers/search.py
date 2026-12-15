"""Suggestions for the shop's search box."""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session, joinedload

from core.minio_service import sign_url
from database.affiliate_models import BrandProfile, Product
from database.config import get_db
from services import search

router = APIRouter(prefix="/api/search", tags=["Search"])


@router.get("/suggest")
def suggest(
    q: str = Query("", max_length=80),
    brand_profile_id: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Public. The closest categories, stores and products for what has been typed so far."""
    if len("".join(search.words(q))) < 2:
        return {"categories": [], "stores": [], "products": [], "total_products": 0}
    found = search.find(db, q, brand_profile_id)
    ids = found["product_ids"][:6]
    rows = {
        p.id: p
        for p in db.query(Product)
        .options(joinedload(Product.brand_profile).joinedload(BrandProfile.brand))
        .filter(Product.id.in_(ids))
    } if ids else {}
    products = []
    for product in (rows[i] for i in ids if i in rows):
        profile = product.brand_profile
        products.append({
            "id": product.id,
            "name": product.name,
            "slug": product.slug,
            "category": product.category,
            "brand_name": profile.brand.name if profile and profile.brand else None,
            "price": float(product.price) if product.price is not None else None,
            "call_to_order": bool(product.call_to_order) or product.price is None,
            "thumbnail": sign_url(product.thumbnail) if product.thumbnail else None,
        })
    stores = found["stores"][:3]
    slugs = dict(
        db.query(BrandProfile.id, BrandProfile.slug).filter(BrandProfile.id.in_([s.key for s in stores])).all()
    ) if stores else {}
    return {
        "categories": [{"name": c.key, "count": c.count} for c in found["categories"][:3]],
        "stores": [
            {"id": s.key, "slug": slugs.get(s.key) or s.key, "brand_name": s.label, "product_count": s.count}
            for s in stores
        ],
        "products": products,
        "total_products": len(found["product_ids"]),
    }
