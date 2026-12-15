"""Catalog feeds the ad platforms fetch, shop-wide and per store, and the admin's view of what is in them.

The feeds are public on purpose and carry nothing the shop does not already show. Pictures
are served only for products that are in a feed, so this cannot be used to fetch anything else.
"""
from __future__ import annotations

import threading
from collections import OrderedDict

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy.orm import Session

from auth.staff import require_area
from database.affiliate_models import Product
from database.config import get_db
from services import feeds
from services.social import http
from services.social.catalogue import image_urls

router = APIRouter(tags=["feeds"])

_PICTURES: "OrderedDict[str, bytes]" = OrderedDict()
_PICTURE_LIMIT = 250
_LOCK = threading.Lock()


@router.api_route("/seo/feeds/{platform}.csv", methods=["GET", "HEAD"])
def catalog_feed(platform: str, db: Session = Depends(get_db)):
    if platform not in feeds.PLATFORMS:
        raise HTTPException(status_code=404, detail="No such feed")
    return Response(
        content=feeds.feed_csv(db, platform),
        media_type="text/csv; charset=utf-8",
        headers={"Cache-Control": "public, max-age=900"},
    )


@router.api_route("/seo/feeds/store/{store}/{platform}.csv", methods=["GET", "HEAD"])
def store_feed(store: str, platform: str, db: Session = Depends(get_db)):
    profile = feeds.find_store(db, store)
    if platform not in feeds.PLATFORMS or not profile:
        raise HTTPException(status_code=404, detail="No such feed")
    return Response(
        content=feeds.store_feed_csv(db, profile, platform),
        media_type="text/csv; charset=utf-8",
        headers={"Cache-Control": "public, max-age=900"},
    )


@router.api_route("/seo/feeds/img/{product_id}/{name}.jpg", methods=["GET", "HEAD"])
def catalog_picture(product_id: str, name: str, db: Session = Depends(get_db)):
    index_text, _, version = name.partition("-")
    product = db.query(Product).filter(Product.id == product_id, Product.status == "active").first()
    if not product or not index_text.isdigit() or feeds.left_out(product) is not None:
        raise HTTPException(status_code=404, detail="No such picture")
    pictures = image_urls(product)[: feeds.MAX_PICTURES]
    index = int(index_text)
    if index >= len(pictures) or version != feeds.picture_version(pictures[index]):
        raise HTTPException(status_code=404, detail="No such picture")

    key = f"{product_id}/{name}"
    with _LOCK:
        body = _PICTURES.get(key)
        if body:
            _PICTURES.move_to_end(key)
    if not body:
        data = http.fetch_bytes(pictures[index], limit=15_000_000)
        try:
            body = feeds.square_jpeg(data) if data else None
        except Exception:
            body = None
        if not body:
            raise HTTPException(status_code=502, detail="The photo could not be read")
        with _LOCK:
            _PICTURES[key] = body
            while len(_PICTURES) > _PICTURE_LIMIT:
                _PICTURES.popitem(last=False)
    return Response(content=body, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=604800"})


@router.get("/api/admin/feeds")
def feed_overview(db: Session = Depends(get_db), _user=Depends(require_area("catalogue"))):
    return feeds.summary(db)
