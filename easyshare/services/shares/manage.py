"""Changing links after they are made: edit, revoke, restore, rotate, and the file-level
"never public" and suspend switches."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from ... import clock
from ...config import Config
from ...models import Artifact, Share, User
from .. import PermissionDenied, ValidationError, audit
from .access import _require, for_artifact, public_allowed, resolve_version, unrestrict_public_impact
from .creation import _clean_max_opens, _random_slug, _require_viewable
from .recipients import _set_shared_pin


@dataclass
class ShareUpdate:
    """Only the fields given are changed. Who can open a link is never editable: that
    would silently change what an already-sent link means, so create a new link instead."""

    label: Optional[str] = None
    viewing_mode: Optional[str] = None
    expires_at: Optional[datetime] = None
    never_expires: bool = False
    starts_at: Optional[datetime] = None
    clear_start: bool = False
    notify_first: Optional[bool] = None
    watermark: Optional[bool] = None
    confirm_public: bool = False
    max_opens: Optional[int] = None
    clear_max_opens: bool = False


def _widens(share: Share, data: ShareUpdate) -> bool:
    """True when the change lets more through than before: downloads where there were
    none, or more opens (or no limit) where there was a limit."""
    downloads = ("preview_download", "download")
    if data.viewing_mode in downloads and share.viewing_mode not in downloads:
        return True
    if share.max_opens is None:
        return False
    return data.clear_max_opens or (data.max_opens is not None and data.max_opens > share.max_opens)


def edit(actor: User, share: Share, data: ShareUpdate) -> None:
    import json

    _require(actor, share)
    if share.revoked_at is not None:
        raise ValidationError("shares.error.revoked")
    if share.mode == "public" and _widens(share, data) and not data.confirm_public:
        # Letting the whole internet download, or open the link more often, is a public act.
        raise ValidationError("shares.error.public_confirm")
    if data.label is not None:
        label = " ".join(data.label.split())
        if not label or len(label) > 120:
            raise ValidationError("shares.error.label")
        share.label = label
    if data.viewing_mode is not None:
        if data.viewing_mode not in ("preview", "preview_download", "download"):
            raise ValidationError("shares.error.viewing")
        if share.artifact_id:
            _require_viewable(resolve_version(share), data.viewing_mode)
        share.viewing_mode = data.viewing_mode
    if data.clear_max_opens:
        share.max_opens = None
    elif data.max_opens is not None:
        share.max_opens = _clean_max_opens(data.max_opens)   # raising it lets people in again
    now = clock.now()
    longer = data.never_expires and share.expires_at is not None or (
        data.expires_at is not None and share.expires_at is not None and data.expires_at > share.expires_at)
    if share.mode == "public" and longer and not data.confirm_public:
        # Keeping something public for longer (or bringing an expired public link back) is a public act.
        raise ValidationError("shares.error.public_confirm")
    if data.never_expires:
        share.expires_at, share.reminded_at = None, None
    elif data.expires_at is not None:
        if data.expires_at <= now:
            raise ValidationError("shares.error.expiry_past")
        share.expires_at, share.reminded_at = data.expires_at, None   # a new end date gets its own reminder
    if data.clear_start:
        share.starts_at = None
    elif data.starts_at is not None:
        share.starts_at = data.starts_at
    if share.starts_at is not None and share.expires_at is not None and share.starts_at >= share.expires_at:
        raise ValidationError("shares.error.start_after_expiry")
    if data.notify_first is not None:
        share.notify_first = data.notify_first
    if data.watermark is not None:
        share.watermark_json = json.dumps({"enabled": True}) if data.watermark else None
    audit.record("share.updated", actor_user_id=actor.id, share_id=share.id, artifact_id=share.artifact_id)



def revoke(actor: User, share: Share) -> None:
    _require(actor, share)
    if share.revoked_at is None:
        share.revoked_at = clock.now()
        share.generation += 1
        audit.record("share.revoked", actor_user_id=actor.id, share_id=share.id, artifact_id=share.artifact_id)


def restore(actor: User, cfg: Config, share: Share, confirm_public: bool = False) -> None:
    """Undo a revocation: the same address works again, with the same PINs and recipients.
    Viewers signed in before the revocation have to pass the gate again. Restoring a
    public link is a public act, so it needs the same confirmation as creating one."""
    _require(actor, share)
    if share.revoked_at is None:
        return
    if share.artifact is not None and share.artifact.trashed_at is not None:
        raise ValidationError("shares.error.file_deleted")
    if share.mode == "public":
        if not public_allowed(cfg):
            raise ValidationError("shares.error.public_disabled")
        if share.artifact is not None and share.artifact.restricted_public:
            raise ValidationError("shares.error.restricted")
        if not confirm_public:
            raise ValidationError("shares.error.public_confirm")
        share.public_confirmed_at = clock.now()
    share.revoked_at = None
    audit.record("share.restored", actor_user_id=actor.id, share_id=share.id, artifact_id=share.artifact_id)


def rotate_url(actor: User, share: Share) -> None:
    """New random URL. The old one stops working and existing viewers are signed out."""
    _require(actor, share)
    share.slug = _random_slug()
    share.custom_slug = False
    share.generation += 1
    audit.record("share.url_rotated", actor_user_id=actor.id, share_id=share.id, artifact_id=share.artifact_id)


def rotate_shared_pin(actor: User, share: Share) -> str:
    _require(actor, share)
    if share.pin_strategy != "shared":
        raise ValidationError("shares.error.pin_strategy")
    pin = _set_shared_pin(share)
    share.generation += 1
    audit.record("share.pin_rotated", actor_user_id=actor.id, share_id=share.id, artifact_id=share.artifact_id)
    return pin



def set_restricted(actor: User, artifact: Artifact, restricted: bool, cfg: Optional[Config] = None,
                   confirm_public: bool = False) -> int:
    """Marking a file restricted revokes every public link to it in the same transaction.
    Lifting the mark inside a publicly shared folder makes the file public, so that needs
    the same explicit confirmation as any other public exposure."""
    if actor.role not in ("owner", "admin") and artifact.owner_id != actor.id:
        raise PermissionDenied()
    if not restricted and cfg is not None and not confirm_public:
        affected = unrestrict_public_impact(artifact, cfg)
        if affected:
            raise ValidationError("files.error.public_confirm", links=", ".join(s.label for s in affected))
    artifact.restricted_public = restricted
    revoked = 0
    if restricted:
        for share in for_artifact(artifact):
            if share.mode == "public" and share.revoked_at is None:
                share.revoked_at = clock.now()
                share.generation += 1
                revoked += 1
    audit.record("artifact.restricted" if restricted else "artifact.unrestricted", actor_user_id=actor.id,
                 artifact_id=artifact.id, metadata={"public_links_revoked": revoked})
    return revoked


def set_suspended(actor: User, artifact: Artifact, suspended: bool) -> None:
    if actor.role not in ("owner", "admin") and artifact.owner_id != actor.id:
        raise PermissionDenied()
    artifact.suspended_at = clock.now() if suspended else None
    audit.record("artifact.suspended" if suspended else "artifact.resumed", actor_user_id=actor.id,
                 artifact_id=artifact.id)
