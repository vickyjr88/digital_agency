"""Encrypt integration secrets before they touch the database.

The key stays in SECRETS_ENCRYPTION_KEY, next to DATABASE_URL and the JWT secret.
It cannot live in the database: that is the key which decrypts the database.
Provider tokens are never read from the environment.
"""
from __future__ import annotations

import base64
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1"


class SecretError(RuntimeError):
    """The server cannot encrypt or decrypt. Safe to show: it names no secret."""


def load_key() -> bytes:
    raw = os.environ.get("SECRETS_ENCRYPTION_KEY", "").strip()
    if not raw:
        raise SecretError("SECRETS_ENCRYPTION_KEY is not set")
    key = _decode(raw)
    if len(key) != 32:
        raise SecretError("SECRETS_ENCRYPTION_KEY must be 32 bytes, as base64 or hex")
    return key


def _decode(raw: str) -> bytes:
    try:
        decoded = base64.b64decode(raw)
    except Exception:
        decoded = b""
    if len(decoded) == 32:
        return decoded
    try:
        return bytes.fromhex(raw)
    except ValueError:
        return b""


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def encrypt_json(payload: dict) -> str:
    """One encrypted string for a provider's whole secrets object."""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    iv = os.urandom(12)
    boxed = AESGCM(load_key()).encrypt(iv, raw, None)
    body, tag = boxed[:-16], boxed[-16:]
    return f"{PREFIX}:{_b64(iv)}:{_b64(tag)}:{_b64(body)}"


def decrypt_json(stored: str) -> dict:
    if not stored or not stored.startswith(PREFIX + ":"):
        raise SecretError("stored secret is not encrypted")
    parts = stored.split(":")
    if len(parts) != 5:
        raise SecretError("stored secret is not encrypted")
    try:
        iv = base64.b64decode(parts[2])
        tag = base64.b64decode(parts[3])
        body = base64.b64decode(parts[4])
        raw = AESGCM(load_key()).decrypt(iv, body + tag, None)
        parsed = json.loads(raw.decode("utf-8"))
    except SecretError:
        raise
    except Exception as exc:
        raise SecretError("stored secret could not be read") from exc
    if not isinstance(parsed, dict):
        raise SecretError("stored secret could not be read")
    return parsed


def mask(value: str | None) -> dict:
    """What an admin read is allowed to return. Never the value itself."""
    text = value or ""
    if not text:
        return {"set": False, "hint": ""}
    if len(text) < 8:
        return {"set": True, "hint": "••••"}
    return {"set": True, "hint": "…" + text[-4:]}
