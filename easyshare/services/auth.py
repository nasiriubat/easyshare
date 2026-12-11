"""Workspace authentication: passwords, server-side sessions, TOTP and recovery codes."""
from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Optional

import pyotp
from sqlalchemy import select, update

from .. import clock
from ..config import Config
from ..db import db
from ..models import KnownDevice, RecoveryCode, Session, User
from ..security import (
    constant_eq,
    decrypt,
    encrypt,
    hash_token,
    keyed_digest,
    new_token,
    verify_password,
)

ADMIN_IDLE = timedelta(minutes=30)
ADMIN_ABSOLUTE = timedelta(hours=12)
TOTP_PENDING_LIFETIME = timedelta(minutes=10)
FRESH_AUTH = timedelta(minutes=5)
RECOVERY_CODE_COUNT = 10


def normalize_email(email: str) -> str:
    """Comparison policy: trimmed, whole address lower-cased. No provider-specific rules."""
    return email.strip().lower()


def authenticate(email: str, password: str) -> Optional[User]:
    user = db.scalar(select(User).where(User.email_norm == normalize_email(email)))
    ok = verify_password(user.password_hash if user else None, password)
    if not ok or user is None or user.status != "active":
        return None
    return user


def start_session(user: User, stage: str = "full", method: str = "password",
                  user_agent: Optional[str] = None, ip: Optional[str] = None) -> str:
    """Create a session and return the raw cookie token. Only its digest is stored."""
    token = new_token()
    lifetime = ADMIN_ABSOLUTE if stage == "full" else TOTP_PENDING_LIFETIME
    db.add(
        Session(
            token_hash=hash_token(token),
            kind="admin",
            user_id=user.id,
            auth_stage=stage,
            auth_method=method,
            expires_at=clock.now() + lifetime,
            user_agent=(user_agent or "")[:300] or None,
            ip=(ip or "")[:64] or None,
        )
    )
    if stage == "full":
        user.last_login_at = clock.now()
    return token


def load_session(token: str) -> Optional[Session]:
    """Return the live session for a cookie token, enforcing revocation and expiry."""
    if not token:
        return None
    sess = db.scalar(select(Session).where(Session.token_hash == hash_token(token)))
    if sess is None or not session_live(sess):
        return None
    now = clock.now()
    if now - sess.last_seen_at > timedelta(seconds=60):
        sess.last_seen_at = now
    return sess


def session_live(sess: Session) -> bool:
    """Revocation, absolute and idle expiry, and account status."""
    if sess.revoked_at is not None:
        return False
    now = clock.now()
    if sess.expires_at <= now or sess.last_seen_at + ADMIN_IDLE <= now:
        return False
    return sess.user is not None and sess.user.status == "active"


def revoke_session(sess: Session) -> None:
    if sess.revoked_at is None:
        sess.revoked_at = clock.now()


def revoke_user_sessions(user_id: str, except_id: Optional[str] = None) -> int:
    stmt = update(Session).where(Session.user_id == user_id, Session.revoked_at.is_(None))
    if except_id:
        stmt = stmt.where(Session.id != except_id)
    return db.execute(stmt.values(revoked_at=clock.now())).rowcount or 0


def is_fresh(sess: Session) -> bool:
    return clock.now() - sess.auth_at <= FRESH_AUTH


# --- TOTP -------------------------------------------------------------------

def begin_totp_enrollment(cfg: Config, user: User) -> str:
    secret = pyotp.random_base32()
    user.totp_pending_enc = encrypt(cfg.encryption_key, secret)
    return secret


def pending_totp_secret(cfg: Config, user: User) -> Optional[str]:
    if not user.totp_pending_enc:
        return None
    return decrypt(cfg.encryption_key, user.totp_pending_enc)


def provisioning_uri(user: User, secret: str, issuer: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=user.email_display, issuer_name=issuer)


def _matching_step(secret: str, code: str) -> Optional[int]:
    code = code.replace(" ", "").strip()
    if not (code.isdigit() and len(code) == 6):
        return None
    totp = pyotp.TOTP(secret)
    current = int(clock.timestamp()) // 30
    for step in (current - 1, current, current + 1):
        if constant_eq(totp.at(step * 30), code):
            return step
    return None


