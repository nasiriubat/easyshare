"""REST API, version 1. Bearer tokens only: session cookies are never accepted here.

Every handler calls the same service functions as the web pages, so the API cannot do
anything the signed-in user could not do in the browser, and a token's scopes can only
narrow that further.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Optional

import segno
from flask import Blueprint, Response, current_app, g, jsonify, request
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from .. import clock
from ..db import db
from ..models import ActivityEvent, Artifact, Folder, IdempotencyKey, Recipient, Share, User, Version
from ..openapi import body_schema, from_text, invalid, operations
from ..services import PermissionDenied, ValidationError, artifacts, folders, ratelimit, shares, tokens, uploads, users
from .hooks import cfg

bp = Blueprint("api", __name__, url_prefix="/api/v1")
MAX_HTML_BYTES = 5 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: Optional[dict] = None):
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}


def _error(status: int, code: str, message: str, headers: Optional[dict] = None):
    body = {"error": {"code": code, "message": message, "request_id": g.get("request_id")}}
    return jsonify(body), status, headers or {}


def json_error_for(exc: HTTPException):
    """Used by the application-wide error pages for paths under /api/."""
    codes = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found",
             405: "method_not_allowed", 413: "too_large", 429: "rate_limited"}
    return _error(exc.code or 500, codes.get(exc.code or 500, "error"), exc.name)


@bp.errorhandler(ApiError)
def _api_error(exc: ApiError):
    db.rollback()
    return _error(exc.status, exc.code, exc.message, exc.headers)


@bp.errorhandler(ValidationError)
def _validation(exc: ValidationError):
    db.rollback()
    message = current_app.extensions["translator"].translate("en", exc.key, **exc.params)
    status = 409 if exc.key in ("files.error.public_confirm", "shares.error.public_confirm",
                                 "folders.error.public_confirm") else 422
    return _error(status, exc.key.replace(".error.", "."), message)


@bp.errorhandler(PermissionDenied)
def _denied(_exc):
    db.rollback()
    return _error(403, "forbidden", "Not allowed")


@bp.before_request
def _authenticate():
    # A browser session must never authorize an API call.
    g.user = None
    g.session = None
    g.api_token = None
    header = request.headers.get("Authorization", "")
    token = tokens.authenticate(header[7:].strip()) if header.startswith("Bearer ") else None
    if token is None:
        return _error(401, "unauthorized", "A valid bearer token is required",
                      {"WWW-Authenticate": 'Bearer realm="Easy Share"'})
    pepper = cfg().credential_pepper
    key = f"api:{token.id}"
    if ratelimit.blocked(pepper, key, 300, 60):
        return _error(429, "rate_limited", "Too many requests", {"Retry-After": "60"})
    ratelimit.hit(pepper, key, 60)
    from ..services import settings

    if token.user.role == "guest":
        return _error(403, "forbidden", "This account can only open what is shared with it")
    if settings.get("require_totp") and not token.user.totp_enabled:
        return _error(403, "two_factor_required", "This install requires two-factor sign-in. Set it up in the browser first.")
    g.user, g.api_token, g.scopes = token.user, token, tokens.scopes_of(token)
    g.api_client = "mcp" if request.headers.get("X-EasyShare-Client") == "mcp" else "api"
    db.commit()
    return None


@bp.before_request
def _check_input():
    """Check the request against this call's entry in the OpenAPI document, so the document
    and the behaviour cannot drift apart: the token's scope first, then the query, then the
    body. Query parameters the document does not name are ignored; an empty one counts as
    not given. Uploaded files are left to the handler."""
    if request.url_rule is None:
        return None
    if request.method == "OPTIONS":
        return None
    path = re.sub(r"<(?:[^:>]+:)?([^>]+)>", r"{\1}", request.url_rule.rule)[len(bp.url_prefix):]
    method = "GET" if request.method == "HEAD" else request.method
    operation = operations().get((method, path))
    if operation is None:
        # Fail closed: a call the document does not describe has no scope and no input check.
        raise ApiError(403, "forbidden", "This call is not part of the API")
    for scope in operation["security"][0]["bearer"]:
        need(scope)
    problem = None
    for parameter in operation.get("parameters", []):
        text = request.args.get(parameter["name"], "") if parameter["in"] == "query" else ""
        if text and not problem:
            problem = invalid(parameter["schema"], from_text(parameter["schema"], text), parameter["name"])
    if problem is None and request.mimetype == "multipart/form-data" and body_schema(operation, "multipart/form-data"):
        problem = invalid(body_schema(operation, "multipart/form-data"), request.form.to_dict())
    elif problem is None and body_schema(operation):
        problem = invalid(body_schema(operation), body())
    if problem:
        raise ApiError(422, *problem)
    return None


IDEMPOTENCY_TTL_HOURS = 24


MAX_KEYS_PER_USER = 2000
IN_PROGRESS = 0


def _request_digest() -> str:
    """Fingerprint of what is being asked for. Uploads are hashed from their parsed parts
    (so a retry with a new multipart boundary matches) and streamed, never held in memory."""
    digest = hashlib.sha256(request.method.encode() + b"\x1f" + request.path.encode() + b"\x1f")
    if request.mimetype == "multipart/form-data":
        for name in sorted(request.form):
            digest.update(f"{name}={request.form[name]}\x1f".encode())
        for name in sorted(request.files):
            item = request.files[name]
            digest.update(f"file:{name}:{item.filename}\x1f".encode())
            for chunk in iter(lambda: item.stream.read(1024 * 1024), b""):
                digest.update(chunk)
            item.stream.seek(0)
    else:
        digest.update(request.get_data(cache=True))
    return digest.hexdigest()


def idempotent(operation: str, scope: str):
    """Honour an Idempotency-Key header: the same key with the same request returns the
    first outcome instead of doing the work again; with a different request it is a
    conflict. The key is claimed before the work starts, so two simultaneous retries
    cannot both run. PINs are shown only by the original response, never by a replay."""
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            key = request.headers.get("Idempotency-Key", "").strip()
            if not key:
                return view(*args, **kwargs)
            need(scope)  # a token that may not do this may not read an earlier result either
            if len(key) > 128 or not key.isprintable():
                raise ApiError(400, "bad_idempotency_key", "Idempotency-Key must be at most 128 printable characters")
            digest = _request_digest()
            identity = (g.user.id, operation, key)
            now = clock.now()
            db.execute(delete(IdempotencyKey).where(IdempotencyKey.user_id == g.user.id, IdempotencyKey.expires_at <= now))
            db.commit()
            held = db.scalar(select(func.count()).select_from(IdempotencyKey).where(IdempotencyKey.user_id == g.user.id))
            if held >= MAX_KEYS_PER_USER:
                raise ApiError(429, "too_many_keys", "Too many idempotency keys in use; retry later", {"Retry-After": "3600"})
            # Claim the key. The primary key makes this atomic across workers.
            db.add(IdempotencyKey(user_id=g.user.id, operation=operation, key=key, request_digest=digest,
                                  response_status=IN_PROGRESS, response_json="{}",
                                  expires_at=now + timedelta(hours=IDEMPOTENCY_TTL_HOURS)))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                stored = db.get(IdempotencyKey, identity)
                if stored is None:
                    raise ApiError(409, "idempotency_retry", "Retry the request")
                if stored.request_digest != digest:
                    raise ApiError(409, "idempotency_conflict", "This Idempotency-Key was already used with a different request")
                if stored.response_status == IN_PROGRESS:
                    raise ApiError(409, "idempotency_in_progress", "The first request with this key is still running",
                                   {"Retry-After": "2"})
                response = jsonify(json.loads(stored.response_json))
                response.status_code = stored.response_status
                response.headers["Idempotent-Replay"] = "true"
                return response

            def release() -> None:
                db.rollback()
                db.execute(delete(IdempotencyKey).where(
                    IdempotencyKey.user_id == g.user.id, IdempotencyKey.operation == operation, IdempotencyKey.key == key))
                db.commit()

            try:
                result = current_app.make_response(view(*args, **kwargs))
            except BaseException:
                release()  # a failed attempt does not use the key up
                raise
            payload = result.get_json(silent=True)
            if 200 <= result.status_code < 300 and isinstance(payload, dict):
                if "pins" in payload:
                    payload = {**payload, "pins": {"shared": None, "recipients": []}}
                stored = db.get(IdempotencyKey, identity)
                if stored is not None:
                    stored.response_status, stored.response_json = result.status_code, json.dumps(payload)
                    db.commit()
            else:
                release()
            return result

        return wrapper

    return decorator


def need(scope: str) -> None:
    if scope not in g.scopes:
        raise ApiError(403, "insufficient_scope", f"This token lacks the {scope} scope")


def body() -> dict:
    """The JSON body. Its fields and their types were checked in `_check_input`."""
    data = request.get_json(silent=True)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ApiError(400, "bad_request", "The request body must be a JSON object")
    return data


def iso(value: Optional[datetime]) -> Optional[str]:
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if value else None


def parse_time(value, name: str) -> Optional[datetime]:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(422, "invalid_time", f"{name} must be an ISO 8601 time such as 2027-01-07T08:00:00Z")
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


def page(items: list) -> dict:
    try:
        limit = min(max(int(request.args.get("limit", 25)), 1), 100)
        offset = max(int(request.args.get("offset", 0)), 0)
    except ValueError:
        raise ApiError(400, "bad_request", "limit and offset must be whole numbers")
    return {"items": items[offset:offset + limit], "total": len(items), "limit": limit, "offset": offset}


# --- Representations -----------------------------------------------------------------

def file_json(a: Artifact) -> dict:
    exposure = shares.exposure(a, cfg())
    return {
        "id": a.id, "name": a.name, "description": a.description, "kind": a.kind, "owner_id": a.owner_id,
        "folder_id": a.folder_id, "published": bool(a.current_version_id), "current_version_id": a.current_version_id,
        "exposure": exposure.level, "scheduled_public": exposure.scheduled_public,
        "tags": [t.name for t in sorted(a.tags, key=lambda t: t.name_norm)],
        "restricted_public": a.restricted_public, "suspended": a.suspended_at is not None,
        "trashed": a.trashed_at is not None, "created_at": iso(a.created_at), "updated_at": iso(a.updated_at),
    }


def version_json(v: Version) -> dict:
    import json

    return {
        "id": v.id, "number": v.number, "state": v.state, "current": v.artifact.current_version_id == v.id,
        "original_name": v.original_name, "size_bytes": v.size_bytes, "sha256": v.sha256,
        "compatibility_notes": json.loads(v.warnings_json) if v.warnings_json else [],
        "published_at": iso(v.published_at), "created_at": iso(v.created_at),
    }


def share_json(s: Share) -> dict:
    return {
        "id": s.id, "label": s.label, "url": f"{cfg().app_url}/s/{s.slug}", "state": shares.state(s, cfg()),
        "target": {"type": "folder", "id": s.folder_id} if s.folder_id else {"type": "file", "id": s.artifact_id},
        "mode": s.mode, "pin_strategy": s.pin_strategy, "version_policy": s.version_policy,
        "fixed_version_id": s.fixed_version_id, "viewing_mode": s.viewing_mode, "starts_at": iso(s.starts_at),
        "expires_at": iso(s.expires_at), "recipient_count": len(s.recipients), "created_at": iso(s.created_at),
        "watermark": shares.watermark_on(s), "notify_first": s.notify_first, "created_via": s.created_via,
        "include_subfolders": s.include_subfolders, "max_opens": s.max_opens, "opens_used": s.opens_used,
        "allow_upload": s.allow_upload, "uploads_count": s.uploads_count, "show_identity": s.show_identity,
    }


def recipient_json(r: Recipient) -> dict:
    return {"id": r.id, "label": r.label, "email": r.email_display, "identity_verified_by_email": r.email_norm is not None,
            "active": shares.recipient_active(r), "revoked_at": iso(r.revoked_at), "expires_at": iso(r.expires_at),
            "invitation": r.invite_state, "invited_at": iso(r.invited_at), "first_opened_at": iso(r.first_opened_at)}


def pins_json(reveal: shares.Reveal) -> dict:
    """PINs appear once, in the response that created them. They cannot be read back."""
    return {"shared": reveal.shared_pin,
            "recipients": [{"label": label, "pin": pin} for label, pin in reveal.recipient_pins]}


def event_json(e: ActivityEvent) -> dict:
    return {"id": e.id, "time": iso(e.occurred_at), "event": e.event_type, "result": e.result, "reason": e.reason_code,
            "actor_type": e.actor_type, "file_id": e.artifact_id, "version_id": e.version_id, "link_id": e.share_id,
            "recipient_id": e.recipient_id, "session": e.session_ref}


# --- Lookups (404 for both missing and not-yours) ----------------------------------------

def _file(file_id: str, allow_trashed: bool = False) -> Artifact:
    artifact = artifacts.get_for(g.user, file_id)
    if artifact is None or (artifact.trashed_at is not None and not allow_trashed):
        raise ApiError(404, "not_found", "No such file")
    return artifact


def _share(share_id: str) -> Share:
    share = shares.get_for(g.user, share_id)
    if share is None:
        raise ApiError(404, "not_found", "No such link")
    return share


def _folder(folder_id: str) -> Folder:
    folder = folders.get_for(g.user, folder_id)
    if folder is None:
        raise ApiError(404, "not_found", "No such folder")
    return folder


def _store(filename: str, stream, entry_path: Optional[str] = None):
    return uploads.ingest(cfg(), filename, stream, entry_path=entry_path)


def _upload_from_request():
    """Either a multipart upload (field `file`) or JSON with `html`. Never both."""
    if request.files:
        item = request.files.get("file")
        if item is None or not item.filename:
            raise ApiError(422, "missing_file", "Send the upload in the multipart field `file`")
        name = request.form.get("name", "").strip() or uploads.clean_name(item.filename).rsplit(".", 1)[0]
        ingested = _store(item.filename, item.stream, request.form.get("entry_path") or None)
        return name, request.form.get("description", ""), ingested
    data = body()
    html = data.get("html")
    if not isinstance(html, str) or not html.strip():
        raise ApiError(422, "missing_file", "Send a multipart `file`, or JSON with `html`")
    raw = html.encode("utf-8")
    if len(raw) > MAX_HTML_BYTES:
        raise ApiError(413, "too_large", "The HTML is larger than 5 MB; upload it as a file instead")
    return str(data.get("name", "")), str(data.get("description", "")), _store("pasted.html", io.BytesIO(raw))


# --- Files -----------------------------------------------------------------------------

@bp.get("/files")
def list_files():
    need("files:read")
    rows = artifacts.list_for(g.user, request.args.get("q", "").strip(), tag=request.args.get("tag", "").strip(),
                              sort="name" if request.args.get("sort") == "name" else "updated")
    return jsonify(page([file_json(a) for a in rows]))


@bp.post("/files")
@idempotent("files.create", "files:write")
def create_file():
    need("files:write")
    name, description, ingested = _upload_from_request()
    try:
        artifact = artifacts.create(g.user, name, ingested, description)
        # Live at once, as in any file drive. A new file has no links yet, so nobody sees it.
        artifacts.publish(g.user, artifact, artifact.versions[0])
        db.commit()
    except BaseException:
        db.rollback()
        uploads.remove_version_files(cfg(), ingested.storage_key)
        raise
    return jsonify({"file": file_json(artifact), "version": version_json(artifact.versions[0])}), 201


@bp.get("/files/<file_id>")
def get_file(file_id: str):
    need("files:read")
    return jsonify(file_json(_file(file_id, allow_trashed=True)))


@bp.patch("/files/<file_id>")
def update_file(file_id: str):
    need("files:write")
    artifact = _file(file_id)
    data = body()
    if "tags" in data:
        artifacts.set_tags(g.user, artifact, data["tags"])
    # Anything here that would make the file public needs the flag and the public scope.
    confirm = bool(data.get("confirm_public")) and "shares:public" in g.scopes
    if "name" in data or "description" in data:
        artifacts.update_details(g.user, artifact, data.get("name"), data.get("description"))
    if "folder_id" in data:
        folder = _folder(data["folder_id"]) if data["folder_id"] else None
        folders.move(g.user, cfg(), artifact, folder, confirm_public=confirm)
    if "restricted_public" in data:
        need("shares:write")
        shares.set_restricted(g.user, artifact, bool(data["restricted_public"]), cfg=cfg(), confirm_public=confirm)
    db.commit()
    return jsonify(file_json(artifact))


@bp.delete("/files/<file_id>")
def trash_file(file_id: str):
    need("files:delete")
    artifact = _file(file_id)
    artifacts.trash(g.user, artifact)
    db.commit()
    return jsonify(file_json(artifact))


@bp.post("/files/<file_id>/copy")
@idempotent("files.copy", "files:write")
def copy_file(file_id: str):
    need("files:write")
    twin = artifacts.copy(g.user, cfg(), _file(file_id))
    db.commit()
    return jsonify({"file": file_json(twin), "version": version_json(twin.versions[0])}), 201


@bp.post("/files/<file_id>/restore")
def restore_file(file_id: str):
    need("files:write")
    artifact = _file(file_id, allow_trashed=True)
    artifacts.restore(g.user, artifact)
    db.commit()
    return jsonify(file_json(artifact))


@bp.post("/files/<file_id>/suspend")
def suspend_file(file_id: str):
    need("shares:write")
    artifact = _file(file_id)
    shares.set_suspended(g.user, artifact, bool(body().get("suspended", True)))
    db.commit()
    return jsonify(file_json(artifact))


@bp.get("/files/<file_id>/versions")
def list_versions(file_id: str):
    need("files:read")
    return jsonify(page([version_json(v) for v in _file(file_id).versions]))


@bp.post("/files/<file_id>/versions")
@idempotent("versions.create", "files:write")
def create_version(file_id: str):
    need("files:write")
    need("versions:publish")    # the new version is live at once
    artifact = _file(file_id)
    # A new version is live at once. Showing it through a public link needs the flag and the scope,
    # checked before any bytes are stored.
    flag = request.form.get("confirm_public") if request.files else body().get("confirm_public")
    confirm = str(flag).lower() in ("1", "true") and "shares:public" in g.scopes
    affected = shares.publish_public_impact(artifact, cfg())
    if affected and not confirm:
        raise ValidationError("files.error.public_confirm", links=", ".join(s.label for s in affected))
    _name, _description, ingested = _upload_from_request()
    try:
        version = artifacts.add_version(g.user, artifact, ingested, cfg=cfg(), confirm_public=confirm)
        db.commit()
    except BaseException:
        db.rollback()
        uploads.remove_version_files(cfg(), ingested.storage_key)
        raise
    return jsonify(version_json(version)), 201


@bp.post("/files/<file_id>/versions/<version_id>/publish")
@idempotent("versions.publish", "versions:publish")
def publish_version(file_id: str, version_id: str):
    need("versions:publish")
    artifact = _file(file_id)
    version = artifacts.get_version(artifact, version_id)
    if version is None:
        raise ApiError(404, "not_found", "No such version")
    # Publishing into public links is a public act: it needs the flag and the scope.
    confirm = bool(body().get("confirm_public")) and "shares:public" in g.scopes
    artifacts.publish(g.user, artifact, version, cfg=cfg(), confirm_public=confirm)
    db.commit()
    return jsonify(version_json(version))


@bp.get("/files/<file_id>/activity")
def file_activity(file_id: str):
    need("activity:read")
    artifact = _file(file_id, allow_trashed=True)
    rows = db.scalars(select(ActivityEvent).where(ActivityEvent.artifact_id == artifact.id)
                      .order_by(ActivityEvent.occurred_at.desc()).limit(1000))
    return jsonify(page([event_json(e) for e in rows]))


# --- Links -------------------------------------------------------------------------------

def _share_input() -> shares.ShareInput:
    data = body()
    if data["mode"] == "public":
        need("shares:public")
    return shares.share_input({**data, "expires_at": parse_time(data.get("expires_at"), "expires_at"),
                               "starts_at": parse_time(data.get("starts_at"), "starts_at")})


def _created(share: Share, reveal: shares.Reveal, show_identity=None):
    if show_identity is None:
        show_identity = body().get("show_identity", True)
    share.show_identity = bool(show_identity)
    db.commit()
    return jsonify({"link": share_json(share), "pins": pins_json(reveal)}), 201


@bp.get("/shares")
def list_shares():
    need("shares:read")
    via = request.args.get("created_via", "")
    return jsonify(page([share_json(s) for s in shares.list_for(g.user) if not via or s.created_via == via]))


@bp.get("/files/<file_id>/shares")
def list_file_shares(file_id: str):
    need("shares:read")
    return jsonify(page([share_json(s) for s in shares.for_artifact(_file(file_id))]))


@bp.post("/files/<file_id>/shares")
@idempotent("shares.create", "shares:write")
def create_file_share(file_id: str):
    need("shares:write")
    return _created(*shares.create(g.user, cfg(), _share_input(), artifact=_file(file_id), via=g.api_client))


@bp.get("/folders/<folder_id>/shares")
def list_folder_shares(folder_id: str):
    need("shares:read")
    return jsonify(page([share_json(s) for s in shares.for_folder(_folder(folder_id).id)]))


@bp.post("/folders/<folder_id>/shares")
@idempotent("shares.create_folder", "shares:write")
def create_folder_share(folder_id: str):
    need("shares:write")
    return _created(*shares.create(g.user, cfg(), _share_input(), folder=_folder(folder_id), via=g.api_client))


@bp.get("/shares/<share_id>")
def get_share(share_id: str):
    need("shares:read")
    return jsonify(share_json(_share(share_id)))


@bp.patch("/shares/<share_id>")
def update_share(share_id: str):
    """Change a link's name, viewing rule, schedule, watermark or notification. Who can
    open it is fixed at creation."""
    need("shares:write")
    share = _share(share_id)
    if share.mode == "public":
        need("shares:public")  # extending or widening a public link is a public act
    data = body()
    change = shares.ShareUpdate(
        label=data.get("label"), viewing_mode=data.get("viewing_mode"),
        expires_at=parse_time(data.get("expires_at"), "expires_at"), never_expires=bool(data.get("never_expires")),
        starts_at=parse_time(data.get("starts_at"), "starts_at"),
        clear_start="starts_at" in data and data["starts_at"] is None,
        notify_first=data.get("notify_first"), watermark=data.get("watermark"),
        confirm_public=bool(data.get("confirm_public")),
        max_opens=data.get("max_opens"), clear_max_opens="max_opens" in data and data["max_opens"] is None)
    shares.edit(g.user, share, change)
    if data.get("show_identity") is not None:
        share.show_identity = bool(data["show_identity"])
    db.commit()
    return jsonify(share_json(share))


@bp.post("/shares/<share_id>/duplicate")
@idempotent("shares.duplicate", "shares:write")
def duplicate_share(share_id: str):
    """A new link with the same settings and recipient list, its own address and PINs."""
    need("shares:write")
    share = _share(share_id)
    if share.mode == "public":
        need("shares:public")
    confirm = bool(body().get("confirm_public"))
    return _created(*shares.duplicate(g.user, cfg(), share, confirm_public=confirm, via=g.api_client),
                    show_identity=share.show_identity)


@bp.post("/shares/<share_id>/revoke")
def revoke_share(share_id: str):
    need("shares:write")
    share = _share(share_id)
    shares.revoke(g.user, share)
    db.commit()
    return jsonify(share_json(share))


@bp.post("/shares/<share_id>/restore")
def restore_share(share_id: str):
    """Make a revoked link work again, with the same address, PIN and people."""
    need("shares:write")
    share = _share(share_id)
    if share.mode == "public":
        need("shares:public")
    confirm = bool(body().get("confirm_public"))
    shares.restore(g.user, cfg(), share, confirm_public=confirm)
    db.commit()
    return jsonify(share_json(share))


@bp.get("/shared")
def shared_with_me():
    """What other people shared with the token's account. Only links that work right now."""
    need("shares:read")
    rows = shares.shared_with(g.user, cfg())
    return jsonify(page([{
        "name": (share.artifact or share.folder).name, "kind": "folder" if share.folder_id else share.artifact.kind,
        "url": f"{cfg().app_url}/s/{share.slug}", "shared_by": share.creator.name, "shared_at": iso(recipient.created_at),
        "expires_at": iso(share.expires_at), "viewing_mode": share.viewing_mode, "needs_pin": share.mode == "email_pin",
        "opened": recipient.first_opened_at is not None,
    } for share, recipient in rows]))


