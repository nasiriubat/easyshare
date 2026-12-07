"""Sharing presets: saved link settings to start a new link from.

A preset holds choices only (who can open it, viewing rule, expiry length, watermark).
It never holds recipients, PINs, addresses or a confirmation to go public.
"""
from __future__ import annotations

import json
from typing import Optional

from sqlalchemy import select

from ..db import db
from ..models import Share, SharingPreset, User
from . import ValidationError, audit, shares

ALLOWED = {
    "mode": ("pin", "email", "email_pin", "public"),
    "pin_strategy": ("shared", "individual", ""),
    "viewing_mode": ("preview", "preview_download", "download"),
    "expiry": ("1", "7", "30", "90", "never"),
    "version_policy": ("fixed", "latest"),
}
MAX_PRESETS = 30


def clean(config: dict) -> dict:
    out = {}
    for key, allowed in ALLOWED.items():
        value = str(config.get(key, "") or "")
        if value not in allowed:
            raise ValidationError("presets.error.config")
        out[key] = value
    out["watermark"] = bool(config.get("watermark"))
    out["notify_first"] = bool(config.get("notify_first"))
    if (out["mode"] in ("pin", "email_pin")) != bool(out["pin_strategy"]):
        raise ValidationError("presets.error.config")
    return out


def from_share(share: Share) -> dict:
    if share.expires_at is None:
        expiry = "never"
    else:
        days = max((share.expires_at - share.created_at).days, 1)
        expiry = min(("1", "7", "30", "90"), key=lambda d: abs(int(d) - days))
    return clean({"mode": share.mode, "pin_strategy": share.pin_strategy or "", "viewing_mode": share.viewing_mode,
                  "expiry": expiry, "version_policy": share.version_policy, "watermark": shares.watermark_on(share),
                  "notify_first": share.notify_first})


def list_for(user: User) -> list[SharingPreset]:
    return list(db.scalars(select(SharingPreset).where(SharingPreset.owner_id == user.id).order_by(SharingPreset.name_norm)))


def get_for(user: User, preset_id: str) -> Optional[SharingPreset]:
    preset = db.get(SharingPreset, preset_id)
    return preset if preset is not None and preset.owner_id == user.id else None


def config_of(preset: SharingPreset) -> dict:
    try:
        return clean(json.loads(preset.config_json))
    except (ValueError, ValidationError):
        return {}


def save(user: User, name: str, config: dict) -> SharingPreset:
    name = " ".join(name.split())
    if not name or len(name) > 80:
        raise ValidationError("presets.error.name")
    cleaned = clean(config)
    existing = db.scalar(select(SharingPreset).where(SharingPreset.owner_id == user.id,
                                                     SharingPreset.name_norm == name.casefold()))
    if existing is None:
        if len(list_for(user)) >= MAX_PRESETS:
            raise ValidationError("presets.error.many", limit=MAX_PRESETS)
        existing = SharingPreset(owner_id=user.id, name=name, name_norm=name.casefold(), config_json="{}")
        db.add(existing)
    existing.name, existing.config_json = name, json.dumps(cleaned, sort_keys=True)
    db.flush()
    audit.record("preset.saved", actor_user_id=user.id, metadata={"preset": existing.id})
    return existing


def delete(user: User, preset_id: str) -> bool:
    preset = get_for(user, preset_id)
    if preset is None:
        return False
    db.delete(preset)
    audit.record("preset.deleted", actor_user_id=user.id, metadata={"preset": preset_id})
    return True
