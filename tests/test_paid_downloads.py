"""Who may download a paid file: the signed-in buyer, or the confirmed owner of the address."""

from datetime import datetime

import pytest

import database.affiliate_models as am
from auth.dependencies import get_optional_current_user
from database.models import User
from routers import orders, products


@pytest.fixture
def paid(env, monkeypatch):
    """A card payment that succeeds, and file links that need no storage."""
    started = {}

    class Paystack:
        def initialize_transaction(self, **kw):
            started.update(kw)
            return {"status": True, "data": {"reference": "PAY-1", "authorization_url": "https://pay.invalid"}}

        def verify_transaction(self, reference):
            return {"status": True, "data": {"status": "success", "amount": 10000, "currency": "KES",
                                             "customer": {"email": started["email"]}, "metadata": started["metadata"]}}

    monkeypatch.setattr(orders, "PaystackService", Paystack)
    monkeypatch.setattr(orders, "generate_download_url", lambda key: "https://files.invalid/book")
    monkeypatch.setattr(products, "generate_download_url", lambda key: "https://files.invalid/book")
    db = env.db()
    db.get(am.Product, "ebook").digital_file_key = "books/ebook.pdf"
    db.commit()
    db.close()


def buy(env, signed_in_as=None, email="buyer@example.com"):
    if signed_in_as:
        db = env.db()
        user = db.get(User, signed_in_as)
        db.close()
        env.client.app.dependency_overrides[get_optional_current_user] = lambda: user
    body = {"product_id": "ebook", "quantity": 1, "customer_name": "Buyer", "customer_phone": "+254712345678",
            "customer_email": email}
    assert env.client.post("/api/orders/initialize-payment", json=body).status_code == 200
    done = env.client.get("/api/orders/verify-payment/PAY-1")
    assert done.status_code == 200, done.text
    return done.json()["order_id"]


def download(env, order_id):
    return env.client.get(f"/api/products/ebook/download-file?order_id={order_id}").status_code


def own_and_confirm(env, user_id, email="buyer@example.com"):
    db = env.db()
    user = db.get(User, user_id)
    user.email, user.email_verified_at = email, datetime.utcnow()
    db.commit()
    db.close()


def test_a_signed_in_buyer_downloads_without_confirming_anything(env, paid):
    order_id = buy(env, signed_in_as="other", email="a-different-address@example.com")
    env.login("other")
    assert download(env, order_id) == 200
    env.login("creator")
    assert download(env, order_id) == 403


def test_a_guest_purchase_needs_the_address_confirmed(env, paid):
    order_id = buy(env)
    env.login("other")
    assert download(env, order_id) == 403
    own_and_confirm(env, "other")
    env.login("other")
    assert download(env, order_id) == 200