@bp.post("/shares/<share_id>/rotate")
def rotate_share(share_id: str):
    need("shares:write")
    share = _share(share_id)
    reveal = shares.Reveal()
    if body()["what"] == "url":
        shares.rotate_url(g.user, share)
    else:
        reveal.shared_pin = shares.rotate_shared_pin(g.user, share)
    db.commit()
    return jsonify({"link": share_json(share), "pins": pins_json(reveal)})


@bp.get("/shares/<share_id>/recipients")
def list_recipients(share_id: str):
    need("shares:read")
    return jsonify(page([recipient_json(r) for r in _share(share_id).recipients]))


@bp.post("/shares/<share_id>/recipients")
def add_recipients(share_id: str):
    need("shares:write")
    share = _share(share_id)
    reveal = shares.add_recipients(g.user, cfg(), share, "\n".join(body()["recipients"]))
    db.commit()
    db.refresh(share)   # so the answer lists the people just added
    return jsonify({"recipients": [recipient_json(r) for r in share.recipients], "pins": pins_json(reveal)}), 201


@bp.post("/shares/<share_id>/invitations")
@idempotent("shares.invite", "shares:write")
def invite_recipients(share_id: str):
    """Email the link to the listed recipients who have not been invited recently."""
    need("shares:write")
    share = _share(share_id)
    from . import mailer
    from .shares import send_invitations

    if (not mailer.available() or share.mode not in ("email", "email_pin")
            or shares.state(share, cfg()) not in ("active", "scheduled")):
        raise ApiError(422, "invitations_unavailable", "Invitations need email to be configured and an active email-based link")
    return jsonify({"queued": send_invitations(share)}), 202


