"""Recipient side of a share link: gate, verification, viewer, folder index, download.

Nothing about the shared file (title, name, type, recipients) is rendered before the
visitor is authorized, and every "not available" reason looks the same from outside.
"""
from __future__ import annotations

import tempfile
import zipfile
from pathlib import PurePosixPath
from typing import Optional

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, send_file, url_for
from sqlalchemy import select

from .. import clock
from ..db import db
from ..models import ContentLease, Session, Share
from ..services import audit, leases, ratelimit, shares, uploads
from . import mailer
from .hooks import cfg

bp = Blueprint("viewer", __name__, url_prefix="/s")


def _t(key: str, **params) -> str:
    return current_app.extensions["translator"].translate(g.locale, key, **params)


def _cookie_name(share: Share) -> str:
    return ("pgv_" if cfg().dev else "__Host-pgv_") + share.id


def _set_cookie(response, share: Share, token: str):
    response.set_cookie(_cookie_name(share), token, httponly=True, secure=not cfg().dev, samesite="Lax", path="/")
    return response


def _unavailable():
    """One neutral answer for unknown, revoked, expired, scheduled and suspended links."""
    return render_template("gate/unavailable.html"), 404


def _load(slug: str) -> Optional[Share]:
    share = db.scalar(select(Share).where(Share.slug == slug))
    if share is None or shares.state(share, cfg()) != "active":
        return None
    return share


def _session(share: Share) -> Optional[Session]:
    return shares.load_viewer_session(request.cookies.get(_cookie_name(share), ""), share)


def _client() -> str:
    return request.remote_addr or "unknown"


def _event(name: str, share: Share, session: Optional[Session] = None, **kw) -> None:
    audit.record(name, actor_type="recipient", share_id=share.id,
                 artifact_id=kw.pop("artifact_id", share.artifact_id),
                 recipient_id=session.recipient_id if session else None,
                 session_ref=session.pseudonym if session else None, **kw)


def _sender():
    """Sends the sign-in code. Delivery happens off the request (see mailer)."""
    def send(to: str, code: str) -> None:
        mailer.send(to, _t("mail.otp.subject", site=g.site_name),
                    _t("mail.otp.body", code=code, minutes=5, site=g.site_name))

    return send


def _gate(share: Share, session: Optional[Session], error: Optional[str] = None, status: int = 200):
    if share.mode == "pin":
        step = "pin"
    elif session is not None and session.auth_stage == "pin_pending":
        step = "pin"
    elif session is not None and session.auth_stage == "preauth" and session.auth_method == "otp_requested":
        step = "code"
    else:
        step = "email"
    return render_template("gate/gate.html", slug=share.slug, step=step, error=error,
                           mail_available=cfg().mail_enabled, needs_pin_after=share.mode == "email_pin"), status


# --- Landing -------------------------------------------------------------------------

@bp.route("/<slug>")
def landing(slug: str):
    share = _load(slug)
    if share is None:
        return _unavailable()
    session = _session(share)
    if share.mode == "public" and session is None:
        key = f"pub-session:{share.id}:{_client()}"
        if ratelimit.blocked(cfg().credential_pepper, key, 60, 300):
            abort(429)
        ratelimit.hit(cfg().credential_pepper, key, 300)
        if not shares.claim_open(share):
            return _used_up(share)
        token = shares.start_viewer_session(share, "full", "public")
        db.commit()
        return _set_cookie(redirect(url_for("viewer.landing", slug=slug)), share, token)
    if session is not None and session.auth_stage == "full":
        if share.folder_id:
            return _folder_index(share, session)
        return _view(share, session, None)
    if shares.used_up(share):
        return _used_up(share)     # nobody new gets in; people already inside finish their visit
    admitted = _admit_account(share, session)
    if admitted is not None:
        return admitted
    _event("share.gate", share, session)
    db.commit()
    return _gate(share, session)


def _used_up(share: Share):
    """The link's open limit is reached: the same neutral page as any link that does not work."""
    _event("share.auth", share, None, result="denied", reason_code="open_limit")
    db.commit()
    return _unavailable()


