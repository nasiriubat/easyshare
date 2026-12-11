"""Database models. Timestamps are naive UTC. IDs are random opaque strings."""
from __future__ import annotations

import secrets
from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from . import clock
from .db import Base

# A guest can only open what was shared with their address; the other roles can upload and share.
ROLES = ("owner", "admin", "publisher", "guest")
USER_STATUSES = ("pending", "active", "suspended")


def new_id() -> str:
    return secrets.token_hex(16)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(default=clock.now)
    updated_at: Mapped[datetime] = mapped_column(default=clock.now, onupdate=clock.now)


class User(Timestamps, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(_in("role", ROLES), name="ck_users_role"),
        CheckConstraint(_in("status", USER_STATUSES), name="ck_users_status"),
        # Exactly one owner account can exist.
        Index("uq_users_single_owner", "role", unique=True, sqlite_where=text("role = 'owner'")),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email_norm: Mapped[str] = mapped_column(String(320), unique=True)
    email_display: Mapped[str] = mapped_column(String(320))
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[Optional[str]] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    locale: Mapped[Optional[str]] = mapped_column(String(35))
    theme: Mapped[str] = mapped_column(String(8), default="system")
    totp_secret_enc: Mapped[Optional[str]] = mapped_column(Text)
    totp_pending_enc: Mapped[Optional[str]] = mapped_column(Text)
    totp_last_step: Mapped[Optional[int]] = mapped_column(Integer)
    last_login_at: Mapped[Optional[datetime]] = mapped_column()
    # off | daily | weekly: one summary email about the account's links instead of one email per event.
    digest: Mapped[str] = mapped_column(String(8), default="off", server_default="off")
    digest_sent_at: Mapped[Optional[datetime]] = mapped_column()
    # IANA zone name such as "Europe/Helsinki"; empty means the installation's zone (Settings).
    timezone: Mapped[Optional[str]] = mapped_column(String(64))

    @property
    def totp_enabled(self) -> bool:
        return self.totp_secret_enc is not None


class RecoveryCode(Base):
    __tablename__ = "recovery_codes"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    used_at: Mapped[Optional[datetime]] = mapped_column()


class AccountToken(Base):
    __tablename__ = "account_tokens"
    __table_args__ = (CheckConstraint("purpose IN ('setup', 'reset')", name="ck_account_tokens_purpose"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column()
    used_at: Mapped[Optional[datetime]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=clock.now)

    user: Mapped[User] = relationship()


class LoginLink(Base):
    """A one-time sign-in link sent by email. Bound to an address, not to an account, so a
    person who was only ever a recipient can use it; the account is created when it is used."""

    __tablename__ = "login_links"
    __table_args__ = (Index("ix_login_links_email", "email_norm"), Index("ix_login_links_expires", "expires_at"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email_norm: Mapped[str] = mapped_column(String(320))
    email_display: Mapped[str] = mapped_column(String(320))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column()
    used_at: Mapped[Optional[datetime]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=clock.now)


class KnownDevice(Base):
    """A browser an account has signed in from, remembered by the digest of a cookie.
    A sign-in from a browser that is not here is reported to the account by email."""

    __tablename__ = "known_devices"
    __table_args__ = (Index("uq_known_devices", "user_id", "device_hash", unique=True),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    device_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(default=clock.now)
    last_seen_at: Mapped[datetime] = mapped_column(default=clock.now)


class Session(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("kind IN ('admin', 'viewer')", name="ck_sessions_kind"),
        CheckConstraint("auth_stage IN ('totp_pending', 'preauth', 'pin_pending', 'full')", name="ck_sessions_stage"),
        Index("ix_sessions_share", "share_id"),
        Index("ix_sessions_user", "user_id"),
        Index("ix_sessions_expires", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(16), default="admin")
    user_id: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    auth_method: Mapped[str] = mapped_column(String(32), default="password")
    auth_stage: Mapped[str] = mapped_column(String(16), default="full")
    auth_at: Mapped[datetime] = mapped_column(default=clock.now)
    last_seen_at: Mapped[datetime] = mapped_column(default=clock.now)
    expires_at: Mapped[datetime] = mapped_column()
    revoked_at: Mapped[Optional[datetime]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=clock.now)
    # Shown to the account's owner in their list of sessions, so they can recognise each one.
    user_agent: Mapped[Optional[str]] = mapped_column(String(300))
    ip: Mapped[Optional[str]] = mapped_column(String(64))
    # Viewer sessions are scoped to exactly one share (and one recipient grant, if any).
    share_id: Mapped[Optional[str]] = mapped_column(ForeignKey("shares.id", ondelete="CASCADE"))
    recipient_id: Mapped[Optional[str]] = mapped_column(ForeignKey("recipients.id", ondelete="CASCADE"))
    share_generation: Mapped[Optional[int]] = mapped_column(Integer)
    recipient_generation: Mapped[Optional[int]] = mapped_column(Integer)
    pseudonym: Mapped[Optional[str]] = mapped_column(String(16))

    user: Mapped[Optional[User]] = relationship()
    recipient: Mapped[Optional["Recipient"]] = relationship()


class ActivityEvent(Base):
    """Append-only audit record. References are plain IDs so history survives deletion."""

    __tablename__ = "activity_events"
    __table_args__ = (
        Index("ix_events_time", "occurred_at"),
        Index("ix_events_artifact", "artifact_id", "occurred_at"),
        Index("ix_events_share", "share_id", "occurred_at"),
        Index("ix_events_actor", "actor_user_id", "occurred_at"),
        Index("ix_events_type", "event_type", "occurred_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    occurred_at: Mapped[datetime] = mapped_column(default=clock.now)
    actor_type: Mapped[str] = mapped_column(String(16))
    actor_user_id: Mapped[Optional[str]] = mapped_column(String(32))
    recipient_id: Mapped[Optional[str]] = mapped_column(String(32))
    artifact_id: Mapped[Optional[str]] = mapped_column(String(32))
    version_id: Mapped[Optional[str]] = mapped_column(String(32))
    share_id: Mapped[Optional[str]] = mapped_column(String(32))
    session_ref: Mapped[Optional[str]] = mapped_column(String(16))
    event_type: Mapped[str] = mapped_column(String(64))
    result: Mapped[str] = mapped_column(String(16), default="ok")
    reason_code: Mapped[Optional[str]] = mapped_column(String(64))
    request_id: Mapped[Optional[str]] = mapped_column(String(32))
    metadata_json: Mapped[Optional[str]] = mapped_column(Text)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[Optional[str]] = mapped_column(String(32))
    updated_at: Mapped[datetime] = mapped_column(default=clock.now, onupdate=clock.now)


class RateLimit(Base):
    __tablename__ = "rate_limits"
    __table_args__ = (Index("ix_rate_limits_expires", "expires_at"),)

    bucket_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_start: Mapped[int] = mapped_column(Integer, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column()


# "text" is CSV, plain text and Markdown (shown as escaped text); "office" is Excel and PowerPoint (download only).
ARTIFACT_KINDS = ("html", "site", "pdf", "docx", "image", "text", "office", "video")


class Folder(Timestamps, Base):
    __tablename__ = "folders"
    __table_args__ = (Index("ix_folders_owner_parent", "owner_id", "parent_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    parent_id: Mapped[Optional[str]] = mapped_column(ForeignKey("folders.id", ondelete="RESTRICT"))
    name: Mapped[str] = mapped_column(String(120))
    name_norm: Mapped[str] = mapped_column(String(120))


class Artifact(Timestamps, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        CheckConstraint(_in("kind", ARTIFACT_KINDS), name="ck_artifacts_kind"),
        Index("ix_artifacts_owner", "owner_id", "trashed_at"),
        Index("ix_artifacts_folder", "folder_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    folder_id: Mapped[Optional[str]] = mapped_column(ForeignKey("folders.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(16))
    # Points at the published version served by "latest" links. Checked in the service layer.
    current_version_id: Mapped[Optional[str]] = mapped_column(String(32))
    restricted_public: Mapped[bool] = mapped_column(default=False)
    suspended_at: Mapped[Optional[datetime]] = mapped_column()
    trashed_at: Mapped[Optional[datetime]] = mapped_column()
    purge_after: Mapped[Optional[datetime]] = mapped_column()

    owner: Mapped[User] = relationship()
    versions: Mapped[list["Version"]] = relationship(back_populates="artifact", order_by="Version.number.desc()")
    tags: Mapped[list["Tag"]] = relationship(secondary="artifact_tags", order_by="Tag.name_norm")


class Version(Base):
    """One immutable upload. Bytes live in private storage under storage_key."""

    __tablename__ = "versions"
    __table_args__ = (
        CheckConstraint("state IN ('draft', 'published')", name="ck_versions_state"),
        CheckConstraint("preview_state IN ('pending', 'ready', 'failed', 'unsupported')", name="ck_versions_preview"),
        Index("uq_versions_artifact_number", "artifact_id", "number", unique=True),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.id", ondelete="RESTRICT"))
    number: Mapped[int] = mapped_column(Integer)
    uploader_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    original_name: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(32), unique=True)
    entry_path: Mapped[Optional[str]] = mapped_column(String(500))
    state: Mapped[str] = mapped_column(String(16), default="draft")
    preview_state: Mapped[str] = mapped_column(String(16), default="ready")
    warnings_json: Mapped[Optional[str]] = mapped_column(Text)
    published_at: Mapped[Optional[datetime]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=clock.now)

    artifact: Mapped[Artifact] = relationship(back_populates="versions")
    uploader: Mapped[User] = relationship()


class ContentLease(Base):
    """Short-lived bearer capability for the content origin. Only the digest is stored."""

    __tablename__ = "content_leases"
    __table_args__ = (
        CheckConstraint("purpose IN ('admin_preview', 'view')", name="ck_leases_purpose"),
        Index("ix_leases_expires", "expires_at"),
        Index("ix_leases_session", "session_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    share_id: Mapped[Optional[str]] = mapped_column(String(32))
    artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.id", ondelete="CASCADE"))
    version_id: Mapped[str] = mapped_column(ForeignKey("versions.id", ondelete="CASCADE"))
    purpose: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime] = mapped_column()
    revoked_at: Mapped[Optional[datetime]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=clock.now)

    session: Mapped[Session] = relationship()
    artifact: Mapped[Artifact] = relationship()
    version: Mapped[Version] = relationship()


SHARE_MODES = ("public", "pin", "email", "email_pin")
VIEWING_MODES = ("preview", "preview_download", "download")


class Share(Timestamps, Base):
    """One link to a file or to a folder. A file or folder can have many."""

    __tablename__ = "shares"
    __table_args__ = (
        CheckConstraint(_in("mode", SHARE_MODES), name="ck_shares_mode"),
        CheckConstraint(_in("viewing_mode", VIEWING_MODES), name="ck_shares_viewing"),
        CheckConstraint("version_policy IN ('fixed', 'latest')", name="ck_shares_version_policy"),
        CheckConstraint("pin_strategy IS NULL OR pin_strategy IN ('shared', 'individual')", name="ck_shares_pin_strategy"),
        CheckConstraint("(artifact_id IS NULL) <> (folder_id IS NULL)", name="ck_shares_one_target"),
        CheckConstraint("folder_id IS NULL OR version_policy = 'latest'", name="ck_shares_folder_latest"),
        CheckConstraint("(mode IN ('pin', 'email_pin')) = (pin_strategy IS NOT NULL)", name="ck_shares_pin_mode"),
        CheckConstraint("(version_policy = 'fixed') = (fixed_version_id IS NOT NULL)", name="ck_shares_fixed"),
        CheckConstraint("created_via IN ('app', 'api', 'mcp')", name="ck_shares_created_via"),
        Index("ix_shares_artifact", "artifact_id"),
        Index("ix_shares_folder", "folder_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    artifact_id: Mapped[Optional[str]] = mapped_column(ForeignKey("artifacts.id", ondelete="RESTRICT"))
    folder_id: Mapped[Optional[str]] = mapped_column(ForeignKey("folders.id", ondelete="RESTRICT"))
    creator_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    label: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    custom_slug: Mapped[bool] = mapped_column(default=False)
    mode: Mapped[str] = mapped_column(String(16))
    pin_strategy: Mapped[Optional[str]] = mapped_column(String(16))
    shared_pin_hash: Mapped[Optional[str]] = mapped_column(String(255))
    version_policy: Mapped[str] = mapped_column(String(8), default="fixed")
    fixed_version_id: Mapped[Optional[str]] = mapped_column(ForeignKey("versions.id", ondelete="RESTRICT"))
    viewing_mode: Mapped[str] = mapped_column(String(24), default="preview")
    watermark_json: Mapped[Optional[str]] = mapped_column(Text)
    focus_allowed: Mapped[bool] = mapped_column(default=True)
    fullscreen_allowed: Mapped[bool] = mapped_column(default=True)
    direct_focus: Mapped[bool] = mapped_column(default=False)
    starts_at: Mapped[Optional[datetime]] = mapped_column()
    expires_at: Mapped[Optional[datetime]] = mapped_column()
    revoked_at: Mapped[Optional[datetime]] = mapped_column()
    suspended_at: Mapped[Optional[datetime]] = mapped_column()
    # Bumped whenever credentials or the URL change; older viewer sessions stop working.
    generation: Mapped[int] = mapped_column(Integer, default=1)
    notify_first: Mapped[bool] = mapped_column(default=False)
    # A folder link lists the folder's own files; with this it also lists everything in its subfolders.
    # Chosen when the link is made and never changed, so a sent link cannot quietly start showing more.
    include_subfolders: Mapped[bool] = mapped_column(default=False, server_default="0")
    # Optional cap on how many times people get through the link's check; opens_used counts them.
    max_opens: Mapped[Optional[int]] = mapped_column(Integer)
    opens_used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Folder links only: people who get through the link may send files into the folder. What they
    # send arrives as unpublished drafts, so no other recipient of the link ever sees it.
    allow_upload: Mapped[bool] = mapped_column(default=False, server_default="0")
    uploads_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # When the "this link ends soon" email went out, so it goes out once.
    reminded_at: Mapped[Optional[datetime]] = mapped_column()
    # Where the link was made: in the web app, by a REST API call, or by an agent through MCP.
    created_via: Mapped[str] = mapped_column(String(8), default="app", server_default="app")
    public_confirmed_at: Mapped[Optional[datetime]] = mapped_column()
    first_opened_at: Mapped[Optional[datetime]] = mapped_column()
    # The PIN and email pages say what is being opened and who shared it. Off, they say only
    # "Protected content", as before.
    show_identity: Mapped[bool] = mapped_column(default=True, server_default="1")
    # When the owner was last told about many refused attempts on this link (at most hourly).
    attempts_alerted_at: Mapped[Optional[datetime]] = mapped_column()

    artifact: Mapped[Optional[Artifact]] = relationship()
    folder: Mapped[Optional[Folder]] = relationship()
    creator: Mapped[User] = relationship()
    fixed_version: Mapped[Optional[Version]] = relationship()
    recipients: Mapped[list["Recipient"]] = relationship(back_populates="share", order_by="Recipient.created_at",
                                                         cascade="all, delete-orphan", passive_deletes=True)


class Recipient(Base):
    """A named grant on a share: an email address, a personal PIN, or both."""

    __tablename__ = "recipients"
    __table_args__ = (
        Index("uq_recipients_share_email", "share_id", "email_norm", unique=True,
              sqlite_where=text("email_norm IS NOT NULL")),
        Index("uq_recipients_share_pin", "share_id", "pin_lookup_digest", unique=True,
              sqlite_where=text("pin_lookup_digest IS NOT NULL")),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    share_id: Mapped[str] = mapped_column(ForeignKey("shares.id", ondelete="CASCADE"))
    email_norm: Mapped[Optional[str]] = mapped_column(String(320))
    email_display: Mapped[Optional[str]] = mapped_column(String(320))
    label: Mapped[str] = mapped_column(String(320))
    pin_hash: Mapped[Optional[str]] = mapped_column(String(255))
    pin_lookup_digest: Mapped[Optional[str]] = mapped_column(String(64))
    expires_at: Mapped[Optional[datetime]] = mapped_column()
    revoked_at: Mapped[Optional[datetime]] = mapped_column()
    generation: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(default=clock.now)
    invited_at: Mapped[Optional[datetime]] = mapped_column()
    invite_state: Mapped[Optional[str]] = mapped_column(String(16))  # queued | sent | failed
    first_opened_at: Mapped[Optional[datetime]] = mapped_column()

    share: Mapped[Share] = relationship(back_populates="recipients")


class OtpChallenge(Base):
    """One emailed code, bound to a share, a recipient and the browser session that asked."""

    __tablename__ = "otp_challenges"
    __table_args__ = (Index("ix_otp_session", "preauth_session_id"), Index("ix_otp_expires", "expires_at"))

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    share_id: Mapped[str] = mapped_column(ForeignKey("shares.id", ondelete="CASCADE"))
    recipient_id: Mapped[str] = mapped_column(ForeignKey("recipients.id", ondelete="CASCADE"))
    preauth_session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    code_digest: Mapped[str] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column()
    consumed_at: Mapped[Optional[datetime]] = mapped_column()
    delivery_state: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(default=clock.now)


API_SCOPES = ("files:read", "files:write", "files:delete", "versions:publish", "shares:read", "shares:write",
              "shares:public", "activity:read", "users:manage")


class ApiToken(Base):
    """Personal API token. Only a digest is stored; the prefix helps the owner recognise it."""

    __tablename__ = "api_tokens"
    __table_args__ = (Index("ix_api_tokens_user", "user_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_prefix: Mapped[str] = mapped_column(String(12))
    scopes_json: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[Optional[datetime]] = mapped_column()
    revoked_at: Mapped[Optional[datetime]] = mapped_column()
    last_used_at: Mapped[Optional[datetime]] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(default=clock.now)

    user: Mapped[User] = relationship()


class Tag(Base):
    """A label a user puts on their own files. Names are unique per owner, ignoring case."""

    __tablename__ = "tags"
    __table_args__ = (Index("uq_tags_owner_name", "owner_id", "name_norm", unique=True),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(40))
    name_norm: Mapped[str] = mapped_column(String(40))


class ArtifactTag(Base):
    __tablename__ = "artifact_tags"

    artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[str] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)


class Favorite(Base):
    __tablename__ = "favorites"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    artifact_id: Mapped[str] = mapped_column(ForeignKey("artifacts.id", ondelete="CASCADE"), primary_key=True)


class SharingPreset(Timestamps, Base):
    """Saved link settings to start from. Never holds recipients, PINs or addresses."""

    __tablename__ = "sharing_presets"
    __table_args__ = (Index("uq_presets_owner_name", "owner_id", "name_norm", unique=True),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(80))
    name_norm: Mapped[str] = mapped_column(String(80))
    config_json: Mapped[str] = mapped_column(Text)


class IdempotencyKey(Base):
    """Remembers the outcome of an API call so a retry with the same key does not repeat it."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (Index("ix_idempotency_expires", "expires_at"),)

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    operation: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_digest: Mapped[str] = mapped_column(String(64))
    response_status: Mapped[int] = mapped_column(Integer)
    response_json: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column()


class ErrorLog(Base):
    """Things that went wrong on the server, for the administrator to look at and clear.
    Holds a short summary and where it happened; never request bodies, addresses or secrets."""

    __tablename__ = "error_log"
    __table_args__ = (Index("ix_error_log_time", "occurred_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    occurred_at: Mapped[datetime] = mapped_column(default=clock.now)
    source: Mapped[str] = mapped_column(String(16))
    summary: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str] = mapped_column(Text, default="")
    endpoint: Mapped[Optional[str]] = mapped_column(String(80))
    request_id: Mapped[Optional[str]] = mapped_column(String(32))
    # Where and for whom it went wrong: plain IDs, so the entry outlives the file, link or account.
    method: Mapped[Optional[str]] = mapped_column(String(8))
    user_id: Mapped[Optional[str]] = mapped_column(String(32))
    artifact_id: Mapped[Optional[str]] = mapped_column(String(32))
    share_id: Mapped[Optional[str]] = mapped_column(String(32))
