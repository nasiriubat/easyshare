"""Workspace pages around the core: API tokens and documentation, activity, trash."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta

import yaml
from flask import Blueprint, Response, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for
from sqlalchemy import or_, select

from .. import clock
from ..db import db
from ..models import API_SCOPES, ActivityEvent, Artifact, Folder, Recipient, Share, User
from ..openapi import SCOPE_HELP, build
from ..services import PermissionDenied, ValidationError, artifacts, audit, errors, folders, shares, tokens
from .api import qr_response
from .hooks import cfg, login_required, paginate, roles_required

bp = Blueprint("manage", __name__, url_prefix="/admin")
PAGE_SIZE = 50
CSV_LIMIT = 10000
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _t(key: str, **params) -> str:
    return current_app.extensions["translator"].translate(g.locale, key, **params)


@bp.errorhandler(PermissionDenied)
def _denied(_exc):
    db.rollback()
    return render_template("errors/error.html", code=403), 403


# --- API page ---------------------------------------------------------------------------

def _api_page(new_token=None, error=None, status=200):
    return render_template("admin/api.html", tokens=tokens.list_for(g.user), scopes=API_SCOPES, scope_help=SCOPE_HELP,
                           new_token=new_token, error=error, now=clock.now(), base_url=f"{cfg().app_url}/api/v1"), status


@bp.route("/api")
@login_required
def api_page():
    return _api_page()


@bp.route("/api/tokens", methods=["POST"])
@login_required
def api_token_create():
    try:
        days = int(request.form.get("days", tokens.DEFAULT_DAYS))
    except ValueError:
        days = 0
    try:
        _token, raw = tokens.create(g.user, request.form.get("label", ""), request.form.getlist("scopes"), days)
        db.commit()
        return _api_page(new_token=raw)
    except ValidationError as exc:
        db.rollback()
        return _api_page(error=_t(exc.key, **exc.params), status=422)


@bp.route("/api/tokens/<token_id>/revoke", methods=["POST"])
@login_required
def api_token_revoke(token_id: str):
    if not tokens.revoke(g.user, token_id):
        abort(404)
    db.commit()
    flash(_t("tokens.revoked"), "success")
    return redirect(url_for("manage.api_page"))


@bp.route("/api/openapi.<any(json, yaml):fmt>")
@login_required
def api_spec(fmt: str):
    """The OpenAPI document for signed-in users: shown by the page, or downloaded."""
    spec = build(cfg().app_url)
    if fmt == "json":
        response = jsonify(spec)
    else:
        response = Response(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True), mimetype="application/yaml")
    if request.args.get("download"):
        response.headers["Content-Disposition"] = f'attachment; filename="easyshare-openapi.{fmt}"'
    return response


# --- Trash --------------------------------------------------------------------------------

def _artifact(artifact_id: str, trashed: bool) -> Artifact:
    artifact = artifacts.get_for(g.user, artifact_id)
    if artifact is None or (artifact.trashed_at is not None) != trashed:
        abort(404)
    return artifact


@bp.route("/trash")
@login_required
def trash():
    rows, page_no, pages = paginate(artifacts.list_trash(g.user))
    return render_template("admin/trash.html", files=rows, page_no=page_no, pages=pages)


@bp.route("/files/<artifact_id>/trash", methods=["POST"])
@login_required
def trash_file(artifact_id: str):
    artifact = _artifact(artifact_id, trashed=False)
    revoked = artifacts.trash(g.user, artifact)
    db.commit()
    flash(_t("trash.moved", name=artifact.name, count=revoked), "success")
    return redirect(url_for("files.index"))


@bp.route("/trash/<artifact_id>/<any(restore, purge):action>", methods=["POST"])
@login_required
def trash_action(artifact_id: str, action: str):
    artifact = _artifact(artifact_id, trashed=True)
    name = artifact.name
    if action == "restore":
        artifacts.restore(g.user, artifact)
        db.commit()
        flash(_t("trash.restored", name=name), "success")
        return redirect(url_for("files.detail", artifact_id=artifact.id))
    artifacts.purge(g.user, artifact, cfg())
    db.commit()
    flash(_t("trash.purged", name=name), "success")
    return redirect(url_for("manage.trash"))


@bp.route("/folders/<folder_id>/delete", methods=["POST"])
@login_required
def folder_delete(folder_id: str):
    folder = folders.get_for(g.user, folder_id)
    if folder is None:
        abort(404)
    try:
        folders.delete(g.user, cfg(), folder)
        db.commit()
        flash(_t("folders.deleted"), "success")
        return redirect(url_for("files.index"))
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
        return redirect(url_for("shares.folder_page", folder_id=folder_id))


# --- Organising files ----------------------------------------------------------------------

def _back(default: str) -> str:
    from .hooks import safe_next

    return safe_next(request.form.get("next")) or default


@bp.route("/files/<artifact_id>/favorite", methods=["POST"])
@login_required
def favorite(artifact_id: str):
    artifact = _artifact(artifact_id, trashed=False)
    artifacts.toggle_favorite(g.user, artifact)
    db.commit()
    return redirect(_back(url_for("files.detail", artifact_id=artifact.id)))


@bp.route("/files/<artifact_id>/tags", methods=["POST"])
@login_required
def set_tags(artifact_id: str):
    artifact = _artifact(artifact_id, trashed=False)
    try:
        artifacts.set_tags(g.user, artifact, request.form.get("tags", "").split(","))
        db.commit()
        flash(_t("tags.saved"), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(url_for("files.detail", artifact_id=artifact.id))


@bp.route("/files/bulk", methods=["POST"])
@login_required
def bulk():
    """Apply one action to the selected files. Each file is checked on its own; files the
    user may not change, or that fail a rule, are skipped and counted."""
    ids = request.form.getlist("ids")[:200]
    action = request.form.get("action", "")
    back = _back(url_for("files.index"))
    if not ids or action not in ("move", "copy", "tag", "trash"):
        flash(_t("bulk.nothing"), "danger")
        return redirect(back)
    folder = None
    if action == "move" and request.form.get("folder_id"):
        folder = folders.get_for(g.user, request.form["folder_id"])
        if folder is None:
            abort(404)
    new_tag = " ".join(request.form.get("tag", "").split())
    done = skipped = 0
    for artifact_id in ids:
        artifact = artifacts.get_for(g.user, artifact_id)
        if artifact is None or artifact.trashed_at is not None:
            skipped += 1
            continue
        try:
            with db.begin_nested():
                if action == "move":
                    folders.move(g.user, cfg(), artifact, folder)  # never confirms public exposure in bulk
                elif action == "copy":
                    artifacts.copy(g.user, cfg(), artifact)
                elif action == "tag":
                    if not new_tag:
                        raise ValidationError("tags.error.empty")
                    artifacts.set_tags(g.user, artifact, [t.name for t in artifact.tags] + [new_tag])
                else:
                    artifacts.trash(g.user, artifact)
            done += 1
        except (ValidationError, PermissionDenied):
            skipped += 1
    db.commit()
    flash(_t("bulk.result", done=done, skipped=skipped), "success" if not skipped else "warning")
    return redirect(back)


@bp.route("/folders/<folder_id>/rename", methods=["POST"])
@login_required
def folder_rename(folder_id: str):
    folder = folders.get_for(g.user, folder_id)
    if folder is None:
        abort(404)
    try:
        folders.rename(g.user, folder, request.form.get("name", ""))
        db.commit()
        flash(_t("folders.renamed"), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(url_for("shares.folder_page", folder_id=folder.id))


# --- QR code -------------------------------------------------------------------------------

@bp.route("/shares/<share_id>/qr.<any(svg, png):fmt>")
@login_required
def share_qr(share_id: str, fmt: str):
    share = shares.get_for(g.user, share_id)
    if share is None:
        abort(404)
    name = "easyshare-link-qr" if request.args.get("download") else None
    return qr_response(f"{cfg().app_url}/s/{share.slug}", fmt, download_name=name)


# --- Activity -------------------------------------------------------------------------------

def _visible_events():
    """Owner and admins see everything. A publisher sees their own actions and anything
    that happened to their own files, folders and links."""
    stmt = select(ActivityEvent)
    if g.user.role in ("owner", "admin"):
        return stmt
    my_files = select(Artifact.id).where(Artifact.owner_id == g.user.id)
    my_folders = select(Folder.id).where(Folder.owner_id == g.user.id)
    my_links = select(Share.id).where(or_(Share.artifact_id.in_(my_files), Share.folder_id.in_(my_folders)))
    return stmt.where(or_(ActivityEvent.actor_user_id == g.user.id, ActivityEvent.artifact_id.in_(my_files),
                          ActivityEvent.share_id.in_(my_links)))


def _filtered():
    stmt = _visible_events()
    args = request.args
    filters = {key: args.get(key, "").strip() for key in ("event", "result", "file", "link", "from", "to")}
    if filters["event"]:
        stmt = stmt.where(ActivityEvent.event_type.like(filters["event"].replace("%", "") + "%"))
    if filters["result"] in ("ok", "denied", "error"):
        stmt = stmt.where(ActivityEvent.result == filters["result"])
    if filters["file"]:
        stmt = stmt.where(ActivityEvent.artifact_id == filters["file"])
    if filters["link"]:
        stmt = stmt.where(ActivityEvent.share_id == filters["link"])
    for key, column_op in (("from", ActivityEvent.occurred_at.__ge__), ("to", ActivityEvent.occurred_at.__lt__)):
        if filters[key]:
            try:
                day = datetime.strptime(filters[key], "%Y-%m-%d")
            except ValueError:
                filters[key] = ""
                continue
            stmt = stmt.where(column_op(day + timedelta(days=1) if key == "to" else day))
    return stmt.order_by(ActivityEvent.occurred_at.desc(), ActivityEvent.id), filters


def _names(events: list[ActivityEvent]) -> dict:
    """Readable names for the IDs in a page of events."""
    def lookup(model, ids, label):
        ids = {i for i in ids if i}
        return {row.id: label(row) for row in db.scalars(select(model).where(model.id.in_(ids)))} if ids else {}

    return {
        "files": lookup(Artifact, (e.artifact_id for e in events), lambda a: a.name),
        "links": lookup(Share, (e.share_id for e in events), lambda s: s.label),
        "users": lookup(User, (e.actor_user_id for e in events), lambda u: u.name),
        "recipients": lookup(Recipient, (e.recipient_id for e in events),
                             lambda r: (r.label, r.email_norm is not None)),
    }


def who(event: ActivityEvent, names: dict) -> tuple[str, str]:
    """(label, kind) where kind is verified | unverified | anonymous | user | system.
    Only an email confirmed by a code counts as verified."""
    if event.recipient_id and event.recipient_id in names["recipients"]:
        label, has_email = names["recipients"][event.recipient_id]
        return label, "verified" if has_email else "unverified"
    if event.actor_type in ("recipient", "anonymous"):
        return event.session_ref or "", "anonymous"
    if event.actor_user_id:
        return names["users"].get(event.actor_user_id, event.actor_user_id[:8]), "user"
    return event.actor_type, "system"


@bp.route("/activity")
@login_required
def activity():
    stmt, filters = _filtered()
    try:
        page_no = max(int(request.args.get("page", 1)), 1)
    except ValueError:
        page_no = 1
    rows = list(db.scalars(stmt.limit(PAGE_SIZE + 1).offset((page_no - 1) * PAGE_SIZE)))
    events, has_next = rows[:PAGE_SIZE], len(rows) > PAGE_SIZE
    names = _names(events)
    query = {k: v for k, v in filters.items() if v}
    return render_template("admin/activity.html", events=events, names=names, who=lambda e: who(e, names),
                           filters=filters, query=query, page_no=page_no, has_next=has_next)


def _cell(value) -> str:
    """Spreadsheets run cells that start with these characters as formulas; neutralise them."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(FORMULA_START) else text


