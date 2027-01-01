"""Admin screens for shop connections, social posting, and the Status kit.

Connections are owner-only. Operations can run the kit and the poster, and
never receives a secret. Posting stays off until someone starts it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from auth.staff import require_area
from database.affiliate_models import Product
from database.config import get_db
from database.social_models import SocialPost
from services import mailer
from services.secrets_crypto import SecretError
from services.social.clients import FacebookClient, InstagramClient, ThreadsClient, TikTokClient, XClient
from services.social.poster import PosterError, connection_ready, notes_for, post_now, post_view, preview, take_down
from services.social.status_kit import card_for, ensure_kit, mark_posted, swap, view
from services.social.store import (
    PROVIDERS, apply_update, channel_enabled, ensure_row, get_row, public_error, public_provider, read_secrets, settings,
)

router = APIRouter(prefix="/api/admin", tags=["social"])

CATALOGUE = Depends(require_area("catalogue"))
KEYS = Depends(require_area("keys"))


class ConnectionUpdate(BaseModel):
    enabled: Optional[bool] = None
    external_id: Optional[str] = None
    config: dict = Field(default_factory=dict)
    secrets: dict = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list)


class SocialSettingsUpdate(BaseModel):
    killed: Optional[bool] = None
    started: Optional[bool] = None
    facebook_enabled: Optional[bool] = None
    instagram_enabled: Optional[bool] = None
    threads_enabled: Optional[bool] = None
    x_enabled: Optional[bool] = None
    tiktok_enabled: Optional[bool] = None
    times: Optional[list[str]] = None
    cooldown_days: Optional[int] = None
    photos_per_post: Optional[int] = None
    status_count: Optional[int] = None
    tiktok_mode: Optional[str] = None
    whatsapp_number: Optional[str] = None
    origin: Optional[str] = None
    wordmark: Optional[str] = None


class PostNowBody(BaseModel):
    channel: str
    product_id: Optional[str] = None


def _user_id(user) -> str:
    return str(getattr(user, "id", "") or "")


@router.get("/connections")
def list_connections(db: Session = Depends(get_db), _user=KEYS):
    return {"providers": [public_provider(get_row(db, name), name) for name in PROVIDERS]}


@router.put("/connections/{provider}")
def save_connection(provider: str, body: ConnectionUpdate, db: Session = Depends(get_db), user=KEYS):
    if provider not in PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown connection.")
    try:
        row = apply_update(db, provider, body.model_dump(exclude_unset=True), _user_id(user))
    except SecretError:
        db.rollback()
        raise HTTPException(status_code=503, detail="Secrets cannot be saved until SECRETS_ENCRYPTION_KEY is set on the server.")
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))
    return public_provider(row, provider)


@router.post("/connections/{provider}/test")
def test_connection(provider: str, db: Session = Depends(get_db), user=KEYS):
    if provider not in PROVIDERS:
        raise HTTPException(status_code=404, detail="Unknown connection.")
    row = ensure_row(db, provider)
    secrets = read_secrets(row)
    if secrets is None:
        row.last_error = "Saved secrets could not be read."
        row.last_checked_at = datetime.utcnow()
        db.commit()
        return public_provider(row, provider)
    result = _email_probe(db, row, user) if provider == "email" else _probe(db, provider, row, secrets)
    row.last_checked_at = datetime.utcnow()
    row.last_error = "" if result.ok else public_error(result.error, secrets)[:500]
    if provider == "threads" and result.ok and result.data.get("id") and not row.external_id:
        row.external_id = str(result.data["id"])
    if provider == "tiktok" and result.ok and result.data.get("open_id") and not row.external_id:
        row.external_id = str(result.data["open_id"])
    row.updated_by = _user_id(user)
    db.commit()
    db.refresh(row)
    return public_provider(row, provider)


@router.get("/social")
def social_home(db: Session = Depends(get_db), _user=CATALOGUE):
    row = settings(db)
    posts = db.query(SocialPost).filter(SocialPost.channel != "status").order_by(SocialPost.created_at.desc()).limit(40).all()
    products = {item.id: item for item in db.query(Product).filter(Product.id.in_([post.product_id for post in posts if post.product_id])).all()} if posts else {}
    return {
        "killed": row.killed,
        "started": row.started,
        "times": row.times or ["09:00", "13:00", "19:00"],
        "cooldown_days": row.cooldown_days,
        "photos_per_post": row.photos_per_post,
        "status_count": row.status_count,
        "tiktok_mode": row.tiktok_mode or "INBOX",
        "whatsapp_number": row.whatsapp_number,
        "origin": row.origin,
        "wordmark": row.wordmark,
        "threads_token_error": row.threads_token_error or "",
        "tiktok_token_error": row.tiktok_token_error or "",
        "channels": [
            {
                "channel": name,
                "enabled": channel_enabled(row, name),
                "connected": connection_ready(db, name),
                "notes": notes_for(name, row),
            }
            for name in ("facebook", "instagram", "threads", "x", "tiktok")
        ],
        "posts": [post_view(post, products.get(post.product_id)) for post in posts],
    }


@router.put("/social/settings")
def save_social_settings(body: SocialSettingsUpdate, db: Session = Depends(get_db), _user=CATALOGUE):
    raw = body.model_dump(exclude_unset=True)
    if any(key in raw for key in ("secrets", "access_token", "token")):
        raise HTTPException(status_code=422, detail="Secrets are saved under Connections.")
    row = settings(db)
    if "times" in raw:
        times = []
        for value in raw["times"] or []:
            text = str(value).strip()
            if len(text) != 5 or text[2] != ":" or not text.replace(":", "").isdigit():
                raise HTTPException(status_code=422, detail="Times are HH:MM, up to six of them.")
            hour, minute = int(text[:2]), int(text[3:])
            if hour > 23 or minute > 59 or text in times:
                raise HTTPException(status_code=422, detail="Times are HH:MM, up to six of them.")
            times.append(text)
        if not times or len(times) > 6:
            raise HTTPException(status_code=422, detail="Times are HH:MM, up to six of them.")
        row.times = times
    if "cooldown_days" in raw:
        if not 1 <= int(raw["cooldown_days"]) <= 90:
            raise HTTPException(status_code=422, detail="Cooldown is between 1 and 90 days.")
        row.cooldown_days = int(raw["cooldown_days"])
    if "photos_per_post" in raw:
        if not 1 <= int(raw["photos_per_post"]) <= 10:
            raise HTTPException(status_code=422, detail="Photos per post are between 1 and 10.")
        row.photos_per_post = int(raw["photos_per_post"])
    if "status_count" in raw:
        if not 1 <= int(raw["status_count"]) <= 8:
            raise HTTPException(status_code=422, detail="The status kit shows between 1 and 8 products.")
        row.status_count = int(raw["status_count"])
    if "tiktok_mode" in raw:
        if raw["tiktok_mode"] not in {"INBOX", "DIRECT"}:
            raise HTTPException(status_code=422, detail="TikTok mode is INBOX or DIRECT.")
        row.tiktok_mode = raw["tiktok_mode"]
    if "whatsapp_number" in raw:
        number = str(raw["whatsapp_number"] or "").strip()
        digits = "".join(ch for ch in number if ch.isdigit())
        if len(digits) < 10:
            raise HTTPException(status_code=422, detail="Enter the shop WhatsApp number.")
        row.whatsapp_number = number
    if "origin" in raw:
        origin = str(raw["origin"] or "").strip().rstrip("/")
        if not origin.startswith("https://"):
            raise HTTPException(status_code=422, detail="The shop address starts with https://.")
        row.origin = origin
    if "wordmark" in raw:
        wordmark = str(raw["wordmark"] or "").strip()
        if not wordmark or len(wordmark) > 40:
            raise HTTPException(status_code=422, detail="The wordmark is required.")
        row.wordmark = wordmark
    for flag in ("killed", "started", "facebook_enabled", "instagram_enabled", "threads_enabled", "x_enabled", "tiktok_enabled"):
        if flag in raw:
            setattr(row, flag, bool(raw[flag]))
    db.commit()
    db.refresh(row)
    return social_home(db)


@router.get("/social/preview")
def social_preview(channel: str, db: Session = Depends(get_db), _user=CATALOGUE):
    if channel not in {"facebook", "instagram", "threads", "x", "tiktok"}:
        raise HTTPException(status_code=422, detail="Unknown channel.")
    return preview(db, channel)


@router.post("/social/post-now")
def social_post_now(body: PostNowBody, db: Session = Depends(get_db), user=CATALOGUE):
    try:
        post = post_now(db, body.channel, product_id=body.product_id, actor=_user_id(user))
    except PosterError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    product = db.get(Product, post.product_id) if post.product_id else None
    return post_view(post, product)


@router.delete("/social/posts/{post_id}")
def social_take_down(post_id: str, db: Session = Depends(get_db), _user=CATALOGUE):
    post = db.get(SocialPost, post_id)
    if post is None or post.channel == "status":
        raise HTTPException(status_code=404, detail="Post not found.")
    ok, message = take_down(db, post)
    product = db.get(Product, post.product_id) if post.product_id else None
    return {"ok": ok, "detail": message, "post": post_view(post, product)}


@router.get("/status-kit")
def status_kit(db: Session = Depends(get_db), _user=CATALOGUE):
    posts = ensure_kit(db, datetime.now(timezone.utc))
    return {
        "notice": "WhatsApp has no Status API. This prepares the picture and the caption. A person shares them by hand.",
        "cards": [view(db, post) for post in posts],
    }


@router.get("/status-kit/image/{product_id}")
def status_image(product_id: str, db: Session = Depends(get_db), _user=CATALOGUE):
    try:
        payload = card_for(db, product_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return Response(content=payload, media_type="image/jpeg")


@router.post("/status-kit/{post_id}/posted")
def status_posted(post_id: str, db: Session = Depends(get_db), _user=CATALOGUE):
    post = db.get(SocialPost, post_id)
    if post is None or post.channel != "status":
        raise HTTPException(status_code=404, detail="Card not found.")
    mark_posted(db, post)
    return view(db, post)


@router.post("/status-kit/{post_id}/swap")
def status_swap(post_id: str, db: Session = Depends(get_db), _user=CATALOGUE):
    post = db.get(SocialPost, post_id)
    if post is None or post.channel != "status":
        raise HTTPException(status_code=404, detail="Card not found.")
    try:
        swap(db, post)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return view(db, post)


def _email_probe(db, row, user):
    """The only real test of sending is to send, so this mails the person asking."""
    from services.social.clients import Result
    if not row.enabled:
        return Result(ok=False, error="Tick “Use this connection” and save first.")
    try:
        mailer.send(db, user.email, "Volt254 test email", "Sending from Volt254 works.")
    except mailer.MailError as exc:
        return Result(ok=False, error=str(exc))
    return Result(ok=True)


def _probe(db, provider: str, row, secrets: dict):
    from services.social.clients import Result
    if provider == "facebook":
        if not row.external_id or not secrets.get("page_access_token"):
            return Result(ok=False, error="Add the Page ID and the Page access token first.")
        return FacebookClient(row.external_id, secrets["page_access_token"]).page_info()
    if provider == "instagram":
        token = secrets.get("access_token") or (read_secrets(get_row(db, "facebook")) or {}).get("page_access_token")
        page = get_row(db, "facebook")
        account = row.external_id or ""
        page_id = page.external_id if page else ""
        if not token or not (account or page_id):
            return Result(ok=False, error="Connect the Facebook Page, or add an Instagram token and account ID.")
        client = InstagramClient(account, token, page_id or "")
        return client.check()
    if provider == "threads":
        if not secrets.get("access_token"):
            return Result(ok=False, error="Add the Threads access token first.")
        return ThreadsClient(secrets["access_token"], row.external_id or "").me()
    if provider == "x":
        if not all(secrets.get(key) for key in ("api_key", "api_secret", "access_token", "access_token_secret")):
            return Result(ok=False, error="Add all four X keys first.")
        return XClient(secrets).me()
    if provider == "tiktok":
        if not secrets.get("access_token"):
            return Result(ok=False, error="Add the TikTok access token first.")
        return TikTokClient(
            secrets.get("client_key") or "", secrets.get("client_secret") or "", secrets["access_token"], secrets.get("refresh_token") or "",
        ).user_info()
    if provider == "push":
        from services.push import PushError, client
        if not row.enabled or not secrets.get("service_account_json"):
            return Result(ok=False, error="Paste the Firebase key, tick “Use this connection” and save first.")
        fcm = client(db)
        if fcm is None:
            return Result(ok=False, error="The saved key can't be read. Paste it again.")
        try:
            fcm.access_token()
        except PushError as exc:
            return Result(ok=False, error=str(exc))
        return Result(ok=True)
    return Result(ok=False, error="Unknown connection.")
