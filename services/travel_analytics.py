"""What visitors do on the car hire (gari_me) and short stays (Mahali Stays) pages.

The website reports each action to `travel_events`; the team reads the totals on the
admin Analytics page. Booking happens on the partner's site, so a tap that opens a car
or a place there is the last thing Volt254 can see.
"""

import re
from collections import Counter, defaultdict
from datetime import timedelta

from sqlalchemy import func

from database.affiliate_models import TravelEvent
from services import partner_listings as partners
from services.shop_analytics import clean_term, today

SECTIONS = {"car-hire": "gari_me", "stays": "Mahali Stays"}
KINDS = ("visit", "open", "browse", "search", "filter")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,119}$")
DATES = ("check_in", "check_out")


def _filter_label(section: str, name: str, value: str):
    """A filter as `name=value`, or None when it is not one the page offers."""
    value = (value or "").strip()
    if section == "car-hire":
        allowed = {
            "county": partners.COUNTIES, "category": partners.CAR_CATEGORIES,
            "driver": partners.DRIVER_MODES, "sort": partners.CAR_SORTS,
        }
        if name in allowed and value in allowed[name]:
            return f"{name}={value}"
        return None
    if name == "city":
        city = clean_term(value)[:60]
        return f"city={city}" if len(city) >= 2 else None
    if name == "guests":
        return f"guests={int(value)}" if value.isdigit() and 1 <= int(value) <= 20 else None
    if name == "type" and value in partners.STAY_TYPES:
        return f"type={value}"
    if name == "sort" and value in partners.STAY_SORTS:
        return f"sort={value}"
    if name in DATES:
        return "dates"  # that dates were picked, not which
    return None


def record(db, section, kind, item=None, label=None, detail=None, results=None) -> bool:
    """Keep one action. Anything that does not fit the page is dropped."""
    if section not in SECTIONS or kind not in KINDS:
        return False
    if kind == "open":
        item = (item or "").strip().lower()
        if not SLUG.match(item):
            return False
        label = " ".join((label or "").split())[:120] or None
    else:
        item = label = None
    if kind == "search":
        detail = clean_term(detail)
        if len(detail) < 2:
            return False
    elif kind == "filter":
        name, _, value = (detail or "").partition("=")
        detail = _filter_label(section, name, value)
        if not detail:
            return False
    else:
        detail = None
    db.add(TravelEvent(
        day=today(), section=section, kind=kind, item=item, label=label, detail=detail,
        results=results if kind == "search" else None,
    ))
    db.commit()
    return True


def _filter_name(section: str, detail: str) -> str:
    """How a filter reads in the report, e.g. "County: Nairobi"."""
    if detail == "dates":
        return "Dates picked"
    name, _, value = detail.partition("=")
    names = {"county": "County", "category": "Kind of car", "driver": "Driver", "sort": "Sort",
             "city": "Where", "guests": "Guests", "type": "Kind of place"}
    labels = {
        ("car-hire", "category"): partners.CAR_CATEGORIES, ("car-hire", "driver"): partners.DRIVER_MODES,
        ("car-hire", "sort"): partners.CAR_SORTS, ("stays", "type"): partners.STAY_TYPES,
        ("stays", "sort"): partners.STAY_SORTS,
    }
    shown = labels.get((section, name), {}).get(value, value.title() if name == "city" else value)
    return f"{names.get(name, name)}: {shown}"


def report(db, days: int) -> dict:
    end = today()
    start = end - timedelta(days=days - 1)
    previous_start = start - timedelta(days=days)

    counts = (
        db.query(TravelEvent.day, TravelEvent.section, TravelEvent.kind, func.count(TravelEvent.id))
        .filter(TravelEvent.day >= previous_start)
        .group_by(TravelEvent.day, TravelEvent.section, TravelEvent.kind)
        .all()
    )
    totals = {s: Counter() for s in SECTIONS}
    previous = {s: Counter() for s in SECTIONS}
    daily = {start + timedelta(days=n): {s: Counter() for s in SECTIONS} for n in range(days)}
    for day, section, kind, count in counts:
        if section not in SECTIONS:
            continue
        if day >= start:
            totals[section][kind] += count
            daily[day][section][kind] += count
        else:
            previous[section][kind] += count

    opened = defaultdict(list)
    for section, item, label, count in (
        db.query(TravelEvent.section, TravelEvent.item, func.max(TravelEvent.label), func.count(TravelEvent.id))
        .filter(TravelEvent.day >= start, TravelEvent.kind == "open")
        .group_by(TravelEvent.section, TravelEvent.item)
        .order_by(func.count(TravelEvent.id).desc(), TravelEvent.item)
    ):
        if len(opened[section]) < 15:
            opened[section].append({"item": item, "name": label or item, "opens": count})

    filters = defaultdict(list)
    for section, detail, count in (
        db.query(TravelEvent.section, TravelEvent.detail, func.count(TravelEvent.id))
        .filter(TravelEvent.day >= start, TravelEvent.kind == "filter")
        .group_by(TravelEvent.section, TravelEvent.detail)
        .order_by(func.count(TravelEvent.id).desc(), TravelEvent.detail)
    ):
        if len(filters[section]) < 15:
            filters[section].append({"filter": _filter_name(section, detail), "count": count})

    searches = defaultdict(list)
    for section, term, count, results in (
        db.query(TravelEvent.section, TravelEvent.detail, func.count(TravelEvent.id), func.max(TravelEvent.results))
        .filter(TravelEvent.day >= start, TravelEvent.kind == "search")
        .group_by(TravelEvent.section, TravelEvent.detail)
        .order_by(func.count(TravelEvent.id).desc(), TravelEvent.detail)
    ):
        if len(searches[section]) < 15:
            searches[section].append({"term": term, "count": count, "results": results})

    first = db.query(func.min(TravelEvent.day)).scalar()
    sections = []
    for key, partner in SECTIONS.items():
        sections.append({
            "key": key,
            "partner": partner,
            "totals": {k: totals[key][k] for k in KINDS},
            "previous": {k: previous[key][k] for k in KINDS},
            "top_listings": opened[key],
            "filters": filters[key],
            "searches": searches[key],
        })
    return {
        "range": {"days": days, "from": start, "to": end},
        "counting_since": first,
        "comparable": bool(first and first <= previous_start),
        "sections": sections,
        "daily": [
            {
                "date": day,
                **{
                    f"{key.replace('-', '_')}_{kind}": daily[day][key][kind]
                    for key in SECTIONS for kind in ("visit", "open")
                },
                # Taps through to the partner's own list count as clicks out too.
                **{f"{key.replace('-', '_')}_browse": daily[day][key]["browse"] for key in SECTIONS},
            }
            for day in sorted(daily)
        ],
    }
