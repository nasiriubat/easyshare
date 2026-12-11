"""What a recipient goes through to open a link: PIN checks, email codes, first open
and viewer sessions."""
from __future__ import annotations

import re
import secrets
from datetime import timedelta
from typing import Callable, Optional

from sqlalchemy import select, update

from ... import clock
from ...config import Config
from ...db import db
from ...models import OtpChallenge, Recipient, Session, Share
from ...security import constant_eq, hash_token, keyed_digest, new_token, verify_password
from .. import audit, ratelimit
from .recipients import _pin_digest, normalize_pin, recipient_active

VIEWER_ABSOLUTE = timedelta(hours=24)
OTP_TTL = timedelta(minutes=5)
OTP_MAX_ATTEMPTS = 5
OTP_COOLDOWN_S = 60
OTP_FAILS_PER_HOUR = 10   # wrong codes for one person on one link, from any browser, before code sign-in locks
OTP_LOCK_S = 3600         # ...for at least this long


# --- PINs ----------------------------------------------------------------------------

def verify_pin(cfg: Config, share: Share, pin: str,
               bound_recipient: Optional[Recipient] = None) -> tuple[bool, Optional[Recipient]]:
    """Check a PIN for this share. With `bound_recipient` (email + PIN mode) a personal
    PIN must belong to that same grant."""
    pin = normalize_pin(pin)
    if share.pin_strategy == "shared":
        return verify_password(share.shared_pin_hash, pin), bound_recipient
    if share.pin_strategy != "individual":
        return False, None
    recipient = db.scalar(select(Recipient).where(Recipient.share_id == share.id,
                                                  Recipient.pin_lookup_digest == _pin_digest(cfg, share.id, pin)))
    ok = verify_password(recipient.pin_hash if recipient else None, pin)
    if not ok or recipient is None or not recipient_active(recipient):
        return False, None
    if bound_recipient is not None and bound_recipient.id != recipient.id:
        return False, None
    return True, recipient



# --- Email codes ------------------------------------------------------------------------

def _otp_digest(cfg: Config, challenge: OtpChallenge, code: str) -> str:
    return keyed_digest(cfg.credential_pepper, "otp", challenge.id, challenge.share_id, challenge.recipient_id,
                        challenge.preauth_session_id, code)


def request_otp(cfg: Config, share: Share, session: Session, email: str,
                send: Callable[[str, str], None], client: str = "") -> None:
    """Send a code if, and only if, the address is on the list. The caller shows the same
    page either way, so the response does not reveal who is listed."""
    norm = email.strip().lower()
    recipient = db.scalar(select(Recipient).where(Recipient.share_id == share.id, Recipient.email_norm == norm))
    if recipient is None or not recipient_active(recipient):
        audit.record("share.otp_requested", actor_type="anonymous", share_id=share.id, result="denied",
                     reason_code="not_listed", session_ref=session.pseudonym)
        return
    if otp_locked(cfg, recipient.id):
        audit.record("share.otp_requested", actor_type="anonymous", share_id=share.id, recipient_id=recipient.id,
                     result="denied", reason_code="locked", session_ref=session.pseudonym)
        return
    pepper = cfg.credential_pepper
    cooldown, hourly = f"otp-cool:{recipient.id}:{client}", f"otp-hour:{recipient.id}"
    if ratelimit.blocked(pepper, cooldown, 1, OTP_COOLDOWN_S) or ratelimit.blocked(pepper, hourly, 30, 3600):
        audit.record("share.otp_requested", actor_type="anonymous", share_id=share.id, recipient_id=recipient.id,
                     result="denied", reason_code="rate_limited", session_ref=session.pseudonym)
        return
    ratelimit.hit(pepper, cooldown, OTP_COOLDOWN_S)
    ratelimit.hit(pepper, hourly, 3600)

    now = clock.now()
    # A new code replaces the earlier unused one requested from this same browser.
    db.execute(update(OtpChallenge).where(OtpChallenge.recipient_id == recipient.id,
                                          OtpChallenge.preauth_session_id == session.id,
                                          OtpChallenge.consumed_at.is_(None)).values(consumed_at=now))
    code = f"{secrets.randbelow(10 ** 6):06d}"
    challenge = OtpChallenge(share_id=share.id, recipient_id=recipient.id, preauth_session_id=session.id,
                             code_digest="", expires_at=now + OTP_TTL)
    db.add(challenge)
    db.flush()
    challenge.code_digest = _otp_digest(cfg, challenge, code)
    try:
        send(recipient.email_display, code)
        challenge.delivery_state = "sent"
    except Exception:
        challenge.delivery_state = "failed"
        challenge.consumed_at = now
    audit.record("share.otp_requested", actor_type="anonymous", share_id=share.id, recipient_id=recipient.id,
                 result="ok" if challenge.delivery_state == "sent" else "error",
                 reason_code=None if challenge.delivery_state == "sent" else "delivery_failed",
                 session_ref=session.pseudonym)


