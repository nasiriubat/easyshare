"""Outbound email over SMTP. TLS certificates are always verified; errors are redacted."""
from __future__ import annotations

import html
import re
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


_URL = re.compile(r"^https?://\S+$")
_CODE = re.compile(r"^[0-9A-Z]{4,10}$")
_INLINE_URL = re.compile(r"(https?://[^\s<]+)")


def render_html(body: str, site: str) -> str:
    """The same message as a simple, calm HTML page: the site's name on top, paragraphs, an address
    on a line of its own as a button with the address under it, a code on its own line large.
    Built only from the plain text, so both parts always say the same thing."""
    blocks = [part.strip("\n") for part in re.split(r"\n\s*\n", body.strip()) if part.strip()]
    if blocks and blocks[-1].strip() == site:
        blocks = blocks[:-1]
    out = []
    for block in blocks:
        lines = block.split("\n")
        rendered = []
        has_url = any(_URL.match(line.strip()) for line in lines)
        for line in lines:
            text = line.strip()
            if has_url and text.endswith(":") and text.rstrip(":").strip() == _button_label(lines):
                continue   # "Open it here:" becomes the button's own words
            if _URL.match(text):
                url = html.escape(text, quote=True)
                rendered.append(
                    f'<a href="{url}" style="display:inline-block;margin:6px 0 4px;padding:11px 18px;border-radius:8px;'
                    f'background:#18181b;color:#ffffff;font-weight:600;text-decoration:none">{html.escape(_button_label(lines))}</a>'
                    f'<br><span style="font-size:12px;color:#71717a;word-break:break-all">{url}</span>')
            elif _CODE.match(text):
                rendered.append(f'<span style="display:inline-block;margin:4px 0;padding:8px 14px;border-radius:8px;background:#f4f4f5;'
                                f'font:600 22px/1.2 ui-monospace,Menlo,Consolas,monospace;letter-spacing:4px">{html.escape(text)}</span>')
            else:
                rendered.append(_INLINE_URL.sub(lambda m: f'<a href="{m.group(1)}" style="color:#0f766e">{m.group(1)}</a>',
                                                html.escape(line)))
        out.append('<p style="margin:0 0 16px">' + "<br>".join(rendered) + "</p>")
    name = html.escape(site)
    return (
        '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        '<meta name="color-scheme" content="light"></head>'
        '<body style="margin:0;padding:0;background:#f4f4f5">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f4f5"><tr><td align="center" style="padding:32px 16px">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px">'
        f'<tr><td style="padding:0 4px 14px;font:600 15px/1.4 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#18181b;letter-spacing:-0.2px">{name}</td></tr>'
        '<tr><td style="background:#ffffff;border:1px solid #e4e4e7;border-radius:12px;padding:28px 28px 12px;'
        'font:15px/1.55 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#18181b">'
        + "".join(out) +
        '</td></tr>'
        f'<tr><td style="padding:14px 4px;font:12px/1.5 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#71717a">{name}</td></tr>'
        '</table></td></tr></table></body></html>'
    )


def _button_label(lines: list[str]) -> str:
    """The words before an address ("Open it here:") make its button; without them, "Open"."""
    for line in lines:
        text = line.strip()
        if text and not _URL.match(text):
            return text.rstrip(":").strip()
    return "Open"


def send_mail(cfg: Config, to: str, subject: str, body: str) -> None:
    """Send one message: the plain text, with the same words as simple HTML beside it.
    Never include file content or PINs in `body`."""
    if not cfg.mail_enabled or not cfg.mail_host or not cfg.mail_from_address:
        raise MailError("email is not configured")
    message = EmailMessage()
    message["From"] = formataddr((_header(cfg.mail_from_name or "Easy Share"), _header(cfg.mail_from_address)))
    message["To"] = _header(to)
    message["Subject"] = _header(subject)
    message.set_content(body)
    message.add_alternative(render_html(body, cfg.mail_from_name or "Easy Share"), subtype="html")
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
