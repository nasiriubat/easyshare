"""Workspace pages: overview, users and profile."""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

import segno
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for
from markupsafe import Markup
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .. import clock, timezones
from ..db import db
from ..models import ActivityEvent, User
from ..security import password_problem, verify_password
from ..services import PermissionDenied, ValidationError, audit, auth, notifications, ratelimit, stats, users
from .hooks import cfg, login_required, paginate, roles_required

bp = Blueprint("admin", __name__, url_prefix="/admin")


def _t(key: str, **params) -> str:
    return current_app.extensions["translator"].translate(g.locale, key, **params)


@bp.errorhandler(PermissionDenied)
def _denied(_exc):
    db.rollback()
    return render_template("errors/error.html", code=403), 403


@bp.route("/")
@login_required
def overview():
    events = select(ActivityEvent).order_by(ActivityEvent.occurred_at.desc()).limit(8)
    if g.user.role not in ("owner", "admin"):
        events = events.where(ActivityEvent.actor_user_id == g.user.id)
    from .manage import _names, who

    rows = list(db.scalars(events))
    names = _names(rows)
    numbers = stats.overview(g.user, cfg())
    return render_template("admin/overview.html", stats=numbers, events=rows, names=names,
                           who=lambda e: who(e, names), setup=_setup_steps(numbers),
                           refused=notifications.alerted_links(g.user, clock.now() - timedelta(days=1)))


SETUP_COOKIE = "es_setup_hidden"


def _setup_steps(numbers: dict) -> Optional[list[tuple[str, bool, str, str]]]:
    """The first-run checklist: (key, done, address, button) per step. None once every step
    is done or the person hid it."""
    if request.cookies.get(SETUP_COOKIE) == g.user.id:
        return None
    from ..models import Share

    steps = []
    if g.user.role == "owner":
        steps.append(("email", cfg().mail_enabled, url_for("settings.page") + "#email", "setup.email_go"))
    steps.append(("upload", numbers["files"] > 0, url_for("files.upload"), "setup.upload_go"))
    made = db.scalar(select(func.count()).select_from(Share).where(Share.creator_id == g.user.id)) or 0
    steps.append(("link", made > 0, url_for("files.index"), "setup.link_go"))
    return None if all(done for _key, done, _href, _label in steps) else steps


@bp.route("/setup/hide", methods=["POST"])
@login_required
def hide_setup():
    """Hide the first-run checklist for this person in this browser."""
    response = redirect(url_for("admin.overview"))
    response.set_cookie(SETUP_COOKIE, g.user.id, max_age=365 * 24 * 3600, httponly=True, secure=not cfg().dev,
                        samesite="Lax", path="/admin")
    return response


# --- Users ------------------------------------------------------------------

@bp.route("/users")
@roles_required("owner", "admin")
def user_list():
    query = request.args.get("q", "").strip().lower()
    role = request.args.get("role", "")
    status = request.args.get("status", "")
    rows = users.visible_users(g.user)
    if query:
        rows = [u for u in rows if query in u.name.lower() or query in u.email_norm]
    if role:
        rows = [u for u in rows if u.role == role]
    if status:
        rows = [u for u in rows if u.status == status]
    rows, page_no, pages = paginate(rows)
    return render_template(
        "admin/users.html", users=rows, query=query, role=role, status=status, page_no=page_no, pages=pages,
        can_manage=lambda u: users.can_manage(g.user, u),
    )


@bp.route("/users/new", methods=["GET", "POST"])
@roles_required("owner", "admin")
def user_new():
    roles = users.assignable_roles(g.user)
    error = None
    form = {"email": "", "name": "", "role": "publisher"}
    if request.method == "POST":
        form = {k: request.form.get(k, "") for k in form}
        try:
            user, token = users.create_user(g.user, form["email"], form["name"], form["role"])
            db.commit()
            if token is None:   # a guest has no password to choose: they sign in by emailed link
                flash(_t("users.guest_created", name=user.name), "success")
                return redirect(url_for("admin.user_list"))
            return render_template("admin/user_link.html", user=user, purpose="setup",
                                   link=url_for("auth.account_token", token=token, _external=True))
        except ValidationError as exc:
            db.rollback()
            error = _t(exc.key, **exc.params)
    return render_template("admin/user_form.html", user=None, form=form, roles=roles, error=error)


