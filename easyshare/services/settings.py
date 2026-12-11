"""Install-wide settings kept in the database and changed in the browser by the owner.

Values in `.env` always win where both exist: a setting here can tighten what `.env`
allows, never loosen it.
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

from flask import g, has_request_context
from PIL import Image
from sqlalchemy import select

from ..config import Config
from ..db import db
from ..models import Setting, User
from . import PermissionDenied, ValidationError, audit

EXPIRY_CHOICES = ("1", "7", "30", "90", "never")
# How long the activity log and the error log are kept before the nightly cleanup removes older
# entries: a number of days, or "forever".
ACTIVITY_RETENTION_CHOICES = ("30", "90", "180", "365", "730", "forever")
ERROR_RETENTION_CHOICES = ("7", "30", "90", "365", "forever")
DEFAULTS: dict[str, Any] = {
    "site_name": "Easy Share",
    "accent": "",          # "#rrggbb" or empty for the built-in colour
    "footer": "",
    "allow_public": True,  # combined with EASYSHARE_ALLOW_PUBLIC; both must allow
    "require_totp": False,
    "webhook_url": "", "webhook_enabled": False, "webhook_secret_enc": "",
    "default_expiry": "30",   # how long a new link lasts unless its maker chooses: days, or "never"
    "link_signin": True,   # people without a password sign in with a one-time emailed link
    "timezone": "UTC",     # the zone shown times and typed dates use; each account may choose its own
    "activity_retention": "365",   # days of activity kept, or "forever"
    "error_retention": "90",       # days of error log kept, or "forever"
    "selfcheck_sent_at": "",   # when the weekly "something needs a look" email last went out (UTC, ISO)
    # Email, used only when .env does not configure it.
    "mail_enabled": False,
    "mail_host": "",
    "mail_port": 465,
    "mail_encryption": "ssl",
    "mail_username": "",
    "mail_password_enc": "",
    "mail_from_address": "",
    "mail_from_name": "",
}
_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
LOGO_MAX_BYTES = 512 * 1024
LOGO_MAX_SIDE = 512


def get_all() -> dict[str, Any]:
    """All settings with defaults filled in. Read once per request."""
    if has_request_context() and "settings" in g:
        return g.settings
    values = dict(DEFAULTS)
    for row in db.scalars(select(Setting)):
        if row.key in DEFAULTS:
            try:
                values[row.key] = json.loads(row.value_json)
            except ValueError:
                pass
    if has_request_context():
        g.settings = values
    return values


def get(key: str) -> Any:
    return get_all()[key]


def _luminance(hex_color: str) -> float:
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g_, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g_) + 0.0722 * channel(b)


def contrast_with_white(hex_color: str) -> float:
    return 1.05 / (_luminance(hex_color) + 0.05)


def mix(hex_color: str, target: int, amount: float) -> str:
    parts = [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(p + (target - p) * amount):02x}" for p in parts)


def update(actor: User, changes: dict[str, Any]) -> None:
    if actor.role != "owner":
        raise PermissionDenied()
    clean: dict[str, Any] = {}
    if "site_name" in changes:
        name = " ".join(str(changes["site_name"]).split())
        if not name or len(name) > 60:
            raise ValidationError("settings.error.site_name")
        clean["site_name"] = name
    if "accent" in changes:
        accent = str(changes["accent"]).strip()
        if accent and not _HEX.match(accent):
            raise ValidationError("settings.error.accent")
        if accent and contrast_with_white(accent) < 4.5:
            raise ValidationError("settings.error.accent_light")
        clean["accent"] = accent.lower()
    if "footer" in changes:
        footer = " ".join(str(changes["footer"]).split())
        if len(footer) > 200:
            raise ValidationError("settings.error.footer")
        clean["footer"] = footer
    if "default_expiry" in changes:
        if str(changes["default_expiry"]) not in EXPIRY_CHOICES:
            raise ValidationError("settings.error.default_expiry")
        clean["default_expiry"] = str(changes["default_expiry"])
    if "timezone" in changes:
        from ..timezones import valid

        zone = str(changes["timezone"]).strip()
        if not valid(zone):
            raise ValidationError("settings.error.timezone")
        clean["timezone"] = zone
    for key, choices in (("activity_retention", ACTIVITY_RETENTION_CHOICES), ("error_retention", ERROR_RETENTION_CHOICES)):
        if key in changes:
            if str(changes[key]) not in choices:
                raise ValidationError("settings.error.retention")
            clean[key] = str(changes[key])
    for flag in ("allow_public", "require_totp", "link_signin"):
        if flag in changes:
            clean[flag] = bool(changes[flag])
    if clean.get("require_totp") and not actor.totp_enabled:
        raise ValidationError("settings.error.totp_first")
    for key, value in clean.items():
        row = db.get(Setting, key)
        if row is None:
            db.add(Setting(key=key, value_json=json.dumps(value), updated_by=actor.id))
        else:
            row.value_json, row.updated_by = json.dumps(value), actor.id
    if has_request_context():
        g.pop("settings", None)
    audit.record("settings.changed", actor_user_id=actor.id, metadata={"keys": sorted(clean)})


def retention_days(key: str) -> int | None:
    """Days to keep for "activity_retention" or "error_retention"; None means keep forever."""
    value = str(get(key))
    return None if value == "forever" else int(value)


def store(actor: User, values: dict[str, Any]) -> None:
    """Write already-validated settings. Callers validate; `update` is the checked way in for forms."""
    for key, value in values.items():
        if key not in DEFAULTS:
            raise KeyError(key)
        row = db.get(Setting, key)
        if row is None:
            db.add(Setting(key=key, value_json=json.dumps(value), updated_by=actor.id))
        else:
            row.value_json, row.updated_by = json.dumps(value), actor.id
    if has_request_context():
        g.pop("settings", None)
    audit.record("settings.changed", actor_user_id=actor.id, metadata={"keys": sorted(values)})


def logo_path(cfg: Config) -> Path:
    return cfg.data_dir / "branding" / "logo.png"


def set_logo(actor: User, cfg: Config, data: bytes) -> None:
    """Accept a PNG, JPEG or WebP and store it re-encoded as PNG, so what is served is
    always a plain raster image whatever was uploaded."""
    if actor.role != "owner":
        raise PermissionDenied()
    if not data or len(data) > LOGO_MAX_BYTES:
        raise ValidationError("settings.error.logo_size")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in ("PNG", "JPEG", "WEBP") or max(image.size) > 4096:
                raise ValidationError("settings.error.logo_type")
            image = image.convert("RGBA")
            image.thumbnail((LOGO_MAX_SIDE, LOGO_MAX_SIDE))
            out = io.BytesIO()
            image.save(out, "PNG")
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("settings.error.logo_type") from exc
    target = logo_path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(out.getvalue())
    tmp.replace(target)
    audit.record("settings.logo_changed", actor_user_id=actor.id)


def remove_logo(actor: User, cfg: Config) -> None:
    if actor.role != "owner":
        raise PermissionDenied()
    logo_path(cfg).unlink(missing_ok=True)
    audit.record("settings.logo_removed", actor_user_id=actor.id)


def theme_css() -> str:
    """Accent colour as a tiny stylesheet (pages allow no inline styles)."""
    accent = get("accent")
    if not accent:
        return "/* built-in colours */\n"
    # Only the colour itself: app.css derives hover, pressed, soft and focus shades from it with
    # color-mix(). The dark theme lifts it towards white so it reads on dark surfaces.
    return (
        f":root,[data-bs-theme=light]{{--es-accent:{accent}}}\n"
        f"[data-bs-theme=dark]{{--es-accent:color-mix(in oklab,{accent} 58%,#fff)}}\n"
    )


# --- Email settings ---------------------------------------------------------------------

def mail_from_env(cfg: Config) -> bool:
    """True when the server's .env configures email; then the browser shows it read-only."""
    return bool(cfg.mail_host or cfg.mail_enabled)


