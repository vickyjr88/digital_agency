"""Typo-tolerant search over the public catalogue: products, stores and categories.

The catalogue is small enough to match in Python, so this needs no database
extension. An index of the words in the active products is kept in memory and
rebuilt when a product changes.
"""

import re
import threading
import time
import unicodedata

from sqlalchemy import func
from sqlalchemy.orm import joinedload

from database.affiliate_models import BrandProfile, Product

# Words that say nothing about what someone is looking for.
FILLER = {"a", "an", "and", "for", "in", "of", "on", "the", "to", "with"}
REBUILD_SECONDS = 300
MAX_WORDS = 8


def words(text):
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.findall(r"[a-z0-9]+", plain)


def with_joins(found):
    """The words, plus neighbours joined, so "airmax" finds "Air Max"."""
    return (set(found) - FILLER) | {a + b for a, b in zip(found, found[1:])}


def singular(word):
    if len(word) > 4 and word.endswith(("ches", "shes", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def typos_allowed(word):
    # A wrong digit is a different model, not a typo.
    if len(word) < 4 or word.isdigit():
        return 0
    return 1 if len(word) < 8 else 2


def distances(word, term):
    """Edits (swapped neighbours count once) from `word` to each prefix of `term`."""
    before, previous = None, list(range(len(term) + 1))
    for i, a in enumerate(word, 1):
        row = [i]
        for j, b in enumerate(term, 1):
            cost = min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + (a != b))
            if i > 1 and j > 1 and a == term[j - 2] and word[i - 2] == b:
                cost = min(cost, before[j - 2] + 1)
            row.append(cost)
        before, previous = previous, row
    return previous


def similarity(word, term):
    if term == word:
        return 1.0
    if term.startswith(word):
        return 0.9
    base = singular(word)
    if base != word and term.startswith(base):
        return 0.85
    if len(word) >= 4 and word in term:
        # "watch" means "smartwatch" too; a match buried mid-word is much weaker.
        return 0.85 if term.endswith((word, word + "s")) else 0.6
    allowed = typos_allowed(word)
    if not allowed:
        return 0
    # Typos seldom change the first letter, and requiring it keeps "nike" from finding "bike".
    if term[0] != word[0] and term[:2] != word[1] + word[0]:
        return 0
    # "forx" is a slip for "forex", not for "for" or "fox".
    if len(term) < max(4, len(word) - allowed):
        return 0
    row = distances(word, term[:len(word) + allowed])
    if len(term) <= len(word) + allowed and row[len(term)] <= allowed:
        return 0.75 - 0.1 * row[len(term)]
    # "wach" is a slip for "watches" as much as for "watch".
    one = singular(term)
    if one != term and len(one) <= len(word) + allowed and distances(word, one)[len(one)] <= allowed:
        return 0.7 - 0.1 * distances(word, one)[len(one)]
    # A typo in a word that is still being typed.
    if len(word) >= 5:
        best = min(row[len(word) - allowed:])
        if best <= allowed:
            return 0.6 - 0.1 * best
    return 0


def matching_terms(word, vocabulary):
    """The catalogue words that `word` may stand for, each with how close it is.

    Guesses are only made when the word matches nothing as typed.
    """
    found = {}
    for term in vocabulary:
        score = similarity(word, term)
        if score:
            found[term] = score
    if any(score >= 0.85 for score in found.values()):
        return {term: score for term, score in found.items() if score >= 0.85}
    return found


class Entry:
    def __init__(self, key, name, context="", body="", **extra):
        self.key = key
        self.name = " ".join(words(name))
        self.title = with_joins(words(name))
        self.context = with_joins(words(context))
        self.body = set(words(body))
        self.__dict__.update(extra)


def rank(entries, query, every_word=False, written=frozenset()):
    """(score, entry) for the entries that match, best first; ties keep their order.

    With `every_word`, an entry must match all the words. `written` holds words that
    exist in the catalogue's text, so that they are never treated as typos.
    """
    asked = words(query)[:MAX_WORDS]
    asked = [w for w in asked if w not in FILLER] or asked
    if not asked:
        return []
    vocabulary = set().union(*(e.title | e.context for e in entries)) if entries else set()
    body_vocabulary = set().union(*(e.body for e in entries)) if entries else set()
    lookups = []
    for word in asked:
        close = matching_terms(word, vocabulary)
        # "boots" is a real word in a description, so do not read it as "books".
        if word in written or word in body_vocabulary:
            close = {term: score for term, score in close.items() if score >= 0.6 and word in term or score >= 0.85}
        mentioned = {t for t in body_vocabulary if t.startswith(word) or t == singular(word)}
        lookups.append((close, mentioned))
    # "new balance" also finds "Newbalance".
    joined = matching_terms("".join(asked), vocabulary) if len(asked) > 1 else {}
    phrase = " ".join(words(query))

    scored = []
    for entry in entries:
        total, covered = 0.0, 0
        for close, mentioned in lookups:
            best = 0.0
            for terms, weight in ((entry.title, 1.0), (entry.context, 0.6)):
                for term in terms & close.keys():
                    best = max(best, weight * close[term])
            if best < 0.4 and not entry.body.isdisjoint(mentioned):
                best = 0.4
            if best:
                total += best
                covered += 1
        together = max((joined[t] for t in entry.title & joined.keys()), default=0)
        if together >= 0.85 and together * len(asked) > total:
            total, covered = together * len(asked), len(asked)
        if covered and (covered == len(asked) or not every_word):
            if len(asked) > 1 and phrase in entry.name:
                total += 1.0 if entry.name.startswith(phrase) else 0.5
            scored.append((covered, total, entry))

    if not scored:
        return []
    # Every word should match; if nothing has them all, take the closest (at least half).
    most = max(covered for covered, _, _ in scored)
    if most * 2 < len(asked):
        return []
    scored = [(total, entry) for covered, total, entry in scored if covered == most]
    scored.sort(key=lambda pair: -pair[0])
    return scored


class Catalogue:
    def __init__(self, db):
        rows = (
            db.query(Product.id, Product.name, Product.description, Product.category, Product.brand_profile_id)
            .filter(Product.status == "active")
            # Equal matches are listed dearest first: a laptop before a laptop bag.
            .order_by(Product.price.is_(None), Product.price.desc(), Product.created_at.desc(), Product.id)
            .all()
        )
        profiles = db.query(BrandProfile).options(joinedload(BrandProfile.brand)).all()
        names = {p.id: p.brand.name for p in profiles if p.brand}
        self.products = [
            Entry(pid, name, f"{category or ''} {names.get(store, '')}", description,
                  store=store, category=category)
            for pid, name, description, category, store in rows
        ]
        counts = {}
        for product in self.products:
            counts[product.store] = counts.get(product.store, 0) + 1
        self.written = frozenset().union(*(p.body for p in self.products))
        self.stores = [
            Entry(p.id, names[p.id], p.business_category, p.business_description,
                  label=names[p.id], category=p.business_category, count=counts[p.id])
            for p in sorted(profiles, key=lambda p: -counts.get(p.id, 0))
            if p.is_active and p.id in names and p.id in counts
        ]


_lock = threading.Lock()
_cached = {"stamp": None, "at": 0.0, "catalogue": None}


def catalogue(db):
    stamp = tuple(
        db.query(func.count(Product.id), func.max(Product.updated_at), func.max(Product.created_at))
        .filter(Product.status == "active")
        .one()
    )
    with _lock:
        if _cached["stamp"] != stamp or time.monotonic() - _cached["at"] > REBUILD_SECONDS:
            _cached.update(stamp=stamp, at=time.monotonic(), catalogue=Catalogue(db))
        return _cached["catalogue"]


def product_ids(db, query):
    """Ids of the active products matching `query`, best match first."""
    return [entry.key for _, entry in rank(catalogue(db).products, query)]


def find(db, query, store_id=None):
    """Matching product ids, stores and categories. Inside one store, no stores are offered."""
    index = catalogue(db)
    products = [p for p in index.products if not store_id or p.store == store_id]
    counts = {}
    for product in products:
        if product.category:
            counts[product.category] = counts.get(product.category, 0) + 1
    categories = [Entry(name, name, count=count) for name, count in sorted(counts.items(), key=lambda c: -c[1])]
    return {
        "product_ids": [entry.key for _, entry in rank(products, query)],
        "stores": [] if store_id else [entry for _, entry in rank(index.stores, query, True, index.written)],
        "categories": [entry for _, entry in rank(categories, query, True, index.written)],
    }
