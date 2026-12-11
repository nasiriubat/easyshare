"""Recipient lists, personal and shared PINs, guest grants and invitations."""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select

from ... import clock
from ...config import Config
from ...db import db
from ...models import Recipient, Share, User
from ...security import hash_password, keyed_digest
from .. import PermissionDenied, ValidationError, audit
from .access import _require, state

MAX_RECIPIENTS = 500
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class Reveal:
    """Secrets shown exactly once, right after creation or rotation."""

    shared_pin: Optional[str] = None
    recipient_pins: list[tuple[str, str]] = field(default_factory=list)


def parse_recipients(text: str, require_email: bool) -> list[str]:
    entries = [part.strip() for part in re.split(r"[,;\n\r]+", text) if part.strip()]
    if len(entries) > MAX_RECIPIENTS:
        raise ValidationError("shares.error.too_many_recipients", limit=MAX_RECIPIENTS)
    seen: set[str] = set()
    for entry in entries:
        if len(entry) > 320 or (require_email and not _EMAIL_RE.match(entry)):
            raise ValidationError("shares.error.bad_recipient", value=entry[:60])
        key = entry.lower()
        if key in seen:
            raise ValidationError("shares.error.duplicate_recipient", value=entry[:60])
        seen.add(key)
    return entries


# --- Recipients ---------------------------------------------------------------------

def add_recipients(actor: User, cfg: Config, share: Share, text: str) -> Reveal:
    _require(actor, share)
    needs_email = share.mode in ("email", "email_pin")
    if not (needs_email or share.pin_strategy == "individual"):
        raise ValidationError("shares.error.no_recipient_list")
    entries = parse_recipients(text, require_email=needs_email)
    if not entries:
        raise ValidationError("shares.error.recipients_required")
    existing = {(r.email_norm or r.label.lower()) for r in share.recipients}
    reveal = Reveal()
    for entry in entries:
        if entry.lower() in existing:
            raise ValidationError("shares.error.duplicate_recipient", value=entry[:60])
        recipient = _add_recipient(share, entry, is_email=needs_email)
        if share.pin_strategy == "individual":
            reveal.recipient_pins.append((recipient.label, _assign_pin(cfg, share, recipient)))
    audit.record("share.recipients_added", actor_user_id=actor.id, share_id=share.id, metadata={"count": len(entries)})
    return reveal


def get_recipient(share: Share, recipient_id: str) -> Optional[Recipient]:
    recipient = db.get(Recipient, recipient_id)
    if recipient is None or recipient.share_id != share.id:
        return None
    return recipient


def revoke_recipient(actor: User, share: Share, recipient: Recipient) -> None:
    _require(actor, share)
    if recipient.revoked_at is None:
        recipient.revoked_at = clock.now()
        recipient.generation += 1
        audit.record("share.recipient_revoked", actor_user_id=actor.id, share_id=share.id, recipient_id=recipient.id)


def set_recipient_expiry(actor: User, share: Share, recipient: Recipient, expires_at: Optional[datetime]) -> None:
    """Give one person an earlier (or no) end date. The link's own expiry still applies;
    whichever comes first wins. Checked on every request, so it also ends open sessions."""
    _require(actor, share)
    if recipient.share_id != share.id or recipient.revoked_at is not None:
        raise ValidationError("shares.error.recipient_gone")
    if expires_at is not None and expires_at <= clock.now():
        raise ValidationError("shares.error.expiry_past")
    recipient.expires_at = expires_at
    audit.record("share.recipient_expiry", actor_user_id=actor.id, share_id=share.id, recipient_id=recipient.id)


def rotate_recipient_pin(actor: User, cfg: Config, share: Share, recipient: Recipient) -> str:
    _require(actor, share)
    if share.pin_strategy != "individual" or recipient.revoked_at is not None:
        raise ValidationError("shares.error.pin_strategy")
    pin = _assign_pin(cfg, share, recipient)
    recipient.generation += 1
    audit.record("share.pin_rotated", actor_user_id=actor.id, share_id=share.id, recipient_id=recipient.id)
    return pin


# --- PINs ----------------------------------------------------------------------------

def _new_pin() -> str:
    return f"{secrets.randbelow(10 ** 8):08d}"


def normalize_pin(pin: str) -> str:
    return re.sub(r"[\s-]", "", pin)[:32]


def _pin_digest(cfg: Config, share_id: str, pin: str) -> str:
    return keyed_digest(cfg.credential_pepper, "pin", share_id, pin)