@bp.patch("/shares/<share_id>/recipients/<recipient_id>")
def update_recipient(share_id: str, recipient_id: str):
    """Set or clear one recipient's own end date."""
    need("shares:write")
    share = _share(share_id)
    recipient = shares.get_recipient(share, recipient_id)
    if recipient is None:
        raise ApiError(404, "not_found", "No such recipient")
    shares.set_recipient_expiry(g.user, share, recipient, parse_time(body()["expires_at"], "expires_at"))
    db.commit()
    return jsonify(recipient_json(recipient))


@bp.delete("/shares/<share_id>/recipients/<recipient_id>")
def revoke_recipient(share_id: str, recipient_id: str):
    need("shares:write")
    share = _share(share_id)
    recipient = shares.get_recipient(share, recipient_id)
    if recipient is None:
        raise ApiError(404, "not_found", "No such recipient")
    shares.revoke_recipient(g.user, share, recipient)
    db.commit()
    return jsonify(recipient_json(recipient))


@bp.get("/shares/<share_id>/qr")
def share_qr(share_id: str):
    """QR code of the link address only. It never contains a PIN or code."""
    need("shares:read")
    share = _share(share_id)
    return qr_response(f"{cfg().app_url}/s/{share.slug}", request.args.get("format", "svg"))


