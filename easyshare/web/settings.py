"""Settings, branding and languages in the browser."""
from __future__ import annotations

import json

from flask import Blueprint, Response, abort, current_app, flash, g, redirect, render_template, request, send_file, url_for

from .. import timezones
from ..db import db
from ..i18n import DEFAULT_LOCALE, valid_code
from ..services import PermissionDenied, ValidationError, audit, mail, maintenance, settings
from .hooks import cfg, roles_required

bp = Blueprint("settings", __name__, url_prefix="/admin")
branding = Blueprint("branding", __name__, url_prefix="/branding")
PAGE = 40
IMPORT_MAX = 512 * 1024


def _t(key: str, **params) -> str:
    return current_app.extensions["translator"].translate(g.locale, key, **params)


def _translator():
    return current_app.extensions["translator"]


@bp.errorhandler(PermissionDenied)
def _denied(_exc):
    db.rollback()
    return render_template("errors/error.html", code=403), 403


# --- Branding assets (public: the sign-in page and recipient pages use them) ---------------

@branding.route("/theme.css")
def theme():
    response = Response(settings.theme_css(), mimetype="text/css")
    response.headers["Cache-Control"] = "no-cache"
    return response


@branding.route("/logo.png")
def logo():
    path = settings.logo_path(cfg())
    if not path.is_file():
        abort(404)
    response = send_file(path, mimetype="image/png")
    response.headers["Cache-Control"] = "no-cache"
    return response


@branding.route("/manifest.webmanifest")
def manifest():
    """Lets a phone put the site on its home screen under the site's own name and colour.
    There is no service worker: nothing, and above all no signed-in page, is kept offline."""
    accent = settings.get("accent") or "#0f766e"
    name = settings.get("site_name")
    body = {
        "name": name, "short_name": name[:12], "start_url": "/admin/", "scope": "/", "display": "standalone",
        "background_color": "#f5f6f7", "theme_color": accent,
        "icons": [{"src": url_for("static", filename=f"icons/app-{size}.png"), "sizes": f"{size}x{size}",
                   "type": "image/png", "purpose": purpose}
                  for size, purpose in ((192, "any"), (512, "any"), (512, "maskable"))],
    }
    response = Response(json.dumps(body, ensure_ascii=False), mimetype="application/manifest+json")
    response.headers["Cache-Control"] = "no-cache"
    return response


# --- Settings (owner; admins see the parts they may use) ----------------------------------------

TABS = ("branding", "sharing", "email", "integrations", "system")


def _back(tab: str) -> str:
    return url_for("settings.page") + "#" + tab


@bp.route("/settings")
@roles_required("owner", "admin")
def page(new_webhook_secret: str = ""):
    """Tabs: Branding, Sharing and sign-in, Email, Integrations, System. An admin who is not the
    owner sees only System, which leads to Languages and the error log."""
    from ..services import errors

    if g.user.role != "owner":
        return render_template("admin/settings.html", limited=True, error_total=errors.count(), tab="system")
    conf = cfg()
    return render_template(
        "admin/settings.html", limited=False, values=settings.get_all(), new_webhook_secret=new_webhook_secret,
        env_public=current_app.config["ES"].allow_public, mail=conf,
        mail_env=settings.mail_from_env(current_app.config["ES"]), error_total=errors.count(),
        checks=maintenance.diagnostics(conf), version=current_app.config.get("ES_VERSION", ""),
        tab="integrations" if new_webhook_secret else "branding", zones=timezones.COMMON,
    )


