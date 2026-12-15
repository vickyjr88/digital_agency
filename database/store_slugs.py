"""Readable store addresses: /shop/store/drip-emporium instead of /shop/store/<uuid>.

A store's slug comes from its brand name and is set once. Renaming the brand keeps the old slug,
so links that were shared or indexed keep working. The id keeps opening the store too: the shop
answers an id address with a permanent redirect to the slug address.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote

from sqlalchemy import event, text

MAX_LENGTH = 100
# A uuid is never a slug, so the two kinds of address cannot meet.
UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
# Words that are already paths under /shop.
RESERVED = {"p", "i", "store", "stores", "payment", "wishlist", "digital-library"}


def slugify(name: str | None) -> str:
    """'Drip Emporium Store' -> 'drip-emporium-store'. Accents are dropped, not the letters."""
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    slug = slug[:MAX_LENGTH].rstrip("-")
    if not slug or slug in RESERVED or UUID.match(slug):
        slug = f"store-{slug}" if slug else "store"
    return slug


def unique_slug(taken, name: str | None) -> str:
    """The first free slug for this name: drip-emporium, then drip-emporium-2, and so on.

    taken(slug) answers whether another store already has the slug.
    """
    base = slugify(name)
    slug, number = base, 1
    while taken(slug):
        number += 1
        suffix = f"-{number}"
        slug = base[: MAX_LENGTH - len(suffix)].rstrip("-") + suffix
    return slug


def key(profile) -> str:
    """What goes in the address: the slug, or the id for a store saved before slugs existed."""
    return getattr(profile, "slug", None) or profile.id


def path(profile) -> str:
    return f"/shop/store/{quote(key(profile), safe='')}"


def find(query, model, value: str):
    """Filter a BrandProfile query to the store this address names, by slug or by id."""
    value = (value or "").strip()
    if UUID.match(value):
        return query.filter(model.id == value)
    return query.filter((model.slug == value.lower()) | (model.id == value))


def fill(connection) -> int:
    """Give every store without a slug one from its brand name, oldest first (-2, -3 for repeats).

    Run on every deploy, after the slug column exists. Stores that have a slug keep it.
    """
    rows = connection.execute(text(
        "SELECT bp.id, b.name FROM brand_profiles bp LEFT JOIN brands b ON b.id = bp.brand_id "
        "WHERE bp.slug IS NULL OR bp.slug = '' ORDER BY bp.created_at, bp.id"
    )).fetchall()
    used = {row[0] for row in connection.execute(text(
        "SELECT slug FROM brand_profiles WHERE slug IS NOT NULL AND slug <> ''"
    ))}
    for profile_id, name in rows:
        slug = unique_slug(lambda candidate: candidate in used, name)
        used.add(slug)
        connection.execute(text("UPDATE brand_profiles SET slug = :slug WHERE id = :id"), {"slug": slug, "id": profile_id})
    connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_brand_profiles_slug ON brand_profiles (slug)"))
    return len(rows)


def _taken_on(connection, exclude_id: str | None, pending: set):
    def taken(slug: str) -> bool:
        if slug in pending:
            return True
        row = connection.execute(
            text("SELECT id FROM brand_profiles WHERE slug = :slug"), {"slug": slug}
        ).first()
        return row is not None and row[0] != exclude_id
    return taken


def _pending(connection) -> set:
    """Slugs handed out in this transaction but maybe not written yet (one flush can save two stores)."""
    transaction = connection.get_transaction()
    store = connection.info.get("store_slugs")
    if not store or store[0] is not transaction:
        store = (transaction, set())
        connection.info["store_slugs"] = store
    return store[1]


def assign(connection, profile) -> None:
    if getattr(profile, "slug", None):
        return
    name = None
    if getattr(profile, "brand_id", None):
        row = connection.execute(text("SELECT name FROM brands WHERE id = :id"), {"id": profile.brand_id}).first()
        name = row[0] if row else None
    pending = _pending(connection)
    profile.slug = unique_slug(_taken_on(connection, profile.id, pending), name)
    pending.add(profile.slug)


def listen(model) -> None:
    @event.listens_for(model, "before_insert")
    def _before_insert(_mapper, connection, target):
        assign(connection, target)

    @event.listens_for(model, "before_update")
    def _before_update(_mapper, connection, target):
        # A store saved before slugs existed gets one the next time it is saved.
        assign(connection, target)
