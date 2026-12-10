import re
from datetime import timedelta

import pyotp
import pytest
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import ActivityEvent, Session, User
from easyshare.security import decrypt
from easyshare.services import PermissionDenied, ValidationError, auth, users

from .conftest import APP, PASSWORD, Browser


def cookie_names(response):
    return [c.split("=")[0] for c in response.headers.getlist("Set-Cookie")]


# --- Sign-in and sessions -----------------------------------------------------

def test_login_logout(browser, owner):
    response = browser.login("OWNER@example.com")
    assert response.status_code == 302 and response.headers["Location"] == "/admin/"
    cookie = next(c for c in response.headers.getlist("Set-Cookie") if c.startswith("__Host-es_session="))
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Lax" in cookie and "Domain" not in cookie
    assert "Olivia Owner" in browser.get("/admin/").get_data(as_text=True)

    assert browser.post("/logout", form_page="/admin/").status_code == 302
    assert browser.get("/admin/").status_code == 302


def test_wrong_password_is_generic_and_audited(app, browser, owner):
    wrong = browser.login("owner@example.com", "nope nope nope nope")
    missing = browser.login("nobody@example.com", "nope nope nope nope")
    assert wrong.status_code == missing.status_code == 401
    assert "not correct" in wrong.get_data(as_text=True)
    with app.app_context():
        events = db.scalars(select(ActivityEvent).where(ActivityEvent.result == "denied")).all()
        assert len(events) == 2
        assert all("nope" not in (e.metadata_json or "") for e in events)


def test_login_rate_limited(browser, owner):
    for _ in range(10):
        assert browser.login("owner@example.com", "wrong wrong wrong").status_code == 401
    assert browser.login("owner@example.com").status_code == 429


def test_stranger_cannot_lock_an_account_out(app, browser, owner):
    attacker = Browser(app)
    for _ in range(12):
        attacker.client.post("/login", base_url=APP, headers={"Origin": APP}, environ_base={"REMOTE_ADDR": "203.0.113.9"},
                             data={"email": "owner@example.com", "password": "wrong wrong wrong",
                                   "csrf_token": attacker.token()})
    assert browser.login("owner@example.com").status_code == 302, "the real owner signs in from another address"


def test_session_is_stored_hashed_and_rotates(app, browser, owner):
    first = browser.login("owner@example.com")
    token = browser.client.get_cookie("__Host-es_session", domain="app.test").value
    with app.app_context():
        assert db.scalar(select(Session).where(Session.token_hash == token)) is None
        assert auth.load_session(token) is not None
    browser.post("/logout", form_page="/admin/")
    browser.login("owner@example.com")
    assert browser.client.get_cookie("__Host-es_session", domain="app.test").value != token
    with app.app_context():
        assert auth.load_session(token) is None
    assert first.status_code == 302


def test_attacker_supplied_session_cookie_is_not_adopted(app, browser, owner):
    browser.client.set_cookie("__Host-es_session", "attacker-chosen-value", domain="app.test")
    browser.login("owner@example.com")
    assert browser.client.get_cookie("__Host-es_session", domain="app.test").value != "attacker-chosen-value"


def test_idle_and_absolute_expiry(app, browser, owner):
    browser.login("owner@example.com")
    start = clock.now()
    clock.set_clock(lambda: start + timedelta(minutes=31))
    assert browser.get("/admin/").status_code == 302

    clock.set_clock(lambda: start)
    active = Browser(app)
    active.login("owner@example.com")
    for minutes in range(20, 12 * 60, 20):
        clock.set_clock(lambda m=minutes: start + timedelta(minutes=m))
        assert active.get("/admin/").status_code == 200
    clock.set_clock(lambda: start + timedelta(hours=12, minutes=1))
    assert active.get("/admin/").status_code == 302


def test_open_redirect_blocked(browser, owner):
    for target in ("https://evil.test/", "//evil.test", "/\\evil.test"):
        response = browser.post("/login", {"email": "owner@example.com", "password": PASSWORD, "next": target})
        assert response.headers["Location"] == "/admin/"
        browser.post("/logout", form_page="/admin/")
    response = browser.post("/login", {"email": "owner@example.com", "password": PASSWORD, "next": "/admin/users"})
    assert response.headers["Location"] == "/admin/users"


# --- CSRF ---------------------------------------------------------------------