def _target(user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        abort(404)
    return user


@bp.route("/users/<user_id>", methods=["GET", "POST"])
@roles_required("owner", "admin")
def user_edit(user_id: str):
    target = _target(user_id)
    if not users.can_manage(g.user, target):
        abort(403)
    roles = users.assignable_roles(g.user)
    error = None
    form = {"email": target.email_display, "name": target.name, "role": target.role}
    if request.method == "POST":
        form["name"] = request.form.get("name", "")
        form["role"] = request.form.get("role", "")
        try:
            users.update_user(g.user, target, form["name"], form["role"])
            db.commit()
            flash(_t("users.saved"), "success")
            return redirect(url_for("admin.user_list"))
        except ValidationError as exc:
            db.rollback()
            error = _t(exc.key, **exc.params)
    return render_template("admin/user_form.html", user=target, form=form, roles=roles, error=error)


@bp.route("/users/<user_id>/access", methods=["GET", "POST"])
@roles_required("owner", "admin")
def user_access(user_id: str):
    """What a person can open because links name their address, and one button to take it all back."""
    from ..services import shares
    from .hooks import cfg

    target = _target(user_id)
    if not users.can_manage(g.user, target):
        abort(403)
    if request.method == "POST":
        count = shares.revoke_all_for(g.user, target.email_norm)
        users.revoke_sessions(g.user, target)
        db.commit()
        flash(_t("users.access_removed", name=target.name, count=count), "success")
        return redirect(url_for("admin.user_access", user_id=target.id))
    rows = [(share, recipient, shares.state(share, cfg())) for share, recipient in shares.grants_for(target.email_norm)]
    return render_template("admin/user_access.html", user=target, rows=rows)


@bp.route("/users/<user_id>/transfer", methods=["GET", "POST"])
@roles_required("owner")
def user_transfer(user_id: str):
    """Hand over ownership. Needs the owner's password again, and a current code if the
    owner uses two-factor sign-in."""
    target = _target(user_id)
    error = None
    if request.method == "POST":
        if not _reauth(request.form.get("current_password", ""),
                       request.form.get("code", "") if g.user.totp_enabled else None):
            audit.record("owner.transfer", result="denied", reason_code="reauth_failed", metadata={"to": target.id})
            db.commit()
            error = _t("users.transfer_reauth")
        else:
            try:
                users.transfer_ownership(g.user, target)
                db.commit()
                flash(_t("users.transferred", name=target.name), "success")
                return redirect(url_for("auth.login"))
            except ValidationError as exc:
                db.rollback()
                error = _t(exc.key, **exc.params)
            except IntegrityError:  # a second submission arrived while the first was finishing
                db.rollback()
                return redirect(url_for("auth.login"))
    return render_template("admin/user_transfer.html", target=target, error=error), (200 if not error else 422)


@bp.route("/users/<user_id>/<action>", methods=["POST"])
@roles_required("owner", "admin")
def user_action(user_id: str, action: str):
    target = _target(user_id)
    if action == "suspend":
        users.suspend(g.user, target)
        flash(_t("users.suspended", name=target.name), "success")
    elif action == "reactivate":
        users.reactivate(g.user, target)
        flash(_t("users.reactivated", name=target.name), "success")
    elif action == "sessions":
        users.revoke_sessions(g.user, target)
        flash(_t("users.sessions_revoked", name=target.name), "success")
    elif action == "delete":
        name = target.name
        try:
            users.delete_user(g.user, target)
            flash(_t("users.deleted", name=name), "success")
        except ValidationError as exc:
            db.rollback()
            flash(_t(exc.key, **exc.params), "danger")
            return redirect(url_for("admin.user_list"))
    elif action == "reset":
        token = users.reset_link(g.user, target)
        db.commit()
        return render_template("admin/user_link.html", user=target, purpose="reset",
                               link=url_for("auth.account_token", token=token, _external=True))
    else:
        abort(404)
    db.commit()
    return redirect(url_for("admin.user_list"))


# --- Profile ----------------------------------------------------------------

def _reauth(password: str, code: Optional[str] = None) -> bool:
    """Re-check the signed-in user's password (and a current code when one is asked for).
    Limited to five failures per fifteen minutes per account, wherever it is used."""
    pepper = cfg().credential_pepper
    key = f"reauth:{g.user.id}"
    if ratelimit.blocked(pepper, key, 5, 900):
        abort(429)
    ok = verify_password(g.user.password_hash, password)
    if ok and code is not None:
        ok = auth.verify_totp(cfg(), g.user, code) or auth.use_recovery_code(cfg(), g.user, code)
    if not ok:
        ratelimit.hit(pepper, key, 900)
        audit.record("auth.reauth", result="denied", reason_code="bad_password_or_code")
    return ok


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name or len(name) > 200:
            flash(_t("users.error.name"), "danger")
        else:
            g.user.name = name
            choice = request.form.get("digest", g.user.digest)
            if choice in ("off", "daily", "weekly") and choice != g.user.digest:
                g.user.digest, g.user.digest_sent_at = choice, None
            zone = request.form.get("timezone", "").strip()
            if zone and not timezones.valid(zone):
                db.rollback()
                flash(_t("settings.error.timezone"), "danger")
                return redirect(url_for("admin.profile"))
            if "timezone" in request.form:
                g.user.timezone = zone or None   # empty: use the installation's zone
            db.commit()
            flash(_t("profile.saved"), "success")
        return redirect(url_for("admin.profile"))
    from ..services import settings

    return render_template("admin/profile.html", sessions=auth.list_sessions(g.user), describe=auth.describe_agent,
                           zones=timezones.COMMON, site_zone=settings.get("timezone"))


@bp.route("/profile/sessions", methods=["POST"])
@login_required
def profile_sessions():
    """Sign out one other session, or all of them. The session making the request always stays."""
    chosen = request.form.get("session", "")
    if chosen:
        mine = {sess.id: sess for sess in auth.list_sessions(g.user)}
        if chosen in mine and chosen != g.session.id:
            auth.revoke_session(mine[chosen])
            audit.record("auth.session_ended", actor_user_id=g.user.id)
            flash(_t("profile.session_ended"), "success")
    else:
        count = auth.revoke_user_sessions(g.user.id, except_id=g.session.id)
        audit.record("auth.sessions_ended", actor_user_id=g.user.id, metadata={"count": count})
        flash(_t("profile.sessions_ended", count=count), "success")
    db.commit()
    return redirect(url_for("admin.profile") + "#sessions")


@bp.route("/profile/password", methods=["POST"])
@login_required
def profile_password():
    current = request.form.get("current_password", "")
    new = request.form.get("password", "")
    if not _reauth(current):
        flash(_t("profile.wrong_password"), "danger")
    elif new != request.form.get("password_confirm", ""):
        flash(_t("password.mismatch"), "danger")
    elif password_problem(new):
        flash(_t(password_problem(new)), "danger")
    else:
        users.set_password(g.user, new, keep_session_id=g.session.id)
        audit.record("user.password_changed")
        flash(_t("profile.password_changed"), "success")
    db.commit()
    return redirect(url_for("admin.profile"))


@bp.route("/profile/two-factor", methods=["GET", "POST"])
@login_required
def profile_totp():
    conf = cfg()
    if request.method == "POST":
        action = request.form.get("action", "")
        if action in ("start", "disable"):
            # Turning two-factor off needs a current code as well, so a stolen password is not enough.
            code = request.form.get("code", "") if action == "disable" else None
            if not _reauth(request.form.get("current_password", ""), code):
                db.commit()
                flash(_t("profile.wrong_password_or_code") if action == "disable" else _t("profile.wrong_password"), "danger")
                return redirect(url_for("admin.profile"))
            if action == "disable":
                auth.disable_totp(g.user)
                audit.record("user.totp_disabled")
                db.commit()
                flash(_t("totp.disabled"), "success")
                return redirect(url_for("admin.profile"))
            auth.begin_totp_enrollment(conf, g.user)
            db.commit()
            return redirect(url_for("admin.profile_totp"))
        if action == "confirm":
            codes = auth.confirm_totp_enrollment(conf, g.user, request.form.get("code", ""))
            if codes is None:
                db.rollback()
                flash(_t("totp.invalid"), "danger")
                return redirect(url_for("admin.profile_totp"))
            auth.revoke_user_sessions(g.user.id, except_id=g.session.id)
            audit.record("user.totp_enabled")
            db.commit()
            return render_template("admin/recovery_codes.html", codes=codes)
        abort(400)

    secret = auth.pending_totp_secret(conf, g.user)
    if not secret:
        return redirect(url_for("admin.profile"))
    uri = auth.provisioning_uri(g.user, secret, "Easy Share")
    qr = segno.make(uri, error="m").svg_inline(scale=4, border=2, dark="#000", light="#fff")
    return render_template("admin/totp_setup.html", secret=secret, qr=Markup(qr))