def qr_response(url: str, fmt: str, download_name: Optional[str] = None) -> Response:
    if fmt not in ("svg", "png"):
        raise ApiError(422, "invalid_format", "format must be svg or png")
    out = io.BytesIO()
    segno.make(url, error="m").save(out, kind=fmt, scale=8, border=2)
    response = Response(out.getvalue(), mimetype="image/svg+xml" if fmt == "svg" else "image/png")
    if download_name:
        response.headers["Content-Disposition"] = f'attachment; filename="{download_name}.{fmt}"'
    response.headers["Content-Security-Policy"] = "sandbox"
    return response


@bp.get("/shares/<share_id>/activity")
def share_activity(share_id: str):
    need("activity:read")
    share = _share(share_id)
    rows = db.scalars(select(ActivityEvent).where(ActivityEvent.share_id == share.id)
                      .order_by(ActivityEvent.occurred_at.desc()).limit(1000))
    return jsonify(page([event_json(e) for e in rows]))


# --- Folders -------------------------------------------------------------------------------

# --- Users --------------------------------------------------------------------------------
# For owner and admin tokens. The API can add and change guests and publishers only: it never
# makes an admin and never hands out a link that sets someone's password.

API_ROLES = ("guest", "publisher")


def user_json(u: User) -> dict:
    return {"id": u.id, "email": u.email_display, "name": u.name, "role": u.role, "status": u.status,
            "two_factor": u.totp_enabled, "last_login_at": iso(u.last_login_at), "created_at": iso(u.created_at)}