def effective_config(cfg: Config) -> Config:
    """The configuration with email filled in from the settings page when .env leaves it out."""
    if mail_from_env(cfg):
        return cfg
    values = get_all()
    if not values["mail_enabled"] or not values["mail_host"]:
        return cfg
    from dataclasses import replace

    from ..security import decrypt

    password = decrypt(cfg.encryption_key, values["mail_password_enc"]) if values["mail_password_enc"] else ""
    return replace(cfg, mail_enabled=True, mail_host=values["mail_host"], mail_port=int(values["mail_port"]),
                   mail_encryption=values["mail_encryption"], mail_username=values["mail_username"],
                   mail_password=password or "", mail_from_address=values["mail_from_address"],
                   mail_from_name=values["mail_from_name"])


def _unsafe_mail_host(host: str) -> bool:
    """Addresses that only ever point back at this machine or at cloud metadata services."""
    import ipaddress

    if host.lower() in ("localhost", "localhost.localdomain") or host.lower().endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast


def update_mail(actor: User, cfg: Config, form: dict) -> None:
    """Save email settings. The password is stored encrypted and is never shown again;
    leaving the field empty keeps the stored one."""
    from ..security import encrypt

    if actor.role != "owner":
        raise PermissionDenied()
    if mail_from_env(cfg):
        raise ValidationError("settings.error.mail_env")
    enabled = bool(form.get("mail_enabled"))
    host = str(form.get("mail_host", "")).strip()
    sender = str(form.get("mail_from_address", "")).strip()
    username = str(form.get("mail_username", "")).strip()
    name = " ".join(str(form.get("mail_from_name", "")).split())
    encryption = str(form.get("mail_encryption", "ssl"))
    try:
        port = int(form.get("mail_port", 465))
    except (TypeError, ValueError):
        port = 0
    if host and (not _HOST.match(host) or (_unsafe_mail_host(host) and not cfg.dev)):
        raise ValidationError("settings.error.mail_host")
    if not 1 <= port <= 65535:
        raise ValidationError("settings.error.mail_port")
    if encryption not in ("ssl", "starttls"):
        raise ValidationError("settings.error.mail_encryption")
    if sender and (not _EMAIL.match(sender) or len(sender) > 320):
        raise ValidationError("settings.error.mail_from")
    if len(username) > 200 or len(name) > 80 or "\r" in name + username or "\n" in name + username:
        raise ValidationError("settings.error.mail_from")
    if enabled and not (host and sender):
        raise ValidationError("settings.error.mail_incomplete")
    changes = {"mail_enabled": enabled, "mail_host": host, "mail_port": port, "mail_encryption": encryption,
               "mail_username": username, "mail_from_address": sender, "mail_from_name": name}
    password = str(form.get("mail_password", ""))
    if form.get("mail_password_clear"):
        changes["mail_password_enc"] = ""
    elif password:
        if len(password) > 500:
            raise ValidationError("settings.error.mail_from")
        changes["mail_password_enc"] = encrypt(cfg.encryption_key, password)
    for key, value in changes.items():
        row = db.get(Setting, key)
        if row is None:
            db.add(Setting(key=key, value_json=json.dumps(value), updated_by=actor.id))
        else:
            row.value_json, row.updated_by = json.dumps(value), actor.id
    if has_request_context():
        g.pop("settings", None)
        g.pop("effective_cfg", None)
    audit.record("settings.mail_changed", actor_user_id=actor.id,
                 metadata={"enabled": enabled, "host": host, "password_changed": "mail_password_enc" in changes})
