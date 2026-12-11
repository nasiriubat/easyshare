"""Share links: policy, credentials and recipient sessions.

Everything that decides whether a recipient may see something lives here, so the web
routes, the content gateway and (later) the API all ask the same questions.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional

from sqlalchemy import select, update

from .. import clock
from ..config import Config
from ..db import db
from ..models import Artifact, Folder, OtpChallenge, Recipient, Session, Share, User, Version
from ..security import constant_eq, hash_password, hash_token, keyed_digest, new_token, verify_password
from . import PermissionDenied, ValidationError, audit, ratelimit

VIEWER_ABSOLUTE = timedelta(hours=24)
DEFAULT_EXPIRY = timedelta(days=30)
OTP_TTL = timedelta(minutes=5)
OTP_MAX_ATTEMPTS = 5
OTP_COOLDOWN_S = 60
MAX_RECIPIENTS = 500
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{4,60})[a-z0-9]$")
RESERVED_SLUGS = {
    "admin", "api", "login", "logout", "static", "account", "prefs", "share", "shares", "files", "public",
    "private", "health", "healthz", "robots", "favicon", "index", "content", "assets", "settings", "users",
}
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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


@dataclass
class Reveal:
    """Secrets shown exactly once, right after creation or rotation."""

    shared_pin: Optional[str] = None
    recipient_pins: list[tuple[str, str]] = field(default_factory=list)


# --- Who may manage -----------------------------------------------------------

def target_owner_id(share: Share) -> str:
    return share.artifact.owner_id if share.artifact_id else share.folder.owner_id


def can_manage(user: User, share: Share) -> bool:
    return user.role in ("owner", "admin") or target_owner_id(share) == user.id


def get_for(user: User, share_id: str) -> Optional[Share]:
    share = db.get(Share, share_id)
    if share is None or not can_manage(user, share):
        return None
    return share


def list_for(user: User) -> list[Share]:
    rows = list(db.scalars(select(Share).order_by(Share.created_at.desc())))
    return [s for s in rows if can_manage(user, s)]


def for_artifact(artifact: Artifact) -> list[Share]:
    return list(db.scalars(select(Share).where(Share.artifact_id == artifact.id).order_by(Share.created_at.desc())))


def for_folder(folder_id: str) -> list[Share]:
    return list(db.scalars(select(Share).where(Share.folder_id == folder_id).order_by(Share.created_at.desc())))


# --- State and what a link serves -----------------------------------------------

def resolve_version(share: Share) -> Optional[Version]:
    """The version an artifact link serves right now, or None."""
    artifact = share.artifact
    if artifact is None:
        return None
    if share.version_policy == "fixed":
        version = share.fixed_version
    else:
        version = db.get(Version, artifact.current_version_id) if artifact.current_version_id else None
    if version is None or version.artifact_id != artifact.id or version.state != "published":
        return None
    return version


def public_allowed(cfg: Config) -> bool:
    """Public links need both the operator's switch (.env) and the owner's setting."""
    from . import settings

    return cfg.allow_public and bool(settings.get("allow_public"))


def state(share: Share, cfg: Config) -> str:
    """Evaluated on every request, so schedules and revocation never wait for a worker."""
    now = clock.now()
    if share.revoked_at is not None:
        return "revoked"
    if share.mode == "public" and not public_allowed(cfg):
        return "blocked"
    if share.suspended_at is not None:
        return "suspended"
    if share.artifact_id:
        artifact = share.artifact
        if artifact.trashed_at is not None or artifact.suspended_at is not None:
            return "suspended"
        if share.mode == "public" and artifact.restricted_public:
            return "blocked"
        if resolve_version(share) is None:
            return "unavailable"
    if share.expires_at is not None and share.expires_at <= now:
        return "expired"
    if share.starts_at is not None and share.starts_at > now:
        return "scheduled"
    return "active"


def subfolder_ids(folder_id: str) -> list[str]:
    """Every folder below this one. Folders nest only a few levels, and a seen-set stops a cycle."""
    found, queue, seen = [], [folder_id], {folder_id}
    while queue:
        children = list(db.scalars(select(Folder.id).where(Folder.parent_id.in_(queue))))
        queue = [c for c in children if c not in seen]
        seen.update(queue)
        found += queue
    return found


def folder_scope(share: Share) -> list[str]:
    """The folders whose files a folder link lists: its own, plus all below it if the link says so."""
    if not share.folder_id:
        return []
    return [share.folder_id] + (subfolder_ids(share.folder_id) if share.include_subfolders else [])


def covering_links(folder_id: str) -> list[Share]:
    """Folder links that list files placed in this folder: links to the folder itself, and
    links to any folder above it that include subfolders. Every rule about what a move,
    an upload or a publish would expose goes through this, so subfolders are never missed."""
    rows = for_folder(folder_id)
    current, steps = db.get(Folder, folder_id), 0
    while current is not None and current.parent_id and steps < 32:
        rows += [share for share in for_folder(current.parent_id) if share.include_subfolders]
        current, steps = db.get(Folder, current.parent_id), steps + 1
    return rows


def folder_paths(share: Share, files: list[Artifact]) -> dict[str, str]:
    """For a folder link's listing: where each file sits below the shared folder ("" = in it)."""
    names: dict[str, str] = {share.folder_id: ""}

    def path(folder_id: str) -> str:
        if folder_id not in names:
            folder = db.get(Folder, folder_id)
            above = path(folder.parent_id) if folder is not None and folder.parent_id else ""
            names[folder_id] = (above + "/" if above else "") + (folder.name if folder is not None else "")
        return names[folder_id]

    return {artifact.id: path(artifact.folder_id) for artifact in files}