def _user(user_id: str, manage: bool = True) -> User:
    need("users:manage")
    if g.user.role not in ("owner", "admin"):
        raise PermissionDenied()
    target = db.get(User, user_id)
    if target is None:
        raise ApiError(404, "not_found", "No such user")
    if manage and (not users.can_manage(g.user, target) or target.role not in API_ROLES):
        raise PermissionDenied()
    return target


@bp.get("/users")
def list_users():
    need("users:manage")
    return jsonify(page([user_json(u) for u in users.visible_users(g.user)]))


@bp.post("/users")
@idempotent("users.create", "users:manage")
def create_user():
    need("users:manage")
    data = body()
    role = data.get("role") or "guest"
    if role not in API_ROLES:
        raise ApiError(422, "invalid_role", "role must be guest or publisher")
    user, _setup_link = users.create_user(g.user, str(data.get("email") or ""), str(data.get("name") or ""), role)
    db.commit()
    return jsonify(user_json(user)), 201


@bp.get("/users/<user_id>")
def get_user(user_id: str):
    return jsonify(user_json(_user(user_id, manage=False)))


@bp.patch("/users/<user_id>")
def update_user(user_id: str):
    target = _user(user_id)
    data = body()
    role = data.get("role") or target.role
    if role not in API_ROLES:
        raise ApiError(422, "invalid_role", "role must be guest or publisher")
    users.update_user(g.user, target, data.get("name") or target.name, role)
    db.commit()
    return jsonify(user_json(target))


