"""Personal API tokens: scoped, expiring, revocable. A token never grants more than its
owner's role and ownership allow."""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Optional

from sqlalchemy import select

from .. import clock
from ..db import db
from ..models import API_SCOPES, ApiToken, User
from ..security import hash_token, new_token
from . import ValidationError, audit

DEFAULT_DAYS = 90
MAX_DAYS = 365
PREFIX = "es_"


def scopes_of(token: ApiToken) -> set[str]:
    return set(json.loads(token.scopes_json))


def list_for(user: User) -> list[ApiToken]:
    return list(db.scalars(select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.created_at.desc())))


def create(user: User, label: str, scopes: list[str], days: int = DEFAULT_DAYS) -> tuple[ApiToken, str]:
    label = " ".join(label.split())
    if not label or len(label) > 120:
        raise ValidationError("tokens.error.label")
    chosen = sorted(set(scopes))
    if not chosen or any(scope not in API_SCOPES for scope in chosen):
        raise ValidationError("tokens.error.scopes")
    if not 1 <= days <= MAX_DAYS:
        raise ValidationError("tokens.error.days", limit=MAX_DAYS)
    raw = PREFIX + new_token()
    token = ApiToken(user_id=user.id, label=label, token_hash=hash_token(raw), token_prefix=raw[:9],
                     scopes_json=json.dumps(chosen), expires_at=clock.now() + timedelta(days=days))
    db.add(token)
    db.flush()
    audit.record("token.created", actor_user_id=user.id, metadata={"token": token.id, "scopes": chosen})
    return token, raw


def revoke(user: User, token_id: str) -> bool:
    token = db.get(ApiToken, token_id)
    if token is None or token.user_id != user.id:
        return False
    if token.revoked_at is None:
        token.revoked_at = clock.now()
        audit.record("token.revoked", actor_user_id=user.id, metadata={"token": token.id})
    return True


def revoke_all_tokens(user: User, reason: str = "manual") -> int:
    """Revoke every live API token of an account. Called whenever the account's credentials
    or role change (password changed or reset, second factor turned off, role changed), so a
    token made under the old credentials does not outlive them. Returns how many were revoked."""
    live = list(db.scalars(select(ApiToken).where(ApiToken.user_id == user.id, ApiToken.revoked_at.is_(None))))
    now = clock.now()
    for token in live:
        token.revoked_at = now
        audit.record("token.revoked", actor_user_id=user.id, metadata={"token": token.id, "reason": reason})
    return len(live)


def authenticate(raw: str) -> Optional[ApiToken]:
    """Return the live token for a bearer value, or None. Suspended accounts lose API access."""
    if not raw.startswith(PREFIX) or len(raw) > 200:
        return None
    token = db.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(raw)))
    if token is None or token.revoked_at is not None:
        return None
    now = clock.now()
    if token.expires_at is not None and token.expires_at <= now:
        return None
    if token.user is None or token.user.status != "active":
        return None
    if token.last_used_at is None or now - token.last_used_at > timedelta(minutes=1):
        token.last_used_at = now
    return token
