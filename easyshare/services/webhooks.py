"""One outgoing webhook for the installation: tell another system when a link is opened,
a file is downloaded, or files are sent in.

The owner sets an https address. Each event is one small JSON POST signed with a secret
(HMAC-SHA256 of the body, in X-EasyShare-Signature), sent in the background, once, with
no retry. The address must resolve to public internet addresses only, checked at every
send, and redirects are never followed, so it cannot be pointed at this server, the
local network or a cloud metadata service.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import socket
import urllib.error
import urllib.request
from typing import Any, Optional
from urllib.parse import urlsplit

from ..config import Config
from ..models import User
from ..security import decrypt, encrypt, new_token
from . import PermissionDenied, ValidationError, settings

EVENTS = ("share.opened", "share.download", "share.download_all", "share.upload")
TIMEOUT = 5


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _clean_url(url: str) -> str:
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or len(url) > 500:
        raise ValidationError("settings.error.webhook_url")
    return url


def public_host(host: str, port: int) -> bool:
    """True only if every address the name resolves to is a public internet address."""
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except OSError:
        return False
    return bool(found) and all(ipaddress.ip_address(address.split("%")[0]).is_global for address in found)


def save(actor: User, cfg: Config, url: str, enabled: bool, new_secret: bool = False) -> Optional[str]:
    """Store the webhook. Returns the secret when a new one was made: it is shown once."""
    if actor.role != "owner":
        raise PermissionDenied()
    url = _clean_url(url) if url.strip() else ""
    if enabled and not url:
        raise ValidationError("settings.error.webhook_url")
    changes: dict[str, Any] = {"webhook_url": url, "webhook_enabled": bool(enabled and url)}
    secret = None
    if url and (new_secret or not settings.get("webhook_secret_enc")):
        secret = new_token()
        changes["webhook_secret_enc"] = encrypt(cfg.encryption_key, secret)
    settings.store(actor, changes)
    return secret


def target(cfg: Config) -> Optional[tuple[str, str]]:
    """(address, secret) when the webhook is switched on."""
    values = settings.get_all()
    if not values["webhook_enabled"] or not values["webhook_url"] or not values["webhook_secret_enc"]:
        return None
    secret = decrypt(cfg.encryption_key, values["webhook_secret_enc"])
    return (values["webhook_url"], secret) if secret else None


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def post(url: str, secret: str, payload: dict) -> Optional[str]:
    """Send one event. Returns None on success, or a short reason for the error log."""
    parts = urlsplit(url)
    if not public_host(parts.hostname or "", parts.port or 443):
        return "the address does not resolve to a public internet address"
    body = json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "EasyShare-Webhook",
        "X-EasyShare-Event": str(payload.get("event", "")), "X-EasyShare-Signature": sign(secret, body)})
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as response:   # https only, checked when saved
            return None if 200 <= response.status < 300 else f"the receiver answered {response.status}"
    except urllib.error.HTTPError as exc:
        return f"the receiver answered {exc.code}"
    except Exception as exc:  # timeouts, TLS and connection errors
        return f"could not be delivered ({type(exc).__name__})"