def folder_files(share: Share) -> list[Artifact]:
    """Files a folder link lists: in the folder (and below it, if the link includes
    subfolders), published, not trashed or suspended."""
    if not share.folder_id:
        return []
    stmt = (
        select(Artifact)
        .where(
            Artifact.folder_id.in_(folder_scope(share)),
            Artifact.owner_id == share.folder.owner_id,
            Artifact.trashed_at.is_(None),
            Artifact.suspended_at.is_(None),
            Artifact.current_version_id.is_not(None),
        )
        .order_by(Artifact.name)
    )
    if share.mode == "public":
        stmt = stmt.where(Artifact.restricted_public.is_(False))
    return list(db.scalars(stmt))


def servable(share: Share, artifact_id: Optional[str] = None) -> Optional[tuple[Artifact, Version]]:
    """The (file, version) this link may serve, or None. Never crosses into other files."""
    if share.artifact_id:
        if artifact_id not in (None, share.artifact_id):
            return None
        version = resolve_version(share)
        return (share.artifact, version) if version else None
    for artifact in folder_files(share):
        if artifact.id == artifact_id:
            version = db.get(Version, artifact.current_version_id)
            if version and version.artifact_id == artifact.id and version.state == "published":
                return artifact, version
    return None


@dataclass
class Exposure:
    level: str  # public | protected | private
    scheduled_public: bool = False


def links_reaching(artifact: Artifact) -> list[Share]:
    """Links to the file itself plus folder links that list it."""
    stmt = select(Share).where(Share.artifact_id == artifact.id)
    rows = list(db.scalars(stmt))
    if artifact.folder_id:
        for share in covering_links(artifact.folder_id):
            if any(a.id == artifact.id for a in folder_files(share)):
                rows.append(share)
    return rows


def exposure(artifact: Artifact, cfg: Config) -> Exposure:
    """Public if any active public link reaches the file; protected if any other active
    link does; private otherwise. A protected link never makes a public file private."""
    result = Exposure("private")
    for share in links_reaching(artifact):
        current = state(share, cfg)
        if current == "active":
            if share.mode == "public":
                result.level = "public"
            elif result.level == "private":
                result.level = "protected"
        elif current == "scheduled" and share.mode == "public":
            result.scheduled_public = True
    return result


