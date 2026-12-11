"""Append-only audit events. Never pass secrets, tokens, codes or request bodies here."""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Optional

from flask import g, has_request_context
from sqlalchemy import delete

from .. import clock
from ..db import db
from ..models import ActivityEvent, User

# Clearing the log leaves a trace of itself: these events are never removed by Clear or by the
# nightly retention, so nobody can wipe the history without that being visible afterwards.
KEPT_EVENTS = ("activity.cleared",)
CLEAR_SCOPES = {"30": 30, "90": 90, "all": None}


def record(
    event_type: str,
    *,
    actor_type: str = "user",
    actor_user_id: Optional[str] = None,
    result: str = "ok",
    reason_code: Optional[str] = None,
    artifact_id: Optional[str] = None,
    version_id: Optional[str] = None,
    share_id: Optional[str] = None,
    recipient_id: Optional[str] = None,
    session_ref: Optional[str] = None,
    metadata: Optional[dict[str, Any]] = None,
) -> ActivityEvent:
    request_id = None
    if has_request_context():
        request_id = g.get("request_id")
        if actor_user_id is None and g.get("user") is not None:
            actor_user_id = g.user.id
        if actor_type == "user" and g.get("api_token") is not None:
            actor_type = "mcp" if g.get("api_client") == "mcp" else "api"
    event = ActivityEvent(
        event_type=event_type,
        actor_type=actor_type,
        actor_user_id=actor_user_id,
        result=result,
        reason_code=reason_code,
        artifact_id=artifact_id,
        version_id=version_id,
        share_id=share_id,
        recipient_id=recipient_id,
        session_ref=session_ref,
        request_id=request_id,
        metadata_json=json.dumps(metadata, sort_keys=True) if metadata else None,
    )
    db.add(event)
    return event


def clear(actor: User, scope: str) -> int:
    """The owner removes activity older than 30 or 90 days, or all of it. One event recording who
    cleared what is written afterwards, and it survives every later clear."""
    from . import PermissionDenied, ValidationError

    if actor.role != "owner":
        raise PermissionDenied()
    if scope not in CLEAR_SCOPES:
        raise ValidationError("activity.error.scope")
    stmt = delete(ActivityEvent).where(ActivityEvent.event_type.not_in(KEPT_EVENTS))
    days = CLEAR_SCOPES[scope]
    if days is not None:
        stmt = stmt.where(ActivityEvent.occurred_at < clock.now() - timedelta(days=days))
    removed = db.execute(stmt).rowcount or 0
    record("activity.cleared", actor_user_id=actor.id, metadata={"scope": scope, "removed": removed})
    return removed


def apply_retention(days: int | None) -> int:
    """Nightly: remove activity older than the kept number of days, except the record of clears."""
    if days is None:
        return 0
    return db.execute(delete(ActivityEvent).where(
        ActivityEvent.occurred_at < clock.now() - timedelta(days=days),
        ActivityEvent.event_type.not_in(KEPT_EVENTS))).rowcount or 0
