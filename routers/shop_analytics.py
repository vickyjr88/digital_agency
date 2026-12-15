"""The website reports what shoppers do; the team reads what it adds up to."""

import re
import time
from collections import defaultdict, deque
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from auth.dependencies import get_current_user
from auth.staff import can, require_area
from database.config import get_db
from database.models import User
from services import shop_analytics, travel_analytics

router = APIRouter(tags=["Shop analytics"])

EVENTS_PER_MINUTE = 120
ROBOTS = re.compile(r"bot|crawl|spider|slurp|preview|headless|lighthouse|facebookexternalhit", re.I)
_recent: dict = defaultdict(deque)


class ShopAction(BaseModel):
    kind: Literal["view", "whatsapp", "cart", "search", "wishlist", "share"]
    product_id: Optional[str] = Field(None, max_length=36)
    brand_profile_id: Optional[str] = Field(None, max_length=36)
    detail: Optional[str] = Field(None, max_length=200)
    results: Optional[int] = Field(None, ge=0, le=100000)


class TravelAction(BaseModel):
    section: Literal["car-hire", "stays"]
    kind: Literal["visit", "open", "browse", "search", "filter"]
    item: Optional[str] = Field(None, max_length=120)
    label: Optional[str] = Field(None, max_length=200)
    detail: Optional[str] = Field(None, max_length=200)
    results: Optional[int] = Field(None, ge=0, le=100000)


def _limit(request: Request) -> None:
    """The address is only held in memory for a minute, to slow down anyone flooding the counts."""
    who = (request.headers.get("cf-connecting-ip") or request.headers.get("x-real-ip")
           or (request.client.host if request.client else "unknown"))
    now = time.monotonic()
    if len(_recent) > 10000:
        _recent.clear()
    seen = _recent[who]
    while seen and now - seen[0] > 60:
        seen.popleft()
    if len(seen) >= EVENTS_PER_MINUTE:
        raise HTTPException(status_code=429, detail="Too many requests.")
    seen.append(now)


@router.post("/api/events", status_code=204)
def record_event(data: ShopAction, request: Request, db: Session = Depends(get_db)):
    """Public. One anonymous shopper action."""
    _limit(request)
    agent = request.headers.get("user-agent", "")
    if agent and not ROBOTS.search(agent):
        shop_analytics.record(db, **data.model_dump())
    return Response(status_code=204)


@router.post("/api/events/travel", status_code=204)
def record_travel_event(data: TravelAction, request: Request, db: Session = Depends(get_db)):
    """Public. One anonymous action on the car hire or short stays page."""
    _limit(request)
    agent = request.headers.get("user-agent", "")
    if agent and not ROBOTS.search(agent):
        travel_analytics.record(db, **data.model_dump())
    return Response(status_code=204)


@router.get("/api/admin/travel-analytics", dependencies=[Depends(require_area("overview"))])
def travel_report(days: int = Query(30, ge=7, le=365), db: Session = Depends(get_db)):
    """Visits, taps through to gari_me and Mahali Stays, filters and searches, by day."""
    return travel_analytics.report(db, days)


@router.get("/api/admin/shop-analytics", dependencies=[Depends(require_area("overview"))])
def shop_report(
    days: int = Query(30, ge=7, le=365),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return shop_analytics.report(db, days, money=can(current_user, "money"))


@router.get("/api/admin/shop-overview", dependencies=[Depends(require_area("overview"))])
def shop_overview(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """What the team should look at first: orders, products and shops."""
    return shop_analytics.overview(db, orders=can(current_user, "orders"))
