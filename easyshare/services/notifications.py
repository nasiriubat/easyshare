"""Emails that are not answers to a click: "this link ends soon" and the activity summary.

Run once a day by `easyshare cleanup` (the nightly job). Every step is safe to repeat: a
reminder goes out once per end date, a summary at most once per period.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

from sqlalchemy import select

from .. import clock
from ..config import Config
from ..db import db
from ..models import ActivityEvent, Recipient, Share, User
from . import shares

REMIND_BEFORE = timedelta(days=3)
DIGEST_PERIODS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
SLACK = timedelta(hours=1)   # the nightly job does not start at the same second every day
COUNTED = {"share.opened": "opens", "share.download": "downloads", "share.download_all": "downloads",
           "share.upload": "received"}

Sender = Callable[[str, str, str], bool]
Translate = Callable[..., str]


def _target_name(share: Share) -> str:
    target = share.folder if share.folder_id else share.artifact
    return target.name if target is not None else ""


def send_reminders(cfg: Config, send: Sender, t: Translate, site: str) -> int:
    """Tell a link's maker that it ends within three days, once, while it still works."""
    now = clock.now()
    due = db.scalars(select(Share).where(Share.revoked_at.is_(None), Share.reminded_at.is_(None),
                                         Share.expires_at.is_not(None), Share.expires_at > now,
                                         Share.expires_at <= now + REMIND_BEFORE))
    sent = 0
    for share in due:
        maker = share.creator
        if maker is None or maker.status != "active" or shares.state(share, cfg) != "active":
            continue
        locale = maker.locale or "en"
        ok = send(maker.email_display, t(locale, "mail.ending.subject", label=share.label),
                  t(locale, "mail.ending.body", label=share.label, name=_target_name(share), site=site,
                    when=share.expires_at.strftime("%Y-%m-%d %H:%M UTC"), url=f"{cfg.app_url}/admin/shares/{share.id}"))
        if ok:
            share.reminded_at = now
            sent += 1
    db.commit()
    return sent


def digest_lines(user: User, since: datetime, t: Translate) -> list[str]:
    """One line per link of the user's that had activity since `since`."""
    locale = user.locale or "en"
    mine = {share.id: share for share in db.scalars(select(Share).where(Share.creator_id == user.id))}
    if not mine:
        return []
    counts: dict[str, dict[str, int]] = {}
    events = db.execute(select(ActivityEvent.share_id, ActivityEvent.event_type, ActivityEvent.result)
                        .where(ActivityEvent.share_id.in_(list(mine)), ActivityEvent.occurred_at > since))
    for share_id, kind, result in events:
        row = counts.setdefault(share_id, {"opens": 0, "downloads": 0, "received": 0, "refused": 0})
        if result == "ok" and kind in COUNTED:
            row[COUNTED[kind]] += 1
        elif result == "denied" and kind in ("share.auth", "share.otp_requested", "share.download"):
            row["refused"] += 1
    lines = []
    for share_id, row in counts.items():
        if not any(row.values()):
            continue
        share = mine[share_id]
        first = [r.label for r in db.scalars(select(Recipient).where(Recipient.share_id == share_id,
                                                                     Recipient.first_opened_at > since))]
        parts = [t(locale, "mail.digest." + key, count=value) for key, value in row.items() if value]
        if first:
            parts.append(t(locale, "mail.digest.first", names=", ".join(first[:10])))
        lines.append(f"{share.label} ({_target_name(share)}): " + "; ".join(parts))
    return sorted(lines)


def send_digests(cfg: Config, send: Sender, t: Translate, site: str) -> int:
    """One summary per user who asked for one, when their period has passed and something happened."""
    now = clock.now()
    sent = 0
    for user in db.scalars(select(User).where(User.digest.in_(tuple(DIGEST_PERIODS)), User.status == "active")):
        period = DIGEST_PERIODS[user.digest]
        if user.digest_sent_at is not None and now - user.digest_sent_at < period - SLACK:
            continue
        since = user.digest_sent_at or now - period
        lines = digest_lines(user, since, t)
        locale = user.locale or "en"
        if lines and not send(user.email_display, t(locale, "mail.digest.subject", site=site),
                              t(locale, "mail.digest.body", site=site, since=since.strftime("%Y-%m-%d %H:%M UTC"),
                                lines="\n".join(lines), url=f"{cfg.app_url}/admin/activity")):
            continue   # could not send: try again next run with the same period
        user.digest_sent_at = now
        sent += 1 if lines else 0
    db.commit()
    return sent
