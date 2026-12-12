"""Publisher side of sharing: create and manage links, folders, exposure controls."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from sqlalchemy import select

from .. import clock, timezones
from ..db import db
from ..models import ActivityEvent, Artifact, Folder, Share, Version
from ..services import PermissionDenied, ValidationError, artifacts, audit, folders, leases, presets, ratelimit, shares
from . import mailer
from .hooks import cfg, login_required, paginate

bp = Blueprint("shares", __name__, url_prefix="/admin")
EXPIRY_DAYS = ("1", "7", "30", "90")


def _t(key: str, **params) -> str:
    return current_app.extensions["translator"].translate(g.locale, key, **params)


@bp.errorhandler(PermissionDenied)
def _denied(_exc):
    db.rollback()
    return render_template("errors/error.html", code=403), 403


def _artifact(artifact_id: str) -> Artifact:
    artifact = artifacts.get_for(g.user, artifact_id)
    if artifact is None or artifact.trashed_at is not None:
        abort(404)
    return artifact


def _folder(folder_id: str) -> Folder:
    folder = folders.get_for(g.user, folder_id)
    if folder is None:
        abort(404)
    return folder


def _share(share_id: str) -> Share:
    share = shares.get_for(g.user, share_id)
    if share is None:
        abort(404)
    return share


def share_url(share: Share) -> str:
    return f"{cfg().app_url}/s/{share.slug}"


def _whole_number(text: str) -> Optional[int]:
    """A typed open limit: empty means none; anything that is not a whole number is refused."""
    if not text:
        return None
    if not text.isdigit():
        raise ValidationError("shares.error.max_opens")
    return int(text)


def _end_of_day(text: str) -> datetime:
    """A typed end date means the end of that day where the person typing it lives: the
    account's own time zone, or the installation's. Stored as UTC."""
    try:
        day = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError("shares.error.expiry_date")
    return timezones.end_of_day(day, timezones.zone_for(g.user))


def _start_time(text: str) -> datetime:
    """A typed start (date and time on the wall clock of the person typing it), as UTC."""
    try:
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise ValidationError("shares.error.start_date")
    return timezones.to_utc(moment, timezones.zone_for(g.user))


def _parse_form() -> tuple[shares.ShareInput, dict]:
    form = {key: request.form.get(key, "").strip() for key in (
        "label", "mode", "pin_strategy", "recipients", "viewing_mode", "expiry", "expires_on", "starts_on",
        "version_policy", "slug")}
    form["confirm_public"] = request.form.get("confirm_public") == "1"
    form["notify_first"] = request.form.get("notify_first") == "1"
    form["watermark"] = request.form.get("watermark") == "1"
    form["include_subfolders"] = request.form.get("include_subfolders") == "1"
    form["max_opens"] = request.form.get("max_opens", "").strip()
    form["allow_upload"] = request.form.get("allow_upload") == "1"
    # "Specific people" with "Also require a PIN" ticked is the combined mode.
    if form["mode"] == "email" and request.form.get("also_pin") == "1":
        form["mode"] = "email_pin"
    data = shares.share_input({**form, "recipients": request.form.get("recipients", "")})
    now = clock.now()
    if form["expiry"] == "never":
        data.never_expires = True
    elif form["expiry"] in EXPIRY_DAYS:
        data.expires_at = now + timedelta(days=int(form["expiry"]))
    elif form["expiry"] == "custom":
        data.expires_at = _end_of_day(form["expires_on"])
    if form["starts_on"]:
        data.starts_at = _start_time(form["starts_on"])
    form["show_identity"] = request.form.get("show_identity") == "1"
    return data, form


DEFAULT_FORM = {"label": "", "mode": "pin", "pin_strategy": "shared", "recipients": "", "viewing_mode": "preview",
                "expiry": "30", "expires_on": "", "starts_on": "", "version_policy": "fixed", "slug": "",
                "confirm_public": False, "notify_first": False, "watermark": False, "include_subfolders": False,
                "max_opens": "", "allow_upload": False, "show_identity": True}


def _create(artifact: Optional[Artifact], folder: Optional[Folder]):
    target = artifact or folder
    back = (url_for("files.detail", artifact_id=artifact.id) if artifact
            else url_for("shares.folder_page", folder_id=folder.id))
    if artifact is not None and not artifact.current_version_id:
        flash(_t("shares.error.not_published"), "danger")
        return redirect(back)
    from ..services import settings

    form, error = {**DEFAULT_FORM, "label": shares.default_label(artifact, folder),
                   "expiry": str(settings.get("default_expiry"))}, None
    current = db.get(Version, artifact.current_version_id) if artifact is not None else None
    if current is not None and current.preview_state == "unsupported":
        form["viewing_mode"] = "preview_download"   # nothing to view in the browser, so offer the download
    chosen = presets.get_for(g.user, request.args.get("preset", "")) if request.args.get("preset") else None
    if chosen is not None:
        form.update(presets.config_of(chosen))  # choices only; recipients and confirmations are never stored
    if request.method == "POST":
        try:
            data, form = _parse_form()
            share, reveal = shares.create(g.user, cfg(), data, artifact=artifact, folder=folder)
            share.show_identity = form["show_identity"]
            db.commit()
            invited = 0
            if request.form.get("send_invite") == "1" and share.mode in ("email", "email_pin") and mailer.available():
                invited = send_invitations(share, note=request.form.get("invite_message", ""))
            return _detail_page(share, reveal=reveal, created=True, invited=invited)
        except ValidationError as exc:
            db.rollback()
            flags = ("confirm_public", "notify_first", "watermark", "include_subfolders", "allow_upload", "show_identity")
            form = {**DEFAULT_FORM, **{k: request.form.get(k, "") for k in DEFAULT_FORM if k not in flags},
                    **{k: request.form.get(k) == "1" for k in flags if k != "confirm_public"}}
            if form["mode"] == "email" and request.form.get("also_pin") == "1":
                form["mode"] = "email_pin"
            error = _t(exc.key, **exc.params)
    return render_template(
        "admin/share_form.html", target=target, is_folder=folder is not None, form=form, error=error, back=back,
        my_presets=presets.list_for(g.user), chosen_preset=chosen,
        mail_enabled=cfg().mail_enabled, public_allowed=shares.public_allowed(cfg())
        and not (artifact is not None and artifact.restricted_public),
    )


@bp.route("/files/<artifact_id>/shares/new", methods=["GET", "POST"])
@login_required
def new_for_file(artifact_id: str):
    if request.method == "GET" and request.args.get("uploaded") == "1":
        flash(_t("upload.created"), "success")   # arrived straight from the upload queue
    return _create(_artifact(artifact_id), None)


@bp.route("/folders/<folder_id>/shares/new", methods=["GET", "POST"])
@login_required
def new_for_folder(folder_id: str):
    return _create(None, _folder(folder_id))


# The filter chips on the links page. Each groups the states a link can be in.
STATE_FILTERS = ("active", "scheduled", "ended", "revoked", "paused")


def _filter_of(share: Share, state: str) -> str:
    if state == "active" and share.max_opens and share.opens_used >= share.max_opens:
        return "ended"   # the open limit is used up: it works no more, like an expired link
    if state == "expired":
        return "ended"
    if state in ("suspended", "blocked", "unavailable"):
        return "paused"
    return state


@bp.route("/shares")
@login_required
def index():
    rows = [(s, shares.state(s, cfg())) for s in shares.list_for(g.user)]
    query = request.args.get("q", "").strip()
    if query:
        needle = query.casefold()
        rows = [row for row in rows if needle in row[0].label.casefold()
                or needle in (row[0].artifact or row[0].folder).name.casefold()]
    # Counted after the search, so each chip says what clicking it would show.
    groups = [_filter_of(share, state) for share, state in rows]
    counts = {"all": len(rows), **{name: groups.count(name) for name in STATE_FILTERS}}
    wanted = request.args.get("state", "")
    if wanted in STATE_FILTERS:
        rows = [row for row, group in zip(rows, groups) if group == wanted]
    elif wanted:   # an exact state, as the overview links to
        rows = [row for row in rows if row[1] == wanted]
    rows, page_no, pages = paginate(rows)
    return render_template("admin/shares.html", rows=rows, wanted=wanted, my_presets=presets.list_for(g.user),
                           preset_config=presets.config_of, page_no=page_no, pages=pages, query=query,
                           counts=counts, filters=STATE_FILTERS)


def _detail_page(share: Share, reveal: Optional[shares.Reveal] = None, created: bool = False, invited: int = 0):
    """The link page. With `reveal` it also shows new PINs, on this one response only: they are
    never put in a redirect, a cookie or the session."""
    from .manage import _names, who

    events = list(db.scalars(select(ActivityEvent).where(ActivityEvent.share_id == share.id)
                             .order_by(ActivityEvent.occurred_at.desc(), ActivityEvent.id).limit(ACTIVITY_SHOWN)))
    names = _names(events)
    return render_template("admin/share_detail.html", share=share, state=shares.state(share, cfg()),
                           url=share_url(share), recipient_active=shares.recipient_active,
                           watermark=shares.watermark_on(share), mail_enabled=cfg().mail_enabled,
                           reveal=reveal, created=created, invited=invited, events=events, names=names,
                           who=lambda e: who(e, names), activity_shown=ACTIVITY_SHOWN)


ACTIVITY_SHOWN = 20


@bp.route("/shares/<share_id>")
@login_required
def detail(share_id: str):
    return _detail_page(_share(share_id))


@bp.route("/shares/<share_id>/duplicate", methods=["POST"])
@login_required
def duplicate(share_id: str):
    share = _share(share_id)
    here = url_for("shares.detail", share_id=share.id)
    try:
        copy, reveal = shares.duplicate(g.user, cfg(), share, confirm_public=request.form.get("confirm_public") == "1")
        copy.show_identity = share.show_identity
        db.commit()
        return _detail_page(copy, reveal=reveal, created=True)
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
        return redirect(here)


@bp.route("/shares/<share_id>/preset", methods=["POST"])
@login_required
def save_preset(share_id: str):
    share = _share(share_id)
    try:
        presets.save(g.user, request.form.get("name", ""), presets.from_share(share))
        db.commit()
        flash(_t("presets.saved"), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(url_for("shares.detail", share_id=share.id))


@bp.route("/presets/<preset_id>/delete", methods=["POST"])
@login_required
def delete_preset(preset_id: str):
    if not presets.delete(g.user, preset_id):
        abort(404)
    db.commit()
    flash(_t("presets.deleted"), "success")
    return redirect(url_for("shares.index"))


@bp.route("/shares/<share_id>/preview")
@login_required
def preview_as_recipient(share_id: str):
    """Show what a recipient sees, with sample data. Nothing here creates a recipient
    session, a code or a PIN, and no recipient "opened" event is written."""
    share = _share(share_id)
    step = request.args.get("step", "gate")
    here = url_for("shares.detail", share_id=share.id)
    if step == "gate" and share.mode != "public":
        gate_step = "pin" if share.mode == "pin" else request.args.get("gate", "email")
        if gate_step not in ("pin", "email", "code"):
            gate_step = "email"
        from .viewer import gate_identity

        return render_template("gate/gate.html", slug=share.slug, step=gate_step, error=None, mail_available=True,
                               needs_pin_after=share.mode == "email_pin", simulation=True, share_id=share.id,
                               identity=gate_identity(share),
                               next_step={"email": "code", "code": "pin" if share.mode == "email_pin" else "viewer",
                                          "pin": "viewer"}[gate_step])
    if share.folder_id and not request.args.get("file"):
        from .viewer import folder_listing

        files = shares.folder_files(share)
        sizes = {a.id: served[1].size_bytes for a in files if (served := shares.servable(share, a.id))}
        return render_template("gate/folder.html", share=share, folder=share.folder, sizes=sizes,
                               simulation=True, exit_href=here, **folder_listing(share, files))
    served = shares.servable(share, request.args.get("file") or None)
    if served is None:
        flash(_t("shares.simulation_unavailable"), "warning")
        return redirect(here)
    artifact, version = served
    frame_url = lease = None
    if share.viewing_mode != "download" and version.preview_state == "ready":
        lease, token = leases.issue(g.session, artifact, version, "admin_preview")
        frame_url = f"{cfg().content_url}/c/{token}/{leases.frame_path(artifact, version, g.get('theme'))}"
    audit.record("share.simulated", share_id=share.id, artifact_id=artifact.id)
    db.commit()
    sample = {"email": "anna@example.com", "email_pin": "anna@example.com",
              "pin": "Anna ({})".format(_t("watermark.unverified")) if share.pin_strategy == "individual" else _t("watermark.anonymous") + " 1a2b3c4d",
              "public": _t("watermark.anonymous") + " 1a2b3c4d"}[share.mode]
    return render_template(
        "gate/viewer.html", share=share, artifact=artifact, version=version, frame_url=frame_url, lease=lease,
        can_download=share.viewing_mode in ("preview_download", "download"), in_folder=bool(share.folder_id),
        watermark=f"{sample} · {clock.now():%Y-%m-%d}" if shares.watermark_on(share) and frame_url else None,
        simulation=True, exit_href=here,
        renew_url=url_for("files.renew_lease", artifact_id=artifact.id, lease_id=lease.id) if lease else None)


@bp.route("/shares/<share_id>/edit", methods=["POST"])
@login_required
def edit(share_id: str):
    share = _share(share_id)
    form = request.form
    data = shares.ShareUpdate(label=form.get("label", ""), viewing_mode=form.get("viewing_mode", ""),
                              notify_first=form.get("notify_first") == "1", watermark=form.get("watermark") == "1",
                              confirm_public=form.get("confirm_public") == "1")
    try:
        choice = form.get("expiry", "keep")
        if choice == "never":
            data.never_expires = True
        elif choice in EXPIRY_DAYS:
            data.expires_at = clock.now() + timedelta(days=int(choice))
        elif choice == "custom":
            data.expires_at = _end_of_day(form.get("expires_on", ""))
        if form.get("starts_on"):
            data.starts_at = _start_time(form["starts_on"])
        else:
            data.clear_start = True
        limit = _whole_number(form.get("max_opens", "").strip())
        data.max_opens, data.clear_max_opens = limit, limit is None
        shares.edit(g.user, share, data)
        if share.mode != "public":   # a public link has no PIN page, so the form has no such box
            share.show_identity = form.get("show_identity") == "1"
        db.commit()
        flash(_t("shares.saved"), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(url_for("shares.detail", share_id=share.id))


NOTE_MAX = 1000


def _clean_note(text: str) -> str:
    """The sender's own opening lines for an invitation: plain text, no control characters,
    at most a few blank lines, capped in length."""
    text = "".join(ch for ch in text.replace("\r\n", "\n").replace("\r", "\n") if ch == "\n" or ch >= " ")
    lines = [line.rstrip() for line in text.strip().split("\n")]
    kept: list[str] = []
    for line in lines:
        if line or (kept and kept[-1]):
            kept.append(line)
    return "\n".join(kept)[:NOTE_MAX].strip()


def send_invitations(share: Share, only=None, note: str = "") -> int:
    """Email the link to listed recipients. The message never contains a PIN or any content.
    It names the file only when the link shows the name on its PIN page too. Sending it
    grants nothing: only being on the list does.
    `note` replaces the opening line with the sender's own words."""
    note = _clean_note(note)
    targets = shares.invitable(share, only)
    # Caps so the install's mail identity cannot be used to send bulk mail.
    pepper = cfg().credential_pepper
    limits = ((f"invite-user:{g.user.id}", 200), ("invite-install", 1000))
    for key, limit in limits:
        if ratelimit.blocked(pepper, key, limit, 3600):
            return 0
    targets = targets[:200]
    for _recipient in targets:
        for key, _limit in limits:
            ratelimit.hit(pepper, key, 3600)
    url = share_url(share)
    from ..services import settings

    portal = bool(settings.get("link_signin"))   # only point people to the sign-in page when it will let them in
    for recipient in targets:
        recipient.invite_state = "queued"
    db.commit()
    from .viewer import gate_identity

    # The same words as the gate page: the site, the sender and, when the link shows it there, the name.
    identity = gate_identity(share)
    subject = (_t("mail.invite.subject_named", sender=g.user.name, name=identity["name"], site=g.site_name) if identity
               else _t("mail.invite.subject", sender=g.user.name, site=g.site_name))
    shared_line = (_t("gate.shared_title", sender=g.user.name, name=identity["name"]) if identity
                   else _t("mail.invite.note_default", sender=g.user.name))
    for recipient in targets:
        rid = recipient.id
        mailer.send(
            recipient.email_display, subject,
            _t("mail.invite.body_note" if note else "mail.invite.body", message=note, sender=g.user.name, url=url,
               shared=shared_line,
               site=g.site_name, how=_t("mail.invite.how." + share.mode, sender=g.user.name)
               + ("\n" + _t("mail.invite.portal", login=cfg().app_url + url_for("auth.login")) if portal else ""),
               expiry=timezones.stamp(share.expires_at, timezones.site_zone()) if share.expires_at else _t("expiry.never")),
            done=lambda ok, rid=rid: shares.mark_invited(rid, ok))
    if targets:
        audit.record("share.invited", share_id=share.id, artifact_id=share.artifact_id, metadata={"count": len(targets)})
        db.commit()
    return len(targets)


