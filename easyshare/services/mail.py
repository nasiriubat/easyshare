"""Outbound email over SMTP. TLS certificates are always verified; errors are redacted."""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

from ..config import Config

TIMEOUT_S = 15


class MailError(Exception):
    pass


def _header(value: str) -> str:
    if "\r" in value or "\n" in value:
        raise MailError("invalid header value")
    return value


def send_mail(cfg: Config, to: str, subject: str, body: str) -> None:
    """Send one plain-text message. Never include file content or PINs in `body`."""
    if not cfg.mail_enabled or not cfg.mail_host or not cfg.mail_from_address:
        raise MailError("email is not configured")
    message = EmailMessage()
    message["From"] = formataddr((_header(cfg.mail_from_name or "Easy Share"), _header(cfg.mail_from_address)))
    message["To"] = _header(to)
    message["Subject"] = _header(subject)
    message.set_content(body)
    context = ssl.create_default_context()
    try:
        if cfg.mail_encryption == "ssl":
            client = smtplib.SMTP_SSL(cfg.mail_host, cfg.mail_port, timeout=TIMEOUT_S, context=context)
        else:
            client = smtplib.SMTP(cfg.mail_host, cfg.mail_port, timeout=TIMEOUT_S)
            client.starttls(context=context)
        with client:
            if cfg.mail_username:
                client.login(cfg.mail_username, cfg.mail_password)
            client.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise MailError(type(exc).__name__) from exc
