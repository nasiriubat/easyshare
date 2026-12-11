"""Numbers for the Overview page, limited to what the signed-in user may see."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select

from .. import clock
from ..config import Config
from ..db import db
from ..models import ActivityEvent, Artifact, User
from . import artifacts, shares


def _scope(user: User, stmt):
    """Owner and admins see everything; a publisher sees events on their own files."""
    if user.role in ("owner", "admin"):
        return stmt
    return stmt.where(ActivityEvent.artifact_id.in_(select(Artifact.id).where(Artifact.owner_id == user.id)))


def _count(user: User, event: str, since, until=None, result: str | None = None) -> int:
    stmt = select(func.count()).select_from(ActivityEvent).where(ActivityEvent.event_type == event,
                                                                 ActivityEvent.occurred_at >= since)
    if until is not None:
        stmt = stmt.where(ActivityEvent.occurred_at < until)
    if result:
        stmt = stmt.where(ActivityEvent.result == result)
    return db.scalar(_scope(user, stmt)) or 0


def link_opens(share_ids: list[str]) -> dict[str, tuple[int, object]]:
    """How often each link was opened and when last, from the activity that is still kept
    (older activity is removed by the cleanup, after the retention set in Settings)."""
    if not share_ids:
        return {}
    rows = db.execute(select(ActivityEvent.share_id, func.count(), func.max(ActivityEvent.occurred_at)).where(
        ActivityEvent.event_type == "share.opened", ActivityEvent.share_id.in_(share_ids)).group_by(ActivityEvent.share_id))
    return {share_id: (count, last) for share_id, count, last in rows}


def overview(user: User, cfg: Config) -> dict:
    now = clock.now()
    week, fortnight = now - timedelta(days=7), now - timedelta(days=14)
    files = artifacts.list_for(user)
    levels = {"public": 0, "protected": 0, "private": 0}
    for artifact in files:
        levels[shares.exposure(artifact, cfg).level] += 1
    links = [(s, shares.state(s, cfg)) for s in shares.list_for(user)]
    active = [s for s, state in links if state == "active"]
    expiring = sorted((s for s in active if s.expires_at and s.expires_at <= now + timedelta(days=7)),
                      key=lambda s: s.expires_at)[:5]

    # Most opened files in the last 30 days.
    top_rows = db.execute(_scope(user, select(ActivityEvent.artifact_id, func.count().label("n")).where(
        ActivityEvent.event_type == "share.opened", ActivityEvent.occurred_at >= now - timedelta(days=30),
        ActivityEvent.artifact_id.is_not(None)).group_by(ActivityEvent.artifact_id).order_by(func.count().desc()).limit(5))).all()
    names = {a.id: a for a in files}
    top = [(names[aid], n) for aid, n in top_rows if aid in names]

    data = {
        "files": len(files), "published": sum(1 for a in files if a.current_version_id), "levels": levels,
        "active_links": len(active), "expiring": expiring,
        "opens_week": _count(user, "share.opened", week), "opens_before": _count(user, "share.opened", fortnight, week),
        "downloads_week": _count(user, "share.download", week, result="ok"),
        "denied_week": _count(user, "share.auth", week, result="denied"),
        "top": top, "top_max": max((n for _a, n in top), default=0),
        "kinds": {"pages": sum(1 for a in files if a.kind in ("html", "site")), "images": sum(1 for a in files if a.kind == "image"),
                  "documents": sum(1 for a in files if a.kind in ("pdf", "docx", "text", "office"))},
        # Files whose newest version is not the published one: something is waiting for a decision.
        "drafts": [a for a in files if a.versions and a.versions[0].id != a.current_version_id],
        "recent": [(a, shares.exposure(a, cfg)) for a in sorted(files, key=lambda a: a.updated_at, reverse=True)[:4]],
    }
    if user.role in ("owner", "admin"):
        data["users"] = db.scalar(select(func.count()).select_from(User).where(User.status == "active")) or 0
    return data

