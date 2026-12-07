"""Append-only audit events. Never pass secrets, tokens, codes or request bodies here."""
from __future__ import annotations

import json
from typing import Any, Optional

from flask import g, has_request_context

from ..db import db
from ..models import ActivityEvent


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
