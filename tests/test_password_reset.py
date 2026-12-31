"""Forgotten password: an emailed code, then a new password, without telling anyone which emails have accounts."""

import re
from datetime import datetime, timedelta

import pytest

from auth.utils import verify_password
from database.models import User
from services import mailer


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(mailer, "ready", lambda db: True)
    monkeypatch.setattr(mailer, "send", lambda db, to, subject, text: sent.append((to, subject, text)))
    return sent


def code_in(outbox):
    return re.search(r"\b\d{6}\b", outbox[-1][2]).group()


def user(env, uid="other"):
    db = env.db()
    row = db.get(User, uid)
    db.expunge(row)
    db.close()
    return row


def change(env, uid="other", **values):
    db = env.db()
    for key, value in values.items():
        setattr(db.get(User, uid), key, value)
    db.commit()
    db.close()


def forgot(env, email="other@example.test"):
    return env.client.post("/api/auth/password/forgot", json={"email": email})


def reset(env, code, password="new-password-1", email="other@example.test"):
    return env.client.post("/api/auth/password/reset", json={"email": email, "code": code, "password": password})


def test_the_emailed_code_sets_a_new_password_and_signs_in(env, outbox):
    r = forgot(env, "Other@Example.test")
    assert r.status_code == 200 and r.json()["sent"] is True
    assert outbox[-1][0] == "other@example.test"
    r = reset(env, code_in(outbox))
    assert r.status_code == 200, r.text
    assert r.json()["access_token"]
    row = user(env)
    assert verify_password("new-password-1", row.password_hash)
    assert row.password_reset_hash is None
    assert row.email_verified_at is not None


def test_a_code_works_once(env, outbox):
    forgot(env)
    code = code_in(outbox)
    assert reset(env, code).status_code == 200
    assert reset(env, code, password="another-pass").status_code == 400
    assert verify_password("new-password-1", user(env).password_hash)


def test_unknown_emails_get_the_same_answer_and_no_email(env, outbox):
    known, unknown = forgot(env), forgot(env, "nobody@example.test")
    assert known.json() == unknown.json()
    assert [to for to, _, _ in outbox] == ["other@example.test"]
    assert reset(env, "123456", email="nobody@example.test").json()["detail"] == reset(env, "123456").json()["detail"]


def test_a_wrong_code_counts_and_five_wrong_tries_end_it(env, outbox):
    forgot(env)
    code = code_in(outbox)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert reset(env, wrong).status_code == 400
    assert reset(env, code).status_code == 400  # even the right one, now
    assert user(env).password_hash == "x"  # the seeded password, unchanged


def test_a_code_runs_out_after_30_minutes(env, outbox):
    forgot(env)
    change(env, password_reset_expires_at=datetime.utcnow() - timedelta(seconds=1))
    assert reset(env, code_in(outbox)).status_code == 400


def test_short_passwords_are_refused(env, outbox):
    forgot(env)
    r = reset(env, code_in(outbox), password="short")
    assert r.status_code == 400 and "8 characters" in r.json()["detail"]
    assert user(env).password_reset_hash is not None  # the code still works for a proper try


def test_one_email_a_minute_and_five_a_day_with_the_same_answer(env, outbox):
    assert forgot(env).status_code == 200
    assert forgot(env).json()["sent"] is True
    assert len(outbox) == 1
    change(env, password_reset_sent_at=datetime.utcnow() - timedelta(minutes=2), password_reset_sends=5)
    assert forgot(env).json()["sent"] is True
    assert len(outbox) == 1
    change(env, password_reset_sent_at=datetime.utcnow() - timedelta(hours=25))
    forgot(env)
    assert len(outbox) == 2


def test_a_new_code_replaces_the_old_one(env, outbox):
    forgot(env)
    first = code_in(outbox)
    change(env, password_reset_sent_at=datetime.utcnow() - timedelta(minutes=2))
    forgot(env)
    second = code_in(outbox)
    if first != second:
        assert reset(env, first).status_code == 400
    assert reset(env, second).status_code == 200


def test_too_many_requests_from_one_place_are_slowed(env, outbox):
    for n in range(10):
        forgot(env, f"x{n}@example.test")
    assert forgot(env).status_code == 429


def test_no_email_service_means_a_plain_refusal(env, monkeypatch):
    monkeypatch.setattr(mailer, "ready", lambda db: False)
    assert forgot(env).status_code == 503


def test_a_failed_send_leaves_no_code_that_works(env, monkeypatch):
    monkeypatch.setattr(mailer, "ready", lambda db: True)

    def fail(db, to, subject, text):
        raise mailer.MailError("down")

    monkeypatch.setattr(mailer, "send", fail)
    assert forgot(env).status_code == 200
    assert user(env).password_reset_hash is None
