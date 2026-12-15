"""Car hire (from gari_me) and short stays (from Mahali Stays) for Volt254's two travel pages.

Volt254 lists them; booking happens on the partner's site. See services/partner_listings.py.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query, Response

from services import partner_listings as partners

router = APIRouter(prefix="/api/travel", tags=["Travel"])

CACHE = "public, max-age=300"


@router.get("/car-hire")
def car_hire(
    response: Response,
    q: Optional[str] = Query(None, max_length=100),
    county: Optional[str] = None,
    category: Optional[str] = None,
    driver: Optional[str] = None,
    sort: Optional[str] = None,
    page: int = Query(1, ge=1, le=partners.MAX_PAGE),
):
    response.headers["Cache-Control"] = CACHE
    result = partners.cars({"q": q, "county": county, "category": category, "driver": driver, "sort": sort}, page)
    return {
        **result,
        "options": {
            "counties": list(partners.COUNTIES),
            "categories": [{"value": k, "label": v} for k, v in partners.CAR_CATEGORIES.items()],
            "drivers": [{"value": k, "label": partners.DRIVER_MODES[k]} for k in ("SELF_DRIVE", "WITH_DRIVER")],
            "sorts": [{"value": k, "label": v} for k, v in partners.CAR_SORTS.items()],
        },
    }


@router.get("/stays")
def short_stays(
    response: Response,
    city: Optional[str] = Query(None, max_length=60),
    guests: Optional[int] = Query(None, ge=1, le=20),
    type: Optional[str] = None,
    sort: Optional[str] = None,
    check_in: Optional[str] = None,
    check_out: Optional[str] = None,
    page: int = Query(1, ge=1, le=partners.MAX_PAGE),
):
    response.headers["Cache-Control"] = CACHE
    result = partners.stays(
        {"city": city, "guests": guests, "type": type, "sort": sort, "check_in": check_in, "check_out": check_out}, page,
    )
    return {
        **result,
        "options": {
            "destinations": partners.destinations(),
            "types": [{"value": k, "label": v} for k, v in partners.STAY_TYPES.items()],
            "sorts": [{"value": k, "label": v} for k, v in partners.STAY_SORTS.items()],
        },
    }
