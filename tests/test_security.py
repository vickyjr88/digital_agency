"""What an outsider tried on 7 December 2026, and the doors next to it."""

from datetime import datetime

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

import database.affiliate_models as am
import server
from auth.dependencies import get_current_user
from database.models import ExternalService, User, UserRole
from routers import orders

PASSWORD = "a-long-test-password"


@pytest.fixture()
def app(env):
    """The whole API on the test database."""
    def get_db():
        s = env.db()
        try:
            yield s
        finally:
            s.close()

    server.app.dependency_overrides[server.get_db] = get_db

    class App:
        client = TestClient(server.app)
        db = env.db

        def login(self, user_id):
            def signed_in(db=Depends(server.get_db)):  # the same database session the route uses
                return db.get(User, user_id)

            server.app.dependency_overrides[get_current_user] = signed_in
            server.app.dependency_overrides[server.get_current_user] = signed_in

    s = env.db()
    s.add(User(id="boss", email="boss@example.test", password_hash="x", name="boss", role=UserRole.ADMIN))
    s.add(User(id="faker", email="faker@example.test", password_hash="x", name="faker", user_type="admin"))
    s.add(ExternalService(name="Partner", api_key="dex_secretsecretsecret"))
    s.get(am.Product, "ebook").digital_file_key = "digital-products/ebook/book.pdf"
    s.commit()
    s.close()
    yield App()
    server.app.dependency_overrides.clear()


def test_nobody_can_sign_up_as_admin(app):
    body = {"email": "new@example.com", "password": PASSWORD, "name": "New", "user_type": "admin"}
    assert app.client.post("/api/auth/register", json=body).status_code == 422
    body["user_type"] = "influencer"
    assert app.client.post("/api/auth/register", json=body).status_code == 200


def test_nobody_can_turn_their_account_into_an_admin(app):
    app.login("other")
    assert app.client.put("/api/auth/profile", json={"user_type": "admin"}).status_code == 403
    assert app.client.put("/api/auth/profile", json={"user_type": "influencer"}).status_code == 200


def test_saving_a_profile_with_the_current_type_still_works(app):
    app.login("boss")
    held = app.client.get("/api/auth/me").json()["user_type"]
    r = app.client.put("/api/auth/profile", json={"name": "The Boss", "user_type": held})
    assert r.status_code == 200, r.text


ADMIN_ONLY = [
    "/api/v2/admin/withdrawals/pending", "/api/v2/admin/withdrawals/history", "/api/v2/wallet/admin/transactions",
    "/api/v2/wallet/admin/pending-withdrawals", "/api/v2/campaigns/admin", "/api/v2/disputes/admin/all",
    "/api/v2/influencers/admin", "/api/v2/packages/admin", "/api/v2/bids/admin/all", "/api/admin/orders",
    "/api/admin/users", "/api/affiliate-analytics/admin/affiliate-stats", "/api/products/admin/all-products",
    "/api/orders/admin/all", "/api/external", "/api/content",
]


@pytest.mark.parametrize("path", ADMIN_ONLY)
def test_an_admin_account_type_without_the_role_gets_nowhere(app, path):
    app.login("faker")
    assert app.client.get(path).status_code == 403, path


@pytest.mark.parametrize("path", [p for p in ADMIN_ONLY if p != "/api/content"])
def test_the_real_admin_still_gets_in(app, path):
    app.login("boss")
    assert app.client.get(path).status_code == 200, path


def test_access_keys_cannot_be_listed_made_or_removed_by_the_public(app):
    for call in (app.client.get("/api/external"), app.client.post("/api/external/register-app?name=Intruder"),
                 app.client.delete("/api/external/anything"), app.client.get("/api/content")):
        assert call.status_code in (401, 403)
    app.login("other")
    assert app.client.post("/api/external/register-app?name=Intruder").status_code == 403
    assert app.db().query(ExternalService).count() == 1


def test_an_existing_key_is_never_sent_again(app):
    app.login("boss")
    listed = app.client.get("/api/external")
    assert "secretsecret" not in listed.text
    assert listed.json()[0]["key_hint"] == "dex_sec…cret"


CUSTOMER = {"customer_name": "Ann", "customer_email": "a@example.com", "customer_phone": "+254700000000"}


def test_a_paid_download_cannot_be_ordered_for_free(app):
    r = app.client.post("/api/orders/place", json={"product_id": "ebook", "quantity": 1, **CUSTOMER})
    assert r.status_code == 400 and r.json()["detail"] == "Digital products are paid for at checkout"
    assert app.db().query(am.Order).count() == 0


def pay(monkeypatch, amount, currency="KES", quantity=1):
    class Paystack:
        def verify_transaction(self, reference):
            return {"status": True, "data": {"status": "success", "amount": amount, "currency": currency,
                                             "customer": {"email": "a@example.com"},
                                             "metadata": {"product_id": "ebook", "quantity": quantity, **CUSTOMER}}}

    monkeypatch.setattr(orders, "PaystackService", Paystack)
    monkeypatch.setattr(orders, "generate_download_url", lambda key: "https://files.example.test/book")


@pytest.mark.parametrize("amount,currency,quantity", [(100, "KES", 1), (10000, "NGN", 1), (10000, "KES", 0), (10000, "KES", 3)])
def test_a_payment_that_is_too_small_gets_no_book(app, monkeypatch, amount, currency, quantity):
    pay(monkeypatch, amount, currency, quantity)
    r = app.client.get("/api/orders/verify-payment/ref-1")
    assert r.status_code == 400, r.text
    assert app.db().query(am.Order).count() == 0


def test_a_full_payment_still_delivers_the_book(app, monkeypatch):
    pay(monkeypatch, 10000)  # the book costs KES 100
    r = app.client.get("/api/orders/verify-payment/ref-2")
    assert r.status_code == 200, r.text
    assert r.json()["download_url"] == "https://files.example.test/book"


def test_purchases_are_only_shown_to_their_owner(app):
    for path in ("/api/orders/my-orders", "/api/digital-products/my-purchases"):
        assert app.client.get(path, params={"email": "owner@example.test"}).status_code in (401, 403)
    app.login("other")
    for path in ("/api/orders/my-orders", "/api/digital-products/my-purchases"):
        assert app.client.get(path, params={"email": "OTHER@example.test"}).status_code == 403  # not confirmed yet
    db = app.db()
    db.get(User, "other").email_verified_at = datetime.utcnow()
    db.commit()
    db.close()
    app.login("other")
    for path in ("/api/orders/my-orders", "/api/digital-products/my-purchases"):
        assert app.client.get(path, params={"email": "owner@example.test"}).status_code == 403
        assert app.client.get(path, params={"email": "OTHER@example.test"}).status_code == 200


@pytest.mark.parametrize("amount,who", [(2900, "other"), (999900, "owner")])
def test_a_subscription_needs_your_own_full_payment(app, monkeypatch, amount, who):
    class Paystack:
        get_plan_details = staticmethod(server.PaystackService.get_plan_details)

        def verify_transaction(self, reference):
            return {"status": True, "data": {"status": "success", "amount": amount, "currency": "KES",
                                             "metadata": {"plan_id": "agency", "user_id": who}}}

    monkeypatch.setattr(server, "PaystackService", Paystack)
    app.login("other")
    assert app.client.get("/api/billing/verify/ref-3").status_code == 400
    assert str(app.db().get(User, "other").subscription_tier).lower().find("agency") < 0
