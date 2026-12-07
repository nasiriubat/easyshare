"""User administration. Every function checks the actor's permission itself."""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Optional

from sqlalchemy import select, update

from .. import clock
from ..db import db
from ..models import AccountToken, User
from ..security import hash_password, hash_token, new_token, password_problem
from . import PermissionDenied, ValidationError, audit, auth

SETUP_TTL = timedelta(days=7)
RESET_TTL = timedelta(hours=24)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def assignable_roles(actor: User) -> list[str]:
    if actor.role == "owner":
        return ["admin", "publisher"]
    if actor.role == "admin":
        return ["publisher"]
    return []


def can_manage(actor: User, target: User) -> bool:
    """Owner manages admins and publishers; admins manage publishers only."""
    if actor.id == target.id:
        return False
    return target.role in assignable_roles(actor)


def _require_manage(actor: User, target: User) -> None:
    if not can_manage(actor, target):
        audit.record("user.manage_denied", actor_user_id=actor.id, result="denied",
                     metadata={"target": target.id})
        db.commit()
        raise PermissionDenied()


def visible_users(actor: User) -> list[User]:
    if actor.role not in ("owner", "admin"):
        raise PermissionDenied()
    return list(db.scalars(select(User).order_by(User.name)))


def validate_email(email: str) -> str:
    email = email.strip()
    if len(email) > 320 or not _EMAIL_RE.match(email):
        raise ValidationError("users.error.email")
    return email


def create_user(actor: User, email: str, name: str, role: str) -> tuple[User, str]:
    if role not in assignable_roles(actor):
        audit.record("user.create_denied", actor_user_id=actor.id, result="denied", metadata={"role": role})
        db.commit()
        raise PermissionDenied()
    email = validate_email(email)
    name = name.strip()
    if not name or len(name) > 200:
        raise ValidationError("users.error.name")
    norm = auth.normalize_email(email)
    if db.scalar(select(User.id).where(User.email_norm == norm)):
        raise ValidationError("users.error.exists")
    user = User(email_norm=norm, email_display=email, name=name, role=role, status="pending")
    db.add(user)
    db.flush()
    token = issue_account_token(user, "setup")
    audit.record("user.created", actor_user_id=actor.id, metadata={"target": user.id, "role": role})
    return user, token


def update_user(actor: User, target: User, name: str, role: str) -> None:
    _require_manage(actor, target)
    if role not in assignable_roles(actor):
        raise PermissionDenied()
    name = name.strip()
    if not name or len(name) > 200:
        raise ValidationError("users.error.name")
    changed_role = role != target.role
    target.name = name
    target.role = role
    if changed_role:
        auth.revoke_user_sessions(target.id)
    audit.record("user.updated", actor_user_id=actor.id, metadata={"target": target.id, "role": role})


def suspend(actor: User, target: User) -> None:
    _require_manage(actor, target)
    target.status = "suspended"
    auth.revoke_user_sessions(target.id)
    audit.record("user.suspended", actor_user_id=actor.id, metadata={"target": target.id})


def reactivate(actor: User, target: User) -> None:
    _require_manage(actor, target)
    if target.status == "suspended":
        target.status = "active" if target.password_hash else "pending"
    audit.record("user.reactivated", actor_user_id=actor.id, metadata={"target": target.id})


def revoke_sessions(actor: User, target: User) -> None:
    _require_manage(actor, target)
    auth.revoke_user_sessions(target.id)
    audit.record("user.sessions_revoked", actor_user_id=actor.id, metadata={"target": target.id})


def reset_link(actor: User, target: User) -> str:
    _require_manage(actor, target)
    purpose = "reset" if target.password_hash else "setup"
    token = issue_account_token(target, purpose)
    audit.record("user.reset_issued", actor_user_id=actor.id, metadata={"target": target.id})
    return token


