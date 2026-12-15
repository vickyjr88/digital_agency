"""Purchases found by email address are shown only once the address is confirmed."""

import re
from datetime import datetime, timedelta

import pytest

import database.affiliate_models as am
from database.models import User
from services import mailer


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "ready", lambda db: True)
    monkeypatch.setattr(mailer, "send", lambda db, to, subject, text: sent.append((to, subject, text)))
    return sent


def an_order_by_email(env, email="other@example.test"):
    db = env.db()
    db.add(am.Order(id="bought", order_number="ORD-1", product_id="priced", brand_profile_id="bp1", quantity=1,
                    customer_name="Buyer", customer_email=email, customer_phone="0700000000",
                    unit_price=100, total_amount=100, status="pending"))
    db.commit()
    db.close()


def code_in(outbox):
    return re.search(r"\b\d{6}\b", outbox[-1][2]).group()


def change(env, **values):
    db = env.db()
    for key, value in values.items():
        setattr(db.get(User, "other"), key, value)
    db.commit()
    db.close()


def test_orders_by_email_stay_hidden_until_the_code_is_typed(env, outbox):
    an_order_by_email(env)
    env.login("other")
    assert env.client.get("/api/me/orders").json() == []
    assert env.client.get("/api/me").json()["email"] == {"address": "other@example.test", "verified": False, "can_send": True}
    assert env.client.post("/api/me/email/send-code").json()["sent_to"] == "other@example.test"
    assert outbox[-1][0] == "other@example.test"
    assert env.client.post("/api/me/email/verify", json={"code": "000000" if code_in(outbox) != "000000" else "111111"}).status_code == 400
    assert env.client.post("/api/me/email/verify", json={"code": code_in(outbox)}).json() == {"verified": True}
    assert [o["reference"] for o in env.client.get("/api/me/orders").json()] == ["ORD-1"]


def test_a_second_code_has_to_wait_and_the_day_has_a_limit(env, outbox):
    env.login("other")
    assert env.client.post("/api/me/email/send-code").status_code == 200
    assert env.client.post("/api/me/email/send-code").status_code == 429
    change(env, email_code_sent_at=datetime.utcnow() - timedelta(minutes=2), email_code_sends=8)
    assert env.client.post("/api/me/email/send-code").status_code == 429
    change(env, email_code_sent_at=datetime.utcnow() - timedelta(hours=25))
    assert env.client.post("/api/me/email/send-code").status_code == 200
    assert len(outbox) == 2


def test_a_code_dies_after_five_wrong_tries_or_with_time(env, outbox):
    env.login("other")
    env.client.post("/api/me/email/send-code")
    right = code_in(outbox)
    wrong = "000000" if right != "000000" else "111111"
    for _ in range(5):
        assert env.client.post("/api/me/email/verify", json={"code": wrong}).status_code == 400
    assert env.client.post("/api/me/email/verify", json={"code": right}).status_code == 400

    change(env, email_code_sent_at=datetime.utcnow() - timedelta(minutes=2))
    env.client.post("/api/me/email/send-code")
    change(env, email_code_expires_at=datetime.utcnow() - timedelta(seconds=1))
    assert env.client.post("/api/me/email/verify", json={"code": code_in(outbox)}).status_code == 400


def test_a_code_sent_to_one_address_does_not_confirm_another(env, outbox):
    env.login("other")
    env.client.post("/api/me/email/send-code")
    change(env, email="someone-else@example.test")
    env.login("other")
    assert env.client.post("/api/me/email/verify", json={"code": code_in(outbox)}).status_code == 400


def test_the_old_email_lookup_needs_a_confirmed_address(env, outbox):
    an_order_by_email(env)
    env.login("other")
    url = "/api/orders/my-orders?email=other@example.test"
    assert env.client.get(url).status_code == 403
    change(env, email_verified_at=datetime.utcnow())
    env.login("other")
    assert len(env.client.get(url).json()) == 1


def test_no_mail_service_says_so(env, monkeypatch):
    monkeypatch.setattr(mailer, "ready", lambda db: False)
    env.login("other")
    assert env.client.post("/api/me/email/send-code").status_code == 503
