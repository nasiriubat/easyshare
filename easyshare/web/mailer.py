"""Sending email from request handlers.

Real delivery runs on a background thread so a slow mail server never holds up a page,
and so response time does not reveal whether an address is on a list. Tests install a
`mail_sender` on the app, which is called directly.
"""
from __future__ import annotations

import threading
from typing import Callable, Optional

from flask import current_app

from ..config import Config
from ..db import db
from ..services import errors, mail
from .hooks import cfg


def available() -> bool:
    return bool(cfg().mail_enabled)


def _send_now(conf: Config, custom: Optional[Callable], to: str, subject: str, body: str) -> bool:
    try:
        if custom is not None:
            custom(to, subject, body)
        else:
            mail.send_mail(conf, to, subject, body)
        return True
    except Exception:
        return False


def send(to: str, subject: str, body: str, done: Optional[Callable[[bool], None]] = None) -> None:
    """Send one message. `done(ok)` runs afterwards inside an application context, with
    its own database session, and is committed for you."""
    app = current_app._get_current_object()
    conf: Config = cfg()
    custom = app.extensions.get("mail_sender")

    def work() -> None:
        ok = _send_now(conf, custom, to, subject, body)
        if not ok:
            # Recorded for the administrator. Only the mail domain is kept, not the address.
            domain = to.rsplit("@", 1)[-1][:80]
            if custom is not None:
                errors.record("mail", f"An email to an address at {domain} could not be sent")
            else:
                with app.app_context():
                    errors.record("mail", f"An email to an address at {domain} could not be sent")
                    db.remove()
        if done is None:
            return
        if custom is not None:  # tests: same thread, same session
            done(ok)
            db.commit()
            return
        with app.app_context():
            try:
                done(ok)
                db.commit()
            except Exception:
                db.rollback()
            finally:
                db.remove()

    if custom is not None:
        work()
    else:
        threading.Thread(target=work, daemon=True).start()
