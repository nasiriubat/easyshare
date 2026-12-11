"""Content leases: short-lived bearer capabilities for the content origin.

A lease is bound server-side to a session, a file and one version. It travels in the URL
path, so anyone holding it can read that version until it expires or is revoked; it is
not an identity. Every content request re-checks that the lease is still authorized.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from sqlalchemy import delete, select, update

from .. import clock
from ..config import Config
from ..db import db
from ..models import Artifact, ContentLease, Session, Share, Version
from ..security import hash_token, new_token
from . import artifacts, auth, shares

LEASE_LIFETIME = timedelta(minutes=5)


def issue(session: Session, artifact: Artifact, version: Version, purpose: str,
          share_id: Optional[str] = None) -> tuple[ContentLease, str]:
    if version.artifact_id != artifact.id:
        raise ValueError("version does not belong to artifact")
    token = new_token()
    lease = ContentLease(
        token_hash=hash_token(token),
        session_id=session.id,
        share_id=share_id,
        artifact_id=artifact.id,
        version_id=version.id,
        purpose=purpose,
        expires_at=clock.now() + LEASE_LIFETIME,
    )
    db.add(lease)
    db.flush()
    return lease, token


def frame_path(artifact: Artifact, version: Version, theme: Optional[str] = None) -> str:
    """Path under the lease that the viewer frame opens first."""
    if artifact.kind in ("html", "site"):
        return version.entry_path or "index.html"
    if artifact.kind == "image":
        # Our own page that fits the picture to the frame. An SVG shown this way is an
        # image, so scripts inside it never run.
        return "__image" + (f"?theme={theme}" if theme in ("light", "dark") else "")
    if artifact.kind == "text":
        # Our own page with the text escaped into it; nothing in the file is ever treated as markup.
        return "__text" + (f"?theme={theme}" if theme in ("light", "dark") else "")
    return "__viewer" if artifact.kind in ("pdf", "docx") else "file"


def resolve(token: str, cfg: Config) -> Optional[ContentLease]:
    """Look up a live lease and re-check everything it depends on."""
    if not token or len(token) > 128:
        return None
    lease = db.scalar(select(ContentLease).where(ContentLease.token_hash == hash_token(token)))
    if lease is None or not still_authorized(lease, cfg):
        return None
    return lease


def still_authorized(lease: ContentLease, cfg: Config) -> bool:
    if lease.revoked_at is not None or lease.expires_at <= clock.now():
        return False
    artifact, version, session = lease.artifact, lease.version, lease.session
    if artifact is None or version is None or session is None:
        return False
    if version.artifact_id != artifact.id or artifact.trashed_at is not None:
        return False
    if lease.purpose == "admin_preview":
        if not auth.session_live(session) or session.auth_stage != "full" or session.user is None:
            return False
        return artifacts.can_access(session.user, artifact)
    if lease.purpose == "view" and lease.share_id:
        share = db.get(Share, lease.share_id)
        if share is None or not shares.viewer_session_ok(session, share) or session.auth_stage != "full":
            return False
        if shares.state(share, cfg) != "active" or share.viewing_mode == "download":
            return False
        served = shares.servable(share, artifact.id)
        return served is not None and served[1].id == version.id
    return False


def renew(lease: ContentLease, cfg: Config) -> bool:
    """Slide the expiry of the same lease so a long viewing session does not reload."""
    if not still_authorized(lease, cfg):
        return False
    lease.expires_at = clock.now() + LEASE_LIFETIME
    return True


def revoke_for_session(session_id: str) -> None:
    db.execute(update(ContentLease).where(ContentLease.session_id == session_id, ContentLease.revoked_at.is_(None))
               .values(revoked_at=clock.now()))


def revoke_for_artifact(artifact_id: str) -> None:
    db.execute(update(ContentLease).where(ContentLease.artifact_id == artifact_id, ContentLease.revoked_at.is_(None))
               .values(revoked_at=clock.now()))


def cleanup() -> int:
    cutoff = clock.now() - timedelta(hours=1)
    return db.execute(delete(ContentLease).where(ContentLease.expires_at < cutoff)).rowcount or 0