def test_csrf_required_everywhere(app, browser, owner):
    assert browser.post("/login", {"email": "owner@example.com", "password": PASSWORD}, csrf=False).status_code == 403
    bad = browser.client.post("/login", base_url=APP,
                              data={"email": "owner@example.com", "password": PASSWORD, "csrf_token": "0" * 64})
    assert bad.status_code == 403
    assert browser.get("/admin/").status_code == 302

    browser.login("owner@example.com")
    assert browser.post("/admin/users/new", {"email": "x@example.com", "name": "X", "role": "publisher"},
                        csrf=False).status_code == 403
    assert browser.post("/logout", csrf=False).status_code == 403
    with app.app_context():
        assert db.scalar(select(User).where(User.email_norm == "x@example.com")) is None


def test_cross_origin_post_rejected(browser, owner):
    token = browser.token()
    response = browser.client.post("/login", base_url=APP, headers={"Origin": "https://evil.test"},
                                   data={"email": "owner@example.com", "password": PASSWORD, "csrf_token": token})
    assert response.status_code == 403


def test_opaque_origin_post_rejected(browser, owner):
    token = browser.token()
    response = browser.client.post("/login", base_url=APP, headers={"Origin": "null"},
                                   data={"email": "owner@example.com", "password": PASSWORD, "csrf_token": token})
    assert response.status_code == 403


def test_csrf_token_of_one_session_fails_in_another(app, browser, owner):
    browser.login("owner@example.com")
    stolen = browser.token("/admin/profile")
    other = Browser(app)
    other.login("owner@example.com")
    response = other.client.post("/admin/profile", base_url=APP, data={"name": "Changed", "csrf_token": stolen})
    assert response.status_code == 403


# --- Roles ----------------------------------------------------------------------

def test_role_matrix_on_pages(app, browser, make_user):
    make_user("pub@example.com")
    make_user("admin@example.com", role="admin")

    browser.login("pub@example.com")
    assert browser.get("/admin/").status_code == 200
    assert browser.get("/admin/users").status_code == 403
    assert browser.post("/admin/users/new", {"email": "a@example.com", "name": "A", "role": "publisher"},
                        form_page="/admin/profile").status_code == 403

    admin = Browser(app)
    admin.login("admin@example.com")
    assert admin.get("/admin/users").status_code == 200
    with app.app_context():
        owner_id = db.scalar(select(User.id).where(User.role == "owner"))
        admin_id = db.scalar(select(User.id).where(User.email_norm == "admin@example.com"))
    assert admin.get(f"/admin/users/{owner_id}").status_code == 403
    assert admin.post(f"/admin/users/{owner_id}/suspend", form_page="/admin/users").status_code == 403
    assert admin.post(f"/admin/users/{owner_id}/reset", form_page="/admin/users").status_code == 403
    assert admin.post(f"/admin/users/{admin_id}/suspend", form_page="/admin/users").status_code == 403
    response = admin.post("/admin/users/new", {"email": "b@example.com", "name": "B", "role": "admin"})
    assert response.status_code == 403
    with app.app_context():
        assert db.scalar(select(User).where(User.email_norm == "b@example.com")) is None
        denied = db.scalars(select(ActivityEvent).where(ActivityEvent.result == "denied")).all()
        assert {e.event_type for e in denied} >= {"user.manage_denied", "user.create_denied"}


def test_role_rules_in_service(app, owner, make_user):
    pub = make_user("pub@example.com")
    admin = make_user("admin@example.com", role="admin")
    with app.app_context():
        owner_, pub_, admin_ = db.merge(owner), db.merge(pub), db.merge(admin)
        assert users.assignable_roles(pub_) == []
        assert users.can_manage(admin_, pub_) and not users.can_manage(admin_, owner_)
        assert not users.can_manage(owner_, owner_)
        with pytest.raises(PermissionDenied):
            users.update_user(admin_, pub_, "Pub", "admin")
        with pytest.raises(PermissionDenied):
            users.create_user(owner_, "o2@example.com", "Second", "owner")
        with pytest.raises(PermissionDenied):
            users.visible_users(pub_)


def test_only_one_owner_can_exist(app, owner):
    with app.app_context():
        with pytest.raises(ValidationError):
            users.create_owner("second@example.com", "Second", PASSWORD)
        db.rollback()
        db.add(User(email_norm="s@example.com", email_display="s@example.com", name="S", role="owner"))
        with pytest.raises(Exception):
            db.commit()
        db.rollback()


def test_suspend_ends_sessions_immediately(app, browser, make_user):
    pub = make_user("pub@example.com")
    victim = Browser(app)
    victim.login("pub@example.com")
    assert victim.get("/admin/").status_code == 200

    browser.login("owner@example.com")
    assert browser.post(f"/admin/users/{pub.id}/suspend", form_page="/admin/users").status_code == 302
    assert victim.get("/admin/").status_code == 302
    assert victim.login("pub@example.com").status_code == 401

    browser.post(f"/admin/users/{pub.id}/reactivate", form_page="/admin/users")
    assert victim.login("pub@example.com").status_code == 302


