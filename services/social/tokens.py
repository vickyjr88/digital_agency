"""Renew Threads and TikTok tokens and write the new values back to the connection.

A failed renewal leaves the current token in place. TikTok's new refresh token is
saved in the same write that replaces the old one: the old value is never cleared first.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from services.social.clients import ThreadsClient, TikTokClient
from services.social.rules import naive_utc
from services.social.store import get_row, public_error, read_secrets, settings, write_secrets

THREADS_WITHIN = timedelta(days=20)
THREADS_GAP = timedelta(hours=1)
TIKTOK_WITHIN = timedelta(minutes=30)


def renew_threads(db, now: datetime) -> str:
    row = get_row(db, "threads")
    secrets = read_secrets(row) or {}
    token = secrets.get("access_token")
    if row is None or not row.enabled or not token or not row.token_expires_at:
        return "not_needed"
    expires = row.token_expires_at
    moment = naive_utc(now)
    if expires - moment > THREADS_WITHIN:
        return "not_needed"
    if row.last_refresh_at and moment - row.last_refresh_at < THREADS_GAP:
        return "not_needed"
    row.last_refresh_at = moment
    db.commit()
    result = ThreadsClient(token, row.external_id or "").refresh()
    current = settings(db)
    new_token = (result.data or {}).get("access_token")
    if result.ok and new_token:
        lifetime = int((result.data or {}).get("expires_in") or 60 * 24 * 3600)
        write_secrets(db, "threads", {"access_token": new_token}, expires_at=moment + timedelta(seconds=lifetime))
        current.threads_token_error = None
        db.commit()
        return "renewed"
    current.threads_token_error = public_error(result.error or "Threads did not return a new token.", secrets)[:240]
    db.commit()
    return "failed"


def renew_tiktok(db, now: datetime) -> str:
    row = get_row(db, "tiktok")
    secrets = read_secrets(row) or {}
    if row is None or not row.enabled or not secrets.get("refresh_token") or not secrets.get("client_key"):
        return "not_needed"
    if row.token_expires_at is None:
        return "not_needed"
    moment = naive_utc(now)
    if row.token_expires_at - moment > TIKTOK_WITHIN:
        return "not_needed"
    if row.last_refresh_at and moment - row.last_refresh_at < THREADS_GAP:
        return "not_needed"
    row.last_refresh_at = moment
    db.commit()
    result = TikTokClient(
        secrets["client_key"], secrets.get("client_secret") or "", secrets.get("access_token") or "", secrets["refresh_token"],
    ).refresh()
    current = settings(db)
    data = result.data or {}
    if not result.ok or not data.get("access_token") or not data.get("refresh_token"):
        current.tiktok_token_error = public_error(result.error or "TikTok did not return a new token.", secrets)[:240]
        db.commit()
        return "failed"
    lifetime = int(data.get("expires_in") or 2 * 3600)
    write_secrets(
        db, "tiktok",
        {"access_token": data["access_token"], "refresh_token": data["refresh_token"]},
        expires_at=moment + timedelta(seconds=lifetime),
    )
    current.tiktok_token_error = None
    db.commit()
    return "renewed"
