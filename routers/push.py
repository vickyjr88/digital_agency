"""Push notifications: phones sign up here, and the team writes and sends notifications.

A notification starts as a draft. It can only go to its audience after a test has reached the
writer's own phone (or one account they name), and only to about as many phones as they saw
and confirmed, so a send never reaches more people than expected. It goes once.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from auth.dependencies import get_optional_current_user
from auth.staff import require_area
from database.config import get_db
from database.models import User
from database.push_models import PushCampaign, PushDevice
from services import push
from services import push_segments as segments

router = APIRouter(prefix="/api", tags=["Push notifications"])
TEAM = Depends(require_area("push"))

LINK = re.compile(r"^(/[^\s]*|https://[^\s]+)$")
VERSION = re.compile(r"^[0-9A-Za-z.+\-_ ]{1,40}$")
REQUESTS_PER_WINDOW, WINDOW_SECONDS = 60, 3600
_recent: dict = defaultdict(deque)


def _limit(request: Request) -> None:
    who = (request.headers.get("cf-connecting-ip") or request.headers.get("x-real-ip")
           or (request.client.host if request.client else "unknown"))
    now = time.monotonic()
    seen = _recent[who]
    while seen and now - seen[0] > WINDOW_SECONDS:
        seen.popleft()
    if len(seen) >= REQUESTS_PER_WINDOW:
        raise HTTPException(status_code=429, detail="Too many requests. Try again later.")
    seen.append(now)


# ---- Phones ----

class DeviceIn(BaseModel):
    token: str = Field(..., min_length=20, max_length=1024)
    platform: str = Field(..., max_length=10)
    app_version: Optional[str] = Field(None, max_length=40)


class TokenIn(BaseModel):
    token: str = Field(..., min_length=20, max_length=1024)


@router.post("/push/devices")
def register_device(data: DeviceIn, request: Request, db: Session = Depends(get_db),
                    user: Optional[User] = Depends(get_optional_current_user)):
    """Saves or refreshes a phone's token. Signed in, the phone is linked to the account."""
    _limit(request)
    platform = data.platform.lower()
    if platform not in ("android", "ios", "web"):
        raise HTTPException(status_code=422, detail="platform must be android, ios or web")
    version = data.app_version if data.app_version and VERSION.match(data.app_version) else None
    now = datetime.utcnow()
    device = db.query(PushDevice).filter(PushDevice.token == data.token).first()
    if device is None:
        device = PushDevice(token=data.token, platform=platform, app_version=version,
                            user_id=user.id if user else None, last_seen_at=now)
        db.add(device)
    else:
        device.platform = platform
        if version:
            device.app_version = version
        if user is not None:  # a signed-out refresh keeps the owner; a sign-in claims it
            device.user_id = user.id
        device.last_seen_at = now
        device.disabled_at = None
    db.commit()
    return {"ok": True, "linked": device.user_id is not None}


@router.post("/push/devices/unlink")
def unlink_device(data: TokenIn, request: Request, db: Session = Depends(get_db)):
    """On sign-out: the phone still gets broadcasts, but no longer that person's own notifications."""
    _limit(request)
    db.query(PushDevice).filter(PushDevice.token == data.token).update(
        {PushDevice.user_id: None}, synchronize_session=False)
    db.commit()
    return {"ok": True}


# ---- The team ----

class SegmentIn(BaseModel):
    segment: dict


class CampaignIn(SegmentIn):
    title: str = Field(..., max_length=200)
    body: str = Field(..., max_length=1000)
    link: Optional[str] = Field(None, max_length=500)


class TestIn(BaseModel):
    email: Optional[str] = Field(None, max_length=254)


class SendIn(BaseModel):
    expected_devices: int = Field(..., ge=1)


