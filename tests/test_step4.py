"""New-browser alerts, the list of sessions, the open limit on links and the default end date."""
import sqlite3
from datetime import timedelta

import pytest
from alembic import command
from sqlalchemy import select

from easyshare import clock, migrate
from easyshare import mcp_server as mcp
from easyshare.db import db
from easyshare.models import KnownDevice, Session, Share, User
from easyshare.services import ValidationError, auth

from .conftest import APP, PASSWORD, Browser
from .test_api import Api, api, make_token, new_file  # noqa: F401
from .test_guests import ANNA, sign_in_by_link
from .test_mcp import InProcess
from .test_shares import cfg, content, enter_pin, events, frame_path, make_share, open_link, outbox, published  # noqa: F401

CHROME = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
FIREFOX = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"


def login_as(app, email, agent=CHROME):
    visitor = Browser(app)
    visitor.client.environ_base["HTTP_USER_AGENT"] = agent
    assert visitor.login(email).status_code == 302
    return visitor


# --- New-browser alert -------------------------------------------------------------------------

def test_sign_in_from_a_new_browser_is_reported_but_not_the_first_or_a_known_one(app, cfg, outbox, owner):
    first = login_as(app, "owner@example.com")
    assert outbox == [], "an account's first browser is not reported"
    first.post("/logout", form_page="/admin/")
    assert first.login("owner@example.com").status_code == 302
    assert outbox == [], "the same browser again is known"

    login_as(app, "owner@example.com", FIREFOX)
    assert len(outbox) == 1
    to, subject, body = outbox[0]
    assert to == "owner@example.com" and "New sign-in" in subject
    assert "Firefox · Windows" in body and "/admin/profile#sessions" in body and PASSWORD not in body
    with app.app_context():
        assert db.scalar(select(KnownDevice).where(KnownDevice.device_hash == "x")) is None
        assert len(list(db.scalars(select(KnownDevice)))) == 2


def test_guests_get_no_new_browser_alert(app, cfg, outbox, published):
    make_share(app, cfg, published, mode="email", recipients=ANNA)
    sign_in_by_link(app, outbox)
    sign_in_by_link(app, outbox)
    assert all("New sign-in" not in subject for _to, subject, _body in outbox)


def test_a_wrong_password_from_a_new_browser_sends_nothing(app, cfg, outbox, owner):
    login_as(app, "owner@example.com")
    stranger = Browser(app)
    assert stranger.login("owner@example.com", "not the password").status_code == 401
    assert outbox == []


# --- Sessions ----------------------------------------------------------------------------------

def test_profile_lists_sessions_and_signs_out_the_others(app, cfg, outbox, owner):
    here = login_as(app, "owner@example.com")
    other = login_as(app, "owner@example.com", FIREFOX)
    third = login_as(app, "owner@example.com", FIREFOX)
    page = here.get("/admin/profile").get_data(as_text=True)
    assert "Chrome · macOS" in page and page.count("Firefox · Windows") == 2 and "This one" in page

    with app.app_context():
        target = [s for s in auth.list_sessions(db.scalar(select(User))) if s.user_agent == FIREFOX][0].id
    assert here.post("/admin/profile/sessions", {"session": target}, form_page="/admin/profile").status_code == 302
    states = sorted(b.get("/admin/").status_code for b in (other, third))
    assert states == [200, 302], "exactly the chosen one was signed out"

    assert here.post("/admin/profile/sessions", form_page="/admin/profile").status_code == 302
    assert other.get("/admin/").status_code == 302 and third.get("/admin/").status_code == 302
    assert here.get("/admin/").status_code == 200, "the browser that asked stays signed in"


def test_nobody_can_end_another_accounts_session(app, cfg, owner, make_user):
    make_user("pub@example.com")
    victim = login_as(app, "owner@example.com")
    attacker = login_as(app, "pub@example.com")
    with app.app_context():
        target = db.scalar(select(Session).join(User, User.id == Session.user_id)
                           .where(User.email_norm == "owner@example.com", Session.auth_stage == "full")).id
    attacker.post("/admin/profile/sessions", {"session": target}, form_page="/admin/profile")
    assert victim.get("/admin/").status_code == 200