# --- One-time account links -------------------------------------------------------

def link_from(response):
    match = re.search(r'value="https://app\.test(/account/[^"]+)"', response.get_data(as_text=True))
    assert match
    return match.group(1)


def test_invite_link_sets_password_once(app, browser, owner):
    browser.login("owner@example.com")
    response = browser.post("/admin/users/new", {"email": "New@Example.com", "name": "New Person", "role": "publisher"})
    assert response.status_code == 200
    path = link_from(response)

    guest = Browser(app)
    assert guest.login("new@example.com").status_code == 401
    short = guest.post(path, {"password": "short", "password_confirm": "short"})
    assert "at least 12" in short.get_data(as_text=True)
    saved = guest.post(path, {"password": PASSWORD, "password_confirm": PASSWORD})
    assert saved.status_code == 302 and saved.headers["Location"].endswith("/admin/"), "signed in straight away"
    assert "Welcome, New Person" in guest.get("/admin/").get_data(as_text=True)
    assert guest.get(path).status_code == 404
    assert Browser(app).login("new@example.com").status_code == 302, "and the password works from elsewhere"


def test_reset_link_revokes_sessions_and_older_links(app, browser, make_user):
    pub = make_user("pub@example.com")
    victim = Browser(app)
    victim.login("pub@example.com")

    browser.login("owner@example.com")
    first = link_from(browser.post(f"/admin/users/{pub.id}/reset", form_page="/admin/users"))
    second = link_from(browser.post(f"/admin/users/{pub.id}/reset", form_page="/admin/users"))
    guest = Browser(app)
    assert guest.get(first).status_code == 404
    new_password = "a brand new password"
    assert guest.post(second, {"password": new_password, "password_confirm": new_password}).status_code == 302
    assert victim.get("/admin/").status_code == 302
    assert guest.get("/admin/").status_code == 200, "the person who reset is signed in"
    assert Browser(app).login("pub@example.com").status_code == 401
    assert Browser(app).login("pub@example.com", new_password).status_code == 302


def test_expired_link_rejected(app, browser, make_user):
    pub = make_user("pub@example.com")
    browser.login("owner@example.com")
    path = link_from(browser.post(f"/admin/users/{pub.id}/reset", form_page="/admin/users"))
    start = clock.now()
    clock.set_clock(lambda: start + timedelta(hours=25))
    assert Browser(app).get(path).status_code == 404


def test_password_change_signs_out_other_devices(app, browser, owner):
    browser.login("owner@example.com")
    other = Browser(app)
    other.login("owner@example.com")
    new = "another long password"
    wrong = browser.post("/admin/profile/password", {"current_password": "bad", "password": new, "password_confirm": new},
                         form_page="/admin/profile", follow_redirects=True)
    assert "not correct" in wrong.get_data(as_text=True)
    browser.post("/admin/profile/password", {"current_password": PASSWORD, "password": new, "password_confirm": new},
                 form_page="/admin/profile")
    assert browser.get("/admin/").status_code == 200
    assert other.get("/admin/").status_code == 302


# --- Two-factor ---------------------------------------------------------------------

def enroll(app, browser, cfg):
    browser.post("/admin/profile/two-factor", {"action": "start", "current_password": PASSWORD}, form_page="/admin/profile")
    with app.app_context():
        user = db.scalar(select(User).where(User.role == "owner"))
        secret = decrypt(cfg.encryption_key, user.totp_pending_enc)
    assert secret in browser.get("/admin/profile/two-factor").get_data(as_text=True)
    response = browser.post("/admin/profile/two-factor", {"action": "confirm", "code": pyotp.TOTP(secret).now()})
    codes = re.findall(r"<li>([0-9a-f]{5}-[0-9a-f]{5})</li>", response.get_data(as_text=True))
    assert len(codes) == 10
    return secret, codes


def test_reset_link_still_asks_for_the_second_factor(app, cfg, browser, owner):
    """A reset link (or a stolen mailbox) must not get around two-factor sign-in."""
    browser.login("owner@example.com")
    enroll(app, browser, cfg)
    with app.app_context():
        token = users.issue_account_token(db.scalar(select(User).where(User.role == "owner")), "reset")
        db.commit()
    guest = Browser(app)
    new_password = "a brand new password"
    saved = guest.post(f"/account/{token}", {"password": new_password, "password_confirm": new_password})
    assert saved.status_code == 302 and saved.headers["Location"].endswith("/login/verify")
    assert guest.get("/admin/").status_code == 302, "not inside the app without the code"


