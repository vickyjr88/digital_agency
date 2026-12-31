"""Forgotten password: a six-digit code sent to the account's email, then a new password.

A typed code rather than a link, so it works the same on the website and in the phone app.
The answers never say whether an address has an account: every request gets the same reply,
and the email is sent after the reply, so the time taken says nothing either.
Codes are stored hashed, work for 30 minutes and once only, and allow 5 tries.
"""
import hashlib
import hmac
import logging
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from auth.utils import SECRET_KEY, create_access_token, get_password_hash
from database.config import get_db
from database.models import User
from services import mailer

router = APIRouter(prefix="/api/auth/password", tags=["Authentication"])
log = logging.getLogger(__name__)

VALID_MINUTES = 30
WAIT_SECONDS = 60
CODES_PER_DAY = 5
TRIES_PER_CODE = 5
REQUESTS_PER_WINDOW, WINDOW_SECONDS = 10, 3600  # per address the requests come from
SENT = {"sent": True, "message": "If that email has a Volt254 account, a code is on its way. It works for 30 minutes."}
WRONG = "That code isn't right or has run out. Check the email, or ask for a new code."
_recent: dict = defaultdict(deque)


def _limit(request: Request) -> None:
    who = (request.headers.get("cf-connecting-ip") or request.headers.get("x-real-ip")
           or (request.client.host if request.client else "unknown"))
    now = time.monotonic()
    seen = _recent[who]
    while seen and now - seen[0] > WINDOW_SECONDS:
        seen.popleft()
    if len(seen) >= REQUESTS_PER_WINDOW:
        raise HTTPException(status_code=429, detail="Too many tries from here. Wait an hour and try again.")
    seen.append(now)


def _digest(user: User, code: str) -> str:
    message = f"reset:{user.id}:{(user.email or '').lower()}:{code}".encode()
    return hmac.new(SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def _find(db: Session, email: str):
    return db.query(User).filter(func.lower(User.email) == email.strip().lower()).first()


class Forgot(BaseModel):
    # Plain text, matched to the saved address: a stricter email check could refuse an address that has an account.
    email: str = Field(..., min_length=3, max_length=255)


class Reset(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    code: str = Field(..., max_length=20)
    password: str = Field(..., max_length=200)


def _send_code(bind, user_id: str, code: str) -> None:
    """Runs after the reply. A new session, as the request's own is closed by then."""
    db = Session(bind=bind)
    try:
        user = db.get(User, user_id)
        mailer.send(db, user.email, f"{code} is your Volt254 password code",
                    f"Someone asked to reset the password of your Volt254 account.\n\n"
                    f"Your code is {code}. Type it where you asked for it, with your new password. "
                    f"It works for {VALID_MINUTES} minutes, once.\n\n"
                    "If you did not ask for this, ignore this email: your password stays as it is. "
                    "Never share this code.")
    except Exception as exc:  # noqa: BLE001 - the reply has gone; only the log can tell
        log.warning("Password code not sent: %s", exc)
        user = db.get(User, user_id)
        if user is not None:
            user.password_reset_hash = None
            db.commit()
    finally:
        db.close()


@router.post("/forgot")
def forgot(data: Forgot, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    _limit(request)
    if not mailer.ready(db):
        raise HTTPException(status_code=503, detail="We can't send emails right now. Please try again later.")
    user = _find(db, data.email)
    if user is None:
        return SENT

    now = datetime.utcnow()
    last, sent = user.password_reset_sent_at, user.password_reset_sends or 0
    recent = sent if last and now - last < timedelta(hours=24) else 0
    if recent >= CODES_PER_DAY:
        return SENT  # quietly: a limit message would show the account exists
    # Take the slot before sending, so many requests at once still send one email.
    got = db.query(User).filter(
        User.id == user.id,
        or_(User.password_reset_sent_at.is_(None), User.password_reset_sent_at < now - timedelta(seconds=WAIT_SECONDS)),
    ).update({User.password_reset_sent_at: now, User.password_reset_sends: recent + 1}, synchronize_session=False)
    db.commit()
    if not got:
        return SENT

    code = f"{secrets.randbelow(10 ** 6):06d}"
    db.refresh(user)
    user.password_reset_hash = _digest(user, code)
    user.password_reset_expires_at = now + timedelta(minutes=VALID_MINUTES)
    user.password_reset_tries = 0
    db.commit()
    background.add_task(_send_code, db.get_bind(), user.id, code)
    return SENT


@router.post("/reset")
def reset(data: Reset, request: Request, db: Session = Depends(get_db)):
    _limit(request)
    if len(data.password) < 8:
        raise HTTPException(status_code=400, detail="Use at least 8 characters for the new password.")
    user = _find(db, data.email)
    if user is None:
        raise HTTPException(status_code=400, detail=WRONG)
    now = datetime.utcnow()
    # Count the try first, so guesses sent together are all counted.
    got = db.query(User).filter(
        User.id == user.id, User.password_reset_hash.isnot(None),
        User.password_reset_expires_at > now, User.password_reset_tries < TRIES_PER_CODE,
    ).update({User.password_reset_tries: User.password_reset_tries + 1}, synchronize_session=False)
    db.commit()
    db.refresh(user)
    typed = "".join(c for c in data.code if c.isdigit())
    if not got or not hmac.compare_digest(user.password_reset_hash or "", _digest(user, typed)):
        raise HTTPException(status_code=400, detail=WRONG)

    user.password_hash = get_password_hash(data.password)
    user.password_reset_hash = None
    user.password_reset_expires_at = None
    if not user.email_verified_at:
        user.email_verified_at = now  # they just read an email sent to it
    db.commit()
    token = create_access_token(data={"sub": user.email, "user_id": user.id})
    return {"access_token": token, "token_type": "bearer"}