def public_latest_links(artifact: Artifact, cfg: Config) -> list[Share]:
    """Public links that would start serving a newly published version of this file."""
    rows = []
    for share in links_reaching(artifact):
        # "blocked" counts too: such a link opens again as soon as public sharing is re-enabled.
        if share.mode != "public" or state(share, cfg) not in ("active", "scheduled", "unavailable", "blocked"):
            continue
        if share.folder_id or share.version_policy == "latest":
            rows.append(share)
    return rows


def publish_public_impact(artifact: Artifact, cfg: Config) -> list[Share]:
    """Public links through which publishing a version of this file exposes new bytes,
    including a first publish inside a publicly shared folder."""
    affected = public_latest_links(artifact, cfg)
    if not artifact.current_version_id and artifact.folder_id and not artifact.restricted_public:
        affected += [s for s in public_folder_links(artifact.folder_id, cfg) if s not in affected]
    return affected


def public_folder_links(folder_id: str, cfg: Config) -> list[Share]:
    return [s for s in covering_links(folder_id) if s.mode == "public" and state(s, cfg) in ("active", "scheduled", "blocked")]


def live_folder_links(folder_id: str, cfg: Config) -> list[Share]:
    return [s for s in covering_links(folder_id) if state(s, cfg) in ("active", "scheduled")]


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


def parse_recipients(text: str, require_email: bool) -> list[str]:
    entries = [part.strip() for part in re.split(r"[,;\n\r]+", text) if part.strip()]
    if len(entries) > MAX_RECIPIENTS:
        raise ValidationError("shares.error.too_many_recipients", limit=MAX_RECIPIENTS)
    seen: set[str] = set()
    for entry in entries:
        if len(entry) > 320 or (require_email and not _EMAIL_RE.match(entry)):
            raise ValidationError("shares.error.bad_recipient", value=entry[:60])
        key = entry.lower()
        if key in seen:
            raise ValidationError("shares.error.duplicate_recipient", value=entry[:60])
        seen.add(key)
    return entries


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


MAX_OPENS_LIMIT = 100000


def default_expiry(now: datetime) -> Optional[datetime]:
    """When a new link ends if its maker does not say: the owner's setting (30 days unless changed)."""
    from . import settings

    choice = str(settings.get("default_expiry"))
    return None if choice == "never" else now + timedelta(days=int(choice))


def _clean_max_opens(value: Optional[int]) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_OPENS_LIMIT:
        raise ValidationError("shares.error.max_opens")
    return value


UPLOADS_PER_LINK = 500


def claim_upload(share: Share) -> bool:
    """Count one file sent through a link. False once the link has taken all it may."""
    done = db.execute(update(Share).where(Share.id == share.id, Share.allow_upload.is_(True),
                                          Share.uploads_count < UPLOADS_PER_LINK)
                      .values(uploads_count=Share.uploads_count + 1)).rowcount == 1
    db.refresh(share)
    return done


def used_up(share: Share) -> bool:
    return share.max_opens is not None and share.opens_used >= share.max_opens


def claim_open(share: Share) -> bool:
    """Count one person getting through the link's check. False if the link's limit is
    already reached. One statement, so two people arriving together cannot both take the last place."""
    from sqlalchemy import or_

    done = db.execute(update(Share).where(Share.id == share.id,
                                          or_(Share.max_opens.is_(None), Share.opens_used < Share.max_opens))
                      .values(opens_used=Share.opens_used + 1)).rowcount == 1
    db.refresh(share)
    return done


def _require_viewable(version: Optional[Version], viewing_mode: str) -> None:
    """A view-only link to a file that cannot be shown in the browser would open onto nothing."""
    if viewing_mode == "preview" and version is not None and version.preview_state == "unsupported":
        raise ValidationError("shares.error.no_preview")


def watermark_on(share: Share) -> bool:
    import json

    try:
        return bool(share.watermark_json and json.loads(share.watermark_json).get("enabled"))
    except ValueError:
        return False


