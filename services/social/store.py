"""Read and write shop connections. Secrets are encrypted as one JSON blob.

A blank secret on write means keep the saved value. `clear` removes one.
Reads return set/hint, never the value. Audit rows store field names only.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from database.social_models import IntegrationAudit, ShopIntegration, SocialSetting
from services.secrets_crypto import SecretError, decrypt_json, encrypt_json, mask

PROVIDERS = {
    "facebook": {
        "label": "Facebook Page",
        "external_id": "Page ID",
        "config": ["app_id"],
        "secrets": ["page_access_token", "app_secret"],
    },
    "instagram": {
        "label": "Instagram",
        "external_id": "Instagram account ID",
        "config": [],
        "secrets": ["access_token"],
    },
    "threads": {
        "label": "Threads",
        "external_id": "Threads user ID",
        "config": ["app_id"],
        "secrets": ["access_token", "app_secret"],
    },
    "x": {
        "label": "X",
        "external_id": None,
        "config": [],
        "secrets": ["api_key", "api_secret", "access_token", "access_token_secret"],
    },
    "email": {
        "label": "Email (sending)",
        "external_id": None,
        "config": ["from_email", "from_name"],
        "secrets": ["brevo_api_key", "resend_api_key"],
    },
    "push": {
        "label": "Push notifications (Firebase)",
        "external_id": None,
        "config": ["project_id"],  # filled from the key file, shown so the owner can tell which project
        "secrets": ["service_account_json"],
    },
    "tiktok": {
        "label": "TikTok",
        "external_id": "Open ID",
        "config": [],
        "secrets": ["client_key", "client_secret", "access_token", "refresh_token"],
    },
}

_SECRET_LEAK = re.compile(
    r"(?i)(access_token|refresh_token|client_secret|app_secret|api_secret|api_key|"
    r"oauth_token|oauth_signature|page_access_token|authorization)(=|:)\s*\S+"
)
_BEARER = re.compile(r"(?i)bearer\s+\S+")


def public_error(text: str, secrets: dict | None = None) -> str:
    cleaned = text or ""
    for value in (secrets or {}).values():
        if isinstance(value, str) and len(value) >= 6:
            cleaned = cleaned.replace(value, "***")
    cleaned = _SECRET_LEAK.sub(r"\1\2***", cleaned)
    cleaned = _BEARER.sub("Bearer ***", cleaned)
    return cleaned[:400]


def get_row(db, provider: str) -> ShopIntegration | None:
    return db.query(ShopIntegration).filter(ShopIntegration.provider == provider).one_or_none()


def ensure_row(db, provider: str) -> ShopIntegration:
    row = get_row(db, provider)
    if row:
        return row
    row = ShopIntegration(provider=provider, enabled=False, config={})
    db.add(row)
    db.flush()
    return row


def read_secrets(row: ShopIntegration | None) -> dict | None:
    """Decrypted secrets, {} when empty, None when the ciphertext cannot be read."""
    if row is None or not row.secrets:
        return {}
    try:
        return decrypt_json(row.secrets)
    except SecretError:
        return None


def secret_value(db, provider: str, key: str) -> str:
    row = get_row(db, provider)
    secrets = read_secrets(row)
    if not secrets:
        return ""
    return str(secrets.get(key) or "")


def configured(db, provider: str) -> bool:
    row = get_row(db, provider)
    if row is None or not row.enabled:
        return False
    secrets = read_secrets(row) or {}
    if provider == "facebook":
        return bool(row.external_id and secrets.get("page_access_token"))
    if provider == "instagram":
        return instagram_ready(db)
    if provider == "threads":
        return bool(secrets.get("access_token"))
    if provider == "x":
        return all(secrets.get(key) for key in PROVIDERS["x"]["secrets"])
    if provider == "tiktok":
        return all(secrets.get(key) for key in ("client_key", "client_secret", "access_token", "refresh_token"))
    if provider == "push":
        return bool(secrets.get("service_account_json"))
    return False


def instagram_ready(db) -> bool:
    """A Page token with an Instagram account id, or an Instagram token of its own."""
    row = get_row(db, "instagram")
    if row is None or not row.enabled:
        return False
    secrets = read_secrets(row) or {}
    token = secrets.get("access_token") or secret_value(db, "facebook", "page_access_token")
    facebook = get_row(db, "facebook")
    account = row.external_id or (facebook.external_id if facebook and facebook.enabled else "")
    return bool(token and account)


def public_provider(row: ShopIntegration | None, provider: str) -> dict:
    spec = PROVIDERS[provider]
    secrets = read_secrets(row)
    unreadable = secrets is None
    secrets = secrets or {}
    masked = {key: mask(secrets.get(key)) for key in spec["secrets"]}
    config = dict(row.config or {}) if row is not None else {}
    return {
        "provider": provider,
        "label": spec["label"],
        "enabled": bool(row and row.enabled),
        "external_id": (row.external_id if row else "") or "",
        "external_label": spec["external_id"],
        "config": {key: config.get(key) or "" for key in spec["config"]},
        "config_fields": list(spec["config"]),
        "secret_fields": list(spec["secrets"]),
        "secrets": masked,
        "secrets_unreadable": unreadable,
        "token_expires_at": _iso(row.token_expires_at) if row else None,
        "last_checked_at": _iso(row.last_checked_at) if row else None,
        "last_error": (row.last_error if row else "") or "",
    }


def apply_update(db, provider: str, body: dict, actor_id: str) -> ShopIntegration:
    spec = PROVIDERS[provider]
    row = ensure_row(db, provider)
    current = read_secrets(row)
    if current is None:
        current = {}
    changed = []
    if "enabled" in body:
        row.enabled = bool(body["enabled"])
        changed.append("enabled")
    if spec["external_id"] and "external_id" in body:
        external = str(body.get("external_id") or "").strip()
        if external and provider in {"facebook", "instagram", "threads"} and not external.isdigit():
            raise ValueError(f"{spec['external_id']} should be a number")
        row.external_id = external or None
        changed.append("external_id")
    incoming_config = body.get("config") or {}
    if not isinstance(incoming_config, dict):
        raise ValueError("config must be an object")
    config = dict(row.config or {})
    for key, value in incoming_config.items():
        if key not in spec["config"]:
            raise ValueError(f"Unknown field {key}")
        config[key] = str(value or "").strip()
        changed.append(key)
    row.config = config
    incoming_secrets = body.get("secrets") or {}
    if not isinstance(incoming_secrets, dict):
        raise ValueError("secrets must be an object")
    clear = body.get("clear") or []
    if not isinstance(clear, list):
        raise ValueError("clear must be a list")
    for key in list(incoming_secrets) + list(clear):
        if key not in spec["secrets"]:
            raise ValueError(f"Unknown field {key}")
    for key in clear:
        current.pop(key, None)
        changed.append(key)
    if provider == "push" and str(incoming_secrets.get("service_account_json") or "").strip():
        from services.push import PushError, parse_service_account
        try:
            account = parse_service_account(incoming_secrets["service_account_json"])
        except PushError as exc:
            raise ValueError(str(exc)) from exc
        config["project_id"] = account["project_id"]
        row.config = dict(config)
    if provider == "push" and "service_account_json" in clear:
        config["project_id"] = ""
        row.config = dict(config)
    wrote_secret = False
    for key, value in incoming_secrets.items():
        if not isinstance(value, str) or not value.strip() or key in clear:
            continue
        current[key] = value.strip()
        changed.append(key)
        wrote_secret = True
    if wrote_secret or clear:
        try:
            row.secrets = encrypt_json(current) if current else None
        except SecretError as exc:
            raise SecretError(str(exc)) from exc
    if provider == "threads" and "access_token" in changed:
        row.token_expires_at = datetime.utcnow() + timedelta(days=60)
    if provider == "tiktok" and "access_token" in changed:
        row.token_expires_at = datetime.utcnow() + timedelta(hours=2)
    row.updated_by = actor_id
    names = list(dict.fromkeys(changed))
    db.add(IntegrationAudit(provider=provider, actor_id=actor_id, action="save", field_names=names))
    db.commit()
    db.refresh(row)
    return row


def write_secrets(db, provider: str, updates: dict, *, actor_id: str = "system", expires_at: datetime | None = None) -> None:
    """Replace named secrets in one write. Used when a token is renewed.

    The new refresh token is saved in the same update that drops the old one.
    """
    row = ensure_row(db, provider)
    current = read_secrets(row) or {}
    for key, value in updates.items():
        if value:
            current[key] = value
        else:
            current.pop(key, None)
    row.secrets = encrypt_json(current) if current else None
    if expires_at is not None:
        row.token_expires_at = expires_at
    row.updated_by = actor_id
    db.add(IntegrationAudit(
        provider=provider, actor_id=actor_id, action="renew", field_names=sorted(updates),
    ))
    db.commit()


def settings(db) -> SocialSetting:
    row = db.get(SocialSetting, "default")
    if row:
        return row
    row = SocialSetting(id="default")
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def channel_enabled(row: SocialSetting, channel: str) -> bool:
    return bool(getattr(row, f"{channel}_enabled", False))


def _iso(value):
    return value.isoformat() if value else None
