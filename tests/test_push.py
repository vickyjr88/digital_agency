"""Push notifications: phones sign up, the team tests a notification on their own phone, then sends it once."""
import base64
import json
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

os.environ.setdefault("SECRETS_ENCRYPTION_KEY", base64.b64encode(b"0123456789abcdef0123456789abcdef").decode())

from auth.dependencies import get_optional_current_user  # noqa: E402
from database.models import User, UserRole  # noqa: E402
from database.push_models import PushCampaign, PushDevice  # noqa: E402
from database.social_models import ShopIntegration  # noqa: E402
from services import push as push_service  # noqa: E402

PEM = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
KEY = json.dumps({"type": "service_account", "project_id": "volt254-test", "private_key_id": "abc",
                  "private_key": PEM, "client_email": "push@volt254-test.iam.gserviceaccount.com",
                  "token_uri": "https://oauth2.googleapis.com/token"}, indent=2)


class Response:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeGoogle:
    """Stands in for Google's sign-in and Firebase. `dead` tokens get UNREGISTERED."""

    def __init__(self, dead=()):
        self.sent = []
        self.dead = set(dead)

    def post(self, url, data=None, json=None, headers=None, timeout=None):
        if url.endswith("/token"):
            assert data["grant_type"].endswith("jwt-bearer") and data["assertion"].count(".") == 2
            return Response(200, {"access_token": "ya29.test", "expires_in": 3600})
        assert url == "https://fcm.googleapis.com/v1/projects/volt254-test/messages:send"
        assert headers["Authorization"] == "Bearer ya29.test"
        message = json["message"]
        if message["token"] in self.dead:
            return Response(404, {"error": {"status": "NOT_FOUND", "details": [{"errorCode": "UNREGISTERED"}]}})
        self.sent.append(message)
        return Response(200, {"name": "projects/volt254-test/messages/1"})


@pytest.fixture(autouse=True)
def fresh_cache():
    push_service._cache.clear()
    yield
    push_service._cache.clear()


def _staff(env, user_id="owner", role=UserRole.ADMIN):
    session = env.db()
    session.get(User, user_id).role = role
    session.commit()
    session.close()
    env.login(user_id)


def _as(env, user_id):
    """The phone's own requests: signed in as this account, or signed out with None."""
    app = env.client.app
    app.dependency_overrides[get_optional_current_user] = (
        (lambda: env.db().get(User, user_id)) if user_id else (lambda: None))


def _phone(env, token, user_id=None, platform="android"):
    _as(env, user_id)
    response = env.client.post("/api/push/devices", json={"token": token, "platform": platform, "app_version": "1.2.0"})
    assert response.status_code == 200, response.text
    return response.json()


def _connect(env, key=KEY):
    return env.client.put("/api/admin/connections/push", json={"enabled": True, "secrets": {"service_account_json": key}})


