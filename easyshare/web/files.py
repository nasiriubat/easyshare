"""Files: list, upload, paste, detail, versions, private preview and download."""
from __future__ import annotations

import io
import json

from flask import Blueprint, abort, current_app, flash, g, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy import select

from ..db import db
from ..models import ActivityEvent, Artifact, ContentLease
from ..services import PermissionDenied, ValidationError, artifacts, audit, folders, leases, shares, uploads
from .hooks import cfg, login_required

bp = Blueprint("files", __name__, url_prefix="/admin/files")
MAX_FILES_PER_UPLOAD = 20
PAGE_SIZE = 24
VIEW_COOKIE = "es_files_view"
MAX_PASTE_BYTES = 5 * 1024 * 1024


def _t(key: str, **params) -> str:
    return current_app.extensions["translator"].translate(g.locale, key, **params)


def _artifact(artifact_id: str) -> Artifact:
    """404 for both missing and forbidden, so IDs of other users' files reveal nothing."""
    artifact = artifacts.get_for(g.user, artifact_id)
    if artifact is None or artifact.trashed_at is not None:
        abort(404)
    return artifact


def _place(artifact: Artifact) -> None:
    """Put a fresh upload into the chosen folder and give it the chosen tags. It is not
    live yet at this point, so the move itself exposes nothing; _go_live comes next."""
    folder_id = request.form.get("folder_id", "")
    if folder_id:
        folder = folders.get_for(g.user, folder_id)
        if folder is None or folder.owner_id != g.user.id:
            raise ValidationError("folders.error.other_owner")
        folders.move(g.user, cfg(), artifact, folder)
    tags = [t for t in request.form.get("tags", "").split(",") if t.strip()]
    if tags:
        artifacts.set_tags(g.user, artifact, tags)


def _public_folder_ids(tree) -> set[str]:
    """Folders in which a new file is shown through a public link."""
    return {f.id for f, _level in tree if shares.public_folder_links(f.id, cfg())}


def _check_public_folder() -> None:
    """An upload into a folder with a public link is public at once, as in any file drive.
    That needs the box ticked, checked before any bytes are stored."""
    folder_id = request.form.get("folder_id", "")
    if folder_id and request.form.get("confirm_public") != "1" and shares.public_folder_links(folder_id, cfg()):
        raise ValidationError("upload.error.public_folder")


def _go_live(artifact: Artifact) -> None:
    """Uploads are live at once, like in any file drive: share them straight away. A new
    file has no links of its own; in a shared folder its links show it."""
    artifacts.publish(g.user, artifact, artifact.versions[0], cfg=cfg(),
                      confirm_public=request.form.get("confirm_public") == "1")


@bp.errorhandler(PermissionDenied)
def _denied(_exc):
    db.rollback()
    return render_template("errors/error.html", code=403), 403