# --- Open limit ----------------------------------------------------------------------------------

def test_link_stops_letting_people_in_at_its_limit(app, cfg, published, content):
    sid, slug, reveal = make_share(app, cfg, published, max_opens=2)
    visitors = [Browser(app) for _ in range(3)]
    assert enter_pin(visitors[0], slug, reveal.shared_pin).status_code == 302
    assert enter_pin(visitors[1], slug, reveal.shared_pin).status_code == 302
    assert visitors[2].get(f"/s/{slug}").status_code == 404, "the third person sees the neutral page, not the PIN form"
    refused = visitors[2].client.post(f"/s/{slug}/pin", data={"pin": reveal.shared_pin, "csrf_token": visitors[0].token(f"/s/{slug}")},
                                      base_url=APP, headers={"Origin": APP})
    assert refused.status_code in (403, 404)
    assert frame_path(open_link(visitors[0], slug).get_data(as_text=True)), "people already inside finish their visit"
    assert frame_path(open_link(visitors[0], slug).get_data(as_text=True)), "and reloading does not use up an open"
    with app.app_context():
        share = db.get(Share, sid)
        assert (share.opens_used, share.max_opens) == (2, 2)
    assert [e.reason_code for e in events(app, "share.auth") if e.result == "denied"][0] == "open_limit"


def test_public_link_with_a_limit(app, cfg, published):
    _sid, slug, _ = make_share(app, cfg, published, mode="public", max_opens=1)
    assert frame_path(open_link(Browser(app), slug).get_data(as_text=True))
    assert open_link(Browser(app), slug).status_code == 404


def test_raising_or_clearing_the_limit_lets_people_in_again(app, cfg, browser, published):
    sid, slug, reveal = make_share(app, cfg, published, max_opens=1)
    assert enter_pin(Browser(app), slug, reveal.shared_pin).status_code == 302
    assert Browser(app).get(f"/s/{slug}").status_code == 404
    listing = browser.get("/admin/shares").get_data(as_text=True)
    assert "Limit reached" in listing and "1 of 1" in listing

    edit = {"label": "Test link", "viewing_mode": "preview", "expiry": "keep"}
    assert browser.post(f"/admin/shares/{sid}/edit", {**edit, "max_opens": "2"}, form_page=f"/admin/shares/{sid}").status_code == 302
    assert enter_pin(Browser(app), slug, reveal.shared_pin).status_code == 302
    assert Browser(app).get(f"/s/{slug}").status_code == 404
    assert browser.post(f"/admin/shares/{sid}/edit", {**edit, "max_opens": ""}, form_page=f"/admin/shares/{sid}").status_code == 302
    assert Browser(app).get(f"/s/{slug}").status_code == 200
    with app.app_context():
        assert db.get(Share, sid).max_opens is None


@pytest.mark.parametrize("bad", [0, -1, 100001, True, "3", 2.5])
def test_bad_limits_are_refused(app, cfg, published, bad):
    with pytest.raises(ValidationError):
        make_share(app, cfg, published, max_opens=bad)


def test_limit_through_the_form_api_and_mcp(app, cfg, api, browser, published):
    made = browser.post(f"/admin/files/{published}/shares/new", {"label": "L", "mode": "pin", "pin_strategy": "shared",
                                                                  "viewing_mode": "preview", "expiry": "30", "max_opens": "5"})
    assert made.status_code == 200
    assert browser.post(f"/admin/files/{published}/shares/new", {"label": "L", "mode": "pin", "pin_strategy": "shared",
                                                                  "viewing_mode": "preview", "expiry": "30", "max_opens": "many"}).status_code == 200
    with app.app_context():
        assert sorted(s.max_opens for s in db.scalars(select(Share))) == [5]

    fid, _vid = new_file(api)
    link = api.post(f"/files/{fid}/shares", json={"mode": "pin", "pin_strategy": "shared", "max_opens": 3}).get_json()["link"]
    assert (link["max_opens"], link["opens_used"]) == (3, 0)
    assert api.post(f"/files/{fid}/shares", json={"mode": "pin", "pin_strategy": "shared", "max_opens": "3"}).status_code == 422
    assert api.call("PATCH", f"/shares/{link['id']}", json={"label": "Renamed"}).get_json()["max_opens"] == 3, "left alone when not named"
    assert api.call("PATCH", f"/shares/{link['id']}", json={"max_opens": None}).get_json()["max_opens"] is None
    agent = InProcess(app, make_token(app))
    assert mcp.create_share_link(agent, "M", "pin", artifact_id=fid, pin_strategy="shared", max_opens=4)["link"]["max_opens"] == 4


