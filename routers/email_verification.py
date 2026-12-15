"""Proving an email address belongs to the account: a six-digit code, typed while signed in.

A typed code rather than a link, so that someone who registered with another person's
address cannot get it confirmed by having that person click something.
"""
import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from auth.dependencies import get_current_user
from database.config import get_db
from database.models import User
from services import mailer

router = APIRouter(prefix="/api/me/email", tags=["My account"])
log = logging.getLogger(__name__)

VALID_MINUTES = 30
WAIT_SECONDS = 60
CODES_PER_DAY = 8
TRIES_PER_CODE = 5


def _digest(user: User, code: str) -> str:
    return hashlib.sha256(f"{user.id}:{(user.email or '').lower()}:{code}".encode()).hexdigest()


@router.post("/send-code")
def send_code(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.get(User, user.id)
    if row.email_verified_at:
        return {"verified": True}
    if not mailer.ready(db):
        raise HTTPException(status_code=503, detail="We can't send emails right now. Please try again later.")

    now = datetime.utcnow()
    last, sent = row.email_code_sent_at, row.email_code_sends or 0
    recent = sent if last and now - last < timedelta(hours=24) else 0
    if recent >= CODES_PER_DAY:
        raise HTTPException(status_code=429, detail="Too many codes today. Try again tomorrow.")
    # Take the slot before sending, so many requests at once still send one email.
    got = db.query(User).filter(
        User.id == row.id,
        or_(User.email_code_sent_at.is_(None), User.email_code_sent_at < now - timedelta(seconds=WAIT_SECONDS)),
    ).update({User.email_code_sent_at: now, User.email_code_sends: recent + 1}, synchronize_session=False)
    db.commit()
    if not got:
        raise HTTPException(status_code=429, detail="A code was just sent. Wait a minute before asking for another.")

    code = f"{secrets.randbelow(10 ** 6):06d}"
    db.refresh(row)
    try:
        mailer.send(db, row.email, f"{code} is your Volt254 code",
                    f"Your Volt254 confirmation code is {code}.\n\n"
                    f"Type it on the screen where you asked for it. It works for {VALID_MINUTES} minutes.\n\n"
                    "If you did not ask for this, ignore this email and do not share the code.")
    except mailer.MailError as exc:
        log.warning("Confirmation email not sent: %s", exc)
        row.email_code_sent_at, row.email_code_sends = last, sent
        db.commit()
        raise HTTPException(status_code=502, detail="We couldn't send the email. Please try again later.")
    row.email_code_hash = _digest(row, code)
    row.email_code_expires_at = now + timedelta(minutes=VALID_MINUTES)
    row.email_code_tries = 0
    db.commit()
    return {"verified": False, "sent_to": row.email}


class Code(BaseModel):
    code: str = Field(..., max_length=20)


@router.post("/verify")
def verify(data: Code, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    now = datetime.utcnow()
    # Count the try first, so guesses sent together are all counted.
    got = db.query(User).filter(
        User.id == user.id, User.email_code_hash.isnot(None),
        User.email_code_expires_at > now, User.email_code_tries < TRIES_PER_CODE,
    ).update({User.email_code_tries: User.email_code_tries + 1}, synchronize_session=False)
    db.commit()
    row = db.get(User, user.id)
    db.refresh(row)
    if row.email_verified_at:
        return {"verified": True}
    if not got:
        raise HTTPException(status_code=400, detail="That code no longer works. Ask for a new one.")
    typed = "".join(c for c in data.code if c.isdigit())
    if not hmac.compare_digest(row.email_code_hash, _digest(row, typed)):
        raise HTTPException(status_code=400, detail="That code is not right.")
    row.email_verified_at = now
    row.email_code_hash = None
    row.email_code_expires_at = None
    db.commit()
    return {"verified": True}
