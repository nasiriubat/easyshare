"""Content gateway: the only place uploaded bytes are served, on a separate origin.

It has no admin routes, no cookies and no sessions of its own. Access is by lease in the
URL path, re-authorized on every request. Every response carries a CSP `sandbox`, so
uploaded HTML runs in an opaque origin even when the URL is opened directly.
"""
from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Optional

from flask import Flask, abort, current_app, request, send_file
from werkzeug.security import safe_join

from .config import Config, load_config
from .db import bind, db, make_engine
from .services import leases
from .services.uploads import version_dir

MIME_OVERRIDES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".wasm": "application/wasm",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".map": "application/json",
}


VENDOR_DIR = Path(__file__).parent / "static" / "vendor"
VIEWER_DIR = Path(__file__).parent / "static" / "viewer"
PDF_VIEWER_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Document</title>
<link rel="stylesheet" href="/_viewer/pdf.css">
</head>
<body>
<p id="status" role="status">Loading…</p>
<div id="pages" data-file="file" data-error="This document could not be displayed."
     data-page-label="Page {n} of {total}"></div>
<script type="module" src="/_viewer/pdf.js"></script>
</body>
</html>
"""


IMAGE_VIEWER_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Image</title>
<style>
html, body { height: 100%; margin: 0; }
body { display: flex; align-items: center; justify-content: center; background: #eef0f3; }
body.dark { background: #15171c; }
@media (prefers-color-scheme: dark) { body:not(.light) { background: #15171c; } }
img { max-width: 100%; max-height: 100%; object-fit: contain; display: block; }
</style>
</head>
<body class="__THEME__">
<img src="file" alt="">
</body>
</html>
"""


def content_csp(cfg: Config) -> str:
    host = cfg.content_origin
    return (
        f"default-src 'none'; script-src 'unsafe-inline' {host}; style-src 'unsafe-inline' {host}; "
        f"img-src {host} data: blob:; font-src {host} data:; media-src {host} blob:; "
        "connect-src 'none'; object-src 'none'; frame-src 'none'; worker-src 'none'; "
        f"form-action 'none'; base-uri 'none'; frame-ancestors {cfg.app_origin}; sandbox allow-scripts"
    )


def create_content_app(config: Optional[Config] = None) -> Flask:
    cfg = config or load_config()
    app = Flask("easyshare.content", static_folder=None)
    app.config["ES"] = cfg
    app.url_map.merge_slashes = False  # no redirects: odd paths are simply not found
    engine = make_engine(cfg.db_path)
    app.extensions["engine"] = engine
    bind(engine)
    csp = content_csp(cfg)

    @app.before_request
    def _host_check():
        if request.path == "/healthz":
            return "ok\n", 200, {"Content-Type": "text/plain; charset=utf-8"}
        if request.host != cfg.content_host:
            abort(404)

    @app.after_request
    def _headers(response):
        # The PDF viewer page sets a policy of its own (same sandbox, one extra permission).
        response.headers.setdefault("Content-Security-Policy", csp)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=(), clipboard-read=(), display-capture=()"
        )
        # The lease in the path is the capability and no cookies exist here, so an
        # uncredentialed wildcard adds no access. It lets module scripts and fonts load
        # inside the opaque sandbox origin.
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers.pop("Set-Cookie", None)
        return response

    @app.teardown_appcontext
    def _teardown(_exc):
        db.remove()

    @app.errorhandler(404)
    @app.errorhandler(405)
    @app.errorhandler(400)
    def _not_found(_exc):
        return "Not found\n", 404, {"Content-Type": "text/plain; charset=utf-8"}

    from flask import got_request_exception

    from .services import errors

    def _log_exception(_sender, exception, **_extra):
        errors.record_exception("content", exception)

    got_request_exception.connect(_log_exception, app, weak=False)

    @app.route("/c/<token>/", defaults={"relpath": ""}, methods=["GET", "HEAD"])
    @app.route("/c/<token>/<path:relpath>", methods=["GET", "HEAD"])
    def serve(token: str, relpath: str):
        lease = leases.resolve(token, current_app.config["ES"])
        if lease is None:
            abort(404)
        version = lease.version
        root = version_dir(current_app.config["ES"], version.storage_key)

        if version.artifact.kind in ("html", "site"):
            target = _bundle_file(root / "bundle", relpath or version.entry_path or "index.html")
            if target is None:
                abort(404)
            mime = MIME_OVERRIDES.get(target.suffix.lower()) or mimetypes.guess_type(target.name)[0]
            return send_file(target, mimetype=mime or "application/octet-stream", conditional=True)

        if version.artifact.kind == "image" and relpath == "__image":
            theme = request.args.get("theme")
            page = IMAGE_VIEWER_PAGE.replace("__THEME__", theme if theme in ("light", "dark") else "")
            return current_app.response_class(page, mimetype="text/html")
        if version.artifact.kind in ("image", "pdf") and relpath == "file":
            return send_file(root / "original", mimetype=version.mime, conditional=True)
        if version.artifact.kind == "docx" and version.preview_state == "ready":
            # A Word document is only ever shown as the PDF made by the isolated converter.
            preview = root / "preview.pdf"
            if relpath == "file" and preview.is_file():
                return send_file(preview, mimetype="application/pdf", conditional=True)
        if version.artifact.kind in ("pdf", "docx") and relpath == "__viewer" and (
                version.artifact.kind == "pdf" or version.preview_state == "ready"):
            # Our own viewer page. It may fetch exactly one thing: this lease's PDF.
            conf = current_app.config["ES"]
            response = current_app.response_class(PDF_VIEWER_PAGE, mimetype="text/html")
            response.headers["Content-Security-Policy"] = csp.replace(
                "connect-src 'none'", f"connect-src {conf.content_origin}/c/{token}/file")
            return response
        abort(404)

    @app.route("/_pdfjs/<any('pdf.min.mjs', 'pdf.worker.min.mjs'):name>")
    def pdfjs_asset(name: str):
        return send_file(VENDOR_DIR / "pdfjs" / name, mimetype="text/javascript")

    @app.route("/_viewer/<any('pdf.js', 'pdf.css'):name>")
    def viewer_asset(name: str):
        return send_file(VIEWER_DIR / name, mimetype="text/javascript" if name.endswith(".js") else "text/css")

    return app


def _bundle_file(bundle: Path, relpath: str) -> Optional[Path]:
    if "\\" in relpath or "\x00" in relpath:
        return None
    joined = safe_join(str(bundle), relpath)
    if joined is None:
        return None
    target = Path(joined)
    if target.is_dir():
        target = target / "index.html"
    try:
        resolved = target.resolve(strict=True)
    except OSError:
        return None
    if bundle.resolve() not in resolved.parents or not resolved.is_file():
        return None
    return resolved
