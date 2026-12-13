"""The only place the poster opens a network connection. Tests replace these two functions."""
from __future__ import annotations

import requests


def exchange(method: str, url: str, *, json_body=None, form=None, headers=None, timeout: int = 30):
    try:
        response = requests.request(
            method, url, json=json_body, data=form, headers=headers or {}, timeout=timeout,
        )
    except requests.RequestException:
        return 0, {"error": {"message": "The network request failed", "code": "1"}}
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {"raw": data}
    return response.status_code, data


def fetch_bytes(url: str, limit: int = 5_000_000, timeout: int = 20) -> bytes | None:
    if not url or not url.startswith("https://"):
        return None
    try:
        response = requests.get(url, timeout=timeout, stream=True)
    except requests.RequestException:
        return None
    if response.status_code >= 400:
        return None
    chunks = []
    size = 0
    for chunk in response.iter_content(65536):
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)