def _set_shared_pin(share: Share) -> str:
    pin = _new_pin()
    share.shared_pin_hash = hash_password(pin)
    return pin


def _add_recipient(share: Share, entry: str, is_email: bool) -> Recipient:
    recipient = Recipient(
        share_id=share.id,
        email_norm=entry.lower() if is_email else None,
        email_display=entry if is_email else None,
        label=entry,
    )
    db.add(recipient)
    db.flush()
    return recipient


def _assign_pin(cfg: Config, share: Share, recipient: Recipient) -> str:
    """Personal PINs are unique within the share, so a PIN identifies exactly one grant."""
    for _ in range(20):
        pin = _new_pin()
        digest = _pin_digest(cfg, share.id, pin)
        clash = db.scalar(select(Recipient.id).where(Recipient.share_id == share.id,
                                                    Recipient.pin_lookup_digest == digest))
        if clash is None:
            recipient.pin_lookup_digest = digest
            recipient.pin_hash = hash_password(pin)
            db.flush()
            return pin
    raise RuntimeError("could not allocate a unique PIN")


def recipient_active(recipient: Recipient) -> bool:
    if recipient.revoked_at is not None:
        return False
    return recipient.expires_at is None or recipient.expires_at > clock.now()


def recipient_for(share: Share, email_norm: str) -> Optional[Recipient]:
    """The live grant an address has on a link, if any."""
    recipient = db.scalar(select(Recipient).where(Recipient.share_id == share.id, Recipient.email_norm == email_norm))
    return recipient if recipient is not None and recipient_active(recipient) else None


def grants_for(email_norm: str) -> list[tuple[Share, Recipient]]:
    """Every link that names this address and has not been taken back, working or not."""
    rows = db.execute(
        select(Share, Recipient).join(Recipient, Recipient.share_id == Share.id)
        .where(Recipient.email_norm == email_norm, Recipient.revoked_at.is_(None), Share.revoked_at.is_(None))
        .order_by(Recipient.created_at.desc()))
    return [(share, recipient) for share, recipient in rows]


def revoke_all_for(actor: User, email_norm: str) -> int:
    """Take an address off every link at once. Owner and admin only: it reaches links of every user."""
    if actor.role not in ("owner", "admin"):
        raise PermissionDenied()
    rows = grants_for(email_norm)
    for share, recipient in rows:
        revoke_recipient(actor, share, recipient)
    return len(rows)


def recent_for(user: User, limit: int = 8) -> list:
    """A person's own recent opens and downloads of what was shared with their address."""
    from ...models import ActivityEvent

    ids = list(db.scalars(select(Recipient.id).where(Recipient.email_norm == user.email_norm)))
    if not ids:
        return []
    return list(db.scalars(
        select(ActivityEvent).where(ActivityEvent.recipient_id.in_(ids), ActivityEvent.result == "ok",
                                    ActivityEvent.event_type.in_(("share.opened", "share.download", "share.download_all")))
        .order_by(ActivityEvent.occurred_at.desc()).limit(limit)))


def shared_with(user: User, cfg: Config) -> list[tuple[Share, Recipient]]:
    """Everything a signed-in person can open because a link names their address: only
    links that work right now, newest first. PIN and public links never appear here."""
    rows = db.execute(
        select(Share, Recipient).join(Recipient, Recipient.share_id == Share.id)
        .where(Recipient.email_norm == user.email_norm, Recipient.revoked_at.is_(None), Share.revoked_at.is_(None))
        .order_by(Recipient.created_at.desc()))
    return [(share, recipient) for share, recipient in rows
            if recipient_active(recipient) and state(share, cfg) == "active"]


# --- Invitations and first open ------------------------------------------------------------

INVITE_COOLDOWN = timedelta(minutes=10)


def invitable(share: Share, only: Optional[Recipient] = None) -> list[Recipient]:
    """Active recipients with an email address that have not just been invited."""
    now = clock.now()
    rows = [only] if only is not None else list(share.recipients)
    return [r for r in rows if r.email_norm and recipient_active(r)
            and (r.invited_at is None or now - r.invited_at >= INVITE_COOLDOWN or r.invite_state == "failed")]


def mark_invited(recipient_id: str, ok: bool) -> None:
    recipient = db.get(Recipient, recipient_id)
    if recipient is not None:
        recipient.invite_state = "sent" if ok else "failed"
        recipient.invited_at = clock.now()