@bp.route("/")
@login_required
def index():
    query = request.args.get("q", "").strip()
    chip = request.args.get("exposure", "")
    tag = request.args.get("tag", "").strip()
    favorites = request.args.get("fav") == "1"
    sort = "name" if request.args.get("sort") == "name" else "updated"
    found = artifacts.list_for(g.user, query, tag=tag, favorites=favorites, sort=sort)
    rows = [(a, shares.exposure(a, cfg())) for a in found]
    counts = {level: sum(1 for _a, e in rows if e.level == level) for level in ("public", "protected", "private")}
    counts["all"] = len(rows)
    if chip in ("public", "protected", "private"):
        rows = [row for row in rows if row[1].level == chip]
    keep = {k: v for k, v in (("q", query), ("tag", tag), ("fav", "1" if favorites else ""),
                              ("sort", sort if sort == "name" else "")) if v}
    pages = max((len(rows) + PAGE_SIZE - 1) // PAGE_SIZE, 1)
    try:
        page_no = min(max(int(request.args.get("page", 1)), 1), pages)
    except ValueError:
        page_no = 1
    total = len(rows)
    rows = rows[(page_no - 1) * PAGE_SIZE:page_no * PAGE_SIZE]
    # The list/grid choice is remembered in this browser.
    view = request.args.get("view") or request.cookies.get(VIEW_COOKIE, "list")
    view = view if view in ("list", "grid") else "list"
    response = current_app.make_response(render_template(
        "admin/files.html", rows=rows, query=query, chip=chip, counts=counts, tag=tag, view=view, page_no=page_no,
        pages=pages, total=total, favorites=favorites, sort=sort, keep=keep, all_tags=artifacts.tags_for(g.user),
        favorite_ids=artifacts.favorite_ids(g.user), folder_tree=folders.tree_for(g.user)))
    if request.args.get("view") in ("list", "grid"):
        response.set_cookie(VIEW_COOKIE, view, max_age=31536000, secure=not cfg().dev, samesite="Lax", httponly=True)
    return response


@bp.route("/upload", methods=["GET", "POST"])
@login_required
def upload():
    tree = folders.tree_for(g.user)
    public_ids = _public_folder_ids(tree)
    if request.method == "GET":
        return render_template("admin/upload.html", results=None, max_mb=cfg().max_upload_mb, folder_tree=tree,
                               public_ids=public_ids, chosen_folder=request.args.get("folder", ""))

    incoming = [f for f in request.files.getlist("files") if f and f.filename]
    if not incoming:
        flash(_t("upload.error.none"), "danger")
        return redirect(url_for("files.upload"))
    if len(incoming) > MAX_FILES_PER_UPLOAD:
        flash(_t("upload.error.too_many", limit=MAX_FILES_PER_UPLOAD), "danger")
        return redirect(url_for("files.upload"))
    try:
        _check_public_folder()
    except ValidationError as exc:
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(results=[{"name": uploads.clean_name(f.filename), "ok": False, "error": _t(exc.key)}
                                    for f in incoming])
        flash(_t(exc.key), "danger")
        return redirect(url_for("files.upload", folder=request.form.get("folder_id", "")))

    entry = request.form.get("entry_path", "").strip() or None
    single_name = request.form.get("name", "").strip() if len(incoming) == 1 else ""
    results = []
    for item in incoming:
        display = uploads.clean_name(item.filename)
        try:
            ingested = uploads.ingest(cfg(), item.filename, item.stream, entry_path=entry)
            try:
                title = single_name or display.rsplit(".", 1)[0] or display
                artifact = artifacts.create(g.user, title, ingested, request.form.get("description", ""))
                _place(artifact)
                _go_live(artifact)
                db.commit()
            except BaseException:
                db.rollback()
                uploads.remove_version_files(cfg(), ingested.storage_key)
                raise
            results.append({"name": display, "ok": True, "artifact": artifact, "warnings": ingested.warnings})
        except ValidationError as exc:
            audit.record("artifact.upload_rejected", result="denied", reason_code=exc.key)
            db.commit()
            results.append({"name": display, "ok": False, "error": _t(exc.key, **exc.params)})
    if request.headers.get("X-Requested-With") == "fetch":
        # The upload page sends files one at a time and shows each result in its queue.
        return jsonify(results=[
            {"name": r["name"], "ok": True, "url": url_for("files.detail", artifact_id=r["artifact"].id),
             "share_url": url_for("shares.new_for_file", artifact_id=r["artifact"].id),
             "warnings": bool(r["warnings"])}
            if r["ok"] else {"name": r["name"], "ok": False, "error": r["error"]} for r in results])
    if len(results) == 1 and results[0]["ok"]:
        # One file: straight on to sharing it.
        flash(_t("upload.created"), "success")
        return redirect(url_for("shares.new_for_file", artifact_id=results[0]["artifact"].id))
    return render_template("admin/upload.html", results=results, max_mb=cfg().max_upload_mb, folder_tree=tree,
                           public_ids=public_ids, chosen_folder=request.form.get("folder_id", ""))


@bp.route("/paste", methods=["GET", "POST"])
@login_required
def paste():
    form = {"name": "", "html": ""}
    error = None
    if request.method == "POST":
        form = {"name": request.form.get("name", ""), "html": request.form.get("html", "")}
        data = form["html"].encode("utf-8")
        try:
            if not form["html"].strip():
                raise ValidationError("upload.error.empty")
            if len(data) > MAX_PASTE_BYTES:
                raise ValidationError("upload.error.too_large", limit=MAX_PASTE_BYTES // (1024 * 1024))
            _check_public_folder()
            ingested = uploads.ingest(cfg(), "pasted.html", io.BytesIO(data))
            try:
                artifact = artifacts.create(g.user, form["name"], ingested)
                _place(artifact)
                _go_live(artifact)
                db.commit()
            except BaseException:
                db.rollback()
                uploads.remove_version_files(cfg(), ingested.storage_key)
                raise
            flash(_t("upload.created"), "success")
            return redirect(url_for("shares.new_for_file", artifact_id=artifact.id))
        except ValidationError as exc:
            error = _t(exc.key, **exc.params)
    tree = folders.tree_for(g.user)
    return render_template("admin/paste.html", form=form, error=error, folder_tree=tree, public_ids=_public_folder_ids(tree),
                           chosen_folder=request.values.get("folder_id", request.args.get("folder", "")))


@bp.route("/<artifact_id>")
@login_required
def detail(artifact_id: str):
    artifact = _artifact(artifact_id)
    current = artifacts.get_version(artifact, artifact.current_version_id) if artifact.current_version_id else None
    latest = artifact.versions[0]
    conf = cfg()
    links = [(s, shares.state(s, conf)) for s in shares.for_artifact(artifact)]
    folder_links = []
    if artifact.folder_id:
        folder_links = [(s, shares.state(s, conf)) for s in shares.for_folder(artifact.folder_id)]
    # A small live preview of the newest version, through the same isolated origin and
    # short-lived lease as the full preview page.
    frame_url = lease = None
    if latest.preview_state == "ready":
        lease, token = leases.issue(g.session, artifact, latest, "admin_preview")
        db.commit()
        frame_url = f"{conf.content_url}/c/{token}/{leases.frame_path(artifact, latest, g.get('theme'))}"
    from .manage import _names, who  # the same names and identities as the Activity page

    recent = list(db.scalars(select(ActivityEvent).where(ActivityEvent.artifact_id == artifact.id)
                             .order_by(ActivityEvent.occurred_at.desc()).limit(6)))
    names = _names(recent)
    return render_template(
        "admin/file_detail.html", artifact=artifact, current=current, latest=latest, frame_url=frame_url, lease=lease,
        recent=recent, recent_names=names, recent_who=lambda e: who(e, names),
        warnings=json.loads(latest.warnings_json) if latest.warnings_json else [],
        exposure=shares.exposure(artifact, conf), links=links, folder_links=folder_links,
        public_impact=[s.label for s in shares.publish_public_impact(artifact, conf)],
        unrestrict_impact=[s.label for s in shares.unrestrict_public_impact(artifact, conf)],
        my_folders=folders.tree_for(artifact.owner), is_favorite=artifact.id in artifacts.favorite_ids(g.user),
    )


@bp.route("/<artifact_id>/copy", methods=["POST"])
@login_required
def copy(artifact_id: str):
    artifact = _artifact(artifact_id)
    try:
        twin = artifacts.copy(g.user, cfg(), artifact)
        db.commit()
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
        return redirect(url_for("files.detail", artifact_id=artifact.id))
    flash(_t("files.copied", name=twin.name), "success")
    return redirect(url_for("files.detail", artifact_id=twin.id))


@bp.route("/<artifact_id>/versions", methods=["POST"])
@login_required
def add_version(artifact_id: str):
    artifact = _artifact(artifact_id)
    item = request.files.get("file")
    if not item or not item.filename:
        flash(_t("upload.error.none"), "danger")
        return redirect(url_for("files.detail", artifact_id=artifact.id))
    try:
        confirm = request.form.get("confirm_public") == "1"
        affected = shares.publish_public_impact(artifact, cfg())
        if affected and not confirm:   # refused before any bytes are stored
            raise ValidationError("files.error.public_confirm", links=", ".join(s.label for s in affected))
        ingested = uploads.ingest(cfg(), item.filename, item.stream,
                                  entry_path=request.form.get("entry_path", "").strip() or None)
        try:
            artifacts.add_version(g.user, artifact, ingested, cfg=cfg(), confirm_public=confirm)
            db.commit()
        except BaseException:
            db.rollback()
            uploads.remove_version_files(cfg(), ingested.storage_key)
            raise
        flash(_t("files.version_added"), "success")
    except ValidationError as exc:
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(url_for("files.detail", artifact_id=artifact.id))


@bp.route("/<artifact_id>/versions/<version_id>/publish", methods=["POST"])
@login_required
def publish(artifact_id: str, version_id: str):
    artifact = _artifact(artifact_id)
    version = artifacts.get_version(artifact, version_id)
    if version is None:
        abort(404)
    try:
        artifacts.publish(g.user, artifact, version, cfg=cfg(), confirm_public=request.form.get("confirm_public") == "1")
        db.commit()
        flash(_t("files.published", number=version.number), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(url_for("files.detail", artifact_id=artifact.id))


@bp.route("/<artifact_id>/preview")
@login_required
def preview(artifact_id: str):
    """Private preview through the same isolated content origin recipients will use."""
    artifact = _artifact(artifact_id)
    version = artifacts.get_version(artifact, request.args.get("version"))
    if version is None:
        abort(404)
    frame_url = lease = None
    if version.preview_state == "ready":
        lease, token = leases.issue(g.session, artifact, version, "admin_preview")
        audit.record("artifact.previewed", artifact_id=artifact.id, version_id=version.id)
        db.commit()
        frame_url = f"{cfg().content_url}/c/{token}/{leases.frame_path(artifact, version, g.get('theme'))}"
    return render_template("admin/preview.html", artifact=artifact, version=version, frame_url=frame_url, lease=lease)


@bp.route("/<artifact_id>/lease/<lease_id>/renew", methods=["POST"])
@login_required
def renew_lease(artifact_id: str, lease_id: str):
    artifact = _artifact(artifact_id)
    lease = db.get(ContentLease, lease_id)
    if lease is None or lease.session_id != g.session.id or lease.artifact_id != artifact.id:
        abort(404)
    if not leases.renew(lease, cfg()):
        db.rollback()
        return jsonify(ok=False), 410
    db.commit()
    return jsonify(ok=True)


@bp.route("/<artifact_id>/download")
@login_required
def download(artifact_id: str):
    """Original bytes for the file's managers, always as an attachment."""
    artifact = _artifact(artifact_id)
    version = artifacts.get_version(artifact, request.args.get("version"))
    if version is None:
        abort(404)
    path = uploads.version_dir(cfg(), version.storage_key) / "original"
    audit.record("artifact.downloaded", artifact_id=artifact.id, version_id=version.id)
    db.commit()
    response = send_file(path, mimetype="application/octet-stream", as_attachment=True,
                         download_name=uploads.clean_name(version.original_name))
    response.headers["Content-Security-Policy"] = "sandbox"
    return response