def issue_account_token(user: User, purpose: str) -> str:
    """Create a one-time token and invalidate earlier unused ones for the account."""
    now = clock.now()
    db.execute(
        update(AccountToken)
        .where(AccountToken.user_id == user.id, AccountToken.used_at.is_(None))
        .values(used_at=now)
    )
    token = new_token()
    ttl = SETUP_TTL if purpose == "setup" else RESET_TTL
    db.add(AccountToken(user_id=user.id, purpose=purpose, token_hash=hash_token(token), expires_at=now + ttl))
    return token


def find_account_token(raw: str) -> Optional[AccountToken]:
    row = db.scalar(select(AccountToken).where(AccountToken.token_hash == hash_token(raw)))
    if row is None or row.used_at is not None or row.expires_at <= clock.now():
        return None
    if row.user.status == "suspended":
        return None
    return row


def consume_account_token(raw: str, password: str) -> User:
    row = find_account_token(raw)
    if row is None:
        raise ValidationError("account.token_invalid")
    problem = password_problem(password)
    if problem:
        raise ValidationError(problem)
    claimed = db.execute(
        update(AccountToken)
        .where(AccountToken.id == row.id, AccountToken.used_at.is_(None))
        .values(used_at=clock.now())
    )
    if claimed.rowcount != 1:
        raise ValidationError("account.token_invalid")
    user = row.user
    set_password(user, password)
    if user.status == "pending":
        user.status = "active"
    audit.record("user.password_set", actor_user_id=user.id, metadata={"purpose": row.purpose})
    return user


def set_password(user: User, password: str, keep_session_id: Optional[str] = None) -> None:
    """Change the password and sign the account out everywhere else."""
    user.password_hash = hash_password(password)
    auth.revoke_user_sessions(user.id, except_id=keep_session_id)


def create_owner(email: str, name: str, password: str) -> User:
    """Bootstrap from the CLI only. There is no web route for this."""
    if db.scalar(select(User.id).where(User.role == "owner")):
        raise ValidationError("users.error.owner_exists")
    email = validate_email(email)
    problem = password_problem(password)
    if problem:
        raise ValidationError(problem)
    user = User(
        email_norm=auth.normalize_email(email),
        email_display=email,
        name=name.strip() or email,
        role="owner",
        status="active",
        password_hash=hash_password(password),
    )
    db.add(user)
    db.flush()
    audit.record("owner.created", actor_type="cli", actor_user_id=user.id)
    return user


def transfer_ownership(actor: User, target: User) -> None:
    """Hand the single owner role to an active admin. The former owner becomes an admin.
    Both are signed out everywhere. The caller must have re-checked the owner's password
    (and second factor) immediately before calling this."""
    if actor.role != "owner":
        raise PermissionDenied()
    if target.id == actor.id or target.role != "admin" or target.status != "active" or not target.password_hash:
        raise ValidationError("users.error.transfer_target")
    actor.role = "admin"
    db.flush()          # the database allows only one owner at a time
    target.role = "owner"
    db.flush()
    auth.revoke_user_sessions(actor.id)
    auth.revoke_user_sessions(target.id)
    audit.record("owner.transferred", actor_user_id=actor.id, metadata={"to": target.id})


def delete_user(actor: User, target: User) -> None:
    """Remove an account that owns nothing, such as one invited by mistake. An account
    that has files, folders or links is suspended instead, so its history stays intact."""
    from ..models import Artifact, Folder, Share, Version

    _require_manage(actor, target)
    owns = (db.scalar(select(Artifact.id).where(Artifact.owner_id == target.id))
            or db.scalar(select(Folder.id).where(Folder.owner_id == target.id))
            or db.scalar(select(Share.id).where(Share.creator_id == target.id))
            or db.scalar(select(Version.id).where(Version.uploader_id == target.id)))
    if owns:
        raise ValidationError("users.error.has_content")
    auth.revoke_user_sessions(target.id)
    audit.record("user.deleted", actor_user_id=actor.id, metadata={"target": target.id})
    db.delete(target)
    db.flush()