# --- Default end date ------------------------------------------------------------------------------

def test_owner_sets_how_long_new_links_last(app, cfg, api, browser, published):
    form = browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert '<option value="30" selected>' in form
    fid, _vid = new_file(api)
    link = api.post(f"/files/{fid}/shares", json={"mode": "pin", "pin_strategy": "shared"}).get_json()["link"]
    assert link["expires_at"] is not None

    saved = browser.post("/admin/settings/sharing", {"allow_public": "1", "link_signin": "1", "default_expiry": "7"},
                         form_page="/admin/settings")
    assert saved.status_code == 302
    assert '<option value="7" selected>' in browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    sid, _slug, _ = make_share(app, cfg, published)
    with app.app_context():
        left = db.get(Share, sid).expires_at - clock.now()
        assert timedelta(days=6, hours=23) < left <= timedelta(days=7)

    browser.post("/admin/settings/sharing", {"allow_public": "1", "default_expiry": "never"}, form_page="/admin/settings")
    assert api.post(f"/files/{fid}/shares", json={"mode": "pin", "pin_strategy": "shared"}).get_json()["link"]["expires_at"] is None
    browser.post("/admin/settings/sharing", {"allow_public": "1", "default_expiry": "5000"}, form_page="/admin/settings")
    assert '<option value="never" selected>' in browser.get("/admin/settings").get_data(as_text=True), "an unknown period is refused"


# --- Migration ---------------------------------------------------------------------------------------

def test_migration_keeps_sessions_and_links(tmp_path):
    path = tmp_path / "easyshare.db"
    command.upgrade(migrate.alembic_config(path), "f3c97a1d5b42")
    con = sqlite3.connect(path)
    now = "2026-12-01 10:00:00"
    con.execute("INSERT INTO users (id, email_norm, email_display, name, role, status, theme, created_at, updated_at) "
                "VALUES ('u1', 'o@example.com', 'o@example.com', 'Olivia', 'owner', 'active', 'system', ?, ?)", (now, now))
    con.execute("INSERT INTO sessions (id, token_hash, kind, user_id, auth_method, auth_stage, auth_at, last_seen_at, "
                "expires_at, created_at) VALUES ('s1', 'h1', 'admin', 'u1', 'password', 'full', ?, ?, ?, ?)", (now,) * 4)
    con.execute("INSERT INTO folders (id, owner_id, name, name_norm, created_at, updated_at) VALUES ('f1', 'u1', 'Pack', 'pack', ?, ?)", (now, now))
    con.execute("INSERT INTO shares (id, folder_id, creator_id, label, slug, custom_slug, mode, pin_strategy, version_policy, "
                "viewing_mode, focus_allowed, fullscreen_allowed, direct_focus, generation, notify_first, created_via, "
                "include_subfolders, created_at, updated_at) VALUES ('l1', 'f1', 'u1', 'Pack', 'slug-one', 0, 'pin', 'shared', "
                "'latest', 'preview', 1, 1, 0, 1, 0, 'app', 1, ?, ?)", (now, now))
    con.commit()
    con.close()
    migrate.upgrade(path)
    con = sqlite3.connect(path)
    assert con.execute("SELECT count(*), max(user_agent) FROM sessions").fetchone() == (1, None)
    assert con.execute("SELECT max_opens, opens_used, include_subfolders FROM shares").fetchone() == (None, 0, 1)
    assert con.execute("SELECT count(*) FROM known_devices").fetchone()[0] == 0
    con.execute("PRAGMA foreign_keys=ON")
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    con.close()
