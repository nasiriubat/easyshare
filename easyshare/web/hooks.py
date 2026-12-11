"""Request lifecycle for the trusted application origin: host check, session loading,
CSRF, locale, security headers."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, current_app, g, redirect, request, url_for
from markupsafe import Markup

from ..config import Config
from ..db import db
from ..models import Folder
from ..services import artifacts, auth, errors, folders, settings, shares, stats

CSRF_COOKIE = "es_csrf"
LANG_COOKIE = "es_lang"
THEME_COOKIE = "es_theme"
THEMES = ("system", "light", "dark")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Everything a guest account may request outside the links shared with it (/s/...).
GUEST_ENDPOINTS = {"shared.index", "auth.logout", "auth.set_language", "auth.set_theme", "static", "branding.logo",
                   "branding.theme", "branding.manifest"}
TOTP_SETUP_ENDPOINTS = {"admin.profile", "admin.profile_totp", "admin.profile_password", "auth.logout", "auth.set_language",
                        "auth.set_theme", "static", "branding.theme", "branding.logo", "branding.manifest", None}
ICON_DIR = Path(__file__).parent.parent / "static" / "icons"
_ICON_NAME = re.compile(r"^[a-z0-9-]+$")
_icon_cache: dict[str, str] = {}
KIND_ICONS = {"html": "file-code", "site": "globe", "pdf": "file-text", "docx": "file-text", "image": "image",
              "text": "file-text", "office": "file", "video": "file"}
# The file's own type, from its name's ending, in plain words. Kinds that hold one type only
# need no entry here; the label falls back to the kind's own name.
TYPE_BY_SUFFIX = {
    ".xlsx": "excel", ".xlsm": "excel", ".xls": "excel_old", ".pptx": "powerpoint", ".ppsx": "powerpoint",
    ".ppt": "powerpoint_old", ".doc": "word_old", ".docx": "word", ".odt": "odt", ".ods": "ods", ".odp": "odp",
    ".csv": "csv", ".tsv": "csv", ".md": "markdown", ".markdown": "markdown", ".txt": "text", ".json": "json",
    ".pdf": "pdf", ".zip": "site", ".html": "html", ".htm": "html",
    ".mp4": "video", ".m4v": "video", ".mov": "video", ".webm": "video", ".mkv": "video", ".avi": "video",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image", ".webp": "image", ".svg": "image",
    ".avif": "image",
}


def file_type_label(artifact, say) -> str:
    """Plain name of a file's type. Uses the newest version's original file name."""
    from pathlib import PurePosixPath

    versions = getattr(artifact, "versions", None) or []
    name = versions[0].original_name if versions else ""
    suffix = PurePosixPath(name or "").suffix.lower()
    found = TYPE_BY_SUFFIX.get(suffix)
    if found == "image":
        return say("filetype.image", format=suffix[1:].upper().replace("JPEG", "JPG"))
    if found:
        return say("filetype." + found)
    text = say("kind." + artifact.kind)
    return artifact.kind if text == "kind." + artifact.kind else text


def cfg() -> Config:
    """The configuration for this request, with email from the settings page when .env has none."""
    if "effective_cfg" not in g:
        conf = settings.effective_config(current_app.config["ES"])
        if conf.mail_enabled and not conf.mail_from_name:
            # Emails come from the site's own name, the name people see on its pages.
            from dataclasses import replace

            conf = replace(conf, mail_from_name=settings.get("site_name"))
        g.effective_cfg = conf
    return g.effective_cfg


def session_cookie_name() -> str:
    return "es_session" if cfg().dev else "__Host-es_session"


def set_session_cookie(response, token: str) -> None:
    response.set_cookie(
        session_cookie_name(), token, httponly=True, secure=not cfg().dev, samesite="Lax", path="/"
    )


def clear_session_cookie(response) -> None:
    response.delete_cookie(session_cookie_name(), path="/")


def csrf_token() -> str:
    binding = g.get("session_token") or g.csrf_cookie
    return hmac.new(cfg().secret_key, b"csrf:" + binding.encode(), hashlib.sha256).hexdigest()


def icon(name: str, cls: str = "") -> Markup:
    """Inline a bundled Lucide icon. Names are validated; content comes only from disk."""
    if not _ICON_NAME.match(name):
        return Markup("")
    if name not in _icon_cache:
        path = ICON_DIR / f"{name}.svg"
        svg = path.read_text(encoding="utf-8") if path.is_file() else ""
        svg = re.sub(r"<!--.*?-->", "", svg, flags=re.S).strip()
        svg = re.sub(r'\s(width|height|class)="[^"]*"', "", svg, count=3)
        _icon_cache[name] = svg
    extra = re.sub(r"[^a-zA-Z0-9 _-]", "", cls)
    return Markup(_icon_cache[name].replace("<svg", f'<svg class="icon {extra}" aria-hidden="true"', 1))


def paginate(items: list, size: int = 25) -> tuple[list, int, int]:
    """(items on this page, page number, number of pages) from the `page` query value."""
    pages = max((len(items) + size - 1) // size, 1)
    try:
        page_no = min(max(int(request.args.get("page", 1)), 1), pages)
    except ValueError:
        page_no = 1
    return items[(page_no - 1) * size:page_no * size], page_no, pages


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if g.user is None:
            target = request.full_path.rstrip("?") if request.method == "GET" else None
            return redirect(url_for("auth.login", next=target))
        return view(*args, **kwargs)

    return wrapper


def roles_required(*roles: str):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(*args, **kwargs):
            if g.user.role not in roles:
                abort(403)
            return view(*args, **kwargs)

        return wrapper

    return decorator


def safe_next(target: str | None) -> str | None:
    """Only same-site absolute paths are accepted, so login cannot be an open redirect."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        return None
    return target


