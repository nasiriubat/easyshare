"""Who may manage a link, what state it is in and what it serves.

The viewer, the content gateway, leases and exposure checks all ask these questions."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from sqlalchemy import select, update

from ... import clock
from ...config import Config
from ...db import db
from ...models import ActivityEvent, Artifact, Folder, Share, User, Version
from .. import PermissionDenied, ValidationError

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


def _require(actor: User, share: Share) -> None:
    if not can_manage(actor, share):
        raise PermissionDenied()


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
    from .. import settings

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


def unrestrict_public_impact(artifact: Artifact, cfg: Config) -> list[Share]:
    """Public folder links that would start listing this file if "never public" is lifted."""
    if not (artifact.restricted_public and artifact.folder_id and artifact.current_version_id):
        return []
    return public_folder_links(artifact.folder_id, cfg)


# --- Open and upload counters ----------------------------------------------------

UPLOADS_PER_LINK = 500
GIB = 1024 ** 3
UPLOAD_BYTES_PER_LINK = 1 * GIB    # stored bytes (unpacked websites counted unpacked) one link may take in
UPLOAD_BYTES_PER_OWNER = 5 * GIB   # received files their owner has not published yet, over all links


def _stored(cfg: Optional[Config], versions) -> int:
    from .. import uploads

    return sum(uploads.stored_size(cfg, version) for version in versions)


def _received(*where) -> list[Version]:
    """Versions that came in through a link ("share.upload" events), filtered further by `where`."""
    return list(db.scalars(
        select(Version).join(ActivityEvent, ActivityEvent.version_id == Version.id)
        .join(Artifact, Artifact.id == Version.artifact_id)
        .where(ActivityEvent.event_type == "share.upload", ActivityEvent.result == "ok", *where).distinct()))


def received_bytes(share: Share, cfg: Optional[Config] = None) -> int:
    """Bytes stored for everything sent in through this link, kept or not."""
    return _stored(cfg, _received(ActivityEvent.share_id == share.id))


def pending_received_bytes(owner_id: str, cfg: Optional[Config] = None) -> int:
    """Bytes stored for files sent to this person through any link that they have not
    published (kept) yet, including those in the trash: they still take disk space."""
    return _stored(cfg, _received(Artifact.owner_id == owner_id, Artifact.current_version_id.is_(None)))


def upload_refusal(share: Share, cfg: Optional[Config] = None, adding: int = 0) -> Optional[str]:
    """Why another file of `adding` bytes may not come in through this link, as an error
    key, or None. Checked before each file, so a link goes over by at most one file."""
    if received_bytes(share, cfg) + adding > UPLOAD_BYTES_PER_LINK:
        return "upload.error.link_quota"
    if pending_received_bytes(target_owner_id(share), cfg) + adding > UPLOAD_BYTES_PER_OWNER:
        return "upload.error.owner_quota"
    return None


def check_upload_room(share: Share, cfg: Optional[Config] = None, adding: int = 0) -> None:
    """Raise ValidationError when the link's (or its owner's) byte budget for received files
    is spent. Pass the stored size of a file already checked to make the limit exact."""
    key = upload_refusal(share, cfg, adding)
    if key is not None:
        limit = UPLOAD_BYTES_PER_LINK if key == "upload.error.link_quota" else UPLOAD_BYTES_PER_OWNER
        raise ValidationError(key, limit=limit // GIB)


def claim_upload(share: Share, cfg: Optional[Config] = None) -> bool:
    """Count one file sent through a link. False once the link has taken all it may: the
    number of files, or the bytes allowed for the link or for its owner's unsorted files."""
    if upload_refusal(share, cfg) is not None:
        return False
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


def watermark_on(share: Share) -> bool:
    import json

    try:
        return bool(share.watermark_json and json.loads(share.watermark_json).get("enabled"))
    except ValueError:
        return False
