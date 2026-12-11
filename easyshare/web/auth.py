"""Sign-in, sign-out, second factor, one-time account links and display preferences."""
from __future__ import annotations

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from sqlalchemy import select

from ..db import db
from ..models import User
from ..services import ValidationError, audit, auth, ratelimit, settings, users
from . import mailer
from .hooks import (
    LANG_COOKIE,
    THEME_COOKIE,
    THEMES,
    cfg,
    clear_session_cookie,
    safe_next,
    set_session_cookie,
)

bp = Blueprint("auth", __name__)


def _translate(key: str, **params) -> str:
    from flask import current_app

    return current_app.extensions["translator"].translate(g.locale, key, **params)


def _client() -> str:
    return request.remote_addr or "unknown"


def link_signin_on() -> bool:
    """Emailed sign-in links need a working mail server and the owner's setting."""
    return mailer.available() and bool(settings.get("link_signin"))


def _home(user: User) -> str:
    return url_for("shared.index") if user.role == "guest" else url_for("admin.overview")


@bp.route("/")
def index():
    return redirect(url_for("files.index"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(_home(g.user))
    next_url = safe_next(request.values.get("next"))
    if request.method == "GET":
        return render_template("auth/login.html", next_url=next_url, error=None, can_reset=mailer.available(), can_link=link_signin_on())

    pepper = cfg().credential_pepper
    email = request.form.get("email", "")
    norm = auth.normalize_email(email)
    limits = [
        (f"login-ip:{_client()}", 20, 300),
        (f"login:{_client()}:{norm}", 10, 900),
        (f"login-email:{norm}", 200, 3600),
    ]
    if any(ratelimit.blocked(pepper, key, limit, window) for key, limit, window in limits):
        abort(429)

    user = auth.authenticate(email, request.form.get("password", ""))
    if user is None:
        for key, _limit, window in limits:
            ratelimit.hit(pepper, key, window)
        audit.record("auth.login", actor_type="anonymous", result="denied", reason_code="bad_credentials")
        db.commit()
        return render_template("auth/login.html", next_url=next_url, error=_translate("login.invalid"),
                               can_reset=mailer.available(), can_link=link_signin_on()), 401

    if g.session is not None:
        auth.revoke_session(g.session)
    stage = "totp_pending" if user.totp_enabled else "full"
    token = auth.start_session(user, stage=stage)
    if stage == "full":
        audit.record("auth.login", actor_user_id=user.id)
        target = next_url or _home(user)
    else:
        target = url_for("auth.totp", next=next_url)
    db.commit()
    response = redirect(target)
    set_session_cookie(response, token)
    return response


@bp.route("/login/link", methods=["GET", "POST"])
def link_request():
    """Ask for a one-time sign-in link by email: the way in for people without a password.

    A link is sent to a guest or publisher account, and to any address that something is
    shared with (its guest account is made when the link is used). Owner and admin accounts
    never get one. The page answers the same way in every case and sends in the background,
    so neither its content nor its timing shows which addresses are known."""
    if not link_signin_on():
        abort(404)
    if g.user is not None:
        return redirect(_home(g.user))
    if request.method == "GET":
        return render_template("auth/link.html", sent=False)

    pepper = cfg().credential_pepper
    email = request.form.get("email", "")
    norm = auth.normalize_email(email)
    limits = [(f"link-ip:{_client()}", 5, 900), (f"link-email:{norm}", 3, 3600)]
    if any(ratelimit.blocked(pepper, key, limit, window) for key, limit, window in limits):
        abort(429)
    for key, _limit, window in limits:
        ratelimit.hit(pepper, key, window)

    token = users.issue_login_link(email)
    if token is not None:
        audit.record("auth.link_requested", actor_type="anonymous")
        url = f"{cfg().app_url}{url_for('auth.link_use', token=token)}"
        mailer.send(email.strip(), _translate("mail.link.subject", site=g.site_name),
                    _translate("mail.link.body", url=url, site=g.site_name,
                               minutes=int(users.LOGIN_LINK_TTL.total_seconds() // 60)))
    else:
        audit.record("auth.link_requested", actor_type="anonymous", result="denied", reason_code="not_eligible")
    db.commit()
    return render_template("auth/link.html", sent=True)


@bp.route("/login/link/<token>", methods=["GET", "POST"])
def link_use(token: str):
    """Opening the emailed link shows a button; pressing it signs in. The extra step keeps
    mail scanners that open every link from using it up, and it works exactly once."""
    row = users.find_login_link(token) if link_signin_on() else None
    if row is None:
        return render_template("auth/link_invalid.html", can_link=link_signin_on()), 410
    if request.method == "GET":
        return render_template("auth/link_confirm.html", email=row.email_display)

    user = users.consume_login_link(token)
    if user is None:
        audit.record("auth.login", actor_type="anonymous", result="denied", reason_code="link_refused")
        db.commit()
        return render_template("auth/link_invalid.html", can_link=link_signin_on()), 410
    if g.session is not None:
        auth.revoke_session(g.session)
    stage = "totp_pending" if user.totp_enabled else "full"
    session_token = auth.start_session(user, stage=stage, method="email_link")
    if stage == "full":
        audit.record("auth.login", actor_user_id=user.id, metadata={"method": "email_link"})
    db.commit()
    response = redirect(_home(user) if stage == "full" else url_for("auth.totp"))
    set_session_cookie(response, session_token)
    return response


@bp.route("/login/forgot", methods=["GET", "POST"])
def forgot():
    """Ask for a reset link by email. Offered only when this install can send email.

    The answer is the same whether or not the address has an account, and the message is
    sent on a background thread, so neither the page nor its timing reveals who has one.
    The link is the same one-time link an administrator can issue: it sets a new password,
    signs out other sessions, and leaves two-factor sign-in in place."""
    if not mailer.available():
        abort(404)
    if g.user is not None:
        return redirect(url_for("admin.overview"))
    if request.method == "GET":
        return render_template("auth/forgot.html", sent=False)

    pepper = cfg().credential_pepper
    norm = auth.normalize_email(request.form.get("email", ""))
    limits = [(f"forgot-ip:{_client()}", 5, 900), (f"forgot-email:{norm}", 3, 3600)]
    if any(ratelimit.blocked(pepper, key, limit, window) for key, limit, window in limits):
        abort(429)
    for key, _limit, window in limits:
        ratelimit.hit(pepper, key, window)

    user = db.scalar(select(User).where(User.email_norm == norm)) if norm else None
    if user is not None and user.status == "active" and user.password_hash:
        token = users.issue_account_token(user, "reset")
        audit.record("auth.reset_requested", actor_type="anonymous", metadata={"target": user.id})
        url = f"{cfg().app_url}{url_for('auth.account_token', token=token)}"
        mailer.send(user.email_display, _translate("mail.reset.subject", site=g.site_name),
                    _translate("mail.reset.body", url=url, hours=int(users.RESET_TTL.total_seconds() // 3600), site=g.site_name))
    else:
        audit.record("auth.reset_requested", actor_type="anonymous", result="denied", reason_code="no_account")
    db.commit()
    return render_template("auth/forgot.html", sent=True)


@bp.route("/login/verify", methods=["GET", "POST"])
def totp():
    sess = g.session
    if sess is None or sess.auth_stage != "totp_pending":
        return redirect(url_for("auth.login"))
    next_url = safe_next(request.values.get("next"))
    if request.method == "GET":
        return render_template("auth/totp.html", next_url=next_url, error=None)

    pepper = cfg().credential_pepper
    user = sess.user
    key, user_key = f"totp:{sess.id}", f"totp-user:{user.id}"
    if ratelimit.blocked(pepper, key, 5, 300) or ratelimit.blocked(pepper, user_key, 10, 900):
        abort(429)
    code = request.form.get("code", "").strip()
    method = "password+totp"
    ok = auth.verify_totp(cfg(), user, code)
    if not ok and auth.use_recovery_code(cfg(), user, code):
        ok, method = True, "password+recovery"
    if not ok:
        ratelimit.hit(pepper, key, 300)
        ratelimit.hit(pepper, user_key, 900)
        audit.record("auth.second_factor", actor_user_id=user.id, result="denied", reason_code="bad_code")
        db.commit()
        return render_template("auth/totp.html", next_url=next_url, error=_translate("totp.invalid")), 401

    auth.revoke_session(sess)
    token = auth.start_session(user, stage="full", method=method)
    audit.record("auth.login", actor_user_id=user.id, metadata={"method": method})
    db.commit()
    response = redirect(next_url or url_for("admin.overview"))
    set_session_cookie(response, token)
    return response


@bp.route("/logout", methods=["POST"])
def logout():
    if g.session is not None:
        auth.revoke_session(g.session)
        audit.record("auth.logout", actor_user_id=g.session.user_id)
        db.commit()
    response = redirect(url_for("auth.login"))
    clear_session_cookie(response)
    return response


@bp.route("/account/<token>", methods=["GET", "POST"])
def account_token(token: str):
    row = users.find_account_token(token)
    if row is None:
        return render_template("auth/token_invalid.html"), 404
    error = None
    if request.method == "POST":
        password = request.form.get("password", "")
        if password != request.form.get("password_confirm", ""):
            error = _translate("password.mismatch")
        else:
            try:
                user = users.consume_account_token(token, password)
                if user.status != "active":
                    db.commit()
                    flash(_translate("account.password_saved"), "success")
                    return redirect(url_for("auth.login"))
                # Whoever holds the one-time link has just chosen the password, so asking for
                # it again proves nothing. Two-factor sign-in is still asked for.
                if g.session is not None:
                    auth.revoke_session(g.session)
                stage = "totp_pending" if user.totp_enabled else "full"
                session_token = auth.start_session(user, stage=stage, method="account_link")
                if stage == "full":
                    audit.record("auth.login", actor_user_id=user.id, metadata={"method": "account_link"})
                db.commit()
                flash(_translate("account.signed_in" if stage == "full" else "account.password_saved_code"), "success")
                response = redirect(url_for("admin.overview") if stage == "full" else url_for("auth.totp"))
                set_session_cookie(response, session_token)
                return response
            except ValidationError as exc:
                db.rollback()
                error = _translate(exc.key, **exc.params)
    return render_template("auth/set_password.html", purpose=row.purpose, error=error)


@bp.route("/prefs/language", methods=["POST"])
def set_language():
    from flask import current_app

    code = request.form.get("locale", "")
    back = safe_next(request.form.get("next")) or url_for("auth.index")
    response = redirect(back)
    if code in current_app.extensions["translator"].locales:
        if g.user is not None:
            g.user.locale = code
            db.commit()
        response.set_cookie(LANG_COOKIE, code, max_age=31536000, secure=not cfg().dev, samesite="Lax", httponly=True)
    return response


@bp.route("/prefs/theme", methods=["POST"])
def set_theme():
    theme = request.form.get("theme", "")
    back = safe_next(request.form.get("next")) or url_for("auth.index")
    response = redirect(back)
    if theme in THEMES:
        if g.user is not None:
            g.user.theme = theme
            db.commit()
        response.set_cookie(THEME_COOKIE, theme, max_age=31536000, secure=not cfg().dev, samesite="Lax", httponly=True)
    return response
