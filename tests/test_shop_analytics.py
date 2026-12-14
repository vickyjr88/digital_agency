"""What shoppers do is counted without saying who, and added up for the team."""

from datetime import datetime, timedelta

import database.affiliate_models as am
from database.models import User, UserRole
from services.shop_analytics import clean_term

PHONE = {"user-agent": "Mozilla/5.0 (iPhone)"}


def send(env, **action):
    return env.client.post("/api/events", json=action, headers=PHONE)


def report(env, role=UserRole.ADMIN, **params):
    session = env.db()
    if not session.get(User, "staff"):
        session.add(User(id="staff", email="staff@example.test", password_hash="x", name="Staff", role=role))
        session.commit()
    session.close()
    env.login("staff")
    response = env.client.get("/api/admin/shop-analytics", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_actions_are_counted_against_the_product_and_its_store(env):
    for kind in ("view", "view", "whatsapp", "cart"):
        assert send(env, kind=kind, product_id="priced", detail="order").status_code == 204
    send(env, kind="whatsapp", brand_profile_id="bp2", detail="store")
    found = report(env)
    assert found["shoppers"]["totals"] == {"view": 2, "whatsapp": 2, "cart": 1, "search": 0, "wishlist": 0, "share": 0}
    assert found["shoppers"]["whatsapp_by_button"] == {"order": 1, "store": 1}
    top = found["top_products"][0]
    assert (top["id"], top["views"], top["whatsapp"], top["cart"]) == ("priced", 2, 1, 1)
    stores = {s["id"]: s for s in found["stores"]}
    assert stores["bp1"]["views"] == 2 and stores["bp2"]["whatsapp"] == 1
    assert found["daily"][-1]["views"] == 2 and len(found["daily"]) == 30
    assert found["counting_since"] and not found["shoppers"]["comparable"]


def test_searches_that_found_nothing_are_listed_and_kept_clean(env):
    send(env, kind="search", detail="  PlayStation   6 ", results=0)
    send(env, kind="search", detail="laptop", results=12)
    send(env, kind="search", detail="laptop", results=12)
    searches = report(env)["searches"]
    assert [(t["term"], t["count"]) for t in searches["top"]] == [("laptop", 2), ("playstation 6", 1)]
    assert [t["term"] for t in searches["empty"]] == ["playstation 6"]
    assert clean_term("call me 0712 345 678 or a@b.co") == "call me or"
    assert clean_term("rtx 4070 16gb") == "rtx 4070 16gb"


def test_robots_and_made_up_products_are_not_counted(env):
    env.client.post("/api/events", json={"kind": "view", "product_id": "priced"},
                    headers={"user-agent": "Googlebot/2.1"})
    assert send(env, kind="view", product_id="no-such").status_code == 204
    assert send(env, kind="view").status_code == 204
    assert send(env, kind="buy", product_id="priced").status_code == 422
    assert report(env)["shoppers"]["totals"]["view"] == 0


def test_a_flood_is_slowed_down(env):
    statuses = {send(env, kind="view", product_id="priced").status_code for _ in range(130)}
    assert statuses == {204, 429}


def test_orders_count_a_cart_once_and_show_what_is_waiting(env):
    session = env.db()
    old = datetime.utcnow() - timedelta(days=3)

    def order(number, group, status, total, channel="whatsapp", paid=None, at=None):
        session.add(am.Order(
            id=number, order_number=number, order_group=group, channel=channel, product_id="priced",
            brand_profile_id="bp1", quantity=1, customer_name="C", customer_email="", customer_phone="+254700000000",
            unit_price=total, total_amount=total, status=status, payment_reference=paid, created_at=at or datetime.utcnow(),
        ))

    order("a1", "A", "pending", 100, at=old)
    order("a2", "A", "pending", 0, at=old)
    order("b1", "B", "fulfilled", 500)
    order("c1", None, "fulfilled", 100, channel=None, paid="ref-1")
    order("d1", None, "cancelled", 900)
    session.commit()
    session.close()

    found = report(env)
    orders = found["orders"]
    assert (orders["total"], orders["completed"], orders["completed_value"]) == (4, 2, 600)
    assert orders["by_channel"] == {"whatsapp": 3, "online": 1, "form": 0}
    assert (orders["waiting"], orders["awaiting_price"]) == (1, 1)
    assert orders["top"][0]["quantity"] == 4                      # the cancelled one is left out
    assert {s["id"]: s for s in found["stores"]}["bp1"]["sales"] == 600


def test_money_is_only_for_those_who_look_after_it(env):
    found = report(env, role=UserRole.OPERATIONS)
    assert found["money"] is False
    assert "completed_value" not in found["orders"] and "subscriptions" not in found["platform"]
    assert all("sales" not in s for s in found["stores"])


def test_catalogue_gaps(env):
    store = {s["id"]: s for s in report(env)["stores"]}["bp1"]
    assert (store["products"], store["price_on_request"], store["no_photo"]) == (3, 1, 3)


def test_shoppers_cannot_read_the_report(env):
    env.login("owner")
    assert env.client.get("/api/admin/shop-analytics").status_code == 403


def test_saves_and_shares_are_counted_against_the_product(env):
    for body in (
        {"kind": "wishlist", "product_id": "priced"},
        {"kind": "share", "product_id": "priced", "detail": "facebook"},
        {"kind": "share", "product_id": "priced", "detail": "somewhere-else"},
        {"kind": "share"},          # no product: dropped
        {"kind": "wishlist"},
    ):
        assert env.client.post("/api/events", json=body, headers={"user-agent": "Mozilla/5.0"}).status_code == 204
    found = report(env)
    assert found["shoppers"]["totals"]["wishlist"] == 1
    assert found["shoppers"]["totals"]["share"] == 2
    line = next(p for p in found["top_products"] if p["id"] == "priced")
    assert (line["saved"], line["shared"]) == (1, 2)


def test_listing_particular_products_skips_ones_no_longer_sold(env):
    found = env.client.get("/api/products/", params={"ids": "priced,unpriced,gone", "page_size": 10})
    assert found.status_code == 200
    assert sorted(p["id"] for p in found.json()) == ["priced", "unpriced"]
    assert env.client.get("/api/products/", params={"ids": ""}).json() == []