def edit(actor: User, share: Share, data: ShareUpdate) -> None:
    import json

    _require(actor, share)
    if share.revoked_at is not None:
        raise ValidationError("shares.error.revoked")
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


def _require(actor: User, share: Share) -> None:
    if not can_manage(actor, share):
        raise PermissionDenied()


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


def add_recipients(actor: User, cfg: Config, share: Share, text: str) -> Reveal:
    _require(actor, share)
    needs_email = share.mode in ("email", "email_pin")
    if not (needs_email or share.pin_strategy == "individual"):
        raise ValidationError("shares.error.no_recipient_list")
    entries = parse_recipients(text, require_email=needs_email)
    if not entries:
        raise ValidationError("shares.error.recipients_required")
    existing = {(r.email_norm or r.label.lower()) for r in share.recipients}
    reveal = Reveal()
    for entry in entries:
        if entry.lower() in existing:
            raise ValidationError("shares.error.duplicate_recipient", value=entry[:60])
        recipient = _add_recipient(share, entry, is_email=needs_email)
        if share.pin_strategy == "individual":
            reveal.recipient_pins.append((recipient.label, _assign_pin(cfg, share, recipient)))
    audit.record("share.recipients_added", actor_user_id=actor.id, share_id=share.id, metadata={"count": len(entries)})
    return reveal


def get_recipient(share: Share, recipient_id: str) -> Optional[Recipient]:
    recipient = db.get(Recipient, recipient_id)
    if recipient is None or recipient.share_id != share.id:
        return None
    return recipient


def revoke_recipient(actor: User, share: Share, recipient: Recipient) -> None:
    _require(actor, share)
    if recipient.revoked_at is None:
        recipient.revoked_at = clock.now()
        recipient.generation += 1
        audit.record("share.recipient_revoked", actor_user_id=actor.id, share_id=share.id, recipient_id=recipient.id)


def set_recipient_expiry(actor: User, share: Share, recipient: Recipient, expires_at: Optional[datetime]) -> None:
    """Give one person an earlier (or no) end date. The link's own expiry still applies;
    whichever comes first wins. Checked on every request, so it also ends open sessions."""
    _require(actor, share)
    if recipient.share_id != share.id or recipient.revoked_at is not None:
        raise ValidationError("shares.error.recipient_gone")
    if expires_at is not None and expires_at <= clock.now():
        raise ValidationError("shares.error.expiry_past")
    recipient.expires_at = expires_at
    audit.record("share.recipient_expiry", actor_user_id=actor.id, share_id=share.id, recipient_id=recipient.id)


def rotate_recipient_pin(actor: User, cfg: Config, share: Share, recipient: Recipient) -> str:
    _require(actor, share)
    if share.pin_strategy != "individual" or recipient.revoked_at is not None:
        raise ValidationError("shares.error.pin_strategy")
    pin = _assign_pin(cfg, share, recipient)
    recipient.generation += 1
    audit.record("share.pin_rotated", actor_user_id=actor.id, share_id=share.id, recipient_id=recipient.id)
    return pin


def unrestrict_public_impact(artifact: Artifact, cfg: Config) -> list[Share]:
    """Public folder links that would start listing this file if "never public" is lifted."""
    if not (artifact.restricted_public and artifact.folder_id and artifact.current_version_id):
        return []
    return public_folder_links(artifact.folder_id, cfg)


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


# --- PINs ----------------------------------------------------------------------------

def _new_pin() -> str:
    return f"{secrets.randbelow(10 ** 8):08d}"


def normalize_pin(pin: str) -> str:
    return re.sub(r"[\s-]", "", pin)[:32]


def _pin_digest(cfg: Config, share_id: str, pin: str) -> str:
    return keyed_digest(cfg.credential_pepper, "pin", share_id, pin)


def _set_shared_pin(share: Share) -> str:
    pin = _new_pin()
    share.shared_pin_hash = hash_password(pin)
    return pin