def _accept_step(user: User, step: int) -> bool:
    """Atomically advance the last used timestep so a code cannot be replayed."""
    result = db.execute(
        update(User)
        .where(User.id == user.id)
        .where((User.totp_last_step.is_(None)) | (User.totp_last_step < step))
        .values(totp_last_step=step)
    )
    return result.rowcount == 1


def confirm_totp_enrollment(cfg: Config, user: User, code: str) -> Optional[list[str]]:
    """Enable TOTP if the code matches. Returns recovery codes to show exactly once."""
    secret = pending_totp_secret(cfg, user)
    if not secret:
        return None
    step = _matching_step(secret, code)
    if step is None or not _accept_step(user, step):
        return None
    user.totp_secret_enc = user.totp_pending_enc
    user.totp_pending_enc = None
    return regenerate_recovery_codes(cfg, user)


def verify_totp(cfg: Config, user: User, code: str) -> bool:
    if not user.totp_secret_enc:
        return False
    secret = decrypt(cfg.encryption_key, user.totp_secret_enc)
    if not secret:
        return False
    step = _matching_step(secret, code)
    return step is not None and _accept_step(user, step)


def disable_totp(user: User) -> None:
    """Turn the second factor off. The account's API tokens are revoked as well."""
    from . import tokens

    tokens.revoke_all_tokens(user, "totp_disabled")
    user.totp_secret_enc = None
    user.totp_pending_enc = None
    user.totp_last_step = None
    db.query(RecoveryCode).filter(RecoveryCode.user_id == user.id).delete()


def _recovery_digest(cfg: Config, code: str) -> str:
    return keyed_digest(cfg.credential_pepper, "recovery", code.replace("-", "").strip().lower())


def regenerate_recovery_codes(cfg: Config, user: User) -> list[str]:
    db.query(RecoveryCode).filter(RecoveryCode.user_id == user.id).delete()
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = secrets.token_hex(5)
        codes.append(f"{raw[:5]}-{raw[5:]}")
        db.add(RecoveryCode(user_id=user.id, code_hash=_recovery_digest(cfg, raw)))
    return codes


def use_recovery_code(cfg: Config, user: User, code: str) -> bool:
    result = db.execute(
        update(RecoveryCode)
        .where(
            RecoveryCode.user_id == user.id,
            RecoveryCode.code_hash == _recovery_digest(cfg, code),
            RecoveryCode.used_at.is_(None),
        )
        .values(used_at=clock.now())
    )
    return result.rowcount == 1


# --- Devices and the list of sessions ----------------------------------------------------------

def remember_device(user: User, device_token: str) -> bool:
    """Note that the account signed in from this browser. True if the browser was already known."""
    digest = hash_token(device_token)
    row = db.scalar(select(KnownDevice).where(KnownDevice.user_id == user.id, KnownDevice.device_hash == digest))
    if row is not None:
        row.last_seen_at = clock.now()
        return True
    db.add(KnownDevice(user_id=user.id, device_hash=digest))
    return False


def list_sessions(user: User) -> list[Session]:
    """The account's signed-in sessions that still work, most recently used first."""
    rows = db.scalars(select(Session).where(Session.user_id == user.id, Session.kind == "admin",
                                            Session.auth_stage == "full", Session.revoked_at.is_(None))
                      .order_by(Session.last_seen_at.desc()))
    return [sess for sess in rows if session_live(sess)]


def describe_agent(user_agent: Optional[str]) -> str:
    """"Chrome on macOS" from a browser's User-Agent header. A label for people, never used for a decision."""
    text = user_agent or ""
    browser = next((name for mark, name in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"),
                                             ("Chrome/", "Chrome"), ("Safari/", "Safari")) if mark in text), "")
    system = next((name for mark, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                            ("Windows", "Windows"), ("Mac OS X", "macOS"), ("Linux", "Linux"))
                   if mark in text), "")
    return " · ".join(part for part in (browser, system) if part)