def test_totp_requires_password_to_start(app, browser, owner):
    browser.login("owner@example.com")
    browser.post("/admin/profile/two-factor", {"action": "start", "current_password": "wrong"}, form_page="/admin/profile")
    with app.app_context():
        assert db.scalar(select(User).where(User.role == "owner")).totp_pending_enc is None


def test_totp_login_replay_and_recovery(app, cfg, browser, owner):
    browser.login("owner@example.com")
    secret, codes = enroll(app, browser, cfg)
    with app.app_context():
        user = db.scalar(select(User).where(User.role == "owner"))
        assert user.totp_enabled and secret not in (user.totp_secret_enc or "")

    start = clock.now()
    clock.set_clock(lambda: start + timedelta(minutes=2))
    totp = pyotp.TOTP(secret)
    code = totp.at(clock.timestamp())

    device = Browser(app)
    response = device.login("owner@example.com")
    assert response.headers["Location"].startswith("/login/verify")
    assert device.get("/admin/").status_code == 302, "password alone must not open the workspace"
    assert device.post("/login/verify", {"code": "000000"}).status_code == 401
    assert device.post("/login/verify", {"code": code}).status_code == 302
    assert device.get("/admin/").status_code == 200

    replay = Browser(app)
    replay.login("owner@example.com")
    assert replay.post("/login/verify", {"code": code}).status_code == 401, "a used code must not work twice"
    assert replay.post("/login/verify", {"code": codes[0]}).status_code == 302

    again = Browser(app)
    again.login("owner@example.com")
    assert again.post("/login/verify", {"code": codes[0]}).status_code == 401, "recovery codes are single use"
    assert again.post("/login/verify", {"code": codes[1].upper()}).status_code == 302


def test_totp_attempts_are_limited(app, cfg, browser, owner):
    browser.login("owner@example.com")
    enroll(app, browser, cfg)
    device = Browser(app)
    device.login("owner@example.com")
    for _ in range(5):
        assert device.post("/login/verify", {"code": "123456"}).status_code == 401
    assert device.post("/login/verify", {"code": "123456"}).status_code == 429


def test_totp_budget_is_per_account_not_per_login(app, cfg, browser, owner):
    browser.login("owner@example.com")
    enroll(app, browser, cfg)
    statuses = []
    for _ in range(4):
        device = Browser(app)
        device.login("owner@example.com")  # a fresh pending session each time
        for _ in range(3):
            statuses.append(device.post("/login/verify", {"code": "123456"}).status_code)
    assert statuses[:10] == [401] * 10 and set(statuses[10:]) == {429}


def test_totp_disable(app, cfg, browser, owner):
    browser.login("owner@example.com")
    secret, codes = enroll(app, browser, cfg)
    # A stolen password alone cannot switch the second factor off.
    browser.post("/admin/profile/two-factor", {"action": "disable", "current_password": PASSWORD}, form_page="/admin/profile")
    browser.post("/admin/profile/two-factor", {"action": "disable", "current_password": PASSWORD, "code": "000000"},
                 form_page="/admin/profile")
    assert Browser(app).login("owner@example.com").headers["Location"].startswith("/login/verify")
    browser.post("/admin/profile/two-factor", {"action": "disable", "current_password": PASSWORD, "code": codes[0]},
                 form_page="/admin/profile")
    device = Browser(app)
    assert device.login("owner@example.com").headers["Location"] == "/admin/"


def test_password_rechecks_are_rate_limited(app, browser, owner):
    browser.login("owner@example.com")
    new = "another long password"
    for _ in range(5):
        browser.post("/admin/profile/password", {"current_password": "guess", "password": new, "password_confirm": new},
                     form_page="/admin/profile")
    blocked = browser.post("/admin/profile/password", {"current_password": PASSWORD, "password": new, "password_confirm": new},
                           form_page="/admin/profile")
    assert blocked.status_code == 429, "a hijacked session cannot keep guessing the password"
    assert Browser(app).login("owner@example.com").status_code == 302, "the password was not changed"


# --- Preferences ------------------------------------------------------------------

def test_language_and_theme_preferences(app, browser, owner):
    browser.post("/prefs/language", {"locale": "fi"}, form_page="/login")
    assert "Kirjaudu sisään" in browser.get("/login").get_data(as_text=True)
    browser.post("/prefs/language", {"locale": "../etc"}, form_page="/login")
    assert "Kirjaudu sisään" in browser.get("/login").get_data(as_text=True)

    browser.login("owner@example.com")
    browser.post("/prefs/theme", {"theme": "dark"}, form_page="/admin/")
    assert 'data-bs-theme="dark"' in browser.get("/admin/").get_data(as_text=True)
    with app.app_context():
        assert db.scalar(select(User).where(User.role == "owner")).theme == "dark"
