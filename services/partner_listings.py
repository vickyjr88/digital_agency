"""Car hire from gari_me and short stays from Mahali Stays, shown on Volt254.

Both are sister sites with public listings APIs. Volt254 only lists: every booking is made on the
partner's own site, so each card links there, tagged so the partner can see the visit came from Volt254.

Rules this keeps, because the partners are other services and can be slow or down:
  - A page never waits long: a call gives up after a few seconds.
  - Answers are kept 10 minutes; if a partner is down, the last good answer (kept a day) is shown.
  - Filters are whitelisted here, so what a visitor types never becomes a parameter the partner does not offer.
  - Only public fields are passed on. Records without a price or a clean slug are dropped.
"""
from __future__ import annotations

import os
import re
import threading
import time
from datetime import date
from urllib.parse import quote, urlencode, urlsplit

import requests

GARIME_API = os.getenv("GARIME_API_URL", "https://garime.co.ke/api").rstrip("/")
MAHALI_API = os.getenv("MAHALI_API_URL", "https://mahali.co.ke/api/v1").rstrip("/")

FRESH_SECONDS = 600
STALE_SECONDS = 86400
WAIT_SECONDS = 4
PAGE_SIZE = 24
MAX_PAGE = 50
CACHE_LIMIT = 400

CAR_UTM = "utm_source=volt254&utm_medium=partner&utm_campaign=car-hire"
STAY_UTM = "utm_source=volt254&utm_medium=partner&utm_campaign=short-stays"

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,150}")

CAR_CATEGORIES = {
    "SALOON": "Saloon", "SUV": "SUV", "FOUR_BY_FOUR": "4x4", "VAN": "Van",
    "MINIBUS": "Minibus", "LUXURY": "Luxury", "OTHER": "Other",
}
DRIVER_MODES = {"SELF_DRIVE": "Self-drive", "WITH_DRIVER": "With a driver", "BOTH": "Self-drive or with a driver"}
CAR_SORTS = {"relevance": "Recommended", "price_asc": "Price: low to high", "price_desc": "Price: high to low", "newest": "Newest"}
COUNTIES = (
    "Nairobi", "Mombasa", "Kwale", "Kilifi", "Kisumu", "Nakuru", "Kiambu", "Machakos",
    "Uasin Gishu", "Nyeri", "Laikipia", "Narok",
)

STAY_TYPES = {"apartment": "Apartment", "house": "House", "villa": "Villa", "studio": "Studio", "cottage": "Cottage", "room": "Room"}
STAY_SORTS = {
    "recommended": "Recommended", "price_asc": "Price: low to high", "price_desc": "Price: high to low",
    "newest": "Newest", "top_rated": "Top rated",
}

_cache: dict = {}
_lock = threading.Lock()


def garime_site() -> str:
    return re.sub(r"/api$", "", GARIME_API)


def mahali_site() -> str:
    return re.sub(r"/api/v1$", "", MAHALI_API)


def car_browse_url() -> str:
    return f"{garime_site()}/hire?{CAR_UTM}"


def stay_browse_url() -> str:
    return f"{mahali_site()}/stays?{STAY_UTM}"


# ---------------------------------------------------------------------------
# Network and cache. Tests replace fetch_json.
# ---------------------------------------------------------------------------