def _add_recipient(share: Share, entry: str, is_email: bool) -> Recipient:
    recipient = Recipient(
        share_id=share.id,
        email_norm=entry.lower() if is_email else None,
        email_display=entry if is_email else None,
        label=entry,
    )
    db.add(recipient)
    db.flush()
    return recipient


def _assign_pin(cfg: Config, share: Share, recipient: Recipient) -> str:
    """Personal PINs are unique within the share, so a PIN identifies exactly one grant."""
    for _ in range(20):
        pin = _new_pin()
        digest = _pin_digest(cfg, share.id, pin)
        clash = db.scalar(select(Recipient.id).where(Recipient.share_id == share.id,
                                                    Recipient.pin_lookup_digest == digest))
        if clash is None:
            recipient.pin_lookup_digest = digest
            recipient.pin_hash = hash_password(pin)
            db.flush()
            return pin
    raise RuntimeError("could not allocate a unique PIN")


def recipient_active(recipient: Recipient) -> bool:
    if recipient.revoked_at is not None:
        return False
    return recipient.expires_at is None or recipient.expires_at > clock.now()


def recipient_for(share: Share, email_norm: str) -> Optional[Recipient]:
    """The live grant an address has on a link, if any."""
    recipient = db.scalar(select(Recipient).where(Recipient.share_id == share.id, Recipient.email_norm == email_norm))
    return recipient if recipient is not None and recipient_active(recipient) else None


def grants_for(email_norm: str) -> list[tuple[Share, Recipient]]:
    """Every link that names this address and has not been taken back, working or not."""
    rows = db.execute(
        select(Share, Recipient).join(Recipient, Recipient.share_id == Share.id)
        .where(Recipient.email_norm == email_norm, Recipient.revoked_at.is_(None), Share.revoked_at.is_(None))
        .order_by(Recipient.created_at.desc()))
    return [(share, recipient) for share, recipient in rows]


def revoke_all_for(actor: User, email_norm: str) -> int:
    """Take an address off every link at once. Owner and admin only: it reaches links of every user."""
    if actor.role not in ("owner", "admin"):
        raise PermissionDenied()
    rows = grants_for(email_norm)
    for share, recipient in rows:
        revoke_recipient(actor, share, recipient)
    return len(rows)


def recent_for(user: User, limit: int = 8) -> list:
    """A person's own recent opens and downloads of what was shared with their address."""
    from ..models import ActivityEvent

    ids = list(db.scalars(select(Recipient.id).where(Recipient.email_norm == user.email_norm)))
    if not ids:
        return []
    return list(db.scalars(
        select(ActivityEvent).where(ActivityEvent.recipient_id.in_(ids), ActivityEvent.result == "ok",
                                    ActivityEvent.event_type.in_(("share.opened", "share.download", "share.download_all")))
        .order_by(ActivityEvent.occurred_at.desc()).limit(limit)))


def shared_with(user: User, cfg: Config) -> list[tuple[Share, Recipient]]:
    """Everything a signed-in person can open because a link names their address: only
    links that work right now, newest first. PIN and public links never appear here."""
    rows = db.execute(
        select(Share, Recipient).join(Recipient, Recipient.share_id == Share.id)
        .where(Recipient.email_norm == user.email_norm, Recipient.revoked_at.is_(None), Share.revoked_at.is_(None))
        .order_by(Recipient.created_at.desc()))
    return [(share, recipient) for share, recipient in rows
            if recipient_active(recipient) and state(share, cfg) == "active"]


def verify_pin(cfg: Config, share: Share, pin: str,
               bound_recipient: Optional[Recipient] = None) -> tuple[bool, Optional[Recipient]]:
    """Check a PIN for this share. With `bound_recipient` (email + PIN mode) a personal
    PIN must belong to that same grant."""
    pin = normalize_pin(pin)
    if share.pin_strategy == "shared":
        return verify_password(share.shared_pin_hash, pin), bound_recipient
    if share.pin_strategy != "individual":
        return False, None
    recipient = db.scalar(select(Recipient).where(Recipient.share_id == share.id,
                                                  Recipient.pin_lookup_digest == _pin_digest(cfg, share.id, pin)))
    ok = verify_password(recipient.pin_hash if recipient else None, pin)
    if not ok or recipient is None or not recipient_active(recipient):
        return False, None
    if bound_recipient is not None and bound_recipient.id != recipient.id:
        return False, None
    return True, recipient