def register(app: Flask) -> None:
    translator = app.extensions["translator"]

    @app.before_request
    def _before():
        conf = cfg()
        if request.path == "/healthz":
            g.user = g.session = g.session_token = None
            return "ok\n", 200, {"Content-Type": "text/plain; charset=utf-8"}
        if request.host != conf.app_host:
            abort(400)
        g.request_id = secrets.token_hex(8)
        translator.refresh()
        g.site_name = settings.get("site_name")
        g.user = None
        g.session = None
        g.session_token = None

        token = request.cookies.get(session_cookie_name(), "")
        sess = auth.load_session(token)
        if sess is not None:
            if db.dirty:
                db.commit()  # persist the sliding idle timestamp
            g.session = sess
            g.session_token = token
            if sess.auth_stage == "full":
                g.user = sess.user

        g.csrf_cookie = request.cookies.get(CSRF_COOKIE) or ""
        g.csrf_set = False
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,64}", g.csrf_cookie):
            g.csrf_cookie = secrets.token_urlsafe(24)
            g.csrf_set = True

        accept = request.accept_languages.best_match(translator.locales)
        g.locale = translator.pick(
            g.user.locale if g.user else None, request.cookies.get(LANG_COOKIE), accept
        )
        theme = g.user.theme if g.user else request.cookies.get(THEME_COOKIE, "system")
        g.theme = theme if theme in THEMES else "system"

        # A guest account reaches its own page, the links shared with it and sign-out. Nothing else:
        # this one check is what keeps every page for files, links, users and settings closed to it.
        if (g.user is not None and g.user.role == "guest" and request.endpoint not in GUEST_ENDPOINTS
                and not request.path.startswith(("/api/", "/s/"))):
            if request.method in SAFE_METHODS:
                return redirect(url_for("shared.index"))
            abort(403)

        # When the owner requires two-factor sign-in, accounts without it can only set it up.
        # Guests are exempt: they have no password to protect and prove their address by email each time.
        if (g.user is not None and g.user.role != "guest" and not g.user.totp_enabled and settings.get("require_totp")
                and request.endpoint not in TOTP_SETUP_ENDPOINTS and not request.path.startswith(("/api/", "/s/"))):
            g.must_enroll = True
            if request.method in SAFE_METHODS:
                return redirect(url_for("admin.profile") + "#two-factor")
            abort(403)

        if request.method not in SAFE_METHODS and not request.path.startswith("/api/"):
            origin = request.headers.get("Origin")
            if origin is not None and origin != conf.app_origin:
                abort(403)
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
            if not sent or not hmac.compare_digest(sent, csrf_token()):
                abort(403)

    @app.after_request
    def _after(response):
        conf = cfg()
        if g.get("csrf_set"):
            response.set_cookie(
                CSRF_COOKIE, g.csrf_cookie, httponly=True, secure=not conf.dev, samesite="Lax", path="/"
            )
        # A response that set its own policy (downloads and QR images carry "sandbox") keeps it.
        response.headers.setdefault("Content-Security-Policy", (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            f"font-src 'self'; connect-src 'self'; frame-src {conf.content_origin}; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        ))
        response.headers["X-Content-Type-Options"] = "nosniff"
        # same-origin, not no-referrer: the latter makes browsers send "Origin: null" on
        # form posts, which would defeat the Origin check above.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        if not conf.dev:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if not request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.teardown_appcontext
    def _teardown(exc):
        if exc is not None:
            db.rollback()
        db.remove()

    def _now():
        from .. import clock

        return clock.now()

    def _zone_label() -> str:
        from .. import clock, timezones

        return timezones.abbreviation(clock.now(), _zone())

    @app.context_processor
    def _context():
        def t(key: str, **params) -> str:
            return translator.translate(g.get("locale", "en"), key, **params)

        def event_label(code: str) -> str:
            """Plain-language name of an activity event, or the code itself if it has none."""
            text = translator.translate(g.get("locale", "en"), "event." + code)
            return code if text == "event." + code else text

        def reason_label(code: str) -> str:
            text = translator.translate(g.get("locale", "en"), "reason." + code)
            return code.replace("_", " ") if text == "reason." + code else text

        def crumb_trail(artifact=None, folder=None, share=None, last=None) -> list[tuple[str, str]]:
            """Where a page sits: All files / folders / file / link. Each step is (name, address)."""
            if share is not None:
                artifact, folder = share.artifact, share.folder
            steps = [(t("nav.files"), url_for("files.index"))]
            home = folder or (db.get(Folder, artifact.folder_id) if artifact is not None and artifact.folder_id else None)
            if home is not None:
                steps += [(step.name, url_for("shares.folder_page", folder_id=step.id)) for step in folders.path_of(home)]
            if artifact is not None:
                steps.append((artifact.name, url_for("files.detail", artifact_id=artifact.id)))
            if share is not None:
                steps.append((share.label, url_for("shares.detail", share_id=share.id)))
            if last:
                steps.append((last, ""))
            return steps

        return {
            "t": t,
            "crumb_trail": crumb_trail,
            "link_opens": lambda rows: stats.link_opens([share.id for share, _state in rows]),
            "event_label": event_label,
            "reason_label": reason_label,
            "csrf_token": csrf_token,
            "icon": icon,
            "current_user": g.get("user"),
            "locale": g.get("locale", "en"),
            "locales": [(code, translator.name(code)) for code in translator.locales],
            "theme": g.get("theme", "system"),
            "site_name": g.get("site_name", "Easy Share"),
            "site_footer": settings.get("footer") if "site_name" in g else "",
            "has_logo": settings.logo_path(cfg()).is_file() if "site_name" in g else False,
            "totp_required": bool(settings.get("require_totp")) if "site_name" in g else False,
            "kind_icon": KIND_ICONS.get,
            "zone_name": lambda: _zone_label(),
            "now_utc": _now,
            "theme_color": (settings.get("accent") or "#0f766e") if "site_name" in g else "#0f766e",
            "nav_folders": (lambda: folders.tree_for(g.user)) if g.get("user") else (lambda: []),
            "nav_shared": (lambda: len(shares.shared_with(g.user, cfg()))) if g.get("user") else (lambda: 0),
            "nav_errors": errors.count if g.get("user") and g.user.role in ("owner", "admin") else (lambda: 0),
            "nav_trash": (lambda: len(artifacts.list_trash(g.user))) if g.get("user") else (lambda: 0),
        }

    @app.template_filter("filesize")
    def _filesize(value):
        size = float(value or 0)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024

    def _zone():
        """The zone this request shows times in: the signed-in person's, else the installation's."""
        if "tz" not in g:
            from .. import timezones

            g.tz = timezones.zone_for(g.get("user")) if "site_name" in g else timezones.zone(None)
        return g.tz

    def _say(key, **params):
        return translator.translate(g.get("locale", "en"), key, **params)

    @app.template_filter("day")
    def _day(value):
        from .. import timezones

        return timezones.day(value, _zone())

    @app.template_filter("ago")
    def _ago(value):
        """A time the way people say it: "just now", "3 days ago", "in 30 days", "tomorrow".
        Further than a week back or two months ahead, it is the date. Days are counted in the
        reader's time zone, so "yesterday" means their yesterday."""
        if not value:
            return "—"
        from .. import clock, timezones

        tz = _zone()
        now = clock.now()
        seconds = (now - value).total_seconds()
        days = (timezones.local(now, tz).date() - timezones.local(value, tz).date()).days
        if seconds >= 0:
            if seconds < 60:
                return _say("time.just_now")
            if seconds < 3600:
                return _say("time.minutes_ago", n=int(seconds // 60))
            if days == 0:
                return _say("time.hours_ago", n=int(seconds // 3600))
            if days == 1:
                return _say("time.yesterday")
            if days < 7:
                return _say("time.days_ago", n=days)
            return timezones.day(value, tz)
        ahead, days = -seconds, -days
        if ahead < 3600:
            return _say("time.in_minutes", n=max(round(ahead / 60), 1))
        if days == 0:
            return _say("time.in_hours", n=int(ahead // 3600))
        if days == 1:
            return _say("time.tomorrow")
        if days <= 60:
            return _say("time.in_days", n=days)
        return timezones.day(value, tz)

    @app.template_filter("dt")
    def _dt(value):
        """The exact time in the reader's zone, with the zone's short name: 2026-12-11 14:05 EET."""
        from .. import timezones

        return timezones.stamp(value, _zone())

    @app.template_filter("local_input")
    def _local_input(value, fmt="%Y-%m-%d"):
        """A stored time as the value of a date or datetime-local field, in the reader's zone."""
        from .. import timezones

        return timezones.local(value, _zone()).strftime(fmt) if value else ""

    @app.template_filter("file_type")
    def _file_type(artifact):
        """The real type in plain words: "Excel workbook", "Image (PNG)", not "Excel or PowerPoint"."""
        return file_type_label(artifact, _say)