def _draft(env, audience="all", **extra):
    body = {"title": "New drops today", "body": "Fresh sneakers from Drip Emporium",
            "link": "/shop/store/drip-emporium", "segment": {"audience": audience, **extra}}
    response = env.client.post("/api/admin/push/campaigns", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_a_phone_signs_up_and_a_sign_in_claims_it(env):
    assert _phone(env, "tok-anonymous-phone-000001")["linked"] is False
    assert _phone(env, "tok-anonymous-phone-000001", "other")["linked"] is True
    # A signed-out refresh keeps the owner.
    assert _phone(env, "tok-anonymous-phone-000001")["linked"] is True
    session = env.db()
    assert session.query(PushDevice).count() == 1
    session.close()
    unlinked = env.client.post("/api/push/devices/unlink", json={"token": "tok-anonymous-phone-000001"})
    assert unlinked.status_code == 200
    session = env.db()
    assert session.query(PushDevice).one().user_id is None
    session.close()
    bad = env.client.post("/api/push/devices", json={"token": "tok-anonymous-phone-000002", "platform": "toaster"})
    assert bad.status_code == 422


def test_the_key_is_checked_encrypted_and_never_shown(env):
    _staff(env)
    wrong = _connect(env, '{"project_id": "x"}')
    assert wrong.status_code == 422 and "missing" in wrong.json()["detail"]
    saved = _connect(env)
    assert saved.status_code == 200, saved.text
    assert PEM.splitlines()[1] not in saved.text
    assert saved.json()["config"]["project_id"] == "volt254-test"
    assert saved.json()["secrets"]["service_account_json"]["set"] is True
    session = env.db()
    row = session.query(ShopIntegration).filter_by(provider="push").one()
    assert row.secrets.startswith("enc:v1:") and "PRIVATE KEY" not in row.secrets
    session.close()


def test_only_the_owner_saves_the_key_and_operations_can_send(env):
    _staff(env, role=UserRole.OPERATIONS)
    assert _connect(env).status_code == 403
    assert env.client.get("/api/admin/push/status").status_code == 200
    env.login("other")  # not staff
    assert env.client.get("/api/admin/push/status").status_code == 403


def test_test_first_then_one_send_to_the_confirmed_audience(env, monkeypatch):
    fake = FakeGoogle(dead={"tok-dead-phone-00000000003"})
    monkeypatch.setattr(push_service.requests, "post", fake.post)
    _phone(env, "tok-owner-phone-0000000001", "owner")
    _phone(env, "tok-signed-out-000000000002")
    _phone(env, "tok-dead-phone-00000000003", "other")
    _staff(env)

    draft = _draft(env)
    # Nothing goes before push is set up.
    assert env.client.post(f"/api/admin/push/campaigns/{draft['id']}/test").status_code == 503
    assert _connect(env).status_code == 200
    status = env.client.get("/api/admin/push/status").json()
    assert status["configured"] is True and status["project_id"] == "volt254-test" and status["devices"] == 3

    # Sending before a test is refused.
    early = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/send", json={"expected_devices": 3})
    assert early.status_code == 400 and "test" in early.json()["detail"]

    tested = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/test")
    assert tested.status_code == 200, tested.text
    assert tested.json()["sent"] == 1
    assert [m["token"] for m in fake.sent] == ["tok-owner-phone-0000000001"]
    first = fake.sent[0]
    assert first["notification"]["title"] == "[Test] New drops today"
    assert first["data"]["link"] == "https://volt254.co.ke/shop/store/drip-emporium"
    assert first["android"]["notification"]["channel_id"] == "volt254_default"

    # More phones than the admin confirmed: look again.
    grown = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/send", json={"expected_devices": 1})
    assert grown.status_code == 409

    fake.sent.clear()
    sent = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/send", json={"expected_devices": 3})
    assert sent.status_code == 200, sent.text
    assert sent.json() == {"devices": 3, "sent": 2, "failed": 1, "removed": 1, "last_error": sent.json()["last_error"]}
    assert len(fake.sent) == 2

    again = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/send", json={"expected_devices": 3})
    assert again.status_code == 409
    assert env.client.put(f"/api/admin/push/campaigns/{draft['id']}", json={
        "title": "Changed", "body": "Changed text", "segment": {"audience": "all"}}).status_code == 409

    session = env.db()
    row = session.get(PushCampaign, draft["id"])
    assert row.status == "sent" and row.success_count == 2 and row.failure_count == 1
    dead = session.query(PushDevice).filter_by(token="tok-dead-phone-00000000003").one()
    assert dead.disabled_at is not None
    session.close()
    assert env.client.get("/api/admin/push/status").json()["devices"] == 2


def test_editing_a_draft_needs_a_new_test(env, monkeypatch):
    fake = FakeGoogle()
    monkeypatch.setattr(push_service.requests, "post", fake.post)
    _phone(env, "tok-owner-phone-0000000001", "owner")
    _staff(env)
    _connect(env)
    draft = _draft(env)
    assert env.client.post(f"/api/admin/push/campaigns/{draft['id']}/test").json()["sent"] == 1
    edited = env.client.put(f"/api/admin/push/campaigns/{draft['id']}", json={
        "title": "New drops tonight", "body": "Fresh sneakers", "segment": {"audience": "all"}})
    assert edited.status_code == 200 and edited.json()["test_sent_at"] is None
    refused = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/send", json={"expected_devices": 1})
    assert refused.status_code == 400


def test_a_test_to_another_account_goes_only_to_that_account(env, monkeypatch):
    fake = FakeGoogle()
    monkeypatch.setattr(push_service.requests, "post", fake.post)
    _phone(env, "tok-creator-phone-00000001", "creator")
    _phone(env, "tok-other-phone-0000000002", "other")
    _staff(env)
    _connect(env)
    draft = _draft(env)
    mine = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/test")
    assert mine.status_code == 400 and "Sign in" in mine.json()["detail"]
    nobody = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/test", json={"email": "nobody@example.test"})
    assert nobody.status_code == 404
    theirs = env.client.post(f"/api/admin/push/campaigns/{draft['id']}/test", json={"email": "Creator@Example.test"})
    assert theirs.status_code == 200 and theirs.json()["sent"] == 1
    assert [m["token"] for m in fake.sent] == ["tok-creator-phone-00000001"]


def test_segments_reach_the_right_phones(env):
    _phone(env, "tok-owner-phone-0000000001", "owner")  # owns two shops
    _phone(env, "tok-owner-iphone-000000002", "owner", platform="ios")
    _phone(env, "tok-creator-phone-00000003", "creator")  # has a creator profile
    _phone(env, "tok-signed-out-000000000004")
    _staff(env)

    def reach(segment):
        response = env.client.post("/api/admin/push/preview", json={"segment": segment})
        assert response.status_code == 200, response.text
        return response.json()

    assert reach({"audience": "all"})["devices"] == 4
    assert reach({"audience": "signed_in"}) == {"devices": 3, "people": 2, "description": "Everyone signed in"}
    assert reach({"audience": "sellers"})["devices"] == 2
    assert reach({"audience": "sellers", "platform": "android"})["devices"] == 1
    assert reach({"audience": "creators"})["devices"] == 1
    assert reach({"audience": "buyers"})["devices"] == 0
    bad = env.client.post("/api/admin/push/preview", json={"segment": {"audience": "martians"}})
    assert bad.status_code == 422


def test_drafts_check_their_words_and_links(env):
    _staff(env)
    short = env.client.post("/api/admin/push/campaigns", json={"title": "x", "body": "Body text", "segment": {"audience": "all"}})
    assert short.status_code == 422
    link = env.client.post("/api/admin/push/campaigns", json={
        "title": "Hello", "body": "Body text", "link": "javascript:alert(1)", "segment": {"audience": "all"}})
    assert link.status_code == 422
    draft = _draft(env)
    listed = env.client.get("/api/admin/push/campaigns").json()
    assert listed["total"] == 1 and listed["items"][0]["audience"] == "Everyone with the app, signed in or not"
    assert env.client.delete(f"/api/admin/push/campaigns/{draft['id']}").status_code == 200
    assert env.client.get("/api/admin/push/campaigns").json()["total"] == 0


def test_personal_notifications_are_quiet_until_push_is_set_up(env, monkeypatch):
    fake = FakeGoogle()
    monkeypatch.setattr(push_service.requests, "post", fake.post)
    _phone(env, "tok-owner-phone-0000000001", "owner")
    session = env.db()
    assert push_service.to_users(session, ["owner"], "Hi", "There") is None
    session.close()
    _staff(env)
    _connect(env)
    session = env.db()
    report = push_service.to_users(session, ["owner"], "New order", "Someone ordered", "/sell", "order_new")
    session.close()
    assert report.sent == 1 and fake.sent[0]["data"]["type"] == "order_new"
