"""A small log of server-side problems the administrator can read and clear.

Entries are written in their own short transaction, because they are usually recorded
while something else is failing. Only a class name, a trimmed message and code locations
are kept: no request bodies, no link addresses, no credentials.
"""
from __future__ import annotations

import traceback
from datetime import timedelta

from flask import g, has_request_context, request
from sqlalchemy import delete, func, select

from .. import clock
from ..db import db
from ..models import ErrorLog, Share, User
from . import PermissionDenied, audit

KEEP = 500


def record(source: str, summary: str, detail: str = "") -> None:
    try:
        db.rollback()
        endpoint = request.endpoint if has_request_context() else None
        request_id = g.get("request_id") if has_request_context() else None
        where = _context() if has_request_context() else {}
        db.add(ErrorLog(source=source[:16], summary=summary[:300], detail=detail[:4000], endpoint=endpoint,
                        request_id=request_id, **where))
        db.commit()
        extra = (db.scalar(select(func.count()).select_from(ErrorLog)) or 0) - KEEP
        if extra > 0:
            old = db.scalars(select(ErrorLog.id).order_by(ErrorLog.occurred_at).limit(extra)).all()
            db.execute(delete(ErrorLog).where(ErrorLog.id.in_(old)))
            db.commit()
    except Exception:
        db.rollback()  # the error log must never cause a second failure


def _context() -> dict:
    """Who was signed in, which file and which link the failing page was about. Only IDs: a link's
    address is a secret, so a recipient page is noted by the link's ID, looked up from the address."""
    args = request.view_args or {}
    user = g.get("user")
    share_id = args.get("share_id")
    if not share_id and args.get("slug"):
        share_id = db.scalar(select(Share.id).where(Share.slug == str(args["slug"])[:80]))
    return {"user_id": user.id if user is not None else None, "artifact_id": args.get("artifact_id"),
            "share_id": share_id, "method": request.method[:8]}


def record_exception(source: str, exc: BaseException) -> None:
    """Where it happened in Easy Share's own code, plus the exception type and a short message."""
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if "/easyshare/" in f.filename][-6:]
    where = "\n".join(f"{f.filename.split('/easyshare/', 1)[1]}:{f.lineno} in {f.name}" for f in frames)
    record(source, f"{type(exc).__name__}: {str(exc)[:200]}", where)


def count() -> int:
    return db.scalar(select(func.count()).select_from(ErrorLog)) or 0


def recent(limit: int, offset: int = 0) -> list[ErrorLog]:
    return list(db.scalars(select(ErrorLog).order_by(ErrorLog.occurred_at.desc()).limit(limit).offset(offset)))


def clear(actor: User) -> int:
    if actor.role not in ("owner", "admin"):
        raise PermissionDenied()
    removed = db.execute(delete(ErrorLog)).rowcount or 0
    audit.record("errors.cleared", actor_user_id=actor.id, metadata={"removed": removed})
    return removed


def apply_retention(days: int | None) -> int:
    """Nightly: remove entries older than the kept number of days."""
    if days is None:
        return 0
    return db.execute(delete(ErrorLog).where(ErrorLog.occurred_at < clock.now() - timedelta(days=days))).rowcount or 0