# --- Email codes ------------------------------------------------------------------------

def _otp_digest(cfg: Config, challenge: OtpChallenge, code: str) -> str:
    return keyed_digest(cfg.credential_pepper, "otp", challenge.id, challenge.share_id, challenge.recipient_id,
                        challenge.preauth_session_id, code)


def request_otp(cfg: Config, share: Share, session: Session, email: str,
                send: Callable[[str, str], None], client: str = "") -> None:
    """Send a code if, and only if, the address is on the list. The caller shows the same
    page either way, so the response does not reveal who is listed."""
    norm = email.strip().lower()
    recipient = db.scalar(select(Recipient).where(Recipient.share_id == share.id, Recipient.email_norm == norm))
    if recipient is None or not recipient_active(recipient):
        audit.record("share.otp_requested", actor_type="anonymous", share_id=share.id, result="denied",
                     reason_code="not_listed", session_ref=session.pseudonym)
        return
    pepper = cfg.credential_pepper
    cooldown, hourly = f"otp-cool:{recipient.id}:{client}", f"otp-hour:{recipient.id}"
    if ratelimit.blocked(pepper, cooldown, 1, OTP_COOLDOWN_S) or ratelimit.blocked(pepper, hourly, 30, 3600):
        audit.record("share.otp_requested", actor_type="anonymous", share_id=share.id, recipient_id=recipient.id,
                     result="denied", reason_code="rate_limited", session_ref=session.pseudonym)
        return
    ratelimit.hit(pepper, cooldown, OTP_COOLDOWN_S)
    ratelimit.hit(pepper, hourly, 3600)

    now = clock.now()
    # A new code replaces the earlier unused one requested from this same browser.
    db.execute(update(OtpChallenge).where(OtpChallenge.recipient_id == recipient.id,
                                          OtpChallenge.preauth_session_id == session.id,
                                          OtpChallenge.consumed_at.is_(None)).values(consumed_at=now))
    code = f"{secrets.randbelow(10 ** 6):06d}"
    challenge = OtpChallenge(share_id=share.id, recipient_id=recipient.id, preauth_session_id=session.id,
                             code_digest="", expires_at=now + OTP_TTL)
    db.add(challenge)
    db.flush()
    challenge.code_digest = _otp_digest(cfg, challenge, code)
    try:
        send(recipient.email_display, code)
        challenge.delivery_state = "sent"
    except Exception:
        challenge.delivery_state = "failed"
        challenge.consumed_at = now
    audit.record("share.otp_requested", actor_type="anonymous", share_id=share.id, recipient_id=recipient.id,
                 result="ok" if challenge.delivery_state == "sent" else "error",
                 reason_code=None if challenge.delivery_state == "sent" else "delivery_failed",
                 session_ref=session.pseudonym)


def verify_otp(cfg: Config, share: Share, session: Session, code: str) -> Optional[Recipient]:
    """Single use, bound to this share and this browser session, at most five attempts."""
    code = re.sub(r"\s", "", code)
    challenge = db.scalar(
        select(OtpChallenge)
        .where(OtpChallenge.preauth_session_id == session.id, OtpChallenge.share_id == share.id,
               OtpChallenge.consumed_at.is_(None), OtpChallenge.expires_at > clock.now())
        .order_by(OtpChallenge.created_at.desc())
    )
    if challenge is None:
        return None
    counted = db.execute(
        update(OtpChallenge)
        .where(OtpChallenge.id == challenge.id, OtpChallenge.consumed_at.is_(None),
               OtpChallenge.attempts < OTP_MAX_ATTEMPTS)
        .values(attempts=OtpChallenge.attempts + 1)
    )
    if counted.rowcount != 1:
        return None
    if not (code.isdigit() and len(code) == 6) or not constant_eq(_otp_digest(cfg, challenge, code), challenge.code_digest):
        return None
    claimed = db.execute(
        update(OtpChallenge).where(OtpChallenge.id == challenge.id, OtpChallenge.consumed_at.is_(None))
        .values(consumed_at=clock.now())
    )
    if claimed.rowcount != 1:
        return None
    recipient = db.get(Recipient, challenge.recipient_id)
    if recipient is None or recipient.share_id != share.id or not recipient_active(recipient):
        return None
    return recipient