def fetch_json(url: str, params: dict, timeout: int = WAIT_SECONDS):
    """The partner's JSON, or None when it cannot be had."""
    try:
        response = requests.get(
            url, params=params, timeout=timeout,
            headers={"Accept": "application/json", "User-Agent": "Volt254/1.0 (+https://volt254.co.ke)"},
        )
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def _cached(key: tuple, url: str, params: dict, build):
    now = time.time()
    with _lock:
        entry = _cache.get(key)
    if entry and now - entry[0] < FRESH_SECONDS:
        return entry[1]
    data = fetch_json(url, params)
    value = None
    if data is not None:
        try:
            value = build(data)
        except (TypeError, ValueError, KeyError, AttributeError):
            value = None
    if value is not None:
        with _lock:
            if len(_cache) >= CACHE_LIMIT:
                for old in sorted(_cache, key=lambda k: _cache[k][0])[: CACHE_LIMIT // 4]:
                    _cache.pop(old, None)
            _cache[key] = (now, value)
        return value
    if entry and now - entry[0] < STALE_SECONDS:
        return entry[1]
    return None


def clear_cache():
    with _lock:
        _cache.clear()


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _kes(amount) -> str:
    return f"KES {int(round(float(amount))):,}"


def _text(value, limit: int = 200) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _page(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 1
    return min(max(number, 1), MAX_PAGE)


def _https(value) -> str | None:
    url = str(value or "")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc or any(c in url for c in "\"'<> "):
        return None
    return url


def _day(value):
    text = str(value or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Car hire (gari_me)
# ---------------------------------------------------------------------------

def car_filters(raw: dict) -> dict:
    """The visitor's choices, kept only where gari_me offers them. Keys are Volt254's own."""
    out = {}
    q = _text(raw.get("q"), 60)
    if q:
        out["q"] = q
    if raw.get("county") in COUNTIES:
        out["county"] = raw["county"]
    if raw.get("category") in CAR_CATEGORIES:
        out["category"] = raw["category"]
    if raw.get("driver") in ("SELF_DRIVE", "WITH_DRIVER"):
        out["driver"] = raw["driver"]
    if raw.get("sort") in CAR_SORTS:
        out["sort"] = raw["sort"]
    return out


def car_photo(original: str | None, width: int = 640) -> str | None:
    """Through gari_me's own resizer, which answers only for widths 640 and 1280."""
    url = _https(original)
    if not url:
        return None
    return f"{garime_site()}/_next/image?url={quote(url, safe='')}&w={1280 if width > 640 else 640}&q=75"


def car_book_url(slug: str) -> str:
    return f"{garime_site()}/hire/{quote(slug, safe='')}?{CAR_UTM}"


def car_from(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    slug = str(item.get("slug") or "")
    title = _text(item.get("title"), 120)
    daily = _int(item.get("dailyRateKes"))
    out_of_town = _int(item.get("outOfCityDailyRateKes"))
    if out_of_town == daily:
        out_of_town = None
    if not SLUG.fullmatch(slug) or not title or not daily:
        return None
    photos = [p.get("url") for p in item.get("photos") or [] if isinstance(p, dict)]
    photo = next((car_photo(p) for p in photos if _https(p)), None)
    category = item.get("category")
    driver = item.get("driverMode") or "SELF_DRIVE"
    operator = item.get("operator") if isinstance(item.get("operator"), dict) else {}
    town, county = _text(item.get("locationTown"), 60), _text(item.get("locationCounty"), 60)
    place = ", ".join(dict.fromkeys(p for p in (town, county) if p))
    transmission = _text(item.get("transmission"), 20).replace("_", " ").title()
    return {
        "slug": slug,
        "title": title,
        "category": CAR_CATEGORIES.get(category, "Other"),
        "year": _int(item.get("year")),
        "transmission": transmission or None,
        "seats": _int(item.get("seats")),
        "daily_rate_kes": daily,
        "daily_rate": _kes(daily),
        # gari_me's rate when the car leaves the town (or county) it is hired in; None when the operator set none.
        "out_of_town_rate_kes": out_of_town,
        "out_of_town_rate": _kes(out_of_town) if out_of_town else None,
        "hire_city": (town or county or None) if out_of_town else None,
        "driver": DRIVER_MODES.get(driver, "Self-drive"),
        "place": place or None,
        "photo": photo,
        "operator": _text(operator.get("businessName"), 80) or None,
        "operator_verified": bool(operator.get("verifiedAt")),
        "book_url": car_book_url(slug),
    }


def cars(raw_filters: dict, page=1) -> dict:
    filters = car_filters(raw_filters)
    page = _page(page)
    params = {"page": page, "limit": PAGE_SIZE}
    mapping = {"q": "q", "county": "locationCounty", "category": "category", "driver": "driverMode", "sort": "sort"}
    for ours, theirs in mapping.items():
        if ours in filters:
            params[theirs] = filters[ours]

    def build(data):
        items = [car for car in (car_from(i) for i in data.get("items") or []) if car]
        return {"items": items, "total": int(data.get("total") or 0), "pages": max(int(data.get("totalPages") or 1), 1)}

    key = ("cars",) + tuple(sorted(params.items()))
    result = _cached(key, f"{GARIME_API}/car-hire/vehicles", params, build)
    return _answer(result, page, filters, car_browse_url())


# ---------------------------------------------------------------------------
# Short stays (Mahali Stays)
# ---------------------------------------------------------------------------

def destinations() -> list[dict]:
    """The towns with places to stay, the most listed first."""
    def build(data):
        # Mahali can list one town twice (two spellings of its slug); show it once.
        towns = {}
        for row in data.get("data") or []:
            name = _text(row.get("name"), 40) if isinstance(row, dict) else ""
            count = _int(row.get("count")) if isinstance(row, dict) else None
            if name and count:
                cheapest = row.get("from") if isinstance(row.get("from"), dict) else {}
                amount = _int(cheapest.get("amount"))
                town = towns.setdefault(name.lower(), {"name": name, "count": 0, "amount": None})
                town["count"] += count
                if amount and (town["amount"] is None or amount < town["amount"]):
                    town["amount"] = amount
        rows = sorted(towns.values(), key=lambda town: -town["count"])
        return [{"name": town["name"], "count": town["count"], "from": _kes(town["amount"]) if town["amount"] else None} for town in rows]

    return _cached(("destinations",), f"{MAHALI_API}/destinations", {}, build) or []


def stay_filters(raw: dict) -> dict:
    out = {}
    city = _text(raw.get("city"), 40)
    if city and re.fullmatch(r"[A-Za-z][A-Za-z .'-]{0,39}", city):
        out["city"] = city
    guests = _int(raw.get("guests"))
    if guests and guests <= 20:
        out["guests"] = guests
    if raw.get("type") in STAY_TYPES:
        out["type"] = raw["type"]
    if raw.get("sort") in STAY_SORTS:
        out["sort"] = raw["sort"]
    check_in, check_out = _day(raw.get("check_in")), _day(raw.get("check_out"))
    if check_in and check_out and check_out > check_in and check_in >= date.today() and (check_out - check_in).days <= 90:
        out["check_in"] = check_in.isoformat()
        out["check_out"] = check_out.isoformat()
    return out


def stay_book_url(slug: str, filters: dict | None = None) -> str:
    extra = {k: (filters or {})[k] for k in ("check_in", "check_out", "guests") if k in (filters or {})}
    tail = f"&{urlencode(extra)}" if extra else ""
    return f"{mahali_site()}/properties/{quote(slug, safe='')}?{STAY_UTM}{tail}"


def stay_from(item, filters: dict | None = None) -> dict | None:
    if not isinstance(item, dict):
        return None
    slug = str(item.get("slug") or "")
    title = _text(item.get("title"), 120)
    price = item.get("price_per_night") if isinstance(item.get("price_per_night"), dict) else {}
    nightly = _int(price.get("amount"))
    if not SLUG.fullmatch(slug) or not title or not nightly:
        return None
    cover = item.get("cover") if isinstance(item.get("cover"), dict) else {}
    photo = _https(cover.get("w800")) or _https(cover.get("w480"))
    rating = item.get("rating") if isinstance(item.get("rating"), dict) else None
    area = _text(item.get("neighbourhood") or item.get("locality"), 60)
    city = _text(item.get("city"), 60)
    return {
        "slug": slug,
        "title": title,
        "type": STAY_TYPES.get(item.get("property_type"), "Place"),
        "city": city or None,
        "area": area if area and area.lower() != city.lower() else None,
        "nightly_kes": nightly,
        "nightly": _kes(nightly),
        "guests": _int(item.get("max_guests")),
        "bedrooms": _int(item.get("bedrooms")),
        "bathrooms": _int(item.get("bathrooms")),
        "rating": (
            {"average": round(float(rating.get("average") or 0), 1), "count": int(rating.get("count") or 0)}
            if rating and rating.get("count") else None
        ),
        "photo": photo,
        "book_url": stay_book_url(slug, filters),
    }


def stays(raw_filters: dict, page=1) -> dict:
    filters = stay_filters(raw_filters)
    page = _page(page)
    params = {"page": page, "per_page": PAGE_SIZE}
    mapping = {"city": "city", "guests": "guests", "type": "property_type", "sort": "sort", "check_in": "check_in", "check_out": "check_out"}
    for ours, theirs in mapping.items():
        if ours in filters:
            params[theirs] = filters[ours]

    def build(data):
        meta = data.get("meta") or {}
        items = [stay for stay in (stay_from(i, filters) for i in data.get("data") or []) if stay]
        return {"items": items, "total": int(meta.get("total") or 0), "pages": max(int(meta.get("pages") or 1), 1)}

    key = ("stays",) + tuple(sorted(params.items()))
    result = _cached(key, f"{MAHALI_API}/properties", params, build)
    return _answer(result, page, filters, stay_browse_url())


def _answer(result, page: int, filters: dict, browse_url: str) -> dict:
    if result is None:
        return {"ok": False, "items": [], "total": 0, "page": page, "pages": 1, "filters": filters, "browse_url": browse_url}
    return {"ok": True, **result, "page": page, "filters": filters, "browse_url": browse_url}
