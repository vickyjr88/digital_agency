"""Connections are encrypted, posting stays off, and a fake network is the only one we call."""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image
import io

from database.affiliate_models import Product
from database.models import UserRole
from database.social_models import IntegrationAudit, ShopIntegration, SocialPost, SocialSetting
from services.secrets_crypto import decrypt_json, encrypt_json
from services.social import http
from services.social.card import HEIGHT, WIDTH, render
from services.social.clients import x_authorization
from services.social.rules import Offer, THREADS_LIMIT, X_LIMIT, caption_for, due_slots, threads_caption, x_caption, x_weight
from services.social.status_kit import picks

TOKEN = "EAA-SECRET-TOKEN-99zzXXXX"
APP_SECRET = "APPSECRET-VALUE-1234"
import os

os.environ["SECRETS_ENCRYPTION_KEY"] = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode()

NAIROBI_NINE = datetime(2026, 11, 18, 6, 10, tzinfo=timezone.utc)  # 09:10 in Nairobi
ROOT = Path(__file__).resolve().parents[1]


def _role(env, user_id, role):
    from database.models import User
    session = env.db()
    user = session.get(User, user_id)
    user.role = role
    session.commit()
    session.close()
    env.login(user_id)


def _owner(env):
    _role(env, "owner", UserRole.ADMIN)


def _photo(env, product_id="priced"):
    session = env.db()
    product = session.get(Product, product_id)
    product.thumbnail = f"https://cdn.example/{product_id}.jpg"
    product.images = [f"https://cdn.example/{product_id}.jpg"]
    product.in_stock = True
    session.commit()
    session.close()


def _save_facebook(env, token=TOKEN):
    return env.client.put("/api/admin/connections/facebook", json={
        "enabled": True,
        "external_id": "111222333",
        "config": {"app_id": "999"},
        "secrets": {"page_access_token": token, "app_secret": APP_SECRET},
    })


def _start(env, **extra):
    body = {"started": True, "facebook_enabled": True, "killed": False}
    body.update(extra)
    return env.client.put("/api/admin/social/settings", json=body)