# --- Invitations and first open ------------------------------------------------------------

INVITE_COOLDOWN = timedelta(minutes=10)


def invitable(share: Share, only: Optional[Recipient] = None) -> list[Recipient]:
    """Active recipients with an email address that have not just been invited."""
    now = clock.now()
    rows = [only] if only is not None else list(share.recipients)
    return [r for r in rows if r.email_norm and recipient_active(r)
            and (r.invited_at is None or now - r.invited_at >= INVITE_COOLDOWN or r.invite_state == "failed")]


def mark_invited(recipient_id: str, ok: bool) -> None:
    recipient = db.get(Recipient, recipient_id)
    if recipient is not None:
        recipient.invite_state = "sent" if ok else "failed"
        recipient.invited_at = clock.now()


def note_first_open(share: Share, session: Session) -> bool:
    """Record the first authorized open, once per recipient grant (or once per link for
    anonymous and shared-PIN viewers). True only for the request that was first, even
    when several arrive together."""
    now = clock.now()
    if session.recipient_id:
        result = db.execute(update(Recipient).where(Recipient.id == session.recipient_id,
                                                    Recipient.first_opened_at.is_(None)).values(first_opened_at=now))
    else:
        result = db.execute(update(Share).where(Share.id == share.id, Share.first_opened_at.is_(None))
                            .values(first_opened_at=now))
    return result.rowcount == 1


def viewer_identity(session: Session) -> tuple[str, str]:
    """(label, kind): kind is verified, unverified or anonymous. Only an email confirmed
    by a code is ever called verified."""
    recipient = session.recipient
    if recipient is not None and recipient.email_norm and session.auth_method.startswith(("email_otp", "email_account")):
        return recipient.email_display, "verified"
    if recipient is not None:
        return recipient.label, "unverified"
    return session.pseudonym or "", "anonymous"


# --- Viewer sessions ----------------------------------------------------------------------

def start_viewer_session(share: Share, stage: str, method: str, recipient: Optional[Recipient] = None) -> str:
    token = new_token()
    now = clock.now()
    expires = now + VIEWER_ABSOLUTE
    for limit in (share.expires_at, recipient.expires_at if recipient else None):
        if limit is not None and limit < expires:
            expires = limit
    db.add(Session(
        token_hash=hash_token(token), kind="viewer", share_id=share.id,
        recipient_id=recipient.id if recipient else None,
        share_generation=share.generation,
        recipient_generation=recipient.generation if recipient else None,
        auth_stage=stage, auth_method=method, pseudonym=secrets.token_hex(4), expires_at=expires,
    ))
    db.flush()
    return token


def viewer_session_ok(session: Optional[Session], share: Share) -> bool:
    """A viewer session works for exactly one share, one credential generation, one grant."""
    if session is None or session.kind != "viewer" or session.share_id != share.id:
        return False
    if session.revoked_at is not None or session.expires_at <= clock.now():
        return False
    if session.share_generation != share.generation:
        return False
    if session.recipient_id:
        recipient = session.recipient
        if recipient is None or recipient.share_id != share.id or not recipient_active(recipient):
            return False
        if recipient.generation != session.recipient_generation:
            return False
    return True


def load_viewer_session(token: str, share: Share) -> Optional[Session]:
    if not token:
        return None
    session = db.scalar(select(Session).where(Session.token_hash == hash_token(token)))
    return session if viewer_session_ok(session, share) else None
