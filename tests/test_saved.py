"""Saved products that follow a signed-in shopper, and closing a shopper account."""

import database.affiliate_models as am
from auth.utils import get_password_hash
from database.models import User


def test_saving_and_unsaving_keeps_newest_first(env):
    env.login("other")
    assert env.client.get("/api/me/saved").json() == {"product_ids": []}
    assert env.client.put("/api/me/saved/priced").status_code == 200
    assert env.client.put("/api/me/saved/second").status_code == 200
    assert env.client.put("/api/me/saved/priced").status_code == 200  # twice is fine
    assert env.client.get("/api/me/saved").json()["product_ids"] == ["second", "priced"]
    assert env.client.put("/api/me/saved/nope").status_code == 404
    env.client.delete("/api/me/saved/second")
    assert env.client.get("/api/me/saved").json()["product_ids"] == ["priced"]
    env.login("creator")
    assert env.client.get("/api/me/saved").json()["product_ids"] == []


def test_products_saved_before_signing_in_are_added_once(env):
    env.login("other")
    env.client.put("/api/me/saved/priced")
    merged = env.client.post("/api/me/saved", json={"product_ids": ["second", "priced", "gone", "unpriced"]}).json()
    assert merged["product_ids"][0] == "second" and sorted(merged["product_ids"]) == ["priced", "second", "unpriced"]


def _with_password(env, user_id, password="secret-pass"):
    s = env.db()
    s.get(User, user_id).password_hash = get_password_hash(password)
    s.commit()
    s.close()


def test_a_shopper_can_close_their_account(env):
    env.login("other")
    reference = env.client.post("/api/orders/whatsapp", json={
        "customer_name": "Buyer", "customer_phone": "0712345678",
        "items": [{"product_id": "priced", "quantity": 1}],
    }).json()["reference"]
    env.client.post("/api/me/orders/claim", json={"orders": [{"reference": reference, "phone": "0712345678"}]})
    env.client.put("/api/me/saved/priced")
    _with_password(env, "other")
    assert env.client.request("DELETE", "/api/me", json={"password": "wrong"}).status_code == 403
    assert env.client.request("DELETE", "/api/me", json={"password": "secret-pass"}).json() == {"status": "deleted"}
    s = env.db()
    assert s.get(User, "other") is None
    order = s.query(am.Order).filter(am.Order.order_group == reference).one()
    assert (order.customer_user_id, order.customer_name, order.customer_phone) == (None, "Deleted account", "")
    assert order.product_id == "priced" and float(order.total_amount) == 15000  # the store keeps its sale
    assert s.query(am.SavedProduct).count() == 0
    s.close()


def test_an_account_with_a_shop_or_creator_profile_is_closed_by_the_team(env):
    for user_id in ("owner", "creator"):
        _with_password(env, user_id)
        env.login(user_id)
        response = env.client.request("DELETE", "/api/me", json={"password": "secret-pass"})
        assert response.status_code == 409 and "info@vitaldigitalmedia.net" in response.json()["detail"]
    s = env.db()
    assert s.get(User, "owner") and s.get(User, "creator")
    s.close()