class Script:
    def __init__(self):
        self.calls = []
        self.handler = self._ok

    def _ok(self, method, url, kwargs):
        if "/photos" in url or "/feed" in url:
            return 200, {"post_id": "POST1", "id": "PHOTO1"}
        if url.endswith("fields=name") or "fields=name" in url:
            return 200, {"id": "111222333", "name": "Volt254"}
        return 200, {"id": "1"}

    def exchange(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.handler(method, url, kwargs)

    def install(self, monkeypatch):
        monkeypatch.setattr(http, "exchange", self.exchange)


def test_encrypt_round_trip_hides_the_token():
    stored = encrypt_json({"page_access_token": TOKEN})
    assert stored.startswith("enc:v1:")
    assert TOKEN not in stored
    assert decrypt_json(stored)["page_access_token"] == TOKEN


def test_connections_mask_secrets_and_audit_names_only(env):
    _owner(env)
    saved = _save_facebook(env)
    assert saved.status_code == 200, saved.text
    body = saved.text
    assert TOKEN not in body and APP_SECRET not in body
    masked = saved.json()["secrets"]["page_access_token"]
    assert masked["set"] is True and masked["hint"].endswith(TOKEN[-4:])

    kept = env.client.put("/api/admin/connections/facebook", json={"secrets": {"page_access_token": "  "}})
    assert kept.status_code == 200
    assert kept.json()["secrets"]["page_access_token"]["set"] is True
    assert TOKEN not in kept.text

    cleared = env.client.put("/api/admin/connections/facebook", json={"clear": ["app_secret"]})
    assert cleared.json()["secrets"]["app_secret"]["set"] is False
    assert APP_SECRET not in cleared.text

    session = env.db()
    row = session.query(ShopIntegration).filter_by(provider="facebook").one()
    assert row.secrets.startswith("enc:v1:") and TOKEN not in row.secrets
    audits = session.query(IntegrationAudit).all()
    dumped = json.dumps([item.field_names for item in audits])
    assert "page_access_token" in dumped and "app_secret" in dumped
    assert TOKEN not in dumped and APP_SECRET not in dumped
    session.close()


def test_a_provider_error_is_stored_without_the_token(env, monkeypatch):
    _owner(env)
    _save_facebook(env)
    script = Script()

    def handler(method, url, kwargs):
        assert TOKEN not in url
        return 400, {"error": {"message": f"bad token {TOKEN}", "code": "190"}}

    script.handler = handler
    script.install(monkeypatch)
    tested = env.client.post("/api/admin/connections/facebook/test")
    assert tested.status_code == 200
    assert TOKEN not in tested.text
    assert "bad token" in tested.json()["last_error"]
    assert "***" in tested.json()["last_error"]


def test_operations_can_use_the_kit_but_not_the_connections(env):
    _owner(env)
    _save_facebook(env)
    _role(env, "creator", "operations")
    assert env.client.get("/api/admin/connections").status_code == 403
    assert env.client.get("/api/admin/status-kit").status_code == 200
    _role(env, "other", "finance")
    assert env.client.get("/api/admin/status-kit").status_code == 403
    assert env.client.get("/api/admin/social").status_code == 403


def test_nothing_posts_until_it_is_started_and_the_kill_switch_wins(env, monkeypatch):
    _owner(env)
    _photo(env)
    _save_facebook(env)
    script = Script()
    script.install(monkeypatch)
    from services.social.poster import tick

    session = env.db()
    tick(session, NAIROBI_NINE)
    assert script.calls == []
    assert session.query(SocialPost).count() == 0

    _start(env)
    session = env.db()
    row = session.get(SocialSetting, "default")
    row.killed = True
    session.commit()
    tick(session, NAIROBI_NINE)
    assert script.calls == []
    refused = env.client.post("/api/admin/social/post-now", json={"channel": "facebook", "product_id": "priced"})
    assert refused.status_code == 409
    assert session.query(SocialPost).count() == 0
    session.close()


def test_a_due_slot_posts_once_and_post_now_ignores_the_channel_switch(env, monkeypatch):
    _owner(env)
    _photo(env)
    _save_facebook(env)
    script = Script()
    script.install(monkeypatch)
    _start(env, facebook_enabled=False)
    preview = env.client.get("/api/admin/social/preview", params={"channel": "facebook"})
    assert preview.status_code == 200
    assert preview.json()["product"]["id"] == "priced"
    assert env.db().query(SocialPost).count() == 0

    made = env.client.post("/api/admin/social/post-now", json={"channel": "facebook", "product_id": "priced"})
    assert made.status_code == 200, made.text
    assert made.json()["status"] == "posted"
    assert made.json()["permalink"].startswith("https://www.facebook.com/")
    assert TOKEN not in made.text
    assert len(script.calls) == 1

    session = env.db()
    session.query(SocialPost).delete()
    setting = session.get(SocialSetting, "default")
    setting.facebook_enabled = True
    setting.started = True
    setting.killed = False
    session.commit()
    from services.social.poster import tick
    tick(session, NAIROBI_NINE)
    tick(session, NAIROBI_NINE)
    posts = session.query(SocialPost).filter_by(channel="facebook").all()
    assert len(posts) == 1
    assert posts[0].status == "posted"
    assert posts[0].slot_key == "2026-11-18@09:00"
    session.close()


def test_a_late_slot_is_dropped_and_a_temporary_failure_is_retried(env, monkeypatch):
    _owner(env)
    _photo(env)
    _save_facebook(env)
    _start(env)
    state = {"n": 0}

    def handler(method, url, kwargs):
        state["n"] += 1
        if state["n"] == 1:
            return 500, {"error": {"message": "busy", "code": "1"}}
        return 200, {"post_id": "POST9", "id": "POST9"}

    script = Script()
    script.handler = handler
    script.install(monkeypatch)
    from services.social.poster import tick
    late = datetime(2026, 11, 18, 8, 0, tzinfo=timezone.utc)  # 11:00 Nairobi, 09:00 is two hours gone
    session = env.db()
    tick(session, late)
    assert session.query(SocialPost).count() == 0

    tick(session, NAIROBI_NINE)
    post = session.query(SocialPost).one()
    assert post.status == "retry" and post.attempts == 1
    post.updated_at = datetime(2026, 11, 18, 5, 50)
    session.commit()
    tick(session, NAIROBI_NINE)
    session.refresh(post)
    assert post.status == "posted" and post.attempts == 2
    session.close()


def test_threads_and_x_captions_keep_the_link_and_the_price():
    offer = Offer(name="N" * 800, category="Computers & Laptops", price_label="KES 15,000")
    url = "https://volt254.co.ke/shop/p/laptop?utm_source=threads&utm_medium=social&utm_campaign=autopost"
    threads = threads_caption(offer, url, "https://wa.me/254727206415")
    assert len(threads) <= THREADS_LIMIT
    assert "KES 15,000" in threads and "volt254.co.ke/shop/p/laptop" in threads
    x_text = x_caption(offer, url, None)
    assert x_weight(x_text) <= X_LIMIT
    assert "KES 15,000" in x_text and url in x_text
    facebook = caption_for("facebook", Offer("Mouse", "Gadgets", "Price on request"), url, "https://wa.me/254727206415")
    assert "Price on request" in facebook and "#Volt254" in facebook


def test_due_slots_use_nairobi_and_a_ninety_minute_grace():
    assert [slot["key"] for slot in due_slots(["09:00", "13:00", "19:00"], NAIROBI_NINE)] == ["2026-11-18@09:00"]
    later = datetime(2026, 11, 18, 8, 0, tzinfo=timezone.utc)
    assert due_slots(["09:00"], later) == []


def test_x_signature_does_not_carry_the_secret():
    creds = {"api_key": "key", "api_secret": "super-secret-value", "access_token": "token", "access_token_secret": "token-secret"}
    header = x_authorization("POST", "https://api.x.com/2/tweets", creds, nonce="abc", timestamp="1700000000")
    assert header.startswith("OAuth ")
    assert "super-secret-value" not in header
    assert header == x_authorization("POST", "https://api.x.com/2/tweets", creds, nonce="abc", timestamp="1700000000")


def test_tiktok_refresh_replaces_both_tokens_together(env, monkeypatch):
    _owner(env)
    saved = env.client.put("/api/admin/connections/tiktok", json={
        "enabled": True,
        "secrets": {
            "client_key": "ck-12345678",
            "client_secret": "cs-12345678",
            "access_token": "old-access-token",
            "refresh_token": "old-refresh-token",
        },
    })
    assert saved.status_code == 200 and "old-refresh-token" not in saved.text
    session = env.db()
    row = session.query(ShopIntegration).filter_by(provider="tiktok").one()
    row.token_expires_at = datetime.utcnow() - timedelta(minutes=1)
    session.commit()

    def handler(method, url, kwargs):
        if "oauth/token" in url:
            body = kwargs.get("json_body") or {}
            assert body.get("refresh_token") == "old-refresh-token"
            return 200, {"access_token": "new-access-token", "refresh_token": "new-refresh-token", "expires_in": 7200}
        return 500, {"error": {"code": "internal", "message": "no"}}

    script = Script()
    script.handler = handler
    script.install(monkeypatch)
    from services.social.tokens import renew_tiktok
    assert renew_tiktok(session, datetime.now(timezone.utc)) == "renewed"
    fresh = decrypt_json(session.query(ShopIntegration).filter_by(provider="tiktok").one().secrets)
    assert fresh["refresh_token"] == "new-refresh-token"
    assert fresh["access_token"] == "new-access-token"
    assert "old-refresh-token" not in json.dumps(fresh)
    session.close()


def test_a_failed_tiktok_refresh_keeps_the_old_token(env, monkeypatch):
    _owner(env)
    env.client.put("/api/admin/connections/tiktok", json={
        "enabled": True,
        "secrets": {
            "client_key": "ck-12345678",
            "client_secret": "cs-12345678",
            "access_token": "old-access-token",
            "refresh_token": "old-refresh-token",
        },
    })
    session = env.db()
    row = session.query(ShopIntegration).filter_by(provider="tiktok").one()
    row.token_expires_at = datetime.utcnow() - timedelta(minutes=1)
    session.commit()
    script = Script()
    script.handler = lambda method, url, kwargs: (400, {"error": {"code": "access_token_invalid", "message": "no"}})
    script.install(monkeypatch)
    from services.social.tokens import renew_tiktok
    assert renew_tiktok(session, datetime.now(timezone.utc)) == "failed"
    fresh = decrypt_json(session.query(ShopIntegration).filter_by(provider="tiktok").one().secrets)
    assert fresh["refresh_token"] == "old-refresh-token"
    session.close()


def test_status_kit_rotates_and_builds_a_picture(env, monkeypatch):
    class Item:
        def __init__(self, id, photo):
            self.id = id
            self.thumbnail = "https://cdn.example/a.jpg" if photo else None
            self.images = None

    products = [Item("a", False), Item("b", True), Item("c", True), Item("d", True)]
    first = [item.id for item in picks(products, "2026-11-18", 2)]
    second = [item.id for item in picks(products, "2026-11-19", 2)]
    assert "a" not in first + second
    assert first != second

    _owner(env)
    _photo(env)
    monkeypatch.setattr(http, "fetch_bytes", lambda url, limit=20_000_000, timeout=20: render("Volt254", "x", "KES 1", "+254"))
    kit = env.client.get("/api/admin/status-kit")
    assert kit.status_code == 200
    card = kit.json()["cards"][0]
    assert "utm_source=whatsapp" in card["caption"] and "utm_campaign=status" in card["caption"]
    assert any(share["channel"] == "whatsapp" for share in card["shares"])
    image = env.client.get(f"/api/admin/status-kit/image/{card['product_id']}")
    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/jpeg")
    opened = Image.open(io.BytesIO(image.content))
    assert opened.size == (WIDTH, HEIGHT)
    marked = env.client.post(f"/api/admin/status-kit/{card['id']}/posted")
    assert marked.json()["status"] == "posted"


def test_instagram_refuses_take_down(env, monkeypatch):
    _owner(env)
    _photo(env)
    _save_facebook(env)
    env.client.put("/api/admin/connections/instagram", json={"enabled": True, "external_id": "555"})
    script = Script()
    script.handler = lambda method, url, kwargs: (200, {"id": "IG1"}) if "media" in url else (200, {"id": "IGACCOUNT"})
    # A single photo container is created, reported finished, then published.
    calls = {"n": 0}

    def handler(method, url, kwargs):
        calls["n"] += 1
        if "status_code" in url:
            return 200, {"status_code": "FINISHED"}
        if "permalink" in url:
            return 200, {"permalink": "https://instagram.com/p/1"}
        return 200, {"id": "IG1"}

    script.handler = handler
    script.install(monkeypatch)
    made = env.client.post("/api/admin/social/post-now", json={"channel": "instagram", "product_id": "priced"})
    assert made.status_code == 200, made.text
    assert made.json()["status"] == "posted"
    removed = env.client.delete(f"/api/admin/social/posts/{made.json()['id']}")
    assert removed.json()["ok"] is False
    assert "Instagram" in removed.json()["detail"]


def test_provider_tokens_are_not_read_from_the_environment():
    paths = list((ROOT / "services" / "social").glob("*.py"))
    paths.append(ROOT / "routers" / "social_admin.py")
    blob = "\n".join(path.read_text() for path in paths)
    assert "os.environ" not in blob and "getenv" not in blob
    for name in ("WHATSAPP_", "FACEBOOK_", "THREADS_", "TIKTOK_", "INSTAGRAM_", "MAUTIC_"):
        assert f'"{name}' not in blob and f"'{name}" not in blob


def test_an_expired_link_to_our_storage_is_signed_again(monkeypatch):
    import core.minio_service as minio
    from services.social.catalogue import _https

    old = "https://storage.example.com/bucket/cover.jpg?X-Amz-Expires=1"
    monkeypatch.setattr(minio, "sign_url", lambda value: value.split("?")[0] + "?fresh=1" if "X-Amz" in value else value)
    assert _https(old) == "https://storage.example.com/bucket/cover.jpg?fresh=1"
    assert _https("https://cdn.example.com/a.jpg") == "https://cdn.example.com/a.jpg"
    assert _https("http://cdn.example.com/a.jpg") is None
    assert _https("https://localhost/a.jpg") is None


def test_photos_the_server_cannot_use_are_left_out():
    from services.social.catalogue import _https

    assert _https("https://cdn.kypecomputers.com/products/a.jpg") is None
    assert _https("https://cdn.example.com/a.avif") is None
    assert _https("https://cdn.example.com/a.png") == "https://cdn.example.com/a.png"



def test_status_card_fits_any_name_and_uses_the_brand():
    from services.social.card import FONTS, VOLT, _clean_name, _heading, _lines

    for name in ("SpaceGrotesk.ttf", "Inter-500.ttf", "Inter-600.ttf"):
        assert (FONTS / name).is_file()
    assert _clean_name("60W-Magsafe-L-Tip-16.5V") == "60W Magsafe L Tip 16.5V"
    assert _clean_name("*Hisense* Wi-Fi 6") == "Hisense Wi-Fi 6"
    image = Image.new("RGB", (WIDTH, HEIGHT))
    from PIL import ImageDraw
    draw = ImageDraw.Draw(image)
    font = _heading(68)
    for line in _lines(draw, "X" * 90 + " end", font, WIDTH - 128):
        assert draw.textlength(line, font=font) <= WIDTH - 128
    card = Image.open(io.BytesIO(render("Volt254", "x", "KES 1", "+254727206415"))).convert("RGB")
    tile = card.getpixel((80, 100))  # the bolt tile, top left
    assert all(abs(a - b) < 12 for a, b in zip(tile, VOLT))
