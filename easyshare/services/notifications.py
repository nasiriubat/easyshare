"""Emails that are not answers to a click: "this link ends soon", the activity summary,
the alert about many refused attempts on a link, and the weekly self-check.

Reminders, summaries and the self-check run once a day from `easyshare cleanup` (the
nightly job). Every step is safe to repeat: a reminder goes out once per end date, a
summary at most once per period, the self-check at most once a week. The refused-attempts
alert runs right after a refused attempt is recorded, at most once per link per hour.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

from sqlalchemy import func, select

from .. import clock, timezones
from ..config import Config
from ..db import db
from ..models import ActivityEvent, Recipient, Setting, Share, User
from . import shares

REMIND_BEFORE = timedelta(days=3)
DIGEST_PERIODS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
SLACK = timedelta(hours=1)   # the nightly job does not start at the same second every day
COUNTED = {"share.opened": "opens", "share.download": "downloads", "share.download_all": "downloads",
           "share.upload": "received"}

# Many refused attempts on one link in a short time: someone may be guessing its PIN or codes.
ALERT_REFUSED = 10
ALERT_WINDOW = timedelta(minutes=15)
ALERT_EVERY = timedelta(hours=1)
# Refusals that are a wrong guess. A used-up open limit or a full rate limit is not a guess.
GUESS_REASONS = ("bad_pin", "bad_code")
SELFCHECK_EVERY = timedelta(days=7)
# Warnings that need action soon. The others (development mode, accounts without two-factor
# sign-in, email off) are choices the owner already sees on the Settings page.
URGENT_WARNINGS = ("Free disk space",)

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
                    when=timezones.stamp(share.expires_at, timezones.zone_for(maker)),
                    url=f"{cfg.app_url}/admin/shares/{share.id}"))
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
        if share.attempts_alerted_at is not None and share.attempts_alerted_at > since:
            parts.append(t(locale, "mail.digest.many_refused"))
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
                              t(locale, "mail.digest.body", site=site, since=timezones.stamp(since, timezones.zone_for(user)),
                                lines="\n".join(lines), url=f"{cfg.app_url}/admin/activity")):
            continue   # could not send: try again next run with the same period
        user.digest_sent_at = now
        sent += 1 if lines else 0
    db.commit()
    return sent


# --- Many refused attempts on one link -----------------------------------------------------

def refused_guesses(share_id: str, since: datetime) -> int:
    """Wrong PINs and wrong codes on one link since `since`."""
    return db.scalar(select(func.count()).select_from(ActivityEvent).where(
        ActivityEvent.share_id == share_id, ActivityEvent.event_type == "share.auth",
        ActivityEvent.result == "denied", ActivityEvent.reason_code.in_(GUESS_REASONS),
        ActivityEvent.occurred_at >= since)) or 0


def check_refused_attempts(cfg: Config, share: Share, send: Sender, t: Translate, site: str) -> bool:
    """Tell the link's maker when it got ALERT_REFUSED wrong guesses within ALERT_WINDOW.
    At most once per link per ALERT_EVERY. Someone who chose a summary email gets it in the
    summary instead of a message of its own. Returns True when the alert was raised. The
    caller commits."""
    now = clock.now()
    if share.attempts_alerted_at is not None and now - share.attempts_alerted_at < ALERT_EVERY:
        return False
    count = refused_guesses(share.id, now - ALERT_WINDOW)
    if count < ALERT_REFUSED:
        return False
    share.attempts_alerted_at = now
    maker = share.creator
    if maker is None or maker.status != "active" or maker.digest != "off" or not cfg.mail_enabled:
        return True
    locale = maker.locale or "en"
    send(maker.email_display, t(locale, "mail.refused.subject", label=share.label, site=site),
         t(locale, "mail.refused.body", label=share.label, name=_target_name(share), count=count,
           minutes=int(ALERT_WINDOW.total_seconds() // 60), site=site,
           url=f"{cfg.app_url}/admin/activity?link={share.id}&result=denied",
           manage=f"{cfg.app_url}/admin/shares/{share.id}"))
    return True


def alerted_links(user: User, since: datetime) -> list[Share]:
    """The user's links that raised the refused-attempts alert since `since` (for the Overview)."""
    stmt = select(Share).where(Share.attempts_alerted_at.is_not(None), Share.attempts_alerted_at >= since,
                               Share.revoked_at.is_(None))
    if user.role not in ("owner", "admin"):
        stmt = stmt.where(Share.creator_id == user.id)
    return list(db.scalars(stmt.order_by(Share.attempts_alerted_at.desc()).limit(5)))


# --- Weekly self-check ------------------------------------------------------------------------

def _stored(key: str) -> str:
    import json

    row = db.get(Setting, key)
    try:
        return json.loads(row.value_json) if row is not None else ""
    except ValueError:
        return ""


def _store(key: str, value: str) -> None:
    import json

    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value_json=json.dumps(value)))
    else:
        row.value_json = json.dumps(value)


def send_selfcheck(cfg: Config, send: Sender, t: Translate, site: str, checks: list[tuple[str, str]]) -> bool:
    """Once a week, email the owner the `doctor` checks that failed, and a low-disk warning.
    Nothing is sent when there is no such problem; the week counts from the last email, so a lasting problem is
    reported once a week, not every night."""
    problems = [(level, text) for level, text in checks if level == "FAIL" or (level == "WARN" and text.startswith(URGENT_WARNINGS))]
    if not problems:
        return False
    last = _stored("selfcheck_sent_at")
    now = clock.now()
    if last:
        try:
            if now - datetime.fromisoformat(last) < SELFCHECK_EVERY - SLACK:
                return False
        except ValueError:
            pass
    owner = db.scalar(select(User).where(User.role == "owner", User.status == "active"))
    if owner is None:
        return False
    locale = owner.locale or "en"
    lines = "\n".join(f"- {t(locale, 'settings.check.' + level.lower())}: {text}" for level, text in problems)
    if not send(owner.email_display, t(locale, "mail.selfcheck.subject", site=site),
                t(locale, "mail.selfcheck.body", site=site, lines=lines, url=f"{cfg.app_url}/admin/settings#system")):
        return False
    _store("selfcheck_sent_at", now.isoformat(timespec="seconds"))
    db.commit()
    return True
