"""Guest accounts: sign-in by emailed link, the "Shared with me" page, and the fence around them."""
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import ActivityEvent, Artifact, LoginLink, Recipient, Share, User
from easyshare.services import ValidationError, artifacts, shares, users

from .conftest import APP, PASSWORD, Browser
from .test_api import Api, make_token
from .test_shares import SECRET_PAGE, cfg, content, enter_pin, events, frame_path, make_share, open_link, outbox, published  # noqa: F401

ANNA = "anna@example.com"


def ask_for_link(visitor, email):
    return visitor.post("/login/link", {"email": email})


def link_from(outbox):
    return re.search(r"https://app\.test(/login/link/\S+)", outbox[-1][2]).group(1)


def sign_in_by_link(app, outbox, email=ANNA):
    visitor = Browser(app)
    assert ask_for_link(visitor, email).status_code == 200
    path = link_from(outbox)
    assert visitor.post(path, form_page=path).status_code == 302
    return visitor


def user_by(app, email):
    with app.app_context():
        return db.scalar(select(User).where(User.email_norm == email))


# --- Signing in ---------------------------------------------------------------------------

def test_recipient_signs_in_by_link_and_sees_what_is_shared(app, cfg, outbox, published):
    _sid, slug, _ = make_share(app, cfg, published, mode="email", recipients=ANNA)
    visitor = Browser(app)
    page = ask_for_link(visitor, "Anna@Example.com")
    assert "on its way" in page.get_data(as_text=True)
    assert outbox[-1][0] == "Anna@Example.com" and "Q3 board pack" not in outbox[-1][2], "no file name in the email"
    path = link_from(outbox)

    assert user_by(app, ANNA) is None, "opening the email creates nothing"
    confirm = visitor.get(path)
    assert confirm.status_code == 200 and "Anna@Example.com" in confirm.get_data(as_text=True)
    assert user_by(app, ANNA) is None, "a mail scanner that only opens the link uses nothing up"

    done = visitor.post(path, form_page=path)
    assert done.status_code == 302 and done.headers["Location"].endswith("/shared")
    account = user_by(app, ANNA)
    assert account.role == "guest" and account.status == "active" and account.password_hash is None

    listing = visitor.get("/shared").get_data(as_text=True)
    assert "Q3 board pack" in listing and f"/s/{slug}" in listing and "Olivia Owner" in listing

    opened = open_link(visitor, slug)
    assert frame_path(opened.get_data(as_text=True)), "no code asked: signing in already proved the address"
    assert len(outbox) == 1, "and no code was emailed"
    auth = [e for e in events(app, "share.auth") if e.result == "ok"]
    assert auth and "email_account" in (auth[-1].metadata_json or "")


def test_link_works_once_and_expires(app, cfg, outbox, published):
    make_share(app, cfg, published, mode="email", recipients=ANNA)
    visitor = Browser(app)
    ask_for_link(visitor, ANNA)
    path = link_from(outbox)
    assert visitor.post(path, form_page=path).status_code == 302
    again = Browser(app)
    assert again.post(path, form_page="/login").status_code == 410, "used"

    ask_for_link(Browser(app), ANNA)
    first = link_from(outbox)
    ask_for_link(Browser(app), ANNA)
    assert Browser(app).get(first).status_code == 410, "a newer link replaces the older one"
    latest = link_from(outbox)
    with app.app_context():
        row = db.scalar(select(LoginLink).where(LoginLink.used_at.is_(None)))
        row.expires_at = clock.now() - timedelta(seconds=1)
        db.commit()
    assert Browser(app).get(latest).status_code == 410, "expired"


def test_same_answer_and_no_email_for_addresses_that_may_not(app, cfg, outbox, published, make_user):
    make_user("admin@example.com", role="admin")
    for email in ("nobody@example.com", "owner@example.com", "admin@example.com", "not an address"):
        page = ask_for_link(Browser(app), email)
        assert page.status_code == 200 and "on its way" in page.get_data(as_text=True)
    assert outbox == [], "strangers, the owner and admins never get a sign-in link"
    assert user_by(app, "nobody@example.com") is None