def _save(changes: dict, message: str, tab: str = "branding"):
    try:
        settings.update(g.user, changes)
        db.commit()
        flash(_t(message), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(_back(tab))


@bp.route("/settings/branding", methods=["POST"])
@roles_required("owner")
def save_branding():
    """The Branding tab in one save: name, colour, footer and, if chosen, a new or no logo.
    Nothing is kept when any part is refused."""
    form = request.form
    try:
        changes = {"site_name": form.get("site_name", ""), "accent": form.get("accent_text", "") or "",
                   "footer": form.get("footer", "")}
        if "timezone" in form:
            changes["timezone"] = form.get("timezone", "")
        settings.update(g.user, changes)
        item = request.files.get("logo")
        if form.get("remove_logo") == "1":
            settings.remove_logo(g.user, cfg())
        elif item is not None and item.filename:
            settings.set_logo(g.user, cfg(), item.read(settings.LOGO_MAX_BYTES + 1))
        db.commit()
        flash(_t("settings.saved"), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(_back("branding"))


@bp.route("/settings/general", methods=["POST"])
@roles_required("owner")
def save_general():
    form = request.form
    return _save({"site_name": form.get("site_name", ""), "accent": form.get("accent_text", "") or "",
                  "footer": form.get("footer", "")}, "settings.saved")


@bp.route("/settings/sharing", methods=["POST"])
@roles_required("owner")
def save_sharing():
    form = request.form
    return _save({"allow_public": form.get("allow_public") == "1", "require_totp": form.get("require_totp") == "1",
                  "link_signin": form.get("link_signin") == "1",
                  "default_expiry": form.get("default_expiry", "30")},
                 "settings.saved", "sharing")


@bp.route("/settings/retention", methods=["POST"])
@roles_required("owner")
def save_retention():
    form = request.form
    return _save({"activity_retention": form.get("activity_retention", "365"),
                  "error_retention": form.get("error_retention", "90")}, "settings.saved", "system")


@bp.route("/settings/webhook", methods=["POST"])
@roles_required("owner")
def save_webhook():
    from ..services import webhooks

    form = request.form
    try:
        secret = webhooks.save(g.user, current_app.config["ES"], form.get("webhook_url", ""),
                               form.get("webhook_enabled") == "1", new_secret=form.get("new_secret") == "1")
        db.commit()
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
        return redirect(_back("integrations"))
    if secret is None:
        flash(_t("settings.saved"), "success")
        return redirect(_back("integrations"))
    # The secret is shown on this one response and never again; it is not put in a redirect or a cookie.
    g.pop("settings", None)
    return page(new_webhook_secret=secret)


@bp.route("/settings/logo", methods=["POST"])
@roles_required("owner")
def save_logo():
    try:
        if request.form.get("remove") == "1":
            settings.remove_logo(g.user, cfg())
        else:
            item = request.files.get("logo")
            settings.set_logo(g.user, cfg(), item.read(settings.LOGO_MAX_BYTES + 1) if item else b"")
        db.commit()
        flash(_t("settings.saved"), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(_back("branding"))


@bp.route("/settings/email", methods=["POST"])
@roles_required("owner")
def save_email():
    try:
        settings.update_mail(g.user, current_app.config["ES"], request.form)
        db.commit()
        flash(_t("settings.saved"), "success")
    except ValidationError as exc:
        db.rollback()
        flash(_t(exc.key, **exc.params), "danger")
    return redirect(_back("email"))


@bp.route("/settings/test-email", methods=["POST"])
@roles_required("owner")
def test_email():
    """Send a test message to the owner's own address and report what the mail server said."""
    conf = cfg()
    custom = current_app.extensions.get("mail_sender")
    subject, body = _t("mail.test.subject", site=g.site_name), _t("mail.test.body", site=g.site_name)
    try:
        if custom is not None:
            custom(g.user.email_display, subject, body)
        else:
            mail.send_mail(conf, g.user.email_display, subject, body)
        audit.record("settings.test_email")
        flash(_t("settings.test_sent", email=g.user.email_display), "success")
    except Exception as exc:  # the class name only: server replies can contain addresses
        audit.record("settings.test_email", result="error", reason_code=type(exc).__name__)
        flash(_t("settings.test_failed", reason=str(exc) if isinstance(exc, mail.MailError) else type(exc).__name__), "danger")
    db.commit()
    return redirect(_back("email"))


# --- Languages (owner and admins) ---------------------------------------------------------------

@bp.route("/languages")
@roles_required("owner", "admin")
def languages():
    tr = _translator()
    rows = [{"code": code, "name": tr.name(code), "bundled": code in tr.bundled, "done": tr.completeness(code),
             "edited": len([k for k in tr.overrides(code) if k != "_name"])} for code in tr.locales]
    return render_template("admin/languages.html", rows=rows)


@bp.route("/languages", methods=["POST"])
@roles_required("owner", "admin")
def language_add():
    tr = _translator()
    code, name = request.form.get("code", "").strip(), " ".join(request.form.get("name", "").split())
    if not valid_code(code) or code in tr.catalogs or not name or len(name) > 60:
        flash(_t("languages.error.code"), "danger")
        return redirect(url_for("settings.languages"))
    tr.save_overrides(code, {"_name": name})
    audit.record("language.added", metadata={"code": code})
    db.commit()
    return redirect(url_for("settings.language", code=code))


def _known(code: str):
    tr = _translator()
    if not valid_code(code) or code not in tr.catalogs:
        abort(404)
    return tr


@bp.route("/languages/<code>")
@roles_required("owner", "admin")
def language(code: str):
    tr = _known(code)
    english = tr.bundled[DEFAULT_LOCALE]
    current, edits = tr.catalogs[code], tr.overrides(code)
    query, missing = request.args.get("q", "").strip().lower(), request.args.get("missing") == "1"
    keys = [k for k in sorted(english) if k != "_name"]
    if query:
        keys = [k for k in keys if query in k.lower() or query in english[k].lower() or query in current.get(k, "").lower()]
    if missing:
        keys = [k for k in keys if k not in current]
    try:
        page_no = max(int(request.args.get("page", 1)), 1)
    except ValueError:
        page_no = 1
    shown = keys[(page_no - 1) * PAGE:page_no * PAGE]
    rows = [{"key": k, "english": english[k], "value": current.get(k, ""), "edited": k in edits,
             "missing": k not in current} for k in shown]
    return render_template("admin/language.html", code=code, name=tr.name(code), rows=rows, query=query, missing=missing,
                           page_no=page_no, pages=max((len(keys) + PAGE - 1) // PAGE, 1), total=len(keys),
                           done=tr.completeness(code), bundled=code in tr.bundled)


def _apply(tr, code: str, incoming: dict[str, str]) -> tuple[int, list[str]]:
    """Merge validated values into the locale's overrides. A value equal to the bundled
    text, or empty, removes the override."""
    edits = tr.overrides(code)
    bundled = tr.bundled.get(code, {})
    changed, rejected = 0, []
    for key, value in incoming.items():
        value = value.replace("\r\n", "\n").strip()
        if value == "" or value == bundled.get(key):
            if key in edits and key != "_name":
                del edits[key]
                changed += 1
            continue
        problem = tr.check_value(key, value)
        if problem:
            rejected.append(key)
            continue
        if edits.get(key) != value:
            edits[key] = value
            changed += 1
    tr.save_overrides(code, edits)
    return changed, rejected


@bp.route("/languages/<code>", methods=["POST"])
@roles_required("owner", "admin")
def language_save(code: str):
    tr = _known(code)
    incoming = {name[2:]: value for name, value in request.form.items() if name.startswith("v:")}
    changed, rejected = _apply(tr, code, incoming)
    audit.record("language.edited", metadata={"code": code, "changed": changed})
    db.commit()
    if rejected:
        flash(_t("languages.rejected", keys=", ".join(rejected[:8])), "danger")
    else:
        flash(_t("languages.saved", count=changed), "success")
    return redirect(request.form.get("back") if str(request.form.get("back", "")).startswith(f"/admin/languages/{code}")
                    else url_for("settings.language", code=code))


@bp.route("/languages/<code>/export")
@roles_required("owner", "admin")
def language_export(code: str):
    tr = _known(code)
    response = Response(json.dumps(tr.catalogs[code], ensure_ascii=False, indent=1, sort_keys=True), mimetype="application/json")
    response.headers["Content-Disposition"] = f'attachment; filename="easyshare-{code}.json"'
    return response


@bp.route("/languages/<code>/import", methods=["POST"])
@roles_required("owner", "admin")
def language_import(code: str):
    tr = _known(code)
    item = request.files.get("file")
    raw = item.read(IMPORT_MAX + 1) if item else b""
    try:
        if not raw or len(raw) > IMPORT_MAX:
            raise ValueError
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
            raise ValueError
    except (ValueError, UnicodeDecodeError):
        flash(_t("languages.error.file"), "danger")
        return redirect(url_for("settings.language", code=code))
    changed, rejected = _apply(tr, code, data)
    audit.record("language.imported", metadata={"code": code, "changed": changed, "rejected": len(rejected)})
    db.commit()
    flash(_t("languages.imported", count=changed, rejected=len(rejected)), "warning" if rejected else "success")
    return redirect(url_for("settings.language", code=code))


@bp.route("/languages/<code>/delete", methods=["POST"])
@roles_required("owner", "admin")
def language_delete(code: str):
    tr = _known(code)
    removed = tr.remove_locale(code)
    audit.record("language.removed" if removed else "language.reset", metadata={"code": code})
    db.commit()
    flash(_t("languages.removed") if removed else _t("languages.reset"), "success")
    return redirect(url_for("settings.languages"))