@bp.route("/activity.csv")
@login_required
def activity_csv():
    stmt, _filters = _filtered()
    events = list(db.scalars(stmt.limit(CSV_LIMIT)))
    names = _names(events)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["time_utc", "event", "result", "reason", "who", "identity", "file", "link"])
    for event in events:
        label, kind = who(event, names)
        writer.writerow([_cell(v) for v in (
            event.occurred_at.strftime("%Y-%m-%d %H:%M:%S"), event.event_type, event.result, event.reason_code,
            label, kind, names["files"].get(event.artifact_id, ""), names["links"].get(event.share_id, ""))])
    audit.record("activity.exported", metadata={"rows": len(events)})
    db.commit()
    response = Response(out.getvalue(), mimetype="text/csv; charset=utf-8")
    response.headers["Content-Disposition"] = 'attachment; filename="easyshare-activity.csv"'
    return response


# --- Error log -----------------------------------------------------------------------------

@bp.route("/errors")
@roles_required("owner", "admin")
def error_log():
    total = errors.count()
    pages = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    try:
        page_no = min(max(int(request.args.get("page", 1)), 1), pages)
    except ValueError:
        page_no = 1
    return render_template("admin/errors.html", rows=errors.recent(PAGE_SIZE, (page_no - 1) * PAGE_SIZE), total=total,
                           page_no=page_no, pages=pages)


@bp.route("/errors/clear", methods=["POST"])
@roles_required("owner", "admin")
def error_log_clear():
    removed = errors.clear(g.user)
    db.commit()
    flash(_t("errors.cleared", count=removed), "success")
    return redirect(url_for("manage.error_log"))


# --- MCP server ------------------------------------------------------------------------------

@bp.route("/mcp")
@login_required
def mcp_page():
    import inspect
    import json as _json

    from .. import mcp_server

    tools = [(tool.__name__, " ".join(inspect.getdoc(tool).split())) for tool in mcp_server.TOOLS]
    config = {"mcpServers": {"easyshare": {
        "command": "uv", "args": ["run", "--project", "/path/to/easyshare", "easyshare-mcp"],
        "env": {"EASYSHARE_URL": cfg().app_url, "EASYSHARE_API_TOKEN": "es_your-token-here"}}}}
    return render_template("admin/mcp.html", tools=tools, config=_json.dumps(config, indent=2), app_url=cfg().app_url)
