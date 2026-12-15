"""Sending goes to whichever service has a key saved in Admin."""

import pytest

from database.social_models import ShopIntegration
from services import mailer
from services.secrets_crypto import encrypt_json


class Reply:
    def __init__(self, status=201, message=""):
        self.status_code, self.message = status, message

    def json(self):
        return {"message": self.message}


@pytest.fixture
def posted(monkeypatch):
    calls = []
    monkeypatch.setattr(mailer.requests, "post", lambda url, **kw: calls.append((url, kw)) or Reply())
    for name in ("BREVO_API_KEY", "RESEND_API_KEY", "FROM_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", "00" * 32)
    return calls


def save(env, **secrets):
    db = env.db()
    db.add(ShopIntegration(provider="email", enabled=True, config={"from_email": "hello@example.test"},
                           secrets=encrypt_json(secrets)))
    db.commit()


def test_nothing_saved_means_not_ready(env, posted, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "a-key-on-the-server")  # ignored
    assert not mailer.ready(env.db())
    with pytest.raises(mailer.MailError):
        mailer.send(env.db(), "a@example.test", "Hi", "Text")
    assert posted == []


@pytest.mark.parametrize("secret,address", [("brevo_api_key", "https://api.brevo.com/"),
                                            ("resend_api_key", "https://api.resend.com/")])
def test_the_saved_key_picks_the_service(env, posted, secret, address):
    save(env, **{secret: "saved-key"})
    mailer.send(env.db(), "a@example.test", "Hi", "Text")
    url, kw = posted[-1]
    assert url.startswith(address) and "saved-key" in " ".join(kw["headers"].values())


def test_a_refusal_is_reported(env, posted, monkeypatch):
    save(env, brevo_api_key="k")
    monkeypatch.setattr(mailer.requests, "post", lambda url, **kw: Reply(401, "Key not found"))
    with pytest.raises(mailer.MailError, match="401"):
        mailer.send(env.db(), "a@example.test", "Hi", "Text")
