"""Send push notifications through Firebase Cloud Messaging (the HTTP v1 API).

The Firebase service account key is saved under Admin > Connections > Push notifications,
encrypted like every other key there. Until it is saved, every send is a quiet no-op and the
admin page says push is not set up. No Firebase SDK: a signed token and two HTTPS calls.
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from database.push_models import PushDevice

log = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
TOKEN_URI = "https://oauth2.googleapis.com/token"
SITE = "https://volt254.co.ke"
ANDROID_CHANNEL = "volt254_default"  # the app creates this channel, with the same id
TIMEOUT = 10
CONCURRENCY = 10
PROVIDER = "push"
SECRET = "service_account_json"


class PushError(RuntimeError):
    """Safe to show: it never holds the key."""


def parse_service_account(raw: str) -> dict:
    """Checks a pasted key file. Accepts the JSON itself or base64 of it."""
    text = (raw or "").strip()
    if not text:
        raise PushError("Paste the whole key file.")
    if not text.startswith("{"):
        try:
            text = base64.b64decode(text).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            raise PushError("That is not a Firebase key file. Paste the whole .json file.") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise PushError("That is not a Firebase key file. Paste the whole .json file.") from exc
    if not isinstance(data, dict) or data.get("type") not in (None, "service_account"):
        raise PushError("That file is not a service account key.")
    missing = [key for key in ("project_id", "client_email", "private_key") if not data.get(key)]
    if missing:
        raise PushError(f"The key file is missing {', '.join(missing)}.")
    try:
        serialization.load_pem_private_key(data["private_key"].encode(), password=None)
    except Exception as exc:  # noqa: BLE001
        raise PushError("The private key in that file can't be read.") from exc
    return {"project_id": data["project_id"], "client_email": data["client_email"],
            "private_key": data["private_key"], "token_uri": data.get("token_uri") or TOKEN_URI}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


@dataclass
class Result:
    ok: bool
    dead: bool = False  # Firebase says this token will never work again
    error: str = ""


class FcmClient:
    def __init__(self, account: dict, session=None):
        self.account = account
        self.http = session or requests
        self._token: Optional[str] = None
        self._expires = 0.0
        self._lock = threading.Lock()

    @property
    def project_id(self) -> str:
        return self.account["project_id"]

    def _assertion(self, now: int) -> str:
        header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = _b64url(json.dumps({
            "iss": self.account["client_email"], "scope": SCOPE,
            "aud": self.account.get("token_uri") or TOKEN_URI, "iat": now, "exp": now + 3600,
        }).encode())
        key = serialization.load_pem_private_key(self.account["private_key"].encode(), password=None)
        signature = key.sign(f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{header}.{claims}.{_b64url(signature)}"

    def access_token(self) -> str:
        with self._lock:
            if self._token and self._expires - 60 > time.time():
                return self._token
            now = int(time.time())
            try:
                response = self.http.post(self.account.get("token_uri") or TOKEN_URI, data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": self._assertion(now),
                }, timeout=TIMEOUT)
            except requests.RequestException as exc:
                raise PushError("Could not reach Google to sign in with the key.") from exc
            if response.status_code != 200:
                raise PushError(f"Google refused the key ({response.status_code}). It may have been deleted; make a new one.")
            body = response.json()
            self._token = body["access_token"]
            self._expires = now + int(body.get("expires_in") or 3600)
            return self._token

    def send(self, token: str, message: dict) -> Result:
        try:
            bearer = self.access_token()
        except PushError as exc:
            return Result(ok=False, error=str(exc))
        try:
            response = self.http.post(
                f"https://fcm.googleapis.com/v1/projects/{self.project_id}/messages:send",
                json={"message": {**message, "token": token}},
                headers={"Authorization": f"Bearer {bearer}"}, timeout=TIMEOUT,
            )
        except requests.RequestException as exc:
            return Result(ok=False, error=f"Could not reach Firebase: {exc.__class__.__name__}")
        if response.status_code == 200:
            return Result(ok=True)
        text = (response.text or "")[:300]
        # 404 UNREGISTERED: the app was removed or the token replaced. 400 naming the
        # registration token: never a real token. Neither will ever work.
        dead = response.status_code == 404 or "UNREGISTERED" in text or (
            response.status_code == 400 and "registration token" in text.lower())
        return Result(ok=False, dead=dead, error=f"Firebase {response.status_code}: {text}")


# One client per saved key, so the Google sign-in is reused between sends.
_cache: Dict[str, FcmClient] = {}


def client(db) -> Optional[FcmClient]:
    """The client for the saved key, or None when push is not set up or switched off."""
    from services.social.store import get_row, read_secrets
    row = get_row(db, PROVIDER)
    if row is None or not row.enabled:
        return None
    raw = (read_secrets(row) or {}).get(SECRET)
    if not raw:
        return None
    if raw in _cache:
        return _cache[raw]
    try:
        account = parse_service_account(raw)
    except PushError as exc:
        log.warning("Push off: %s", exc)
        return None
    _cache.clear()
    _cache[raw] = FcmClient(account)
    return _cache[raw]


def absolute(link: Optional[str]) -> Optional[str]:
    if not link:
        return None
    if link.startswith("https://") or link.startswith("http://"):
        return link
    return SITE + (link if link.startswith("/") else "/" + link)


def build_message(title: str, body: str, link: Optional[str] = None, kind: str = "",
                  data: Optional[Dict[str, str]] = None) -> dict:
    payload = {str(k): str(v) for k, v in (data or {}).items()}
    url = absolute(link)
    if url:
        payload["link"] = url
    if kind:
        payload["type"] = kind
    message = {
        "notification": {"title": title[:120], "body": body[:400]},
        "data": payload,
        # No click_action: a tap opens the app, which reads `link` and goes to that screen.
        "android": {"priority": "HIGH", "notification": {"channel_id": ANDROID_CHANNEL}},
    }
    if url:
        message["webpush"] = {"fcm_options": {"link": url}}
    return message


@dataclass
class Report:
    devices: int = 0
    sent: int = 0
    failed: int = 0
    removed: int = 0
    last_error: str = ""
    errors: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"devices": self.devices, "sent": self.sent, "failed": self.failed,
                "removed": self.removed, "last_error": self.last_error}


def deliver(db, fcm: FcmClient, devices: Iterable[PushDevice], message: dict) -> Report:
    """Sends to each device, and switches off tokens Firebase rejects for good."""
    targets = [(d.id, d.token) for d in devices]
    report = Report(devices=len(targets))
    if not targets:
        return report
    with ThreadPoolExecutor(max_workers=min(CONCURRENCY, len(targets))) as pool:
        results = list(pool.map(lambda t: (t[0], fcm.send(t[1], message)), targets))
    dead = []
    for device_id, result in results:
        if result.ok:
            report.sent += 1
        else:
            report.failed += 1
            report.last_error = result.error
            if result.dead:
                dead.append(device_id)
    if dead:
        db.query(PushDevice).filter(PushDevice.id.in_(dead)).update(
            {PushDevice.disabled_at: datetime.utcnow()}, synchronize_session=False)
        db.commit()
        report.removed = len(dead)
    if report.failed > report.removed:
        log.warning("Push: %s failed sends, last: %s", report.failed - report.removed, report.last_error)
    return report


def to_users(db, user_ids: List[str], title: str, body: str, link: Optional[str] = None,
             kind: str = "", data: Optional[Dict[str, str]] = None) -> Optional[Report]:
    """For notifications about one person's own things. None when push is not set up."""
    fcm = client(db)
    if fcm is None or not user_ids:
        return None
    devices = db.query(PushDevice).filter(PushDevice.user_id.in_(user_ids), PushDevice.disabled_at.is_(None)).all()
    return deliver(db, fcm, devices, build_message(title, body, link, kind, data))