def _admit_account(share: Share, session: Optional[Session]):
    """Someone signed in to this site whose address is on the link's list skips the emailed
    code: their sign-in already proved the address. A PIN, if the link has one, is still asked."""
    user = g.get("user")
    if user is None or share.mode not in ("email", "email_pin") or (session is not None and session.auth_stage != "preauth"):
        return None
    recipient = shares.recipient_for(share, user.email_norm)
    if recipient is None:
        return None
    if session is not None:
        session.revoked_at = clock.now()
    stage = "pin_pending" if share.mode == "email_pin" else "full"
    if stage == "full" and not shares.claim_open(share):
        return _used_up(share)
    token = shares.start_viewer_session(share, stage, "email_account", recipient=recipient)
    audit.record("share.auth", actor_type="recipient", share_id=share.id, artifact_id=share.artifact_id,
                 recipient_id=recipient.id, metadata={"auth": "email_account", "complete": stage == "full"})
    db.commit()
    return _set_cookie(redirect(url_for("viewer.landing", slug=share.slug)), share, token)


@bp.route("/<slug>/f/<artifact_id>")
def folder_file(slug: str, artifact_id: str):
    share = _load(slug)
    if share is None or not share.folder_id:
        return _unavailable()
    session = _session(share)
    if session is None or session.auth_stage != "full":
        return redirect(url_for("viewer.landing", slug=slug))
    return _view(share, session, artifact_id)


def folder_listing(share: Share, files: list) -> dict:
    """Template values for a folder link's page: files ordered by subfolder, then name."""
    paths = shares.folder_paths(share, files)
    ordered = sorted(files, key=lambda a: (paths[a.id].lower(), a.name.lower()))
    return {"files": ordered, "paths": paths,
            "can_download_all": share.viewing_mode in ("preview_download", "download") and bool(files)}


DOWNLOAD_ALL_MAX_BYTES = 2 * 1024 * 1024 * 1024


def _archive_name(taken: set, folder: str, filename: str) -> str:
    """A safe, unique path inside the ZIP: cleaned names only, never a path of the uploader's."""
    parts = [uploads.clean_name(part).replace("/", "_") for part in folder.split("/") if part]
    stem, suffix = PurePosixPath(uploads.clean_name(filename)).stem, PurePosixPath(uploads.clean_name(filename)).suffix
    for number in range(1, 10000):
        name = "/".join(parts + [f"{stem}{'' if number == 1 else f' ({number})'}{suffix}"])
        if name.lower() not in taken:
            taken.add(name.lower())
            return name
    raise RuntimeError("could not name an archive member")


@bp.route("/<slug>/download-all")
def download_all(slug: str):
    """Every file of a folder link as one ZIP. Same rule as a single download: the link
    must allow downloading, and each file is the version the link serves right now."""
    share = _load(slug)
    if share is None or not share.folder_id:
        return _unavailable()
    session = _session(share)
    if session is None or session.auth_stage != "full":
        return redirect(url_for("viewer.landing", slug=slug))
    if share.viewing_mode not in ("preview_download", "download"):
        _event("share.download", share, session, result="denied", reason_code="preview_only")
        db.commit()
        abort(403)
    key = f"zip:{session.id}"
    if ratelimit.blocked(cfg().credential_pepper, key, 10, 600):
        abort(429)
    ratelimit.hit(cfg().credential_pepper, key, 600)

    files = shares.folder_files(share)
    paths = shares.folder_paths(share, files)
    served = [(a, shares.servable(share, a.id)) for a in files]
    served = [(a, pair[1]) for a, pair in served if pair is not None]
    if not served:
        return _unavailable()
    if sum(version.size_bytes for _a, version in served) > DOWNLOAD_ALL_MAX_BYTES:
        abort(413)
    staging = cfg().data_dir / "staging"
    staging.mkdir(parents=True, exist_ok=True, mode=0o700)
    spool = tempfile.TemporaryFile(dir=staging)   # unnamed: gone as soon as the response is sent
    taken: set = set()
    # Stored, not compressed: most shared files are compressed already, and it keeps the server light.
    with zipfile.ZipFile(spool, "w", zipfile.ZIP_STORED, allowZip64=True) as archive:
        for artifact, version in served:
            archive.write(uploads.version_dir(cfg(), version.storage_key) / "original",
                          _archive_name(taken, paths[artifact.id], version.original_name))
    spool.seek(0)
    _event("share.download_all", share, session, metadata={"files": len(served)})
    db.commit()
    response = send_file(spool, mimetype="application/zip", as_attachment=True,
                         download_name=uploads.clean_name(share.folder.name) + ".zip")
    response.headers["Content-Security-Policy"] = "sandbox"
    return response


