"""Web-layer fixes from the security review: re-authentication for API tokens, a page's own
CSP is kept, and API calls the OpenAPI document does not describe are refused."""
import re
from datetime import timedelta

import pyotp
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import ApiToken, User
from easyshare.security import decrypt

from .conftest import PASSWORD, Browser
from .test_api import Api, make_token, new_file  # noqa: F401
from .test_shares import cfg, make_share, open_link, published  # noqa: F401


def _create(browser, **extra):
    data = {"label": "CI", "days": "30", "scopes": ["files:read"], **extra}
    return browser.post("/admin/api/tokens", data, form_page="/admin/api")


def _token_count(app):
    with app.app_context():
        return len(list(db.scalars(select(ApiToken).where(ApiToken.revoked_at.is_(None)))))


def test_creating_a_token_asks_for_the_password(app, browser, owner):
    browser.login("owner@example.com")
    page = browser.get("/admin/api").get_data(as_text=True)
    assert 'name="current_password"' in page.split('id="create-token-heading"')[1]
    assert _create(browser).status_code == 403
    assert _create(browser, current_password="wrong password!").status_code == 403
    assert _token_count(app) == 0
    made = _create(browser, current_password=PASSWORD)
    assert made.status_code == 200 and re.search(r'id="new-token" value="es_', made.get_data(as_text=True))


def test_with_two_factor_a_token_also_needs_a_code(app, cfg, browser, owner):
    browser.login("owner@example.com")
    browser.post("/admin/profile/two-factor", {"action": "start", "current_password": PASSWORD}, form_page="/admin/profile")
    with app.app_context():
        secret = decrypt(cfg.encryption_key, db.scalar(select(User).where(User.role == "owner")).totp_pending_enc)
    start = clock.now()
    browser.post("/admin/profile/two-factor", {"action": "confirm", "code": pyotp.TOTP(secret).at(clock.timestamp())})
    assert 'name="code"' in browser.get("/admin/api").get_data(as_text=True).split('id="create-token-heading"')[1]
    assert _create(browser, current_password=PASSWORD).status_code == 403, "the password alone is not enough"
    clock.set_clock(lambda: start + timedelta(minutes=2))
    code = pyotp.TOTP(secret).at(clock.timestamp())
    assert _create(browser, current_password=PASSWORD, code=code).status_code == 200


def test_an_account_without_a_password_sets_one_first(app, browser, owner):
    with app.app_context():
        user = db.scalar(select(User).where(User.role == "owner"))
        browser.login("owner@example.com")
        user = db.merge(user)
        user.password_hash = None
        db.commit()
    refused = _create(browser, current_password="anything at all")
    assert refused.status_code == 422 and "Set a password" in refused.get_data(as_text=True)


def test_revoke_all_my_tokens(app, browser, owner):
    make_token(app)
    make_token(app)
    browser.login("owner@example.com")
    assert "Revoke all" in browser.get("/admin/api").get_data(as_text=True)
    assert "/admin/api" in browser.get("/admin/profile").get_data(as_text=True), "the profile points to the API page"
    assert browser.post("/admin/api/tokens/revoke-all", form_page="/admin/api").status_code == 302
    assert _token_count(app) == 0


def test_a_response_keeps_its_own_sandbox_policy(app, cfg, browser, published):
    sid, slug, reveal = make_share(app, cfg, published, mode="public", viewing_mode="preview_download")
    qr = browser.get(f"/admin/shares/{sid}/qr.svg")
    assert qr.status_code == 200 and qr.headers["Content-Security-Policy"].startswith("sandbox")
    visitor = Browser(app)
    open_link(visitor, slug)
    download = visitor.get(f"/s/{slug}/download")
    assert download.status_code == 200 and download.headers["Content-Security-Policy"] == "sandbox"
    page = browser.get("/admin/files/")
    assert "default-src 'self'" in page.headers["Content-Security-Policy"], "pages still get the full policy"


def test_api_calls_without_a_documented_operation_are_refused(app, owner):
    app.add_url_rule("/api/v1/probe", endpoint="api.probe", view_func=lambda: {"secret": True}, methods=["GET", "POST"])
    api = Api(app, make_token(app))
    for method in ("GET", "POST", "HEAD"):
        response = api.call(method, "/probe")
        assert response.status_code == 403, method
        if method != "HEAD":
            assert response.get_json()["error"]["code"] == "forbidden"
    fid, _ = new_file(api)
    assert api.call("HEAD", f"/files/{fid}").status_code == 200, "HEAD is checked like GET"