@bp.route("/shares/<share_id>/invite", methods=["POST"])
@login_required
def invite(share_id: str):
    share = _share(share_id)
    here = url_for("shares.detail", share_id=share.id)
    if not mailer.available() or share.mode not in ("email", "email_pin") or shares.state(share, cfg()) not in ("active", "scheduled"):
        flash(_t("shares.invite_unavailable"), "danger")
        return redirect(here)
    only = None
    if request.form.get("recipient_id"):
        only = shares.get_recipient(share, request.form["recipient_id"])
        if only is None:
            abort(404)
    count = send_invitations(share, only)
    flash(_t("shares.invited", count=count) if count else _t("shares.invite_none"), "success" if count else "warning")
    return redirect(here)


@bp.route("/shares/<share_id>/<action>", methods=["POST"])
@login_required
def action(share_id: str, action: str):
    share = _share(share_id)
    here = url_for("shares.detail", share_id=share.id)
    try:
        if action == "revoke":
            shares.revoke(g.user, share)
            flash(_t("shares.revoked"), "success")
        elif action == "restore":
            shares.restore(g.user, cfg(), share, confirm_public=request.form.get("confirm_public") == "1")
            flash(_t("shares.restored"), "success")
        elif action == "rotate-url":
            shares.rotate_url(g.user, share)
            flash(_t("shares.url_rotated"), "success")
        elif action == "rotate-pin":
            pin = shares.rotate_shared_pin(g.user, share)
            db.commit()
            return _detail_page(share, reveal=shares.Reveal(shared_pin=pin))
        elif action == "add-recipients":
            reveal = shares.add_recipients(g.user, cfg(), share, request.form.get("recipients", ""))
            db.commit()
            flash(_t("shares.recipients_added"), "success")
            if reveal.recipient_pins:
                return _detail_page(share, reveal=reveal)
        else:
            abort(404)
        db.commit()
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(here)