@bp.post("/users/<user_id>/suspend")
def suspend_user(user_id: str):
    target = _user(user_id)
    users.suspend(g.user, target)
    db.commit()
    return jsonify(user_json(target))


@bp.post("/users/<user_id>/reactivate")
def reactivate_user(user_id: str):
    target = _user(user_id)
    users.reactivate(g.user, target)
    db.commit()
    return jsonify(user_json(target))


@bp.get("/users/<user_id>/access")
def user_access(user_id: str):
    target = _user(user_id, manage=False)
    return jsonify(page([{"link": share_json(share), "name": (share.folder if share.folder_id else share.artifact).name,
                          "shared_by": share.creator.name, "first_opened_at": iso(recipient.first_opened_at)}
                         for share, recipient in shares.grants_for(target.email_norm)]))


@bp.delete("/users/<user_id>/access")
def remove_user_access(user_id: str):
    target = _user(user_id)
    removed = shares.revoke_all_for(g.user, target.email_norm)
    users.revoke_sessions(g.user, target)
    db.commit()
    return jsonify({"removed": removed})


def folder_json(f: Folder) -> dict:
    return {"id": f.id, "name": f.name, "parent_id": f.parent_id, "owner_id": f.owner_id, "created_at": iso(f.created_at)}


@bp.get("/folders")
def list_folders():
    need("files:read")
    return jsonify(page([folder_json(f) for f in folders.list_for(g.user)]))


@bp.post("/folders")
def create_folder():
    need("files:write")
    data = body()
    parent = _folder(data["parent_id"]) if data.get("parent_id") else None
    folder = folders.create(g.user, str(data.get("name", "")), parent=parent)
    db.commit()
    return jsonify(folder_json(folder)), 201


@bp.delete("/folders/<folder_id>")
def delete_folder(folder_id: str):
    need("files:write")
    folder = _folder(folder_id)
    folders.delete(g.user, cfg(), folder)
    db.commit()
    return "", 204


# --- Documentation ---------------------------------------------------------------------------

@bp.get("/openapi.json")
def openapi_json():
    from ..openapi import build

    return jsonify(build(cfg().app_url))


@bp.get("/openapi.yaml")
def openapi_yaml():
    import yaml

    from ..openapi import build

    return Response(yaml.safe_dump(build(cfg().app_url), sort_keys=False, allow_unicode=True), mimetype="application/yaml")

