"""A signed-in person's shops and purchases."""

import database.affiliate_models as am
from auth.dependencies import get_optional_current_user
from database.models import User


def signed_in_at_checkout(env, user_id):
    session = env.db()
    user = session.get(User, user_id)
    session.close()
    env.client.app.dependency_overrides[get_optional_current_user] = lambda: user


def checkout(env, *ids, phone="0712 345 678"):
    response = env.client.post("/api/orders/whatsapp", json={
        "customer_name": "Buyer", "customer_phone": phone,
        "items": [{"product_id": i, "quantity": 1} for i in ids],
    })
    assert response.status_code == 201, response.text
    return response.json()["reference"]


def test_an_order_placed_signed_in_shows_under_my_orders(env):
    signed_in_at_checkout(env, "other")
    reference = checkout(env, "priced", "unpriced", "second")
    env.login("other")
    found = env.client.get("/api/me/orders").json()
    assert {(o["reference"], o["store"]["name"]) for o in found} == {(reference, "Store254"), (reference, "Second Store")}
    first = next(o for o in found if o["store"]["name"] == "Store254")
    assert len(first["items"]) == 2 and first["total"] == 15000 and first["to_be_confirmed"]
    assert first["status"] == "pending" and first["store"]["whatsapp"] == "254700000001"
    env.login("creator")
    assert env.client.get("/api/me/orders").json() == []


def test_an_order_sent_before_signing_in_can_be_claimed_with_its_phone_number(env):
    reference = checkout(env, "priced")
    env.login("other")
    assert env.client.get("/api/me/orders").json() == []
    wrong = {"orders": [{"reference": reference, "phone": "0799999999"}]}
    assert env.client.post("/api/me/orders/claim", json=wrong).json() == {"claimed": 0}
    right = {"orders": [{"reference": reference, "phone": "+254712345678"}]}
    assert env.client.post("/api/me/orders/claim", json=right).json() == {"claimed": 1}
    assert [o["reference"] for o in env.client.get("/api/me/orders").json()] == [reference]
    env.login("creator")  # already someone's
    assert env.client.post("/api/me/orders/claim", json=right).json() == {"claimed": 0}


def test_summary_says_what_is_set_up(env):
    checkout(env, "priced", "second")
    env.login("owner")
    mine = env.client.get("/api/me").json()
    assert [(s["name"], s["products"], s["open_orders"]) for s in mine["shops"]] == [("Store254", 3, 1), ("Second Store", 1, 1)]
    assert mine["creator"] is None and mine["details"]["onboarded"] is False
    env.login("creator")
    theirs = env.client.get("/api/me").json()
    assert theirs["shops"] == [] and theirs["creator"] == {"id": "inf"}


def test_checkout_details_are_kept_and_the_welcome_is_remembered(env):
    env.login("other")
    assert env.client.put("/api/me/details", json={"phone": " 0712345678 ", "delivery_area": "Westlands"}).status_code == 200
    assert env.client.get("/api/me").json()["details"] == {"phone": "0712345678", "delivery_area": "Westlands", "onboarded": False}
    env.client.put("/api/me/details", json={"onboarded": True})
    assert env.client.get("/api/me").json()["details"]["onboarded"] is True


def test_a_new_product_goes_into_the_shop_the_seller_chose(env):
    env.login("owner")
    body = {"brand_profile_id": "bp2", "name": "Desk lamp", "description": "A lamp for the desk",
            "category": "Computers", "price": 900, "commission_rate": 10}
    created = env.client.post("/api/products/", json=body)
    assert created.status_code == 201, created.text
    session = env.db()
    assert session.get(am.Product, created.json()["id"]).brand_profile_id == "bp2"
    session.close()
    env.login("other")  # not their shop
    assert env.client.post("/api/products/", json=body).status_code == 400


def test_admin_overview_counts_what_is_waiting(env):
    checkout(env, "priced", "unpriced", "second")
    session = env.db()
    session.get(User, "other").role = "admin"
    session.commit()
    session.close()
    env.login("other")
    found = env.client.get("/api/admin/shop-overview")
    assert found.status_code == 200, found.text
    data = found.json()
    assert data["orders_waiting"] == 2 and data["orders_this_week"] == 1 and data["items_without_price"] == 1
    assert data["products_live"] == 4 and data["products_without_price"] == 1
    assert data["shops"] == 2 and data["empty_shops"] == []
    assert {(o["store"], o["items"]) for o in data["latest_orders"]} == {("Store254", 2), ("Second Store", 1)}
    env.login("owner")  # a seller, not on the team
    assert env.client.get("/api/admin/shop-overview").status_code == 403