def _clean(data: CampaignIn) -> dict:
    title, body = data.title.strip(), data.body.strip()
    link = (data.link or "").strip() or None
    if not 2 <= len(title) <= 65:
        raise HTTPException(status_code=422, detail="Title must be 2 to 65 characters.")
    if not 2 <= len(body) <= 240:
        raise HTTPException(status_code=422, detail="Message must be 2 to 240 characters.")
    if link and not LINK.match(link):
        raise HTTPException(status_code=422, detail="Link must be a site path like /shop or a full https:// address.")
    try:
        segment = segments.parse(data.segment)
    except segments.SegmentError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"title": title, "body": body, "link": link, "segment": segment}


def _view(row: PushCampaign, db: Session, with_reach: bool = False) -> dict:
    try:
        audience = segments.describe(segments.parse(row.segment))
    except segments.SegmentError:
        audience = "Unknown audience"
    author = db.get(User, row.created_by) if row.created_by else None
    out = {
        "id": row.id, "title": row.title, "body": row.body, "link": row.link, "segment": row.segment,
        "audience": audience, "status": row.status, "created_by": (author.name or author.email) if author else None,
        "test_sent_at": _iso(row.test_sent_at), "sent_at": _iso(row.sent_at),
        "recipient_count": row.recipient_count, "success_count": row.success_count,
        "failure_count": row.failure_count, "last_error": row.last_error, "created_at": _iso(row.created_at),
    }
    if with_reach:
        try:
            out["current_reach"] = segments.reach(db, segments.parse(row.segment))
        except segments.SegmentError:
            out["current_reach"] = None
    return out


def _iso(value):
    return value.isoformat() if value else None


