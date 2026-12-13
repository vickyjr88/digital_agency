"""A signed-in session alone cannot take an account over, and the leftover login is gone."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import server
from auth.dependencies import decode_access_token
from auth.utils import get_password_hash, verify_password
from database.models import User

OLD = "old-password-123"


@pytest.fixture()
def profile(env):
    session = env.db()
    user = session.get(User, "creator")
    user.email = "creator@example.com"
    user.password_hash = get_password_hash(OLD)
    session.commit()
    session.close()

    def get_db():
        s = env.db()
        try:
            yield s
        finally:
            s.close()

    def current_user(db=server.Depends(server.get_db)):
        return db.get(User, "creator")

    server.app.dependency_overrides[server.get_db] = get_db
    server.app.dependency_overrides[server.get_current_user] = current_user
    yield TestClient(server.app), env
    server.app.dependency_overrides.clear()


def _user(env):
    session = env.db()
    user = session.get(User, "creator")
    session.close()
    return user


def test_email_and_password_need_the_current_password(profile):
    client, env = profile
    for body in ({"password": "brand-new-pass-1"}, {"email": "taken-over@example.com"}):
        missing = client.put("/api/auth/profile", json=body)
        wrong = client.put("/api/auth/profile", json={**body, "current_password": "not-it-at-all"})
        assert missing.status_code == 400 and wrong.status_code == 400
        assert wrong.json()["detail"] == "Current password is incorrect"
    user = _user(env)
    assert user.email == "creator@example.com" and verify_password(OLD, user.password_hash)


def test_a_name_alone_needs_no_password(profile):
    client, env = profile
    answer = client.put("/api/auth/profile", json={"name": "New Name", "email": "creator@example.com"})
    assert answer.status_code == 200 and "access_token" not in answer.json()
    assert _user(env).name == "New Name"


def test_with_the_password_both_change_and_the_session_carries_on(profile):
    client, env = profile
    answer = client.put("/api/auth/profile", json={
        "email": "creator-new@example.com", "password": "brand-new-pass-1", "current_password": OLD,
    })
    assert answer.status_code == 200
    assert decode_access_token(answer.json()["access_token"]).email == "creator-new@example.com"
    user = _user(env)
    assert user.email == "creator-new@example.com" and verify_password("brand-new-pass-1", user.password_hash)


def test_the_leftover_login_is_gone(profile):
    client, _ = profile
    assert client.post("/api/login", json={"username": "admin", "password": "password"}).status_code in (404, 405)
