"""Channel calls. Each one takes the saved connection and returns a Result.

Nothing here reads tokens from the environment. Errors are the provider's words,
with any secret value stripped before they are stored.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets as pysecrets
import time
from dataclasses import dataclass, field
from urllib.parse import quote, parse_qsl

from services.social import http
from services.social.rules import is_transient
from services.social.store import public_error

GRAPH = "https://graph.facebook.com/v21.0"
THREADS = "https://graph.threads.net/v1.0"
X_API = "https://api.x.com/2"
TIKTOK = "https://open.tiktokapis.com/v2"

TIKTOK_HINTS = {
    "unaudited_client_can_only_post_to_private_accounts":
        "TikTok has not audited this app yet, so it cannot post publicly. Leave TikTok on inbox until the audit is passed.",
    "url_ownership_unverified":
        "TikTok has not verified the picture address. It only takes pictures from domains verified under the app's URL properties.",
    "access_token_invalid": "The TikTok login is no longer valid. Connect TikTok again.",
    "scope_not_authorized": "The TikTok login is missing the posting permission. Connect TikTok again.",
}
TIKTOK_TRANSIENT = frozenset({"rate_limit_exceeded", "internal_error", "photo_pull_failed", "internal"})


@dataclass
class Result:
    ok: bool
    id: str = ""
    error: str = ""
    code: str = ""
    data: dict = field(default_factory=dict)
    transient: bool = False


def _graph_failure(status: int, data: dict, secrets: dict) -> Result:
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        message = str(err.get("message") or "The request was refused")
        code = str(err.get("code") or "")
    else:
        message = "The request was refused"
        code = ""
    return Result(
        ok=False,
        error=public_error(message, secrets),
        code=code,
        transient=is_transient(code, status),
    )


def _ok_id(data: dict, *keys: str) -> str:
    for key in keys:
        if data.get(key):
            return str(data[key])
    return ""


class FacebookClient:
    def __init__(self, page_id: str, token: str):
        self.page_id = page_id
        self.token = token
        self._secrets = {"page_access_token": token}

    def post_photo(self, image_url: str, caption: str) -> Result:
        return self._call("POST", f"/{self.page_id}/photos", {"url": image_url, "caption": caption, "published": True}, "post_id")

    def upload_photo(self, image_url: str) -> Result:
        return self._call("POST", f"/{self.page_id}/photos", {"url": image_url, "published": False}, "id")

    def post_with_photos(self, message: str, photo_ids: list[str]) -> Result:
        media = [{"media_fbid": photo_id} for photo_id in photo_ids]
        return self._call("POST", f"/{self.page_id}/feed", {"message": message, "attached_media": media}, "id")

    def delete_post(self, post_id: str) -> Result:
        return self._call("DELETE", f"/{post_id}", None, "id")

    def page_info(self) -> Result:
        return self._call("GET", f"/{self.page_id}?fields=name", None, "id")

    def _call(self, method: str, path: str, body, id_key: str) -> Result:
        status, data = http.exchange(method, GRAPH + path, json_body=body, headers={"Authorization": f"Bearer {self.token}"})
        if status >= 400 or status == 0 or (isinstance(data.get("error"), dict) and data["error"].get("message")):
            if method == "DELETE" and 200 <= status < 300:
                return Result(ok=True, data=data)
            return _graph_failure(status, data, self._secrets)
        if method == "DELETE":
            return Result(ok=True, data=data)
        found = _ok_id(data, id_key, "id")
        if not found:
            return Result(ok=False, error="Facebook accepted the call but gave no id.", transient=False)
        return Result(ok=True, id=found, data=data)


class InstagramClient:
    def __init__(self, account_id: str, token: str, page_id: str = ""):
        self.account_id = account_id
        self.page_id = page_id
        self.token = token
        self._secrets = {"access_token": token}

    def resolve_account(self) -> Result:
        if self.account_id:
            return Result(ok=True, id=self.account_id)
        found = self._call("GET", f"/{self.page_id}?fields=instagram_business_account{{id,username}}", None)
        if not found.ok:
            return found
        linked = (found.data.get("instagram_business_account") or {})
        if not linked.get("id"):
            return Result(ok=False, error="No Instagram Professional account is linked to the Facebook Page.", transient=False)
        self.account_id = str(linked["id"])
        return Result(ok=True, id=self.account_id, data=linked)

    def check(self) -> Result:
        """Ask Instagram about the account, so a test proves the token and not just a saved id."""
        account = self.resolve_account()
        if not account.ok:
            return account
        found = self._call("GET", f"/{account.id}?fields=username", None)
        return Result(ok=True, id=account.id, data=found.data) if found.ok else found

    def create_container(self, image_url: str, caption: str) -> Result:
        account = self.resolve_account()
        if not account.ok:
            return account
        return self._call("POST", f"/{account.id}/media", {"image_url": image_url, "caption": caption})

    def create_item(self, image_url: str) -> Result:
        account = self.resolve_account()
        if not account.ok:
            return account
        return self._call("POST", f"/{account.id}/media", {"image_url": image_url, "is_carousel_item": True})

    def create_carousel(self, children: list[str], caption: str) -> Result:
        account = self.resolve_account()
        if not account.ok:
            return account
        return self._call("POST", f"/{account.id}/media", {
            "media_type": "CAROUSEL", "children": ",".join(children), "caption": caption,
        })

    def container_status(self, container_id: str) -> Result:
        return self._call("GET", f"/{container_id}?fields=status_code", None)

    def publish(self, creation_id: str) -> Result:
        account = self.resolve_account()
        if not account.ok:
            return account
        return self._call("POST", f"/{account.id}/media_publish", {"creation_id": creation_id})

    def permalink(self, media_id: str) -> Result:
        return self._call("GET", f"/{media_id}?fields=permalink", None)

    def delete_post(self, _post_id: str) -> Result:
        return Result(ok=False, error="Instagram does not let other apps delete posts.", transient=False)

    def _call(self, method: str, path: str, body) -> Result:
        status, data = http.exchange(method, GRAPH + path, json_body=body, headers={"Authorization": f"Bearer {self.token}"})
        if status >= 400 or status == 0 or (isinstance(data.get("error"), dict) and data["error"].get("message")):
            failed = _graph_failure(status, data, self._secrets)
            if failed.code in {"10", "200", "190"}:
                failed.error = (failed.error + " The Facebook token needs instagram_basic and instagram_content_publish.")[:400]
            return failed
        return Result(ok=True, id=_ok_id(data, "id"), data=data)


class ThreadsClient:
    def __init__(self, token: str, user_id: str = ""):
        self.token = token
        self.user_id = user_id
        self._secrets = {"access_token": token}

    def me(self) -> Result:
        return self._request("GET", "/me?fields=id,username")

    def user_id_result(self) -> Result:
        if self.user_id:
            return Result(ok=True, id=self.user_id)
        found = self.me()
        if found.ok and found.data.get("id"):
            self.user_id = str(found.data["id"])
            return Result(ok=True, id=self.user_id, data=found.data)
        return found if not found.ok else Result(ok=False, error="Threads did not return an account id.", transient=False)

    def create_container(self, image_url: str, text: str) -> Result:
        who = self.user_id_result()
        if not who.ok:
            return who
        return self._request("POST", f"/{who.id}/threads", {"media_type": "IMAGE", "image_url": image_url, "text": text})

    def create_item(self, image_url: str) -> Result:
        who = self.user_id_result()
        if not who.ok:
            return who
        return self._request("POST", f"/{who.id}/threads", {"media_type": "IMAGE", "image_url": image_url, "is_carousel_item": "true"})

    def create_carousel(self, children: list[str], text: str) -> Result:
        who = self.user_id_result()
        if not who.ok:
            return who
        return self._request("POST", f"/{who.id}/threads", {"media_type": "CAROUSEL", "children": ",".join(children), "text": text})

    def container_status(self, container_id: str) -> Result:
        return self._request("GET", f"/{container_id}?fields=status,error_message")

    def publish(self, creation_id: str) -> Result:
        who = self.user_id_result()
        if not who.ok:
            return who
        return self._request("POST", f"/{who.id}/threads_publish", {"creation_id": creation_id})

    def permalink(self, post_id: str) -> Result:
        return self._request("GET", f"/{post_id}?fields=permalink")

    def delete_post(self, post_id: str) -> Result:
        return self._request("DELETE", f"/{post_id}")

    def refresh(self) -> Result:
        return self._request("GET", "/refresh_access_token?grant_type=th_refresh_token", base="https://graph.threads.net")

    def _request(self, method: str, path: str, fields: dict | None = None, base: str = THREADS) -> Result:
        # The token has to travel as a query parameter. Failures name the path, never this URL.
        joiner = "&" if "?" in path else "?"
        url = f"{base}{path}{joiner}access_token={quote(self.token, safe='')}"
        status, data = http.exchange(method, url, form=fields if method == "POST" else None)
        if status >= 400 or status == 0 or (isinstance(data.get("error"), dict) and data["error"].get("message")):
            return _graph_failure(status, data, self._secrets)
        if method == "DELETE":
            return Result(ok=True, data=data)
        return Result(ok=True, id=_ok_id(data, "id"), data=data)


def x_authorization(method: str, url: str, creds: dict, *, nonce: str | None = None, timestamp: str | None = None) -> str:
    """OAuth 1.0a header. A JSON body is not signed. The secrets are the HMAC key, not header fields."""
    nonce = nonce or pysecrets.token_hex(16)
    timestamp = timestamp or str(int(time.time()))
    oauth = {
        "oauth_consumer_key": creds["api_key"],
        "oauth_nonce": nonce,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp,
        "oauth_token": creds["access_token"],
        "oauth_version": "1.0",
    }
    base, _, query = url.partition("?")
    collected = dict(parse_qsl(query, keep_blank_values=True))
    collected.update(oauth)
    normalised = "&".join(
        f"{_oauth_escape(key)}={_oauth_escape(value)}"
        for key, value in sorted((str(key), str(value)) for key, value in collected.items())
    )
    signature_base = "&".join([method.upper(), _oauth_escape(base), _oauth_escape(normalised)])
    key = f"{_oauth_escape(creds['api_secret'])}&{_oauth_escape(creds['access_token_secret'])}"
    digest = hmac.new(key.encode(), signature_base.encode(), hashlib.sha1).digest()
    oauth["oauth_signature"] = base64.b64encode(digest).decode()
    pairs = ", ".join(f'{_oauth_escape(name)}="{_oauth_escape(oauth[name])}"' for name in sorted(oauth))
    return "OAuth " + pairs


def _oauth_escape(value: str) -> str:
    return quote(str(value), safe="")


class XClient:
    def __init__(self, creds: dict):
        self.creds = creds

    def upload(self, image_bytes: bytes) -> Result:
        made = self._signed("POST", f"{X_API}/media/upload", {
            "media": base64.b64encode(image_bytes).decode(),
            "media_category": "tweet_image",
        })
        if not made.ok:
            return made
        media_id = str((made.data.get("data") or {}).get("id") or "")
        if not media_id:
            return Result(ok=False, error="X accepted the picture but gave no media id.", transient=False)
        return Result(ok=True, id=media_id, data=made.data)

    def tweet(self, text: str, media_ids: list[str]) -> Result:
        made = self._signed("POST", f"{X_API}/tweets", {"text": text, "media": {"media_ids": media_ids}})
        if not made.ok:
            return made
        post_id = str((made.data.get("data") or {}).get("id") or "")
        if not post_id:
            return Result(ok=False, error="X accepted the post but gave no id.", transient=False)
        return Result(ok=True, id=post_id, data={"permalink": f"https://x.com/i/web/status/{post_id}"})

    def delete_post(self, post_id: str) -> Result:
        result = self._signed("DELETE", f"{X_API}/tweets/{quote(post_id, safe='')}", None)
        if result.ok and (result.data.get("data") or {}).get("deleted") is False:
            return Result(ok=False, error="X did not delete the post.", transient=False)
        return result

    def me(self) -> Result:
        return self._signed("GET", f"{X_API}/users/me", None)

    def _signed(self, method: str, url: str, body) -> Result:
        header = x_authorization(method, url, self.creds)
        status, data = http.exchange(method, url, json_body=body, headers={"Authorization": header})
        if status == 0 or status >= 400:
            detail = ""
            if isinstance(data, dict):
                detail = str(data.get("detail") or data.get("title") or "")
                errors = data.get("errors") or []
                if errors and isinstance(errors[0], dict):
                    detail = detail or str(errors[0].get("message") or "")
            detail = detail or f"HTTP {status}"
            if status == 402 or "credit" in detail.lower():
                detail = "X has no credit left for this account. Add credit in the X developer console. (" + detail + ")"
            elif status == 401:
                detail = "X refused the keys. Check the four keys under Connections, and that the token can write. (" + detail + ")"
            return Result(ok=False, error=public_error(detail, self.creds)[:400], code=str(status), transient=status == 0 or status >= 500)
        return Result(ok=True, id=str((data.get("data") or {}).get("id") or ""), data=data)


class TikTokClient:
    def __init__(self, client_key: str, client_secret: str, access_token: str = "", refresh_token: str = ""):
        self.client_key = client_key
        self.client_secret = client_secret
        self.access_token = access_token
        self.refresh_token = refresh_token

    def init_photo(self, image_urls: list[str], title: str, description: str, mode: str) -> Result:
        if mode == "DIRECT":
            options = self._creator_options()
            if not options.ok:
                return options
            privacy = options.data.get("privacy") or []
            if "PUBLIC_TO_EVERYONE" not in privacy:
                offered = ", ".join(privacy) or "nothing"
                return Result(ok=False, error=f"This TikTok account does not allow public posts from other apps (it offers: {offered}).", transient=False)
            post_info = {"title": title, "description": description, "privacy_level": "PUBLIC_TO_EVERYONE", "disable_comment": False, "auto_add_music": True}
            post_mode = "DIRECT_POST"
        else:
            post_info = {"title": title, "description": description}
            post_mode = "MEDIA_UPLOAD"
        body = {
            "media_type": "PHOTO",
            "post_mode": post_mode,
            "post_info": post_info,
            "source_info": {"source": "PULL_FROM_URL", "photo_cover_index": 0, "photo_images": image_urls},
        }
        status, data = self._json("POST", "/post/publish/content/init/", body)
        publish_id = str((data.get("data") or {}).get("publish_id") or "")
        failed = self._failure(status, data)
        if failed or not publish_id:
            return failed or Result(ok=False, error="TikTok accepted the call but gave no id.", transient=False)
        return Result(ok=True, id=publish_id, data=data.get("data") or {})

    def publish_status(self, publish_id: str) -> Result:
        status, data = self._json("POST", "/post/publish/status/fetch/", {"publish_id": publish_id})
        failed = self._failure(status, data)
        if failed:
            return failed
        return Result(ok=True, id=publish_id, data=data.get("data") or {})

    def refresh(self) -> Result:
        status, data = http.exchange("POST", f"{TIKTOK}/oauth/token/", json_body={
            "client_key": self.client_key,
            "client_secret": self.client_secret,
            "grant_type": "refresh_token",
            "refresh_token": self.refresh_token,
        })
        if status >= 400 or status == 0 or not data.get("access_token") or not data.get("refresh_token"):
            failed = self._failure(status, data)
            return failed or Result(ok=False, error="TikTok did not return a new token.", transient=status == 0 or status >= 500)
        return Result(ok=True, data=data)

    def user_info(self) -> Result:
        status, data = http.exchange(
            "GET", f"{TIKTOK}/user/info/?fields=open_id,display_name",
            headers={"Authorization": f"Bearer {self.access_token}"},
        )
        failed = self._failure(status, data)
        if failed:
            return failed
        return Result(ok=True, data=(data.get("data") or {}).get("user") or {})

    def delete_post(self, _post_id: str) -> Result:
        return Result(ok=False, error="TikTok does not let other apps delete posts.", transient=False)

    def _creator_options(self) -> Result:
        status, data = self._json("POST", "/post/publish/creator_info/query/", {})
        failed = self._failure(status, data)
        if failed:
            return failed
        return Result(ok=True, data={"privacy": (data.get("data") or {}).get("privacy_level_options") or []})

    def _json(self, method: str, path: str, body: dict):
        return http.exchange(method, TIKTOK + path, json_body=body, headers={
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        })

    def _failure(self, status: int, data: dict) -> Result | None:
        err = data.get("error")
        code = ""
        message = ""
        if isinstance(err, dict):
            code = str(err.get("code") or "")
            message = str(err.get("message") or "")
        elif err:
            code = str(err)
        if code == "ok":
            code = ""
        if status < 400 and status != 0 and not code:
            return None
        secrets = {"access_token": self.access_token, "refresh_token": self.refresh_token, "client_secret": self.client_secret}
        text = TIKTOK_HINTS.get(code) or message or f"HTTP {status}"
        if code and code not in TIKTOK_HINTS:
            text = f"{code}: {text}"
        return Result(
            ok=False,
            error=public_error(text, secrets)[:400],
            code=code,
            transient=code in TIKTOK_TRANSIENT or status == 0 or status >= 500,
        )