def test_requests_are_rate_limited(app, cfg, outbox, published):
    make_share(app, cfg, published, mode="email", recipients=ANNA)
    visitor = Browser(app)
    codes = [ask_for_link(visitor, ANNA).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert len(outbox) == 3


def test_link_refused_after_everything_was_taken_back(app, cfg, outbox, published):
    sid, _slug, _ = make_share(app, cfg, published, mode="email", recipients=ANNA)
    visitor = Browser(app)
    ask_for_link(visitor, ANNA)
    path = link_from(outbox)
    with app.app_context():
        share = db.get(Share, sid)
        shares.revoke(share.creator, share)
        db.commit()
    assert visitor.post(path, form_page=path).status_code == 410
    assert user_by(app, ANNA) is None


def test_suspended_guest_cannot_sign_in(app, cfg, outbox, published, owner):
    make_share(app, cfg, published, mode="email", recipients=ANNA)
    sign_in_by_link(app, outbox)
    with app.app_context():
        users.suspend(db.merge(owner), db.merge(user_by(app, ANNA)))
        db.commit()
    before = len(outbox)
    ask_for_link(Browser(app), ANNA)
    assert len(outbox) == before


def test_publisher_without_password_can_use_a_link_and_two_factor_is_still_asked(app, cfg, outbox, owner, make_user):
    with app.app_context():
        users.create_user(db.merge(owner), "pat@example.com", "Pat", "publisher")
        db.commit()
    visitor = Browser(app)
    ask_for_link(visitor, "pat@example.com")
    path = link_from(outbox)
    done = visitor.post(path, form_page=path)
    assert done.status_code == 302 and not done.headers["Location"].endswith("/shared")
    assert user_by(app, "pat@example.com").status == "active"
    assert visitor.get("/admin/files/").status_code == 200

    with app.app_context():
        pat = user_by(app, "pat@example.com")
        pat = db.merge(pat)
        pat.totp_secret_enc = "x"   # two-factor is on
        db.commit()
    second = Browser(app)
    ask_for_link(second, "pat@example.com")
    path = link_from(outbox)
    step = second.post(path, form_page=path)
    assert "/login/verify" in step.headers["Location"]
    assert second.get("/admin/files/").status_code == 302, "not signed in until the code is entered"


# --- The fence ------------------------------------------------------------------------------

STAFF_PAGES = ["/admin/", "/admin/files/", "/admin/files/upload", "/admin/shares", "/admin/activity", "/admin/api",
               "/admin/mcp", "/admin/trash", "/admin/users", "/admin/settings", "/admin/profile", "/admin/languages",
               "/admin/errors", "/admin/activity.csv", "/admin/api/openapi.json"]


def test_guest_reaches_nothing_but_their_own_page(app, cfg, outbox, published):
    sid, _slug, _ = make_share(app, cfg, published, mode="email", recipients=ANNA)
    guest = sign_in_by_link(app, outbox)
    for path in STAFF_PAGES + [f"/admin/files/{published}", f"/admin/shares/{sid}", f"/admin/files/{published}/download",
                               f"/admin/files/{published}/preview"]:
        response = guest.get(path)
        assert response.status_code == 302 and response.headers["Location"].endswith("/shared"), path
    token = guest.token("/shared")
    for path in (f"/admin/files/{published}/trash", f"/admin/files/{published}/copy", f"/admin/shares/{sid}/revoke",
                 "/admin/files/paste", "/admin/users/new", "/admin/api/tokens", "/admin/files/bulk"):
        response = guest.client.post(path, data={"csrf_token": token}, base_url=APP, headers={"Origin": APP})
        assert response.status_code == 403, path
    with app.app_context():
        assert db.get(Artifact, published).trashed_at is None and db.get(Share, sid).revoked_at is None


def test_guest_page_shows_only_working_links_addressed_to_them(app, cfg, outbox, published):
    make_share(app, cfg, published, mode="email", recipients=ANNA, label="For Anna")
    make_share(app, cfg, published, mode="email", recipients="ben@example.com", label="For Ben")
    make_share(app, cfg, published, mode="pin", label="PIN link")
    gone, _slug, _ = make_share(app, cfg, published, mode="email", recipients=ANNA, label="Taken back")
    guest = sign_in_by_link(app, outbox)
    with app.app_context():
        share = db.get(Share, gone)
        shares.revoke(share.creator, share)
        db.commit()
        rows = shares.shared_with(user_by(app, ANNA), cfg)
        assert [s.label for s, _r in rows] == ["For Anna"]
    assert guest.get("/shared").get_data(as_text=True).count("btn btn-primary shared-open") == 1


def test_guest_cannot_open_a_link_that_does_not_name_them(app, cfg, outbox, published):
    make_share(app, cfg, published, mode="email", recipients=ANNA)
    _sid, other, _ = make_share(app, cfg, published, mode="email", recipients="ben@example.com")
    guest = sign_in_by_link(app, outbox)
    page = open_link(guest, other).get_data(as_text=True)
    assert frame_path(page) is None and "CONFIDENTIAL-MARKER" not in page


def test_pin_is_still_asked_on_a_link_with_both(app, cfg, outbox, published):
    _sid, slug, reveal = make_share(app, cfg, published, mode="email_pin", recipients=ANNA)
    guest = sign_in_by_link(app, outbox)
    page = open_link(guest, slug).get_data(as_text=True)
    assert frame_path(page) is None and 'name="pin"' in page
    assert enter_pin(guest, slug, reveal.shared_pin).status_code == 302
    assert frame_path(open_link(guest, slug).get_data(as_text=True))


def test_removed_recipient_loses_the_item_at_once(app, cfg, outbox, published):
    sid, slug, _ = make_share(app, cfg, published, mode="email", recipients=ANNA)
    guest = sign_in_by_link(app, outbox)
    assert frame_path(open_link(guest, slug).get_data(as_text=True))
    with app.app_context():
        share = db.get(Share, sid)
        shares.revoke_recipient(share.creator, share, share.recipients[0])
        db.commit()
    assert "Q3 board pack" not in guest.get("/shared").get_data(as_text=True)
    assert frame_path(open_link(guest, slug).get_data(as_text=True)) is None


def test_guest_tokens_and_api_are_closed(app, cfg, outbox, published, owner):
    make_share(app, cfg, published, mode="email", recipients=ANNA)
    sign_in_by_link(app, outbox)
    raw = make_token(app, email=ANNA)     # as if left over from before a demotion
    assert Api(app, raw).get("/files").status_code == 403


# --- Admin side -----------------------------------------------------------------------------

def test_admin_adds_a_guest_and_later_lets_them_upload(app, cfg, outbox, browser, owner):
    browser.login("owner@example.com")
    made = browser.post("/admin/users/new", {"email": "kim@example.com", "name": "Kim", "role": "guest"})
    assert made.status_code == 302
    kim = user_by(app, "kim@example.com")
    assert kim.role == "guest" and kim.status == "active"

    guest = sign_in_by_link(app, outbox, "kim@example.com")
    assert guest.get("/admin/files/").status_code == 302
    assert "Nothing is shared" in guest.get("/shared").get_data(as_text=True)

    assert browser.post(f"/admin/users/{kim.id}", {"name": "Kim", "role": "publisher"}).status_code == 302
    assert guest.get("/shared").status_code == 302, "changing the role signs the account out"
    again = sign_in_by_link(app, outbox, "kim@example.com")
    assert again.get("/admin/files/").status_code == 200 and again.get("/admin/files/upload").status_code == 200


def test_account_with_files_cannot_become_a_guest(app, published, owner, make_user):
    make_user("admin@example.com", role="admin")
    with app.app_context():
        boss = user_by(app, "admin@example.com")
        target = db.merge(make_user("pub@example.com"))
        artifact = db.get(Artifact, published)
        artifact.owner_id = target.id
        db.commit()
        with pytest.raises(ValidationError):
            users.update_user(db.merge(owner), target, "Pub", "guest")


def test_staff_see_shared_with_me_only_when_there_is_something(app, cfg, browser, published, make_user):
    make_user("pub@example.com")
    staff = Browser(app)
    staff.login("pub@example.com")
    assert 'href="/shared"' not in staff.get("/admin/files/").get_data(as_text=True)
    _sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="pub@example.com")
    assert 'href="/shared"' in staff.get("/admin/files/").get_data(as_text=True)
    assert frame_path(open_link(staff, slug).get_data(as_text=True)), "their sign-in stands in for the emailed code"


def test_invitation_points_to_the_sign_in_page(app, cfg, outbox, browser, published):
    browser.post(f"/admin/files/{published}/shares/new", {"label": "Pack", "mode": "email", "recipients": ANNA,
                                                          "send_invite": "1", "viewing_mode": "preview"})
    assert outbox and "https://app.test/login" in outbox[-1][2]
