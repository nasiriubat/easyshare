"""User administration. Every function checks the actor's permission itself."""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Optional

from sqlalchemy import select, update

from .. import clock
from ..db import db
from ..models import AccountToken, LoginLink, Recipient, Share, User
from ..security import hash_password, hash_token, new_token, password_problem
from . import PermissionDenied, ValidationError, audit, auth, tokens

SETUP_TTL = timedelta(days=7)
RESET_TTL = timedelta(hours=24)
LOGIN_LINK_TTL = timedelta(minutes=15)
# Sign-in by emailed link is for people without a password. Owner and admin always use theirs.
LINK_ROLES = ("guest", "publisher")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def assignable_roles(actor: User) -> list[str]:
    if actor.role == "owner":
        return ["admin", "publisher", "guest"]
    if actor.role == "admin":
        return ["publisher", "guest"]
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


def create_user(actor: User, email: str, name: str, role: str) -> tuple[User, Optional[str]]:
    """Add an account. A guest has no password and signs in by emailed link, so there is
    no setup link to pass on; every other role gets a one-time link to choose a password."""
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
    user = User(email_norm=norm, email_display=email, name=name, role=role,
                status="active" if role == "guest" else "pending")
    db.add(user)
    db.flush()
    token = None if role == "guest" else issue_account_token(user, "setup")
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
    if changed_role and role == "guest" and owns_content(target):
        # A guest cannot reach the pages that manage files and links, so they would be stranded.
        raise ValidationError("users.error.guest_has_content")
    target.name = name
    target.role = role
    if changed_role:
        auth.revoke_user_sessions(target.id)
        tokens.revoke_all_tokens(target, "role_changed")
    audit.record("user.updated", actor_user_id=actor.id, metadata={"target": target.id, "role": role})


def suspend(actor: User, target: User) -> None:
    _require_manage(actor, target)
    target.status = "suspended"
    auth.revoke_user_sessions(target.id)
    audit.record("user.suspended", actor_user_id=actor.id, metadata={"target": target.id})


def reactivate(actor: User, target: User) -> None:
    _require_manage(actor, target)
    if target.status == "suspended":
        target.status = "active" if target.password_hash or target.role == "guest" else "pending"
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
    """Change the password, sign the account out everywhere else and revoke its API tokens.
    Also used when a password is set or reset through an emailed link."""
    user.password_hash = hash_password(password)
    auth.revoke_user_sessions(user.id, except_id=keep_session_id)
    tokens.revoke_all_tokens(user, "password_changed")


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
    tokens.revoke_all_tokens(actor, "role_changed")
    tokens.revoke_all_tokens(target, "role_changed")
    audit.record("owner.transferred", actor_user_id=actor.id, metadata={"to": target.id})


def owns_content(target: User) -> bool:
    from ..models import Artifact, Folder, Version

    return bool(db.scalar(select(Artifact.id).where(Artifact.owner_id == target.id))
                or db.scalar(select(Folder.id).where(Folder.owner_id == target.id))
                or db.scalar(select(Share.id).where(Share.creator_id == target.id))
                or db.scalar(select(Version.id).where(Version.uploader_id == target.id)))


def delete_user(actor: User, target: User) -> None:
    """Remove an account that owns nothing, such as one invited by mistake. An account
    that has files, folders or links is suspended instead, so its history stays intact."""
    _require_manage(actor, target)
    if owns_content(target):
        raise ValidationError("users.error.has_content")
    auth.revoke_user_sessions(target.id)
    audit.record("user.deleted", actor_user_id=actor.id, metadata={"target": target.id})
    db.delete(target)
    db.flush()


# --- Sign-in by emailed link ---------------------------------------------------------------

def _has_shares(email_norm: str) -> bool:
    """Whether anything is still shared with this address (the link may be paused or ended)."""
    return bool(db.scalar(
        select(Recipient.id).join(Share, Share.id == Recipient.share_id)
        .where(Recipient.email_norm == email_norm, Recipient.revoked_at.is_(None), Share.revoked_at.is_(None))
        .limit(1)))


def _link_account(email_norm: str) -> tuple[Optional[User], bool]:
    """(account, allowed). An address may sign in by link if it has a guest or publisher
    account that is not suspended, or no account yet and something shared with it."""
    user = db.scalar(select(User).where(User.email_norm == email_norm))
    if user is not None:
        return user, user.status != "suspended" and user.role in LINK_ROLES
    return None, _has_shares(email_norm)


def issue_login_link(email: str) -> Optional[str]:
    """Make a one-time sign-in link for an address, or None if it may not have one. The
    caller answers the same way in both cases. Earlier unused links for the address stop
    working, so only the newest email counts."""
    try:
        display = validate_email(email)
    except ValidationError:
        return None
    norm = auth.normalize_email(display)
    _user, allowed = _link_account(norm)
    if not allowed:
        return None
    now = clock.now()
    db.execute(update(LoginLink).where(LoginLink.email_norm == norm, LoginLink.used_at.is_(None)).values(used_at=now))
    token = new_token()
    db.add(LoginLink(email_norm=norm, email_display=display, token_hash=hash_token(token),
                     expires_at=now + LOGIN_LINK_TTL))
    return token


def find_login_link(raw: str) -> Optional[LoginLink]:
    row = db.scalar(select(LoginLink).where(LoginLink.token_hash == hash_token(raw))) if raw else None
    if row is None or row.used_at is not None or row.expires_at <= clock.now():
        return None
    return row


def consume_login_link(raw: str) -> Optional[User]:
    """Use a sign-in link once and return its account, creating a guest account the first
    time. The rules are checked again here, because they may have changed since the link
    was sent (the account was suspended, or the last thing shared was taken back)."""
    row = find_login_link(raw)
    if row is None:
        return None
    row.used_at = clock.now()
    user, allowed = _link_account(row.email_norm)
    if not allowed:
        return None
    if user is None:
        name = row.email_display.split("@", 1)[0][:200] or row.email_display[:200]
        user = User(email_norm=row.email_norm, email_display=row.email_display, name=name, role="guest", status="active")
        db.add(user)
        db.flush()
        audit.record("user.created", actor_type="anonymous", metadata={"target": user.id, "role": "guest", "by": "sign_in_link"})
    elif user.status == "pending":
        user.status = "active"    # the emailed link proved the address, which is what the setup link is for
    return user