def _folder_index(share: Share, session: Session):
    files = shares.folder_files(share)
    sizes = {a.id: served[1].size_bytes for a in files if (served := shares.servable(share, a.id))}
    _event("share.folder_opened", share, session)
    db.commit()
    return render_template("gate/folder.html", share=share, folder=share.folder, sizes=sizes,
                           **folder_listing(share, files))


def _view(share: Share, session: Session, artifact_id: Optional[str]):
    served = shares.servable(share, artifact_id)
    if served is None:
        return _unavailable()
    artifact, version = served
    can_download = share.viewing_mode in ("preview_download", "download")
    frame_url = lease = None
    if share.viewing_mode != "download" and version.preview_state == "ready":
        lease, token = leases.issue(session, artifact, version, "view", share_id=share.id)
        frame_url = f"{cfg().content_url}/c/{token}/{leases.frame_path(artifact, version, g.get('theme'))}"
    # One "open" per authorized viewer response; asset requests are not counted.
    _event("share.opened", share, session, artifact_id=artifact.id, version_id=version.id,
           metadata={"auth": session.auth_method})
    who, kind = shares.viewer_identity(session)
    first = shares.note_first_open(share, session)
    db.commit()
    if first and share.notify_first and mailer.available():
        mailer.send(share.creator.email_display, _t("mail.opened.subject", label=share.label),
                    _t("mail.opened.body", label=share.label, who=who or _t("watermark.anonymous"),
                       identity=_t("activity.identity." + kind), time=clock.now().strftime("%Y-%m-%d %H:%M UTC"),
                       site=g.site_name))
    watermark = None
    if shares.watermark_on(share) and frame_url:
        shown = who if kind == "verified" else (f"{who} ({_t('watermark.unverified')})" if kind == "unverified"
                                                else f"{_t('watermark.anonymous')} {who}")
        watermark = f"{shown} · {clock.now():%Y-%m-%d}"
    return render_template("gate/viewer.html", share=share, artifact=artifact, version=version,
                           frame_url=frame_url, lease=lease, can_download=can_download,
                           in_folder=bool(share.folder_id), watermark=watermark)


# --- Verification --------------------------------------------------------------------

@bp.route("/<slug>/pin", methods=["POST"])
def verify_pin(slug: str):
    share = _load(slug)
    if share is None or share.mode not in ("pin", "email_pin"):
        return _unavailable()
    session = _session(share)
    if share.mode == "email_pin" and (session is None or session.auth_stage != "pin_pending"):
        # The PIN step is unreachable until the email step succeeded for this browser.
        return redirect(url_for("viewer.landing", slug=slug))

    pepper = cfg().credential_pepper
    limits = [(f"pin:{share.id}:{_client()}", 5, 300), (f"pin-share:{share.id}", 500, 900)]
    if any(ratelimit.blocked(pepper, key, limit, window) for key, limit, window in limits):
        return _gate(share, session, _t("gate.too_many"), 429)

    bound = session.recipient if share.mode == "email_pin" else None
    ok, recipient = shares.verify_pin(cfg(), share, request.form.get("pin", ""), bound_recipient=bound)
    if not ok:
        for key, _limit, window in limits:
            ratelimit.hit(pepper, key, window)
        _event("share.auth", share, session, result="denied", reason_code="bad_pin")
        db.commit()
        return _gate(share, session, _t("gate.bad_pin"), 401)

    if share.mode == "email_pin":
        method = session.auth_method + "+pin_" + share.pin_strategy
        recipient = session.recipient
    else:
        method = "pin_" + share.pin_strategy
    if not shares.claim_open(share):
        return _used_up(share)
    if session is not None:
        session.revoked_at = session.revoked_at or clock.now()
    token = shares.start_viewer_session(share, "full", method, recipient=recipient)
    audit.record("share.auth", actor_type="recipient", share_id=share.id, artifact_id=share.artifact_id,
                 recipient_id=recipient.id if recipient else None, metadata={"auth": method})
    db.commit()
    return _set_cookie(redirect(url_for("viewer.landing", slug=slug)), share, token)


