"""Making links: the input shape, checks on it, creation and duplication."""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select

from ... import clock
from ...config import Config
from ...db import db
from ...models import Artifact, Folder, Share, User, Version
from .. import PermissionDenied, ValidationError, audit
from .access import _require, for_artifact, for_folder, public_allowed, watermark_on
from .recipients import Reveal, _add_recipient, _assign_pin, _set_shared_pin, parse_recipients, recipient_active

DEFAULT_EXPIRY = timedelta(days=30)
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{4,60})[a-z0-9]$")
RESERVED_SLUGS = {
    "admin", "api", "login", "logout", "static", "account", "prefs", "share", "shares", "files", "public",
    "private", "health", "healthz", "robots", "favicon", "index", "content", "assets", "settings", "users",
}


@dataclass
class ShareInput:
    label: str = ""
    mode: str = ""
    pin_strategy: Optional[str] = None
    recipients: str = ""
    viewing_mode: str = "preview"
    expires_at: Optional[datetime] = None
    never_expires: bool = False
    starts_at: Optional[datetime] = None
    version_policy: str = "fixed"
    slug: str = ""
    confirm_public: bool = False
    notify_first: bool = False
    watermark: bool = False
    fixed_version_id: Optional[str] = None  # only used when duplicating a fixed-version link
    include_subfolders: bool = False        # folder links only
    max_opens: Optional[int] = None         # stop after this many opens; None = no limit
    allow_upload: bool = False              # folder links only, never public: recipients may send files


def share_input(values: dict) -> ShareInput:
    """Build a ShareInput from a plain mapping: an API body or a browser form.

    Flags may be true/false or a ticked box ("1"). Recipients may be a list or one text.
    max_opens may be a number or typed digits. expires_at and starts_at are taken as they
    are, so the caller parses its own time format first. Other keys are ignored."""
    def text(key: str) -> str:
        return str(values.get(key) or "").strip()

    def flag(key: str) -> bool:
        return values.get(key) is True or values.get(key) in ("1", "true", "on")

    listed = values.get("recipients") or ""
    if not isinstance(listed, str):
        listed = "\n".join(str(r.get("email") or r.get("label") or "") if isinstance(r, dict) else str(r) for r in listed)
    limit = values.get("max_opens")
    if isinstance(limit, str):
        limit = limit.strip()
        if limit and not limit.isdigit():
            raise ValidationError("shares.error.max_opens")
        limit = int(limit) if limit else None
    return ShareInput(
        label=text("label"), mode=text("mode"), pin_strategy=text("pin_strategy") or None, recipients=listed,
        viewing_mode=text("viewing_mode") or "preview", expires_at=values.get("expires_at"),
        never_expires=flag("never_expires"), starts_at=values.get("starts_at"),
        version_policy=text("version_policy") or "fixed", slug=text("slug"), confirm_public=flag("confirm_public"),
        notify_first=flag("notify_first"), watermark=flag("watermark"), include_subfolders=flag("include_subfolders"),
        max_opens=limit, allow_upload=flag("allow_upload"))



# --- Create and change ------------------------------------------------------------

def _random_slug() -> str:
    return secrets.token_urlsafe(18)  # 144 bits


def _validate_slug(slug: str) -> str:
    slug = slug.strip().lower()
    if not SLUG_RE.match(slug) or "--" in slug or slug in RESERVED_SLUGS:
        raise ValidationError("shares.error.slug")
    if db.scalar(select(Share.id).where(Share.slug == slug)):
        raise ValidationError("shares.error.slug_taken")
    return slug



VIA = ("app", "api", "mcp")


def default_label(artifact: Optional[Artifact] = None, folder: Optional[Folder] = None) -> str:
    """The link name used when none is given: the file or folder name, numbered from the
    second link on ("Report", "Report (2)") so links to one target stay distinguishable."""
    target = artifact or folder
    taken = {s.label for s in (for_artifact(artifact) if artifact else for_folder(folder.id))}
    number = 1
    while True:
        suffix = f" ({number})" if number > 1 else ""
        label = target.name[:120 - len(suffix)].rstrip() + suffix
        if label not in taken:
            return label
        number += 1


