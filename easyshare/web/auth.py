"""Sign-in, sign-out, second factor, one-time account links and display preferences."""
from __future__ import annotations

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from ..db import db
from ..services import ValidationError, audit, auth, ratelimit, users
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


@bp.route("/")
def index():
    return redirect(url_for("files.index"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("admin.overview"))
    next_url = safe_next(request.values.get("next"))
    if request.method == "GET":
        return render_template("auth/login.html", next_url=next_url, error=None)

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
        return render_template("auth/login.html", next_url=next_url, error=_translate("login.invalid")), 401

    if g.session is not None:
        auth.revoke_session(g.session)
    stage = "totp_pending" if user.totp_enabled else "full"
    token = auth.start_session(user, stage=stage)
    if stage == "full":
        audit.record("auth.login", actor_user_id=user.id)
        target = next_url or url_for("admin.overview")
    else:
        target = url_for("auth.totp", next=next_url)
    db.commit()
    response = redirect(target)
    set_session_cookie(response, token)
    return response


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
                users.consume_account_token(token, password)
                db.commit()
                flash(_translate("account.password_saved"), "success")
                return redirect(url_for("auth.login"))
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
