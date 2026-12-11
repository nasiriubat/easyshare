"""Easy Share trusted application (admin UI, recipient gate, API)."""
from __future__ import annotations

from typing import Optional

from flask import Flask, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config, load_config
from .db import bind, make_engine
from .i18n import Translator

__version__ = "0.1.0"


def create_app(config: Optional[Config] = None) -> Flask:
    cfg = config or load_config()
    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    app = Flask(__name__)
    app.config.update(
        ES=cfg,
        SECRET_KEY=cfg.secret_key,
        SESSION_COOKIE_NAME="es_flash",
        SESSION_COOKIE_SECURE=not cfg.dev,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        MAX_CONTENT_LENGTH=cfg.max_upload_mb * 1024 * 1024,
    )
    if cfg.trusted_proxies:
        n = cfg.trusted_proxies
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=n, x_proto=n, x_host=n)

    engine = make_engine(cfg.db_path)
    app.extensions["engine"] = engine
    bind(engine)
    app.extensions["translator"] = Translator(cfg.data_dir / "locales")

    from .web import admin, api, auth, files, hooks, manage, settings, shared, shares, viewer

    hooks.register(app)
    app.register_blueprint(auth.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(files.bp)
    app.register_blueprint(shares.bp)
    app.register_blueprint(viewer.bp)
    app.register_blueprint(manage.bp)
    app.register_blueprint(shared.bp)
    app.register_blueprint(api.bp)
    app.register_blueprint(settings.bp)
    app.register_blueprint(settings.branding)
    app.config["ES_VERSION"] = __version__

    from flask import got_request_exception

    from .services import errors

    def _log_exception(_sender, exception, **_extra):
        errors.record_exception("app", exception)

    got_request_exception.connect(_log_exception, app, weak=False)

    for code in (400, 403, 404, 405, 413, 429, 500):
        app.register_error_handler(code, _error_page(code))
    return app


def _error_page(code: int):
    def handler(exc):
        from flask import request

        if request.path.startswith("/api/"):
            from .web.api import json_error_for

            return json_error_for(exc)
        return render_template("errors/error.html", code=code), code

    return handler