def create(actor: User, cfg: Config, data: ShareInput, artifact: Optional[Artifact] = None,
           folder: Optional[Folder] = None, via: str = "app") -> tuple[Share, Reveal]:
    if (artifact is None) == (folder is None):
        raise ValueError("exactly one target")
    if via not in VIA:
        raise ValueError("unknown origin")
    owner_id = artifact.owner_id if artifact else folder.owner_id
    if actor.role not in ("owner", "admin") and owner_id != actor.id:
        raise PermissionDenied()

    label = " ".join(data.label.split()) or default_label(artifact, folder)
    if len(label) > 120:
        raise ValidationError("shares.error.label")
    if data.mode not in ("public", "pin", "email", "email_pin"):
        raise ValidationError("shares.error.mode")
    if data.viewing_mode not in ("preview", "preview_download", "download"):
        raise ValidationError("shares.error.viewing")

    needs_pin = data.mode in ("pin", "email_pin")
    pin_strategy = data.pin_strategy if needs_pin else None
    if needs_pin and pin_strategy not in ("shared", "individual"):
        raise ValidationError("shares.error.pin_strategy")
    needs_email = data.mode in ("email", "email_pin")
    if needs_email and not cfg.mail_enabled:
        raise ValidationError("shares.error.mail_off")
    needs_list = needs_email or pin_strategy == "individual"
    entries = parse_recipients(data.recipients, require_email=needs_email) if needs_list else []
    if needs_list and not entries:
        raise ValidationError("shares.error.recipients_required")

    now = clock.now()
    if data.mode == "public":
        if not public_allowed(cfg):
            raise ValidationError("shares.error.public_disabled")
        if artifact is not None and artifact.restricted_public:
            raise ValidationError("shares.error.restricted")
        if not data.confirm_public:
            raise ValidationError("shares.error.public_confirm")

    fixed_version_id = None
    version_policy = "latest"
    if artifact is not None:
        if artifact.trashed_at is not None or not artifact.current_version_id:
            raise ValidationError("shares.error.not_published")
        if data.version_policy not in ("fixed", "latest"):
            raise ValidationError("shares.error.version_policy")
        version_policy = data.version_policy
        if version_policy == "fixed":
            fixed_version_id = artifact.current_version_id
            if data.fixed_version_id:
                pinned = db.get(Version, data.fixed_version_id)
                if pinned is None or pinned.artifact_id != artifact.id or pinned.state != "published":
                    raise ValidationError("shares.error.version_policy")
                fixed_version_id = pinned.id

    expires_at = None if data.never_expires else (data.expires_at or default_expiry(now))
    max_opens = _clean_max_opens(data.max_opens)
    if data.allow_upload:
        if folder is None:
            raise ValidationError("shares.error.upload_folder")
        if data.mode == "public":
            # Anyone on the internet could fill the disk; a file request always has a PIN or a named list.
            raise ValidationError("shares.error.upload_public")
    if expires_at is not None and expires_at <= now:
        raise ValidationError("shares.error.expiry_past")
    if data.starts_at is not None and expires_at is not None and data.starts_at >= expires_at:
        raise ValidationError("shares.error.start_after_expiry")

    if artifact is not None:
        _require_viewable(db.get(Version, fixed_version_id or artifact.current_version_id), data.viewing_mode)

    share = Share(
        artifact_id=artifact.id if artifact else None,
        folder_id=folder.id if folder else None,
        include_subfolders=bool(data.include_subfolders) and folder is not None,
        max_opens=max_opens,
        allow_upload=bool(data.allow_upload),
        creator_id=actor.id,
        label=label,
        slug=_validate_slug(data.slug) if data.slug.strip() else _random_slug(),
        custom_slug=bool(data.slug.strip()),
        mode=data.mode,
        pin_strategy=pin_strategy,
        version_policy=version_policy,
        fixed_version_id=fixed_version_id,
        viewing_mode=data.viewing_mode,
        starts_at=data.starts_at,
        expires_at=expires_at,
        public_confirmed_at=now if data.mode == "public" else None,
        notify_first=bool(data.notify_first),
        watermark_json='{"enabled": true}' if data.watermark else None,
        created_via=via,
    )
    db.add(share)
    db.flush()

    reveal = Reveal()
    if pin_strategy == "shared":
        reveal.shared_pin = _set_shared_pin(share)
    for entry in entries:
        recipient = _add_recipient(share, entry, is_email=needs_email)
        if pin_strategy == "individual":
            reveal.recipient_pins.append((recipient.label, _assign_pin(cfg, share, recipient)))
    audit.record("share.created", actor_user_id=actor.id, share_id=share.id, artifact_id=share.artifact_id,
                 metadata={"mode": share.mode, "folder": share.folder_id, "recipients": len(entries)})
    return share, reveal



MAX_OPENS_LIMIT = 100000


def default_expiry(now: datetime) -> Optional[datetime]:
    """When a new link ends if its maker does not say: the owner's setting (30 days unless changed)."""
    from .. import settings

    choice = str(settings.get("default_expiry"))
    return None if choice == "never" else now + timedelta(days=int(choice))


def _clean_max_opens(value: Optional[int]) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_OPENS_LIMIT:
        raise ValidationError("shares.error.max_opens")
    return value


def _require_viewable(version: Optional[Version], viewing_mode: str) -> None:
    """A view-only link to a file that cannot be shown in the browser would open onto nothing."""
    if viewing_mode == "preview" and version is not None and version.preview_state == "unsupported":
        raise ValidationError("shares.error.no_preview")



def duplicate(actor: User, cfg: Config, share: Share, confirm_public: bool = False,
              via: str = "app") -> tuple[Share, "Reveal"]:
    """A new link to the same target with the same settings and recipient list. It gets
    its own address and its own PINs; sessions and codes of the original are not carried
    over. Duplicating a public link is a new public link, so it needs confirmation."""
    _require(actor, share)
    if share.revoked_at is not None:
        raise ValidationError("shares.error.revoked")  # a revoked link's list is not brought back
    listed = [r.email_display or r.label for r in share.recipients if recipient_active(r)]
    lifetime = (share.expires_at - share.created_at) if share.expires_at else None
    data = ShareInput(
        label=("Copy of " + share.label)[:120], mode=share.mode, pin_strategy=share.pin_strategy,
        recipients="\n".join(listed), viewing_mode=share.viewing_mode,
        expires_at=clock.now() + lifetime if lifetime else None, never_expires=lifetime is None,
        version_policy=share.version_policy, confirm_public=confirm_public,
        notify_first=share.notify_first, watermark=watermark_on(share),
        fixed_version_id=share.fixed_version_id,  # the copy serves the same version, not a newer one
        include_subfolders=share.include_subfolders, max_opens=share.max_opens, allow_upload=share.allow_upload)
    return create(actor, cfg, data, artifact=share.artifact if share.artifact_id else None,
                  folder=share.folder if share.folder_id else None, via=via)
