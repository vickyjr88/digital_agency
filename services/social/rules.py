"""When to post, which product, and how the caption fits. Pure: no database, no network.

`now` is always a parameter, so a test does not depend on the time of day.
Nairobi is UTC+3 all year. A slot older than 90 minutes is dropped: never late,
and never a burst after an outage.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NAIROBI = ZoneInfo("Africa/Nairobi")
GRACE = timedelta(minutes=90)
THREADS_LIMIT = 500
INSTAGRAM_LIMIT = 2200
X_LIMIT = 280
X_LINK_WEIGHT = 23
TIKTOK_TITLE_LIMIT = 90
TIKTOK_DESCRIPTION_LIMIT = 4000
SMALL_CATALOGUE = 10
SMALL_GAP = timedelta(days=7)
TRANSIENT_CODES = frozenset({"1", "2", "4", "17", "32", "341", "613"})
PHOTO_CAP = {"facebook": 10, "instagram": 10, "threads": 10, "x": 4, "tiktok": 10}
CHANNELS = ("facebook", "instagram", "threads", "x", "tiktok")
_LINK = re.compile(r"https?://\S+")


@dataclass(frozen=True)
class Candidate:
    id: str
    category: str
    photo_count: int
    created_at: datetime | None


@dataclass(frozen=True)
class Offer:
    name: str
    category: str
    price_label: str


def as_utc(now: datetime) -> datetime:
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def naive_utc(now: datetime) -> datetime:
    return as_utc(now).replace(tzinfo=None)


def due_slots(times, now: datetime) -> list[dict]:
    local = as_utc(now).astimezone(NAIROBI)
    found = []
    seen = set()
    for time in times or []:
        if time in seen or not _clock(time):
            continue
        seen.add(time)
        hour, minute = (int(part) for part in time.split(":"))
        at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at <= local and local - at < GRACE:
            found.append({"key": f"{at.date().isoformat()}@{time}", "at": naive_utc(at)})
    return found


def _clock(value: str) -> bool:
    parts = str(value).split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return False
    hour, minute = int(parts[0]), int(parts[1])
    return 0 <= hour <= 23 and 0 <= minute <= 59


def score(item: Candidate, now: datetime) -> int:
    created = item.created_at
    fresh = 0
    if created is not None:
        if created.tzinfo is not None:
            created = naive_utc(created)
        if created >= naive_utc(now) - timedelta(days=30):
            fresh = 2
    return item.photo_count * 3 + fresh


def pick(candidates, last_posted: dict, now: datetime, cooldown_days: int, last_category: str | None = None):
    """Never-posted first, then the one posted longest ago. Skip the cooldown.

    A catalogue under 10 products shortens the gap to 7 days, or the line would
    run out. Avoid the same category twice in a row when there is another choice.
    """
    if not candidates:
        return None
    gap = SMALL_GAP if len(candidates) < SMALL_CATALOGUE else timedelta(days=max(int(cooldown_days), 1))
    moment = naive_utc(now)
    fresh = sorted((item for item in candidates if item.id not in last_posted), key=lambda item: (-score(item, now), item.id))
    if fresh:
        pool = fresh
    else:
        pool = sorted(
            (item for item in candidates if _posted_at(last_posted.get(item.id)) <= moment - gap),
            key=lambda item: (_posted_at(last_posted.get(item.id)), item.id),
        )
    if not pool:
        return None
    varied = [item for item in pool if item.category != last_category]
    return (varied or pool)[0]


def _posted_at(value):
    if value is None:
        return datetime.min
    if getattr(value, "tzinfo", None):
        return naive_utc(value)
    return value


def hashtags_for(category: str) -> list[str]:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", category or "")
    tags = ["#Volt254", "#Kenya"]
    if cleaned:
        tags.append("#" + cleaned)
    return tags


def facebook_caption(offer: Offer, url: str, whatsapp: str | None = None) -> str:
    lines = [offer.name, offer.category, offer.price_label, f"Shop: {url}"]
    if whatsapp:
        lines.append(f"WhatsApp: {whatsapp}")
    lines.append(" ".join(hashtags_for(offer.category)))
    return "\n".join(line for line in lines if line)


def threads_caption(offer: Offer, url: str, whatsapp: str | None = None) -> str:
    """500 characters. The link and the price are never dropped."""
    optional = [
        ("tags", " ".join(hashtags_for(offer.category))),
        ("whatsapp", f"WhatsApp: {whatsapp}" if whatsapp else ""),
        ("category", offer.category),
    ]

    def build(name: str, keep: set[str]) -> str:
        lines = [name, offer.price_label, f"Shop: {url}"]
        for key, text in reversed(optional):
            if key in keep and text:
                if key == "category":
                    lines.insert(1, text)
                else:
                    lines.append(text)
        return "\n".join(lines)

    keep = {key for key, text in optional if text}
    name = offer.name
    text = build(name, keep)
    while len(text) > THREADS_LIMIT and keep:
        keep.discard(next(key for key, _text in optional if key in keep))
        text = build(name, keep)
    if len(text) > THREADS_LIMIT:
        room = THREADS_LIMIT - (len(text) - len(name)) - 1
        name = (name[: max(room, 1)].rstrip() + "…")
        text = build(name, keep)
    return text[:THREADS_LIMIT]


def instagram_caption(offer: Offer, url: str, whatsapp: str | None = None) -> str:
    """Links are not clickable, so the address is written without https://."""
    plain = re.sub(r"^https?://", "", url).split("?", 1)[0]
    number = re.sub(r"^https?://", "", whatsapp or "")
    lines = [offer.name, offer.category, offer.price_label, f"Shop: {plain}"]
    if number:
        lines.append(f"WhatsApp: {number}")
    lines.append(" ".join(hashtags_for(offer.category)))
    return "\n".join(line for line in lines if line)[:INSTAGRAM_LIMIT]


