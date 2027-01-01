"""Who an admin notification goes to.

- all: every phone with the app, signed in or not
- signed_in: phones signed in to an account
- sellers: owners of an open shop
- buyers: accounts that have placed an order while signed in
- creators: accounts with a creator profile
`platform` narrows any of these to Android or iPhone.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import or_

from database.affiliate_models import BrandProfile, Order
from database.marketplace_models import InfluencerProfile
from database.push_models import PushDevice

AUDIENCES = {
    "all": "Everyone with the app, signed in or not",
    "signed_in": "Everyone signed in",
    "sellers": "Shop owners",
    "buyers": "People who have ordered while signed in",
    "creators": "Creators",
}
PLATFORMS = {"android": "Android", "ios": "iPhone"}


class SegmentError(ValueError):
    pass


def parse(raw) -> dict:
    if not isinstance(raw, dict):
        raise SegmentError("Choose who gets it.")
    audience = raw.get("audience")
    if audience not in AUDIENCES:
        raise SegmentError(f"Audience must be one of {', '.join(AUDIENCES)}.")
    platform: Optional[str] = raw.get("platform") or None
    if platform is not None and platform not in PLATFORMS:
        raise SegmentError("Platform must be android or ios.")
    return {"audience": audience, "platform": platform}


def describe(segment: dict) -> str:
    text = AUDIENCES.get(segment.get("audience"), "Unknown audience")
    if segment.get("platform"):
        text += f" ({PLATFORMS[segment['platform']]} only)"
    return text


def devices_query(db, segment: dict):
    """Working devices the segment reaches."""
    query = db.query(PushDevice).filter(PushDevice.disabled_at.is_(None))
    if segment.get("platform"):
        query = query.filter(PushDevice.platform == segment["platform"])
    audience = segment["audience"]
    if audience == "all":
        return query
    query = query.filter(PushDevice.user_id.isnot(None))
    if audience == "sellers":
        owners = db.query(BrandProfile.user_id).filter(or_(BrandProfile.is_active.is_(True), BrandProfile.is_active.is_(None)))
        query = query.filter(PushDevice.user_id.in_(owners))
    elif audience == "buyers":
        query = query.filter(PushDevice.user_id.in_(
            db.query(Order.customer_user_id).filter(Order.customer_user_id.isnot(None))))
    elif audience == "creators":
        query = query.filter(PushDevice.user_id.in_(db.query(InfluencerProfile.user_id)))
    return query


def reach(db, segment: dict) -> dict:
    query = devices_query(db, segment)
    devices = query.count()
    people = query.filter(PushDevice.user_id.isnot(None)).with_entities(PushDevice.user_id).distinct().count()
    return {"devices": devices, "people": people, "description": describe(segment)}
