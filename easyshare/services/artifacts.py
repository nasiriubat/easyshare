"""Files and their immutable versions. Access rules live here, not in routes."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func, select

from .. import clock
from ..db import db
from ..models import Artifact, User, Version
from . import PermissionDenied, ValidationError, audit
from .uploads import Ingested


def can_access(user: User, artifact: Artifact) -> bool:
    """Owner and admins manage every file; publishers only their own."""
    return user.role in ("owner", "admin") or artifact.owner_id == user.id


def get_for(user: User, artifact_id: str) -> Optional[Artifact]:
    """Return the file if the user may see it. Callers answer 404 either way."""
    artifact = db.get(Artifact, artifact_id)
    if artifact is None or not can_access(user, artifact):
        return None
    return artifact


def list_for(user: User, query: str = "", tag: str = "", favorites: bool = False, sort: str = "updated") -> list[Artifact]:
    from ..models import ArtifactTag, Favorite, Tag

    stmt = select(Artifact).where(Artifact.trashed_at.is_(None))
    if user.role not in ("owner", "admin"):
        stmt = stmt.where(Artifact.owner_id == user.id)
    if query:
        like = f"%{query.lower()}%"
        tagged = select(ArtifactTag.artifact_id).join(Tag, Tag.id == ArtifactTag.tag_id).where(Tag.name_norm.like(like))
        stmt = stmt.where(func.lower(Artifact.name).like(like) | func.lower(Artifact.description).like(like)
                          | Artifact.id.in_(tagged))
    if tag:
        stmt = stmt.where(Artifact.id.in_(
            select(ArtifactTag.artifact_id).join(Tag, Tag.id == ArtifactTag.tag_id).where(Tag.name_norm == tag.casefold())))
    if favorites:
        stmt = stmt.where(Artifact.id.in_(select(Favorite.artifact_id).where(Favorite.user_id == user.id)))
    stmt = stmt.order_by(func.lower(Artifact.name) if sort == "name" else Artifact.updated_at.desc())
    return list(db.scalars(stmt))


MAX_TAGS = 10


def set_tags(actor: User, artifact: Artifact, names: list[str]) -> None:
    """Replace a file's tags. Tags belong to the file's owner and are unique ignoring case."""
    from ..models import Tag

    if not can_access(actor, artifact):
        raise PermissionDenied()
    cleaned: dict[str, str] = {}
    for raw in names:
        name = " ".join(str(raw).split())
        if not name:
            continue
        if len(name) > 40:
            raise ValidationError("tags.error.long")
        cleaned.setdefault(name.casefold(), name)
    if len(cleaned) > MAX_TAGS:
        raise ValidationError("tags.error.many", limit=MAX_TAGS)
    tags = []
    for norm, name in cleaned.items():
        tag = db.scalar(select(Tag).where(Tag.owner_id == artifact.owner_id, Tag.name_norm == norm))
        if tag is None:
            tag = Tag(owner_id=artifact.owner_id, name=name, name_norm=norm)
            db.add(tag)
        tags.append(tag)
    artifact.tags = tags
    db.flush()
    # Tags no file uses any more are removed.
    from ..models import ArtifactTag

    db.execute(Tag.__table__.delete().where(Tag.owner_id == artifact.owner_id,
                                           Tag.id.not_in(select(ArtifactTag.tag_id))))
    audit.record("artifact.tagged", actor_user_id=actor.id, artifact_id=artifact.id)


def tags_for(user: User) -> list:
    from ..models import Tag

    stmt = select(Tag).order_by(Tag.name_norm)
    if user.role not in ("owner", "admin"):
        stmt = stmt.where(Tag.owner_id == user.id)
    seen, out = set(), []
    for tag in db.scalars(stmt):
        if tag.name_norm not in seen:
            seen.add(tag.name_norm)
            out.append(tag)
    return out


def favorite_ids(user: User) -> set[str]:
    from ..models import Favorite

    return set(db.scalars(select(Favorite.artifact_id).where(Favorite.user_id == user.id)))


def toggle_favorite(user: User, artifact: Artifact) -> bool:
    """Favourites are personal: they change nothing about the file or who can see it."""
    from ..models import Favorite

    if not can_access(user, artifact):
        raise PermissionDenied()
    row = db.get(Favorite, (user.id, artifact.id))
    if row is not None:
        db.delete(row)
        return False
    db.add(Favorite(user_id=user.id, artifact_id=artifact.id))
    return True


def _clean_title(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > 200:
        raise ValidationError("files.error.name")
    return name


def create(actor: User, name: str, ingested: Ingested, description: str = "") -> Artifact:
    artifact = Artifact(owner_id=actor.id, name=_clean_title(name), description=description.strip()[:2000],
                        kind=ingested.kind)
    db.add(artifact)
    db.flush()
    version = _new_version(actor, artifact, ingested, number=1)
    audit.record("artifact.created", actor_user_id=actor.id, artifact_id=artifact.id, version_id=version.id,
                 metadata={"kind": artifact.kind})
    return artifact


def copy(actor: User, cfg, artifact: Artifact) -> Artifact:
    """Make a separate file from another one's current version: same folder, owner, tags
    and description, its own history and no links. The copy is live when the source is;
    it holds the same bytes, so a folder link that lists it shows nothing new."""
    from . import uploads

    if not can_access(actor, artifact):
        raise PermissionDenied()
    source = db.get(Version, artifact.current_version_id) if artifact.current_version_id else None
    published = source is not None
    source = source or (artifact.versions[0] if artifact.versions else None)
    if artifact.trashed_at is not None or source is None:
        raise ValidationError("files.error.version")
    suffix = " (copy)"
    key = uploads.copy_version_files(cfg, source.storage_key)
    try:
        twin = Artifact(owner_id=artifact.owner_id, folder_id=artifact.folder_id, name=artifact.name[:200 - len(suffix)] + suffix,
                        description=artifact.description, kind=artifact.kind, restricted_public=artifact.restricted_public)
        twin.tags = list(artifact.tags)
        db.add(twin)
        db.flush()
        version = Version(artifact_id=twin.id, number=1, uploader_id=actor.id, original_name=source.original_name,
                          mime=source.mime, size_bytes=source.size_bytes, sha256=source.sha256, storage_key=key,
                          entry_path=source.entry_path, preview_state=source.preview_state,
                          warnings_json=source.warnings_json)
        db.add(version)
        db.flush()
        audit.record("artifact.copied", actor_user_id=actor.id, artifact_id=twin.id, version_id=version.id,
                     metadata={"from": artifact.id})
        if published:
            publish(actor, twin, version)
    except BaseException:
        uploads.remove_version_files(cfg, key)
        raise
    return twin


def add_version(actor: User, artifact: Artifact, ingested: Ingested, cfg=None, confirm_public: bool = False) -> Version:
    """A replacement goes live at once, as in any file drive: links that follow the latest
    version show it straight away. Older bytes are kept, never overwritten, so a version can
    be put back. If that would show new bytes through a public link, it needs confirm_public."""
    if not can_access(actor, artifact):
        raise PermissionDenied()
    if ingested.kind != artifact.kind:
        raise ValidationError("files.error.kind_changed")
    latest = db.scalar(select(func.max(Version.number)).where(Version.artifact_id == artifact.id)) or 0
    version = _new_version(actor, artifact, ingested, number=latest + 1)
    artifact.updated_at = clock.now()
    audit.record("version.uploaded", actor_user_id=actor.id, artifact_id=artifact.id, version_id=version.id)
    publish(actor, artifact, version, cfg=cfg, confirm_public=confirm_public)
    return version


def _new_version(actor: User, artifact: Artifact, ingested: Ingested, number: int) -> Version:
    version = Version(
        artifact_id=artifact.id,
        number=number,
        uploader_id=actor.id,
        original_name=ingested.original_name,
        mime=ingested.mime,
        size_bytes=ingested.size_bytes,
        sha256=ingested.sha256,
        storage_key=ingested.storage_key,
        entry_path=ingested.entry_path,
        preview_state=ingested.preview_state,
        warnings_json=ingested.warnings_json,
    )
    db.add(version)
    db.flush()
    return version


def get_version(artifact: Artifact, version_id: Optional[str]) -> Optional[Version]:
    """A version of this file only; never one that belongs to another file."""
    if not version_id:
        return artifact.versions[0] if artifact.versions else None
    version = db.get(Version, version_id)
    if version is None or version.artifact_id != artifact.id:
        return None
    return version


def publish(actor: User, artifact: Artifact, version: Version, cfg=None, confirm_public: bool = False) -> None:
    """Make a version the current published one. Also used for rollback.

    If public links follow the latest version (or a public folder link lists the file),
    publishing exposes the new bytes publicly, so it needs an explicit confirmation."""
    if not can_access(actor, artifact):
        raise PermissionDenied()
    if version.artifact_id != artifact.id or artifact.trashed_at is not None:
        raise ValidationError("files.error.version")
    if cfg is not None and not confirm_public:
        from . import shares

        affected = shares.publish_public_impact(artifact, cfg)
        if affected:
            raise ValidationError("files.error.public_confirm", links=", ".join(s.label for s in affected))
    now = clock.now()
    rollback = version.state == "published" and artifact.current_version_id != version.id
    version.state = "published"
    version.published_at = version.published_at or now
    artifact.current_version_id = version.id
    artifact.updated_at = now
    audit.record("version.rolled_back" if rollback else "version.published", actor_user_id=actor.id,
                 artifact_id=artifact.id, version_id=version.id)


# --- Trash ---------------------------------------------------------------------------

TRASH_DAYS = 30


def list_trash(user: User) -> list[Artifact]:
    stmt = select(Artifact).where(Artifact.trashed_at.is_not(None)).order_by(Artifact.trashed_at.desc())
    if user.role not in ("owner", "admin"):
        stmt = stmt.where(Artifact.owner_id == user.id)
    return list(db.scalars(stmt))


def trash(actor: User, artifact: Artifact) -> int:
    """Move to trash. Every link to the file is revoked, so restoring it later never
    brings old links back to life."""
    from datetime import timedelta

    from ..models import Share

    if not can_access(actor, artifact):
        raise PermissionDenied()
    now = clock.now()
    revoked = 0
    for share in db.scalars(select(Share).where(Share.artifact_id == artifact.id, Share.revoked_at.is_(None))):
        share.revoked_at = now
        share.generation += 1
        revoked += 1
    artifact.trashed_at = now
    artifact.purge_after = now + timedelta(days=TRASH_DAYS)
    artifact.folder_id = None  # restored files come back private and outside any shared folder
    audit.record("artifact.trashed", actor_user_id=actor.id, artifact_id=artifact.id, metadata={"links_revoked": revoked})
    return revoked


def restore(actor: User, artifact: Artifact) -> None:
    if not can_access(actor, artifact):
        raise PermissionDenied()
    artifact.trashed_at = None
    artifact.purge_after = None
    audit.record("artifact.restored", actor_user_id=actor.id, artifact_id=artifact.id)


def purge(actor: Optional[User], artifact: Artifact, cfg) -> None:
    """Permanently delete a trashed file: links, versions and stored bytes."""
    from sqlalchemy import delete

    from ..models import ContentLease, Share
    from . import uploads

    if actor is not None and not can_access(actor, artifact):
        raise PermissionDenied()
    if artifact.trashed_at is None:
        raise ValidationError("files.error.not_trashed")
    keys = [v.storage_key for v in artifact.versions]
    db.execute(delete(ContentLease).where(ContentLease.artifact_id == artifact.id))
    for share in db.scalars(select(Share).where(Share.artifact_id == artifact.id)):
        db.delete(share)
    db.flush()
    for version in list(artifact.versions):
        db.delete(version)
    db.flush()
    audit.record("artifact.purged", actor_type="user" if actor else "system",
                 actor_user_id=actor.id if actor else None, artifact_id=artifact.id)
    db.delete(artifact)
    db.flush()
    for key in keys:
        uploads.remove_version_files(cfg, key)


def update_details(actor: User, artifact: Artifact, name: Optional[str] = None, description: Optional[str] = None) -> None:
    if not can_access(actor, artifact):
        raise PermissionDenied()
    if name is not None:
        artifact.name = _clean_title(name)
    if description is not None:
        artifact.description = description.strip()[:2000]
    audit.record("artifact.updated", actor_user_id=actor.id, artifact_id=artifact.id)
