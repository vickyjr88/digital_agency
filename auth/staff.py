"""Who on the Dexter team may do what. This table is the only place that decides it.

Staff are told apart by `User.role`, which only an owner can change. Sellers and creators are not staff:
they reach their own stores, campaigns and links through ownership checks in the routes themselves.
"""
from fastapi import Depends, HTTPException, status

from auth.dependencies import get_current_user

OWNER, OPERATIONS, FINANCE = "admin", "operations", "finance"
STAFF_ROLES = (OWNER, OPERATIONS, FINANCE)

EVERYONE = frozenset(STAFF_ROLES)
RUNNING_THE_PLATFORM = frozenset({OWNER, OPERATIONS})

AREAS = {
    "overview": EVERYONE,                       # headline numbers (money figures need "money")
    "users": EVERYONE,                          # look people up
    "users.manage": RUNNING_THE_PLATFORM,       # remove accounts
    "catalogue": RUNNING_THE_PLATFORM,          # products, categories, storefronts
    "orders": EVERYONE,                         # see orders
    "orders.manage": RUNNING_THE_PLATFORM,      # move them along, resend downloads
    "marketplace": RUNNING_THE_PLATFORM,        # creators, campaigns, bids, content, disputes, packages
    "delivery": RUNNING_THE_PLATFORM,           # Tumanasi riders and deliveries
    "push": RUNNING_THE_PLATFORM,               # write, test and send push notifications to app users
    "money": frozenset({OWNER, FINANCE}),       # wallets, withdrawals, payments, subscriptions
    "keys": frozenset({OWNER}),                 # access keys for other applications
    "team": frozenset({OWNER}),                 # who is staff
}


def role_of(user) -> str:
    role = getattr(user, "role", None)
    return str(getattr(role, "value", role) or "").lower()


def is_staff(user) -> bool:
    return role_of(user) in STAFF_ROLES


def can(user, area: str) -> bool:
    return role_of(user) in AREAS[area]


def areas_of(user) -> list:
    return [area for area, roles in AREAS.items() if role_of(user) in roles]


def require_area(area: str):
    """Route dependency: signed in, and on the team that looks after this area."""
    if area not in AREAS:
        raise ValueError(f"Unknown admin area {area!r}")

    async def check(current_user=Depends(get_current_user)):
        if not can(current_user, area):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Your role does not include this")
        return current_user

    check.area = area
    return check