def _get(db: Session, campaign_id: str) -> PushCampaign:
    row = db.get(PushCampaign, campaign_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Notification not found.")
    return row


def _draft(db: Session, campaign_id: str) -> PushCampaign:
    row = _get(db, campaign_id)
    if row.status != "draft":
        raise HTTPException(status_code=409, detail="Only a draft can be changed.")
    return row


def _client(db: Session):
    fcm = push.client(db)
    if fcm is None:
        raise HTTPException(status_code=503, detail="Push is not set up yet. Save the Firebase key under Connections first.")
    return fcm


@router.get("/admin/push/status")
def status(db: Session = Depends(get_db), _user=TEAM):
    live = db.query(PushDevice).filter(PushDevice.disabled_at.is_(None))
    by_platform = dict(live.with_entities(PushDevice.platform, func.count(PushDevice.id)).group_by(PushDevice.platform).all())
    fcm = push.client(db)
    return {
        "configured": fcm is not None,
        "project_id": fcm.project_id if fcm else None,
        "devices": sum(by_platform.values()),
        "platforms": by_platform,
        "signed_in": live.filter(PushDevice.user_id.isnot(None)).count(),
        "audiences": segments.AUDIENCES,
        "platform_names": segments.PLATFORMS,
    }


@router.post("/admin/push/preview")
def preview(data: SegmentIn, db: Session = Depends(get_db), _user=TEAM):
    try:
        return segments.reach(db, segments.parse(data.segment))
    except segments.SegmentError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/admin/push/campaigns")
def list_campaigns(page: int = Query(1, ge=1), limit: int = Query(20, ge=1, le=100),
                   db: Session = Depends(get_db), _user=TEAM):
    query = db.query(PushCampaign)
    total = query.count()
    rows = query.order_by(PushCampaign.created_at.desc(), PushCampaign.id).offset((page - 1) * limit).limit(limit).all()
    return {"items": [_view(r, db) for r in rows], "page": page, "limit": limit, "total": total}


@router.post("/admin/push/campaigns", status_code=201)
def create_campaign(data: CampaignIn, db: Session = Depends(get_db), user=TEAM):
    fields = _clean(data)
    row = PushCampaign(**fields, status="draft", created_by=user.id)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _view(row, db, with_reach=True)


@router.get("/admin/push/campaigns/{campaign_id}")
def get_campaign(campaign_id: str, db: Session = Depends(get_db), _user=TEAM):
    return _view(_get(db, campaign_id), db, with_reach=True)


@router.put("/admin/push/campaigns/{campaign_id}")
def update_campaign(campaign_id: str, data: CampaignIn, db: Session = Depends(get_db), _user=TEAM):
    row = _draft(db, campaign_id)
    for key, value in _clean(data).items():
        setattr(row, key, value)
    row.test_sent_at = None  # changed words have not been tested
    db.commit()
    db.refresh(row)
    return _view(row, db, with_reach=True)


@router.delete("/admin/push/campaigns/{campaign_id}")
def delete_campaign(campaign_id: str, db: Session = Depends(get_db), _user=TEAM):
    row = _draft(db, campaign_id)
    db.delete(row)
    db.commit()
    return {"ok": True}


@router.post("/admin/push/campaigns/{campaign_id}/test")
def test_campaign(campaign_id: str, data: Optional[TestIn] = None, db: Session = Depends(get_db), user=TEAM):
    """Sends the draft to the writer's own phones, or to the phones of one account they name. Never further."""
    row = _get(db, campaign_id)
    fcm = _client(db)
    target = user
    email = ((data.email if data else None) or "").strip().lower()
    if email:
        target = db.query(User).filter(func.lower(User.email) == email).first()
        if target is None:
            raise HTTPException(status_code=404, detail="No Volt254 account uses that email.")
    devices = db.query(PushDevice).filter(PushDevice.user_id == target.id, PushDevice.disabled_at.is_(None)).all()
    if not devices:
        raise HTTPException(status_code=400, detail=(
            "That account has no phone that can get notifications yet. Sign in to the Volt254 app with it first."
            if email else
            "None of your phones can get notifications yet. Sign in to the Volt254 app on your phone first."))
    report = push.deliver(db, fcm, devices, push.build_message(
        f"[Test] {row.title}", row.body, row.link, "campaign_test", {"campaign_id": row.id}))
    if report.sent and row.status == "draft":
        row.test_sent_at = datetime.utcnow()
        db.commit()
    return report.as_dict()


@router.post("/admin/push/campaigns/{campaign_id}/send")
def send_campaign(campaign_id: str, data: SendIn, db: Session = Depends(get_db), _user=TEAM):
    row = _get(db, campaign_id)
    if row.status != "draft":
        raise HTTPException(status_code=409, detail="This notification was already sent.")
    if not row.test_sent_at:
        raise HTTPException(status_code=400, detail="Send a test to your own phone first.")
    fcm = _client(db)
    try:
        segment = segments.parse(row.segment)
    except segments.SegmentError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    devices = segments.devices_query(db, segment).all()
    if not devices:
        raise HTTPException(status_code=400, detail="Nobody in this audience can get notifications yet.")
    # A few new installs between checking and sending are fine; more means look again.
    slack = max(1, -(-data.expected_devices * 2 // 100))
    if len(devices) > data.expected_devices + slack:
        raise HTTPException(status_code=409, detail=(
            f"The audience has grown to {len(devices)} phones since you checked. Look again and confirm."))
    # Claim the draft first, so a double click can't send twice.
    claimed = db.query(PushCampaign).filter(PushCampaign.id == row.id, PushCampaign.status == "draft").update(
        {PushCampaign.status: "sending", PushCampaign.recipient_count: len(devices)}, synchronize_session=False)
    db.commit()
    if not claimed:
        raise HTTPException(status_code=409, detail="This notification is already being sent.")
    try:
        report = push.deliver(db, fcm, devices, push.build_message(
            row.title, row.body, row.link, "campaign", {"campaign_id": row.id}))
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        row = _get(db, campaign_id)
        row.status, row.last_error = "failed", str(exc)[:500]
        db.commit()
        raise HTTPException(status_code=502, detail="Sending stopped part way. Nothing will be sent again automatically.")
    row = _get(db, campaign_id)
    row.status = "sent" if report.sent else "failed"
    row.sent_at = datetime.utcnow()
    row.success_count, row.failure_count = report.sent, report.failed
    row.last_error = report.last_error[:500] or None
    db.commit()
    return report.as_dict()