@bp.route("/<slug>/email", methods=["POST"])
def request_code(slug: str):
    share = _load(slug)
    if share is None or share.mode not in ("email", "email_pin"):
        return _unavailable()
    if not cfg().mail_enabled:
        # Fail closed: without email there is no way to verify, and no weaker fallback.
        return _gate(share, None, _t("gate.mail_off"), 503)

    pepper = cfg().credential_pepper
    key = f"otp-ip:{share.id}:{_client()}"
    allowed = not ratelimit.blocked(pepper, key, 10, 900)
    session = _session(share)
    token = None
    if session is None or session.auth_stage != "preauth":
        if not allowed:
            return _gate(share, None, _t("gate.too_many"), 429)
        token = shares.start_viewer_session(share, "preauth", "none")
        session = shares.load_viewer_session(token, share)

    if allowed:
        ratelimit.hit(pepper, key, 900)
        shares.request_otp(cfg(), share, session, request.form.get("email", ""), _sender(), client=_client())
    session.auth_method = "otp_requested"
    db.commit()
    response = redirect(url_for("viewer.landing", slug=slug))
    return _set_cookie(response, share, token) if token else response


@bp.route("/<slug>/code", methods=["POST"])
def verify_code(slug: str):
    share = _load(slug)
    if share is None or share.mode not in ("email", "email_pin"):
        return _unavailable()
    session = _session(share)
    if session is None or session.auth_stage != "preauth":
        return redirect(url_for("viewer.landing", slug=slug))

    pepper = cfg().credential_pepper
    key = f"otp-verify:{session.id}"
    if ratelimit.blocked(pepper, key, 10, 900):
        return _gate(share, session, _t("gate.too_many"), 429)
    recipient = shares.verify_otp(cfg(), share, session, request.form.get("code", ""))
    if recipient is None:
        ratelimit.hit(pepper, key, 900)
        _event("share.auth", share, session, result="denied", reason_code="bad_code")
        db.commit()
        return _gate(share, session, _t("gate.bad_code"), 401)

    stage = "pin_pending" if share.mode == "email_pin" else "full"
    if stage == "full" and not shares.claim_open(share):
        return _used_up(share)
    session.revoked_at = clock.now()
    token = shares.start_viewer_session(share, stage, "email_otp", recipient=recipient)
    audit.record("share.auth", actor_type="recipient", share_id=share.id, artifact_id=share.artifact_id,
                 recipient_id=recipient.id, metadata={"auth": "email_otp", "complete": stage == "full"})
    db.commit()
    return _set_cookie(redirect(url_for("viewer.landing", slug=slug)), share, token)


@bp.route("/<slug>/restart", methods=["POST"])
@bp.route("/<slug>/exit", methods=["POST"])
def leave(slug: str):
    """Start over with another address, or sign out of the link."""
    share = db.scalar(select(Share).where(Share.slug == slug))
    if share is None:
        return _unavailable()
    session = _session(share)
    if session is not None:
        session.revoked_at = clock.now()
        db.commit()
    # Someone signed in to the site would be let straight back in, so they return to their list.
    response = redirect(url_for("shared.index") if g.get("user") is not None else url_for("viewer.landing", slug=slug))
    response.delete_cookie(_cookie_name(share), path="/")
    return response


# --- Download and lease renewal ----------------------------------------------------------

@bp.route("/<slug>/download")
@bp.route("/<slug>/f/<artifact_id>/download")
def download(slug: str, artifact_id: Optional[str] = None):
    share = _load(slug)
    if share is None:
        return _unavailable()
    session = _session(share)
    if session is None or session.auth_stage != "full":
        return redirect(url_for("viewer.landing", slug=slug))
    served = shares.servable(share, artifact_id)
    if served is None:
        return _unavailable()
    if share.viewing_mode not in ("preview_download", "download"):
        _event("share.download", share, session, result="denied", reason_code="preview_only",
               artifact_id=served[0].id)
        db.commit()
        abort(403)
    artifact, version = served
    _event("share.download", share, session, artifact_id=artifact.id, version_id=version.id)
    db.commit()
    response = send_file(uploads.version_dir(cfg(), version.storage_key) / "original",
                         mimetype="application/octet-stream", as_attachment=True,
                         download_name=uploads.clean_name(version.original_name))
    response.headers["Content-Security-Policy"] = "sandbox"
    return response


@bp.route("/<slug>/lease/<lease_id>/renew", methods=["POST"])
def renew(slug: str, lease_id: str):
    share = _load(slug)
    session = _session(share) if share else None
    lease = db.get(ContentLease, lease_id)
    if share is None or session is None or lease is None or lease.session_id != session.id:
        abort(404)
    if not leases.renew(lease, cfg()):
        db.rollback()
        return jsonify(ok=False), 410
    db.commit()
    return jsonify(ok=True)