@bp.route("/shares/<share_id>/recipients/<recipient_id>/<action>", methods=["POST"])
@login_required
def recipient_action(share_id: str, recipient_id: str, action: str):
    share = _share(share_id)
    recipient = shares.get_recipient(share, recipient_id)
    if recipient is None:
        abort(404)
    here = url_for("shares.detail", share_id=share.id)
    try:
        if action == "revoke":
            shares.revoke_recipient(g.user, share, recipient)
            flash(_t("shares.recipient_revoked", name=recipient.label), "success")
        elif action == "expiry":
            raw = request.form.get("expires_on", "").strip()
            when = _end_of_day(raw) if raw else None
            shares.set_recipient_expiry(g.user, share, recipient, when)
            flash(_t("shares.recipient_expiry_saved", name=recipient.label), "success")
        elif action == "rotate-pin":
            pin = shares.rotate_recipient_pin(g.user, cfg(), share, recipient)
            db.commit()
            return _detail_page(share, reveal=shares.Reveal(recipient_pins=[(recipient.label, pin)]))
        else:
            abort(404)
        db.commit()
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(here)


# --- Folders ---------------------------------------------------------------------------

@bp.route("/folders", methods=["POST"])
@login_required
def folder_create():
    try:
        parent = _folder(request.form["parent_id"]) if request.form.get("parent_id") else None
        folder = folders.create(g.user, request.form.get("name", ""), parent=parent)
        db.commit()
        return redirect(url_for("shares.folder_page", folder_id=folder.id))
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
        return redirect(url_for("files.index"))