def _otp_fail_key(recipient_id: str) -> str:
    return f"otp-fail:{recipient_id}"


def otp_locked(cfg: Config, recipient_id: str) -> bool:
    """Too many wrong codes for this recipient lately: code sign-in is paused."""
    return ratelimit.recent(cfg.credential_pepper, _otp_fail_key(recipient_id), OTP_LOCK_S) >= OTP_FAILS_PER_HOUR


def verify_otp(cfg: Config, share: Share, session: Session, code: str) -> Optional[Recipient]:
    """Single use, bound to this share and this browser session, at most five attempts.
    Wrong codes are also counted per recipient across browsers: after OTP_FAILS_PER_HOUR of
    them, code sign-in for that recipient stops for at least an hour, even with a right code."""
    code = re.sub(r"\s", "", code)
    challenge = db.scalar(
        select(OtpChallenge)
        .where(OtpChallenge.preauth_session_id == session.id, OtpChallenge.share_id == share.id,
               OtpChallenge.consumed_at.is_(None), OtpChallenge.expires_at > clock.now())
        .order_by(OtpChallenge.created_at.desc())
    )
    if challenge is None:
        return None
    counted = db.execute(
        update(OtpChallenge)
        .where(OtpChallenge.id == challenge.id, OtpChallenge.consumed_at.is_(None),
               OtpChallenge.attempts < OTP_MAX_ATTEMPTS)
        .values(attempts=OtpChallenge.attempts + 1)
    )
    if counted.rowcount != 1:
        return None
    if otp_locked(cfg, challenge.recipient_id):
        return None   # the caller records the refusal, as for a wrong code
    if not (code.isdigit() and len(code) == 6) or not constant_eq(_otp_digest(cfg, challenge, code), challenge.code_digest):
        ratelimit.hit(cfg.credential_pepper, _otp_fail_key(challenge.recipient_id), OTP_LOCK_S)
        return None
    claimed = db.execute(
        update(OtpChallenge).where(OtpChallenge.id == challenge.id, OtpChallenge.consumed_at.is_(None))
        .values(consumed_at=clock.now())
    )
    if claimed.rowcount != 1:
        return None
    recipient = db.get(Recipient, challenge.recipient_id)
    if recipient is None or recipient.share_id != share.id or not recipient_active(recipient):
        return None
    return recipient


# --- First open and who is viewing ---------------------------------------------------------

def note_first_open(share: Share, session: Session) -> bool:
    """Record the first authorized open, once per recipient grant (or once per link for
    anonymous and shared-PIN viewers). True only for the request that was first, even
    when several arrive together."""
    now = clock.now()
    if session.recipient_id:
        result = db.execute(update(Recipient).where(Recipient.id == session.recipient_id,
                                                    Recipient.first_opened_at.is_(None)).values(first_opened_at=now))
    else:
        result = db.execute(update(Share).where(Share.id == share.id, Share.first_opened_at.is_(None))
                            .values(first_opened_at=now))
    return result.rowcount == 1


def viewer_identity(session: Session) -> tuple[str, str]:
    """(label, kind): kind is verified, unverified or anonymous. Only an email confirmed
    by a code is ever called verified."""
    recipient = session.recipient
    if recipient is not None and recipient.email_norm and session.auth_method.startswith(("email_otp", "email_account")):
        return recipient.email_display, "verified"
    if recipient is not None:
        return recipient.label, "unverified"
    return session.pseudonym or "", "anonymous"



# --- Viewer sessions ----------------------------------------------------------------------

def start_viewer_session(share: Share, stage: str, method: str, recipient: Optional[Recipient] = None) -> str:
    token = new_token()
    now = clock.now()
    expires = now + VIEWER_ABSOLUTE
    for limit in (share.expires_at, recipient.expires_at if recipient else None):
        if limit is not None and limit < expires:
            expires = limit
    db.add(Session(
        token_hash=hash_token(token), kind="viewer", share_id=share.id,
        recipient_id=recipient.id if recipient else None,
        share_generation=share.generation,
        recipient_generation=recipient.generation if recipient else None,
        auth_stage=stage, auth_method=method, pseudonym=secrets.token_hex(4), expires_at=expires,
    ))
    db.flush()
    return token


def viewer_session_ok(session: Optional[Session], share: Share) -> bool:
    """A viewer session works for exactly one share, one credential generation, one grant."""
    if session is None or session.kind != "viewer" or session.share_id != share.id:
        return False
    if session.revoked_at is not None or session.expires_at <= clock.now():
        return False
    if session.share_generation != share.generation:
        return False
    if session.recipient_id:
        recipient = session.recipient
        if recipient is None or recipient.share_id != share.id or not recipient_active(recipient):
            return False
        if recipient.generation != session.recipient_generation:
            return False
    return True


def load_viewer_session(token: str, share: Share) -> Optional[Session]:
    if not token:
        return None
    session = db.scalar(select(Session).where(Session.token_hash == hash_token(token)))
    return session if viewer_session_ok(session, share) else None
