"""Unattended product posts. Off until a person starts it, and a kill switch stops everything.

The database claims each (channel, slot) before any network call, so two server
processes cannot post the same slot. A slot older than 90 minutes is skipped.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from database.affiliate_models import Product
from database.social_models import SocialPost
from services.social import http
from services.social.catalogue import image_urls, offer_for, postable, product_url, whatsapp_link
from services.social.clients import (
    FacebookClient, InstagramClient, Result, ThreadsClient, TikTokClient, XClient,
)
from services.social.rules import CHANNELS, caption_for, due_slots, naive_utc, photo_limit, pick
from services.social.store import (
    channel_enabled, configured, get_row, instagram_ready, public_error, read_secrets, secret_value, settings,
)
from services.social.tokens import renew_threads, renew_tiktok

MAX_ATTEMPTS = 3
RETRY_GAP = timedelta(minutes=10)
RETRY_WINDOW = timedelta(hours=2)
POLL_STEPS = 20


class PosterError(ValueError):
    """A reason the screen can show. It never contains a token."""


def tick(db, now: datetime | None = None, sleeper=time.sleep) -> None:
    moment = now or datetime.now(timezone.utc)
    row = settings(db)
    if row.killed:
        return
    renew_threads(db, moment)
    renew_tiktok(db, moment)
    if not row.started:
        return
    for channel in CHANNELS:
        if not channel_enabled(row, channel) or not connection_ready(db, channel):
            continue
        settle_stuck(db, channel, moment)
        for slot in due_slots(row.times or [], moment):
            run_slot(db, channel, slot, moment, sleeper, row)
        retry_due(db, channel, moment, sleeper, row)


def preview(db, channel: str, now: datetime | None = None) -> dict:
    moment = now or datetime.now(timezone.utc)
    row = settings(db)
    product, reason = choose(db, channel, moment, row)
    if product is None:
        return {"product": None, "reason": reason, "notes": notes_for(channel, row)}
    urls = image_urls(product)[: photo_limit(channel, row.photos_per_post)]
    return {
        "product": {"id": product.id, "name": product.name, "slug": product.slug, "price_label": offer_for(product).price_label},
        "caption": _caption(db, channel, product, row),
        "image_url": urls[0] if urls else "",
        "photos": len(urls),
        "notes": notes_for(channel, row),
        "reason": "",
    }


def post_now(db, channel: str, *, product_id: str | None, actor: str, now: datetime | None = None, sleeper=time.sleep) -> SocialPost:
    moment = now or datetime.now(timezone.utc)
    row = settings(db)
    if row.killed:
        raise PosterError("Posting is switched off for the whole shop.")
    if channel not in CHANNELS:
        raise PosterError("Unknown channel.")
    if not connection_ready(db, channel):
        raise PosterError(f"{channel.title()} is not set up under Connections.")
    if product_id:
        product = db.get(Product, product_id)
        if product is None or not image_urls(product):
            raise PosterError("That product has no photo that can be fetched over https.")
    else:
        product, reason = choose(db, channel, moment, row)
        if product is None:
            raise PosterError(reason)
    slot = f"manual-{int(moment.timestamp())}-{uuid.uuid4().hex[:4]}"
    post = SocialPost(
        channel=channel, slot_key=slot, product_id=product.id, status="pending",
        scheduled_for=naive_utc(moment), triggered_by=str(actor)[:40],
        created_at=naive_utc(moment), updated_at=naive_utc(moment), attempts=0,
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    return publish(db, post, moment, sleeper, row)


def take_down(db, post: SocialPost) -> tuple[bool, str]:
    if post.channel in {"instagram", "tiktok"}:
        message = "Instagram does not let other apps delete posts." if post.channel == "instagram" else "TikTok does not let other apps delete posts."
        post.detail = message
        db.commit()
        return False, message
    if post.status != "posted" or not post.external_id:
        return False, "This post is not live on the channel."
    client = build_client(db, post.channel)
    if client is None:
        return False, "That channel is not set up under Connections."
    result = client.delete_post(post.external_id)
    if result.ok:
        post.status = "removed"
        post.detail = "Taken down"
        db.commit()
        return True, ""
    post.detail = (result.error or "Could not take it down.")[:500]
    db.commit()
    return False, post.detail


def connection_ready(db, channel: str) -> bool:
    if channel == "instagram":
        return instagram_ready(db)
    return configured(db, channel)


def build_client(db, channel: str):
    if channel == "facebook":
        row = get_row(db, "facebook")
        secrets = read_secrets(row) or {}
        if not row or not secrets.get("page_access_token"):
            return None
        return FacebookClient(row.external_id or "", secrets["page_access_token"])
    if channel == "instagram":
        row = get_row(db, "instagram")
        facebook = get_row(db, "facebook")
        secrets = read_secrets(row) or {}
        token = secrets.get("access_token") or secret_value(db, "facebook", "page_access_token")
        account = (row.external_id if row else "") or ""
        page_id = facebook.external_id if facebook else ""
        if not token or not (account or page_id):
            return None
        return InstagramClient(account, token, page_id or "")
    if channel == "threads":
        row = get_row(db, "threads")
        secrets = read_secrets(row) or {}
        if not secrets.get("access_token"):
            return None
        return ThreadsClient(secrets["access_token"], (row.external_id if row else "") or "")
    if channel == "x":
        row = get_row(db, "x")
        secrets = read_secrets(row) or {}
        if not all(secrets.get(key) for key in ("api_key", "api_secret", "access_token", "access_token_secret")):
            return None
        return XClient(secrets)
    if channel == "tiktok":
        row = get_row(db, "tiktok")
        secrets = read_secrets(row) or {}
        needed = ("client_key", "client_secret", "access_token", "refresh_token")
        if not all(secrets.get(key) for key in needed):
            return None
        return TikTokClient(secrets["client_key"], secrets["client_secret"], secrets["access_token"], secrets["refresh_token"])
    return None


def publish(db, post: SocialPost, now: datetime, sleeper, row) -> SocialPost:
    moment = naive_utc(now)
    product = db.get(Product, post.product_id) if post.product_id else None
    urls = image_urls(product) if product else []
    urls = urls[: photo_limit(post.channel, row.photos_per_post)]
    if not urls:
        post.status = "failed"
        post.detail = "The product has no photo that can be fetched over https."
        post.updated_at = moment
        db.commit()
        return post
    post.caption = _caption(db, post.channel, product, row)
    post.image_url = urls[0]
    post.attempts = (post.attempts or 0) + 1
    post.updated_at = moment
    db.commit()
    try:
        result = _send(db, post, urls, sleeper, row)
    except Exception as exc:
        result = Result(ok=False, error=public_error(f"{type(exc).__name__}"), transient=True)
    if result.ok:
        post.status = "posted"
        post.external_id = result.id
        permalink = (result.data or {}).get("permalink") or _permalink(post.channel, result.id)
        post.permalink = permalink
        post.posted_at = moment
        post.detail = ((result.data or {}).get("detail") or "")[:500]
    elif result.transient and post.attempts < MAX_ATTEMPTS:
        post.status = "retry"
        post.detail = (result.error or "Temporary failure")[:500]
    else:
        post.status = "failed"
        post.detail = (result.error or "The post was refused")[:500]
    post.updated_at = moment
    db.commit()
    db.refresh(post)
    return post


def post_view(post: SocialPost, product=None) -> dict:
    return {
        "id": post.id,
        "channel": post.channel,
        "slot_key": post.slot_key,
        "product_id": post.product_id,
        "product_name": getattr(product, "name", "") or "",
        "caption": post.caption or "",
        "image_url": post.image_url or "",
        "status": post.status,
        "detail": post.detail or "",
        "attempts": post.attempts or 0,
        "permalink": post.permalink or "",
        "posted_at": post.posted_at.isoformat() if post.posted_at else None,
        "scheduled_for": post.scheduled_for.isoformat() if post.scheduled_for else None,
        "triggered_by": post.triggered_by or "",
    }


def notes_for(channel: str, row) -> list[str]:
    found = []
    if channel == "x":
        found.append("X charges about US$0.20 for a post that contains a link.")
    if channel == "tiktok":
        if (row.tiktok_mode or "INBOX") != "DIRECT":
            found.append("TikTok posts go to the account inbox until the app is audited. Open TikTok to publish them.")
        found.append("TikTok cannot delete a post through this screen.")
    if channel == "instagram":
        found.append("Instagram cannot delete a post through this screen.")
    return found


def choose(db, channel: str, now: datetime, row):
    products = postable(db)
    if not products:
        return None, "No product with a photo is ready to post."
    last_posted = _last_posted(db, channel)
    last_category = _last_category(db, channel)
    from services.social.catalogue import candidate_for
    candidates = [candidate_for(product) for product in products]
    chosen = pick(candidates, last_posted, now, row.cooldown_days or 30, last_category)
    if chosen is None:
        return None, "Every ready product was posted recently."
    return db.get(Product, chosen.id), ""


def run_slot(db, channel, slot, now, sleeper, row) -> None:
    moment = naive_utc(now)
    post = SocialPost(
        channel=channel, slot_key=slot["key"], status="pending", scheduled_for=slot["at"],
        triggered_by="schedule", attempts=0, created_at=moment, updated_at=moment,
    )
    try:
        db.add(post)
        db.commit()
    except IntegrityError:
        db.rollback()
        return
    db.refresh(post)
    product, reason = choose(db, channel, now, row)
    if product is None:
        post.status = "skipped"
        post.detail = reason[:500]
        post.updated_at = moment
        db.commit()
        return
    post.product_id = product.id
    db.commit()
    publish(db, post, now, sleeper, row)


def retry_due(db, channel, now, sleeper, row) -> None:
    moment = naive_utc(now)
    earliest = moment - RETRY_WINDOW
    rows = (
        db.query(SocialPost)
        .filter(SocialPost.channel == channel, SocialPost.status == "retry", SocialPost.attempts < MAX_ATTEMPTS)
        .all()
    )
    for post in rows:
        if post.scheduled_for and post.scheduled_for < earliest:
            post.status = "failed"
            post.detail = (post.detail or "The slot expired before it could be posted.")[:500]
            post.updated_at = moment
            db.commit()
            continue
        if post.updated_at and moment - post.updated_at < RETRY_GAP:
            continue
        claimed = (
            db.query(SocialPost)
            .filter(SocialPost.id == post.id, SocialPost.status == "retry")
            .update({"status": "pending", "updated_at": moment})
        )
        db.commit()
        if claimed != 1:
            continue
        db.refresh(post)
        publish(db, post, now, sleeper, row)


def settle_stuck(db, channel, now) -> None:
    """A pending row left by a crash is not sent again once a send was counted.

    Sending twice would publish the product twice. The person can Post now after checking the channel.
    """
    moment = naive_utc(now)
    cutoff = moment - RETRY_GAP
    rows = db.query(SocialPost).filter(SocialPost.channel == channel, SocialPost.status == "pending").all()
    for post in rows:
        if post.updated_at and post.updated_at >= cutoff:
            continue
        if post.attempts:
            post.status = "failed"
            post.detail = "Interrupted after a send was attempted. Check the channel before posting it again."
        else:
            post.status = "retry"
        post.updated_at = moment
        db.commit()


def _send(db, post: SocialPost, urls: list[str], sleeper, row) -> Result:
    channel = post.channel
    if channel == "facebook":
        return _facebook(db, post.caption or "", urls)
    if channel == "instagram":
        return _carousel_graph(build_client(db, "instagram"), "Instagram", post.caption or "", urls, sleeper)
    if channel == "threads":
        return _carousel_graph(build_client(db, "threads"), "Threads", post.caption or "", urls, sleeper)
    if channel == "x":
        return _x(db, post.caption or "", urls)
    if channel == "tiktok":
        return _tiktok(db, post.caption or "", urls, sleeper, row)
    return Result(ok=False, error="Unknown channel.", transient=False)


def _facebook(db, caption: str, urls: list[str]) -> Result:
    client = build_client(db, "facebook")
    if client is None:
        return Result(ok=False, error="Facebook is not set up under Connections.", transient=False)
    if len(urls) < 2:
        result = client.post_photo(urls[0], caption)
        if result.ok:
            result.data = {**result.data, "permalink": f"https://www.facebook.com/{result.id}"}
        return result
    ids = []
    left_out = 0
    for index, url in enumerate(urls):
        uploaded = client.upload_photo(url)
        if uploaded.ok:
            ids.append(uploaded.id)
        elif index == 0 or uploaded.transient:
            return uploaded
        else:
            left_out += 1
    if len(ids) < 2:
        result = client.post_photo(urls[0], caption)
    else:
        result = client.post_with_photos(caption, ids)
    if result.ok:
        result.data = {**result.data, "permalink": f"https://www.facebook.com/{result.id}", "detail": _left_out(left_out)}
    return result


def _carousel_graph(client, label: str, caption: str, urls: list[str], sleeper) -> Result:
    if client is None:
        return Result(ok=False, error=f"{label} is not set up under Connections.", transient=False)
    ids = []
    left_out = 0
    if len(urls) > 1:
        for index, url in enumerate(urls):
            item = _container_ready(client, client.create_item(url), sleeper, label)
            if item.ok:
                ids.append(item.id)
            elif index == 0 or item.transient:
                return item
            else:
                left_out += 1
    if len(ids) > 1:
        created = client.create_carousel(ids, caption)
    else:
        created = client.create_container(urls[0], caption)
    ready = _container_ready(client, created, sleeper, label)
    if not ready.ok:
        return ready
    published = client.publish(ready.id)
    if not published.ok:
        return published
    link = client.permalink(published.id)
    permalink = (link.data or {}).get("permalink") if link.ok else ""
    return Result(ok=True, id=published.id, data={"permalink": permalink or "", "detail": _left_out(left_out)})


def _container_ready(client, created: Result, sleeper, label: str) -> Result:
    if not created.ok:
        return created
    for _step in range(POLL_STEPS):
        status = client.container_status(created.id)
        if not status.ok:
            return status
        state = (status.data or {}).get("status_code") or (status.data or {}).get("status")
        if state == "FINISHED":
            return created
        if state in {"ERROR", "EXPIRED"}:
            message = (status.data or {}).get("error_message") or f"{label} could not use the picture ({state})."
            return Result(ok=False, error=str(message)[:400], transient=False)
        sleeper(3)
    return Result(ok=False, error=f"{label} was still preparing the post. It will be tried again.", transient=True)


def _x(db, caption: str, urls: list[str]) -> Result:
    client = build_client(db, "x")
    if client is None:
        return Result(ok=False, error="X is not set up under Connections.", transient=False)
    media_ids = []
    left_out = 0
    for index, url in enumerate(urls[:4]):
        blob = http.fetch_bytes(url)
        if not blob:
            if index == 0:
                return Result(ok=False, error="The product photo could not be downloaded for X.", transient=True)
            left_out += 1
            continue
        uploaded = client.upload(blob)
        if uploaded.ok:
            media_ids.append(uploaded.id)
        elif index == 0 or uploaded.transient:
            return uploaded
        else:
            left_out += 1
    if not media_ids:
        return Result(ok=False, error="X received no picture.", transient=False)
    result = client.tweet(caption, media_ids)
    if result.ok and left_out:
        result.data = {**result.data, "detail": _left_out(left_out)}
    return result


def _tiktok(db, caption: str, urls: list[str], sleeper, row) -> Result:
    client = build_client(db, "tiktok")
    if client is None:
        return Result(ok=False, error="TikTok is not set up under Connections.", transient=False)
    title, _, description = (caption or "").partition("\n")
    started = client.init_photo(urls, title[:90], description, row.tiktok_mode or "INBOX")
    if not started.ok:
        return started
    state = ""
    data = {}
    for _step in range(30):
        status = client.publish_status(started.id)
        if not status.ok:
            return status
        data = status.data or {}
        state = data.get("status") or ""
        if state in {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX", "FAILED"}:
            break
        sleeper(3)
    if state == "FAILED":
        reason = str(data.get("fail_reason") or "unknown reason")
        return Result(ok=False, error=f"TikTok could not post it: {reason}"[:400], transient=reason in {"rate_limit_exceeded", "internal_error", "photo_pull_failed"})
    if state == "SEND_TO_USER_INBOX":
        detail = "In the TikTok inbox. Open TikTok to finish and publish it."
    elif state == "PUBLISH_COMPLETE" and (row.tiktok_mode or "INBOX") != "DIRECT":
        detail = "Finished in the TikTok app."
    elif state == "PUBLISH_COMPLETE":
        detail = ""
    else:
        detail = "TikTok was still processing it. Check the TikTok app."
    return Result(ok=True, id=started.id, data={"detail": detail})


def _caption(db, channel: str, product, row) -> str:
    url = product_url(row.origin, product.slug, channel, "autopost")
    whatsapp = whatsapp_link(row.whatsapp_number)
    return caption_for(channel, offer_for(product), url, whatsapp)


def _last_posted(db, channel: str) -> dict:
    found = {}
    rows = db.query(SocialPost).filter(SocialPost.channel == channel, SocialPost.status == "posted").all()
    for post in rows:
        if not post.product_id or not post.posted_at:
            continue
        previous = found.get(post.product_id)
        if previous is None or post.posted_at > previous:
            found[post.product_id] = post.posted_at
    return found


def _last_category(db, channel: str) -> str | None:
    post = (
        db.query(SocialPost)
        .filter(SocialPost.channel == channel, SocialPost.status == "posted")
        .order_by(SocialPost.posted_at.desc())
        .first()
    )
    if not post or not post.product_id:
        return None
    product = db.get(Product, post.product_id)
    return product.category if product else None


def _permalink(channel: str, external_id: str) -> str:
    if channel == "facebook" and external_id:
        return f"https://www.facebook.com/{external_id}"
    if channel == "x" and external_id:
        return f"https://x.com/i/web/status/{external_id}"
    return ""


def _left_out(count: int) -> str:
    if not count:
        return ""
    word = "photo was" if count == 1 else "photos were"
    return f"{count} {word} refused and left out"