def x_weight(text: str) -> int:
    links = _LINK.findall(text or "")
    rest = text or ""
    for link in links:
        rest = rest.replace(link, "", 1)
    return sum(_x_char_weight(char) for char in rest) + len(links) * X_LINK_WEIGHT


def _x_char_weight(char: str) -> int:
    code = ord(char)
    if code <= 4351 or 8192 <= code <= 8205 or 8208 <= code <= 8223 or 8242 <= code <= 8247:
        return 1
    return 2


def x_caption(offer: Offer, url: str, whatsapp: str | None = None) -> str:
    """280 weighted characters. A link counts as 23. Price and link stay."""
    tags = " ".join(hashtags_for(offer.category)[:2])
    optional = [("tags", tags), ("category", offer.category)]

    def build(name: str, keep: set[str]) -> str:
        lines = [name]
        if "category" in keep and offer.category:
            lines.append(offer.category)
        lines.extend([offer.price_label, url])
        if "tags" in keep and tags:
            lines.append(tags)
        return "\n".join(lines)

    keep = {key for key, text in optional if text}
    name = offer.name
    text = build(name, keep)
    while x_weight(text) > X_LIMIT and keep:
        keep.discard(next(key for key, _text in optional if key in keep))
        text = build(name, keep)
    while x_weight(text) > X_LIMIT and len(name) > 1:
        name = name[: max(len(name) - 5, 1)].rstrip() + "…"
        text = build(name, keep)
    return text


def tiktok_title(offer: Offer) -> str:
    name = offer.name or ""
    if len(name) <= TIKTOK_TITLE_LIMIT:
        return name
    return name[: TIKTOK_TITLE_LIMIT - 1].rstrip() + "…"


def tiktok_description(offer: Offer, url: str, whatsapp: str | None = None) -> str:
    body = instagram_caption(offer, url, whatsapp)
    rest = body.split("\n", 1)[1] if "\n" in body else ""
    return rest[:TIKTOK_DESCRIPTION_LIMIT]


def caption_for(channel: str, offer: Offer, url: str, whatsapp: str | None = None) -> str:
    if channel == "threads":
        return threads_caption(offer, url, whatsapp)
    if channel == "instagram":
        return instagram_caption(offer, url, whatsapp)
    if channel == "x":
        return x_caption(offer, url, whatsapp)
    if channel == "tiktok":
        return tiktok_title(offer) + "\n" + tiktok_description(offer, url, whatsapp)
    return facebook_caption(offer, url, whatsapp)


def photo_limit(channel: str, chosen: int) -> int:
    cap = PHOTO_CAP.get(channel, 10)
    return max(1, min(int(chosen or 1), cap, 10))


def is_transient(code: str, status: int) -> bool:
    if status == 0 or status >= 500:
        return True
    return str(code) in TRANSIENT_CODES
