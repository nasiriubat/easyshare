"""Folders organise files. Being in a folder grants nothing by itself; only an explicit
folder link does."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select

from ..config import Config
from ..db import db
from ..models import Artifact, Folder, User
from . import PermissionDenied, ValidationError, audit, shares


def can_access(user: User, folder: Folder) -> bool:
    return user.role in ("owner", "admin") or folder.owner_id == user.id


def get_for(user: User, folder_id: str) -> Optional[Folder]:
    folder = db.get(Folder, folder_id)
    if folder is None or not can_access(user, folder):
        return None
    return folder


def list_for(user: User) -> list[Folder]:
    """A user's own folders. Admins reach other people's folders through their files."""
    return list(db.scalars(select(Folder).where(Folder.owner_id == user.id).order_by(Folder.name_norm)))


def files_in(folder: Folder) -> list[Artifact]:
    return list(db.scalars(select(Artifact).where(Artifact.folder_id == folder.id, Artifact.trashed_at.is_(None))
                           .order_by(Artifact.name)))


MAX_DEPTH = 5


def depth(folder: Folder) -> int:
    """1 for a top-level folder. Walks up at most MAX_DEPTH + 1 steps, so a cycle cannot loop."""
    level, current = 1, folder
    while current.parent_id and level <= MAX_DEPTH:
        current = db.get(Folder, current.parent_id)
        level += 1
    return level


def _clean_name(owner_id: str, parent_id: Optional[str], name: str, ignore_id: Optional[str] = None) -> tuple[str, str]:
    name = " ".join(name.split())
    if not name or len(name) > 120:
        raise ValidationError("folders.error.name")
    norm = name.casefold()
    stmt = select(Folder.id).where(Folder.owner_id == owner_id, Folder.name_norm == norm)
    stmt = stmt.where(Folder.parent_id == parent_id) if parent_id else stmt.where(Folder.parent_id.is_(None))
    clash = db.scalar(stmt)
    if clash and clash != ignore_id:
        raise ValidationError("folders.error.exists")
    return name, norm


def create(actor: User, name: str, parent: Optional[Folder] = None) -> Folder:
    """Create a folder for the actor, optionally inside one of their own folders."""
    if parent is not None:
        if parent.owner_id != actor.id:
            raise PermissionDenied()
        if depth(parent) >= MAX_DEPTH:
            raise ValidationError("folders.error.too_deep", limit=MAX_DEPTH)
    name, norm = _clean_name(actor.id, parent.id if parent else None, name)
    folder = Folder(owner_id=actor.id, parent_id=parent.id if parent else None, name=name, name_norm=norm)
    db.add(folder)
    db.flush()
    audit.record("folder.created", actor_user_id=actor.id, metadata={"folder": folder.id})
    return folder


def rename(actor: User, folder: Folder, name: str) -> None:
    if not can_access(actor, folder):
        raise PermissionDenied()
    folder.name, folder.name_norm = _clean_name(folder.owner_id, folder.parent_id, name, ignore_id=folder.id)
    audit.record("folder.renamed", actor_user_id=actor.id, metadata={"folder": folder.id})


def children(folder: Folder) -> list[Folder]:
    return list(db.scalars(select(Folder).where(Folder.parent_id == folder.id).order_by(Folder.name_norm)))


def tree_for(user: User) -> list[tuple[Folder, int]]:
    """The user's folders in display order with their nesting level (0 = top)."""
    rows = list_for(user)
    by_parent: dict[Optional[str], list[Folder]] = {}
    for row in rows:
        by_parent.setdefault(row.parent_id, []).append(row)
    out: list[tuple[Folder, int]] = []

    def walk(parent_id: Optional[str], level: int) -> None:
        if level >= MAX_DEPTH:
            return
        for row in by_parent.get(parent_id, []):
            out.append((row, level))
            walk(row.id, level + 1)

    walk(None, 0)
    return out


def path_of(folder: Folder) -> list[Folder]:
    trail, current = [folder], folder
    while current.parent_id and len(trail) <= MAX_DEPTH:
        current = db.get(Folder, current.parent_id)
        trail.append(current)
    return list(reversed(trail))


def move(actor: User, cfg: Config, artifact: Artifact, folder: Optional[Folder], confirm_public: bool = False) -> None:
    """Move a file. Moving into a publicly shared folder exposes it, so that needs an
    explicit confirmation; restricted files stay hidden from public folder links."""
    if actor.role not in ("owner", "admin") and artifact.owner_id != actor.id:
        raise PermissionDenied()
    if folder is not None:
        if folder.owner_id != artifact.owner_id:
            raise ValidationError("folders.error.other_owner")
        public = shares.public_folder_links(folder.id, cfg)
        if public and artifact.current_version_id and not artifact.restricted_public and not confirm_public:
            raise ValidationError("folders.error.public_confirm", links=", ".join(s.label for s in public))
    artifact.folder_id = folder.id if folder else None
    audit.record("artifact.moved", actor_user_id=actor.id, artifact_id=artifact.id,
                 metadata={"folder": folder.id if folder else None})


def delete(actor: User, cfg: Config, folder: Folder) -> None:
    """Delete an empty folder. Its links must be revoked first; nothing is deleted implicitly."""
    from ..models import Share

    if not can_access(actor, folder):
        raise PermissionDenied()
    if db.scalar(select(Artifact.id).where(Artifact.folder_id == folder.id)) or children(folder):
        raise ValidationError("folders.error.not_empty")
    links = shares.for_folder(folder.id)
    if any(link.revoked_at is None for link in links):
        raise ValidationError("folders.error.has_links")
    for link in links:
        db.delete(link)
    db.flush()
    audit.record("folder.deleted", actor_user_id=actor.id, metadata={"folder": folder.id})
    db.delete(folder)