@bp.route("/folders/<folder_id>")
@login_required
def folder_page(folder_id: str):
    folder = _folder(folder_id)
    links = [(s, shares.state(s, cfg())) for s in shares.for_folder(folder.id)]
    return render_template("admin/folder.html", folder=folder, files=folders.files_in(folder), links=links,
                           shared=any(state in ("active", "scheduled") for _s, state in links),
                           subfolders=folders.children(folder), trail=folders.path_of(folder),
                           favorite_ids=artifacts.favorite_ids(g.user), folder_tree=folders.tree_for(g.user),
                           can_nest=folders.depth(folder) < folders.MAX_DEPTH and folder.owner_id == g.user.id)


# --- Exposure controls on a file -----------------------------------------------------------

@bp.route("/files/<artifact_id>/move", methods=["POST"])
@login_required
def move(artifact_id: str):
    artifact = _artifact(artifact_id)
    folder_id = request.form.get("folder_id", "")
    folder = _folder(folder_id) if folder_id else None
    try:
        folders.move(g.user, cfg(), artifact, folder, confirm_public=request.form.get("confirm_public") == "1")
        db.commit()
        live = shares.live_folder_links(folder.id, cfg()) if folder else []
        if live and artifact.current_version_id:
            flash(_t("folders.moved_shared", links=", ".join(s.label for s in live)), "warning")
        else:
            flash(_t("folders.moved"), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(url_for("files.detail", artifact_id=artifact.id))


@bp.route("/files/<artifact_id>/<any(restrict, unrestrict, suspend, resume):action>", methods=["POST"])
@login_required
def exposure_action(artifact_id: str, action: str):
    artifact = _artifact(artifact_id)
    if action in ("restrict", "unrestrict"):
        try:
            revoked = shares.set_restricted(g.user, artifact, action == "restrict", cfg=cfg(),
                                            confirm_public=request.form.get("confirm_public") == "1")
        except ValidationError as exc:
            db.rollback()
            flash(_t(exc.key, **exc.params), "danger")
            return redirect(url_for("files.detail", artifact_id=artifact.id))
        flash(_t("files.restricted_on", count=revoked) if action == "restrict" else _t("files.restricted_off"), "success")
    else:
        shares.set_suspended(g.user, artifact, action == "suspend")
        flash(_t("files.suspended_on") if action == "suspend" else _t("files.suspended_off"), "success")
    db.commit()
    return redirect(url_for("files.detail", artifact_id=artifact.id))
