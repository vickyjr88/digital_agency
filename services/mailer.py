"""Send one plain email through Brevo or Resend.

The key is saved under Admin → Connections → Email, and only there: until it is,
nobody is asked to confirm an address, because no code could reach them.
"""
from __future__ import annotations

import os

import requests

from services.social.store import get_row, read_secrets

TIMEOUT = 15


class MailError(RuntimeError):
    pass


def _settings(db) -> dict | None:
    row = get_row(db, "email")
    saved = (read_secrets(row) or {}) if row is not None and row.enabled else {}
    config = dict(row.config or {}) if row is not None else {}
    for provider, key in (("brevo", saved.get("brevo_api_key")), ("resend", saved.get("resend_api_key"))):
        if key:
            return {
                "provider": provider, "key": key,
                "from_email": config.get("from_email") or os.environ.get("FROM_EMAIL") or "",
                "from_name": config.get("from_name") or "Volt254",
            }
    return None


def ready(db) -> bool:
    found = _settings(db)
    return bool(found and found["from_email"])


def send(db, to: str, subject: str, text: str) -> None:
    found = _settings(db)
    if not found or not found["from_email"]:
        raise MailError("Email sending is not set up.")
    if found["provider"] == "brevo":
        url = "https://api.brevo.com/v3/smtp/email"
        headers = {"api-key": found["key"]}
        body = {"sender": {"email": found["from_email"], "name": found["from_name"]},
                "to": [{"email": to}], "subject": subject, "textContent": text}
    else:
        url = "https://api.resend.com/emails"
        headers = {"Authorization": f"Bearer {found['key']}"}
        body = {"from": f"{found['from_name']} <{found['from_email']}>", "to": [to], "subject": subject, "text": text}
    try:
        response = requests.post(url, json=body, headers=headers, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise MailError(f"Could not reach {found['provider']}.") from exc
    if response.status_code >= 300:
        try:
            reason = str(response.json().get("message") or "")
        except ValueError:
            reason = ""
        raise MailError(f"{found['provider']} refused the message ({response.status_code}). {reason}".strip())
