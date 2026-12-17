"""A signed-in shopper's wishlist is kept on their account."""

from database.affiliate_models import Product
from routers import wishlist


def ids(env):
    return [i["product_id"] for i in env.client.get("/api/me/wishlist").json()]


def test_saving_and_removing_a_product(env):
    env.login("other")
    assert ids(env) == []
    assert env.client.put("/api/me/wishlist/priced", json={"affiliate_code": "C-priced"}).json() == {"saved": True}
    env.client.put("/api/me/wishlist/unpriced")
    found = env.client.get("/api/me/wishlist").json()
    assert [i["product_id"] for i in found] == ["unpriced", "priced"]  # newest first
    assert found[1]["affiliate_code"] == "C-priced"
    assert found[1]["name"] == "priced item"

    # Saving again changes nothing.
    env.client.put("/api/me/wishlist/priced")
    assert ids(env) == ["unpriced", "priced"]

    assert env.client.delete("/api/me/wishlist/priced").status_code == 204
    assert ids(env) == ["unpriced"]
    assert env.client.delete("/api/me/wishlist/priced").status_code == 204  # already gone is fine


def test_each_shopper_sees_only_their_own(env):
    env.login("other")
    env.client.put("/api/me/wishlist/priced")
    env.login("creator")
    assert ids(env) == []
    env.client.delete("/api/me/wishlist/priced")  # cannot remove someone else's
    env.login("other")
    assert ids(env) == ["priced"]


def test_an_unknown_product_cannot_be_saved(env):
    env.login("other")
    assert env.client.put("/api/me/wishlist/nope").status_code == 404
    assert ids(env) == []


def test_the_browser_wishlist_moves_into_the_account_on_sign_in(env):
    env.login("other")
    env.client.put("/api/me/wishlist/second")
    browser = [{"product_id": "ebook"}, {"product_id": "priced", "affiliate_code": "C-priced"},
               {"product_id": "gone"}, {"product_id": "second"}, {"product_id": "ebook"}]
    merged = env.client.post("/api/me/wishlist/merge", json={"items": browser}).json()
    # Unknown products are skipped, repeats count once, and what was already saved stays as it was.
    assert sorted(i["product_id"] for i in merged) == ["ebook", "priced", "second"]
    assert {i["product_id"]: i["affiliate_code"] for i in merged}["priced"] == "C-priced"
    # Merging the same list again adds nothing.
    again = env.client.post("/api/me/wishlist/merge", json={"items": browser}).json()
    assert len(again) == 3


def test_a_full_wishlist_says_so(env, monkeypatch):
    monkeypatch.setattr(wishlist, "LIMIT", 2)
    env.login("other")
    env.client.put("/api/me/wishlist/priced")
    env.client.put("/api/me/wishlist/unpriced")
    full = env.client.put("/api/me/wishlist/second")
    assert full.status_code == 409
    assert "full" in full.json()["detail"]
    # Merging fills only the room left.
    env.client.delete("/api/me/wishlist/unpriced")
    merged = env.client.post("/api/me/wishlist/merge", json={"items": [{"product_id": "second"}, {"product_id": "ebook"}]}).json()
    assert len(merged) == 2


def test_a_product_taken_down_drops_out_of_the_list(env):
    env.login("other")
    env.client.put("/api/me/wishlist/priced")
    env.client.put("/api/me/wishlist/second")
    s = env.db()
    s.query(Product).filter_by(id="second").delete()  # Postgres removes the saved row too; SQLite does not
    s.commit()
    s.close()
    assert ids(env) == ["priced"]


def test_signing_in_is_required(env):
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    app = FastAPI()
    app.include_router(wishlist.router)
    client = TestClient(app)
    assert client.get("/api/me/wishlist").status_code in (401, 403)
    assert client.put("/api/me/wishlist/priced").status_code in (401, 403)
