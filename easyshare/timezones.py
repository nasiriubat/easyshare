"""Time zones for what people read and type. Stored times stay naive UTC everywhere.

The installation has one zone (Settings, Branding), each account may choose its own on
the profile page. Pages and emails show times in that zone, with its abbreviation; dates
typed into forms ("ends on the 10th") mean that day in that zone.
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

DEFAULT = "UTC"
# Offered in the select. Any other IANA name can be typed and is checked against the zone database.
COMMON = (
    "UTC", "Europe/Helsinki", "Europe/Stockholm", "Europe/Oslo", "Europe/Copenhagen", "Europe/Tallinn",
    "Europe/Riga", "Europe/Vilnius", "Europe/Berlin", "Europe/Amsterdam", "Europe/Brussels", "Europe/Paris",
    "Europe/Madrid", "Europe/Rome", "Europe/Warsaw", "Europe/London", "Europe/Dublin", "Europe/Lisbon",
    "Europe/Athens", "Europe/Istanbul", "America/New_York", "America/Chicago", "America/Denver",
    "America/Los_Angeles", "America/Toronto", "America/Sao_Paulo", "Asia/Dubai", "Asia/Kolkata",
    "Asia/Singapore", "Asia/Shanghai", "Asia/Tokyo", "Australia/Sydney", "Pacific/Auckland",
)
_END_OF_DAY = time(23, 59, 59)


def valid(name: str) -> bool:
    """True for a zone name the zone database knows. Names are checked against the list of
    available zones, never opened as a path."""
    if not name or len(name) > 64:
        return False
    if name == "UTC":
        return True
    try:
        return name in available_timezones()
    except Exception:  # no zone database on this machine
        return False


def zone(name: Optional[str]) -> ZoneInfo | timezone:
    """The zone for a name; UTC when the name is empty or unknown on this machine."""
    if name and name != "UTC" and valid(name):
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return timezone.utc


def local(value: datetime, tz) -> datetime:
    """A stored naive UTC time as an aware time in `tz`."""
    return value.replace(tzinfo=timezone.utc).astimezone(tz)


def to_utc(value: datetime, tz) -> datetime:
    """A naive wall-clock time in `tz` (from a form) as naive UTC for storing."""
    return value.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def end_of_day(day: date, tz) -> datetime:
    """The last second of `day` in `tz`, as naive UTC. "Ends on the 10th" in Helsinki is
    the 10th at 23:59:59 Helsinki time, which is 21:59:59 or 20:59:59 UTC."""
    return to_utc(datetime.combine(day, _END_OF_DAY), tz)


def abbreviation(value: datetime, tz) -> str:
    """Short name of the zone at that moment: EET, EEST, UTC. Zones without a letter
    abbreviation show their offset, such as +04."""
    return local(value, tz).tzname() or "UTC"


def stamp(value: Optional[datetime], tz) -> str:
    """"2026-12-11 14:05 EET". Used in pages and emails."""
    if value is None:
        return "—"
    moment = local(value, tz)
    return f"{moment:%Y-%m-%d %H:%M} {moment.tzname() or 'UTC'}"


def day(value: Optional[datetime], tz) -> str:
    """The local date of a stored time."""
    return local(value, tz).strftime("%Y-%m-%d") if value else "—"


def site_zone():
    """The installation's zone, for emails and pages without a signed-in person."""
    from .services import settings

    return zone(settings.get("timezone"))


def zone_for(user) -> ZoneInfo | timezone:
    """A person's own zone, or the installation's when they have not chosen one."""
    if user is not None and getattr(user, "timezone", None):
        return zone(user.timezone)
    return site_zone()
