import dataclasses
import io
import re
import secrets
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from easyshare import clock
from easyshare.config import Config
from easyshare.content import create_content_app
from easyshare.db import db
from easyshare.models import ActivityEvent, Artifact, Folder, OtpChallenge, Recipient, Session, Share, User, Version
from easyshare.services import PermissionDenied, ValidationError, artifacts, folders, shares, uploads

from .conftest import APP, Browser
from .test_files import CONTENT, artifact_id, upload

SECRET_PAGE = b"<!doctype html><title>Q3 board pack</title><h1>CONFIDENTIAL-MARKER</h1>"


@pytest.fixture()
def cfg(tmp_path):
    return Config(
        app_url=APP, content_url=CONTENT, data_dir=tmp_path / "data",
        secret_key=secrets.token_urlsafe(48).encode(), encryption_key=Fernet.generate_key().decode(),
        credential_pepper=secrets.token_urlsafe(48).encode(),
        mail_enabled=True, mail_host="smtp.test", mail_from_address="easyshare@example.org",
    )


@pytest.fixture()
def outbox(app):
    sent = []
    app.extensions["mail_sender"] = lambda to, subject, body: sent.append((to, subject, body))
    return sent


@pytest.fixture()
def content(app, cfg):
    return create_content_app(cfg).test_client()


@pytest.fixture()
def published(app, browser, owner):
    """A published confidential file owned by the owner. Returns its ID."""
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "Q3 board pack.html", SECRET_PAGE))
    with app.app_context():
        artifact = db.get(Artifact, aid)
        artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()
    return aid


def make_share(app, cfg, aid=None, folder_id=None, user_email="owner@example.com", show_identity=True, **kw):
    """show_identity=False: the PIN and email pages say only "Protected content"."""
    kw.setdefault("label", "Test link")
    kw.setdefault("mode", "pin")
    if kw["mode"] in ("pin", "email_pin"):
        kw.setdefault("pin_strategy", "shared")
    if kw["mode"] == "public":
        kw.setdefault("confirm_public", True)
    with app.app_context():
        actor = db.scalar(select(User).where(User.email_norm == user_email))
        share, reveal = shares.create(actor, cfg, shares.ShareInput(**kw),
                                      artifact=db.get(Artifact, aid) if aid else None,
                                      folder=db.get(Folder, folder_id) if folder_id else None)
        share.show_identity = show_identity
        db.commit()
        return share.id, share.slug, reveal


def frame_path(html):
    match = re.search(r'<iframe class="viewer-frame" src="https://content\.test(/c/[^"]+)" sandbox="allow-scripts"', html)
    return match.group(1) if match else None


def open_link(visitor, slug):
    return visitor.get(f"/s/{slug}", follow_redirects=True)


def enter_pin(visitor, slug, pin):
    return visitor.post(f"/s/{slug}/pin", {"pin": pin}, form_page=f"/s/{slug}")


def code_from(outbox):
    return re.search(r"\b(\d{6})\b", outbox[-1][2]).group(1)


def events(app, name):
    with app.app_context():
        return list(db.scalars(select(ActivityEvent).where(ActivityEvent.event_type == name)))


# --- Creating links -------------------------------------------------------------------

def test_create_pin_link_through_the_form(app, browser, published):
    page = browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert "Anyone with the PIN" in page
    response = browser.post(f"/admin/files/{published}/shares/new",
                            {"label": "Client review", "mode": "pin", "pin_strategy": "shared",
                             "viewing_mode": "preview", "expiry": "30", "version_policy": "fixed"})
    html = response.get_data(as_text=True)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    slug = re.search(r'value="https://app\.test/s/([A-Za-z0-9_-]+)"', html).group(1)
    pin = re.search(r'id="shared-pin" value="(\d{8})"', html).group(1)
    assert len(slug) >= 22, "random addresses carry at least 128 bits"
    with app.app_context():
        share = db.scalar(select(Share).where(Share.slug == slug))
        assert pin not in (share.shared_pin_hash or "") and share.shared_pin_hash.startswith("$argon2id$")
        assert share.version_policy == "fixed" and share.fixed_version_id
        days = (share.expires_at - clock.now()).days
        assert 29 <= days <= 30
        manage = browser.get(f"/admin/shares/{share.id}").get_data(as_text=True)
    assert pin not in manage, "the PIN is shown once and never again"
    assert "Private" not in browser.get(f"/admin/files/{published}").get_data(as_text=True).split("</h1>")[1][:400]


def test_draft_file_cannot_be_shared(app, cfg, folder):
    with pytest.raises(ValidationError) as error:
        make_share(app, cfg, folder["draft.html"])
    assert error.value.key == "shares.error.not_published"


def test_upload_into_a_shared_folder_shows_in_its_link_at_once(app, cfg, browser, folder):
    """Like any file drive: a file put into a shared folder is shared with it."""
    _sid, slug, reveal = make_share(app, cfg, folder_id=folder["folder"], label="Folder link", show_identity=False)
    response = upload(browser, "late.html", b"<h1>LATE</h1>", folder_id=folder["folder"])
    assert response.headers["Location"].endswith("/shares/new"), "one upload goes straight on to sharing"
    aid = artifact_id(response)
    with app.app_context():
        assert db.get(Artifact, aid).current_version_id == db.get(Artifact, aid).versions[0].id
    page = browser.get(f"/admin/files/{aid}").get_data(as_text=True)
    assert "Only you can see this file" not in page and f"/admin/files/{aid}/shares/new" in page
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    assert "late" in open_link(visitor, slug).get_data(as_text=True)


def test_upload_into_a_public_folder_needs_the_box_ticked(app, cfg, browser, folder):
    make_share(app, cfg, folder_id=folder["folder"], mode="public", label="Open folder")
    form = browser.get(f"/admin/files/upload?folder={folder['folder']}").get_data(as_text=True)
    assert 'data-public="1"' in form and 'name="confirm_public"' in form
    with app.app_context():
        before = db.scalar(select(func.count()).select_from(Artifact))
        blobs = len(list((cfg.data_dir / "blobs").rglob("original")))
    refused = upload(browser, "open.html", b"<h1>OPEN</h1>", folder_id=folder["folder"])
    assert refused.status_code == 302 and "/upload" in refused.headers["Location"]
    with app.app_context():
        assert db.scalar(select(func.count()).select_from(Artifact)) == before, "nothing stored without the tick"
        assert len(list((cfg.data_dir / "blobs").rglob("original"))) == blobs
    aid = artifact_id(upload(browser, "open.html", b"<h1>OPEN</h1>", folder_id=folder["folder"], confirm_public="1"))
    with app.app_context():
        assert db.get(Artifact, aid).current_version_id is not None


def test_revoked_link_can_be_restored(app, cfg, browser, published):
    sid, slug, reveal = make_share(app, cfg, published)
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    assert 'name="pin"' not in open_link(visitor, slug).get_data(as_text=True)
    browser.post(f"/admin/shares/{sid}/revoke", form_page=f"/admin/shares/{sid}")
    assert open_link(visitor, slug).status_code == 404
    assert "Restore link" in browser.get(f"/admin/shares/{sid}").get_data(as_text=True)

    browser.post(f"/admin/shares/{sid}/restore", form_page=f"/admin/shares/{sid}")
    with app.app_context():
        assert db.get(Share, sid).revoked_at is None and shares.state(db.get(Share, sid), cfg) == "active"
    again = open_link(visitor, slug)
    assert again.status_code == 200 and 'name="pin"' in again.get_data(as_text=True), \
        "a viewer from before the revocation passes the gate again"
    fresh = Browser(app)
    enter_pin(fresh, slug, reveal.shared_pin)
    opened = open_link(fresh, slug)
    assert opened.status_code == 200 and 'name="pin"' not in opened.get_data(as_text=True), "same address, same PIN"

    # A public link comes back only with the public confirmation.
    pid, _slug, _ = make_share(app, cfg, published, mode="public", label="Open")
    with app.app_context():
        actor = db.scalar(select(User).where(User.role == "owner"))
        shares.revoke(actor, db.get(Share, pid))
        with pytest.raises(ValidationError) as error:
            shares.restore(actor, cfg, db.get(Share, pid))
        assert error.value.key == "shares.error.public_confirm"
        shares.restore(actor, cfg, db.get(Share, pid), confirm_public=True)
        assert db.get(Share, pid).revoked_at is None


def test_rows_show_opens_restore_and_where_you_are(app, cfg, browser, published):
    sid, slug, reveal = make_share(app, cfg, published, label="Board")
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    open_link(visitor, slug)
    page = browser.get(f"/admin/files/{published}").get_data(as_text=True)
    assert "Opens: 1" in page, "the link row says how often it was opened"
    assert "Recent activity" in page and "Opened · Board" in page, "the file page shows what happened to it"
    crumbs = page.split('class="crumbs"')[1].split("</nav>")[0]
    assert 'href="/admin/files/"' in crumbs and '<span aria-current="page">Q3 board pack</span>' in crumbs

    browser.post(f"/admin/shares/{sid}/revoke", form_page=f"/admin/shares/{sid}")
    listing = browser.get("/admin/shares").get_data(as_text=True)
    assert f'action="/admin/shares/{sid}/restore"' in listing and "</svg>Restore</button>" in listing, \
        "a revoked link is restored from its row"
    link_page = browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    trail = link_page.split('class="crumbs"')[1].split("</nav>")[0]
    assert f'href="/admin/files/{published}"' in trail and '<span aria-current="page">Board</span>' in trail


def test_link_of_a_deleted_file_says_so_and_cannot_be_restored(app, cfg, browser, published):
    sid, _slug, _ = make_share(app, cfg, published, label="Board")
    browser.post(f"/admin/files/{published}/trash", form_page="/admin/files/")
    listing = browser.get("/admin/shares").get_data(as_text=True)
    assert "File deleted" in listing and f'action="/admin/shares/{sid}/restore"' not in listing
    link_page = browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    assert "no longer exists" in link_page and f'action="/admin/shares/{sid}/restore"' not in link_page
    answer = browser.post(f"/admin/shares/{sid}/restore", form_page=f"/admin/shares/{sid}", follow_redirects=True).get_data(as_text=True)
    assert "no longer exists" in answer
    with app.app_context():
        assert db.get(Share, sid).revoked_at is not None, "still revoked"


def test_breadcrumb_of_a_file_in_a_folder_passes_through_the_folder(browser, folder):
    inside = browser.get(f"/admin/files/{folder['inside.html']}").get_data(as_text=True)
    assert f'href="/admin/folders/{folder["folder"]}"' in inside.split('class="crumbs"')[1].split("</nav>")[0]


def test_creating_an_email_link_can_email_it_with_your_own_message(app, cfg, browser, published, outbox):
    form = browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert 'name="send_invite" value="1" checked' in form and "shared something with you." in form, \
        "sending is on by default and the message is prefilled"
    assert "data-recipients" in form

    fields = {"label": "Board", "mode": "email", "recipients": "anna@example.com\nben@example.com", "viewing_mode": "preview",
              "expiry": "30", "version_policy": "fixed", "send_invite": "1",
              "invite_message": "Hi both,\r\n\r\n\r\n\r\nhere is the pack for Thursday.\x07"}
    page = browser.post(f"/admin/files/{published}/shares/new", fields, form_page=f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert "emailed to 2 people" in page
    assert sorted(to for to, _s, _b in outbox) == ["anna@example.com", "ben@example.com"]
    body = outbox[0][2]
    assert body.startswith("Hi both,\n\nhere is the pack for Thursday.\n\nOpen it here:\nhttps://app.test/s/"), \
        "your words first, tidied: no control characters, no runs of blank lines"
    assert "Q3 board" not in body and "Enter this email address when asked" in body, "still no file name, and how to open it"

    # Unticked: the link is made and nobody is emailed.
    del outbox[:]
    quiet = {**fields, "label": "Quiet"}
    quiet.pop("send_invite")
    assert "emailed to" not in browser.post(f"/admin/files/{published}/shares/new", quiet,
                                            form_page=f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert outbox == []


def test_forgot_password_sends_a_one_time_link(app, owner, outbox):
    visitor = Browser(app)
    assert 'href="/login/forgot"' in visitor.get("/login").get_data(as_text=True), "offered because email works"

    unknown = visitor.post("/login/forgot", {"email": "nobody@example.com"}, form_page="/login/forgot")
    assert unknown.status_code == 200 and "on its way" in unknown.get_data(as_text=True)
    assert outbox == [], "no mail for an address without an account"

    known = visitor.post("/login/forgot", {"email": " Owner@Example.com "}, form_page="/login/forgot")
    assert "on its way" in known.get_data(as_text=True), "the same answer either way"
    assert len(outbox) == 1 and outbox[0][0].lower() == "owner@example.com"
    path = re.search(r"https://[^/\s]+(/account/\S+)", outbox[0][2]).group(1)

    new_password = "a brand new passphrase 42"
    saved = visitor.post(path, {"password": new_password, "password_confirm": new_password}, form_page=path)
    assert saved.status_code == 302
    assert visitor.get(path).status_code == 404, "the link works once"
    assert Browser(app).login("owner@example.com").status_code == 401, "the old password is gone"
    assert Browser(app).login("owner@example.com", new_password).status_code == 302


def test_forgot_password_is_rate_limited(app, owner, outbox):
    visitor = Browser(app)
    codes = [visitor.post("/login/forgot", {"email": "owner@example.com"}, form_page="/login/forgot").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429] and len(outbox) == 3


def test_link_name_defaults_to_the_target_name(app, cfg, browser, published):
    form = browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert 'name="label" value="Q3 board pack"' in form, "the form suggests a name"
    first, _slug, _ = make_share(app, cfg, published, label="")
    second, _slug, _ = make_share(app, cfg, published, label="   ")
    with app.app_context():
        assert [db.get(Share, sid).label for sid in (first, second)] == ["Q3 board pack", "Q3 board pack (2)"]


@pytest.mark.parametrize(
    "kw,key",
    [
        ({"mode": "public", "confirm_public": False}, "shares.error.public_confirm"),
        ({"mode": "weird"}, "shares.error.mode"),
        ({"mode": "pin", "pin_strategy": "nope"}, "shares.error.pin_strategy"),
        ({"mode": "email"}, "shares.error.recipients_required"),
        ({"mode": "email", "recipients": "not-an-email"}, "shares.error.bad_recipient"),
        ({"mode": "email", "recipients": "a@example.com, A@Example.com"}, "shares.error.duplicate_recipient"),
        ({"mode": "pin", "pin_strategy": "individual"}, "shares.error.recipients_required"),
        ({"label": "x" * 121}, "shares.error.label"),
        ({"viewing_mode": "everything"}, "shares.error.viewing"),
        ({"slug": "admin"}, "shares.error.slug"),
        ({"slug": "a/b/../c"}, "shares.error.slug"),
        ({"slug": "short"}, "shares.error.slug"),
        ({"expires_at": clock.now() - timedelta(days=1)}, "shares.error.expiry_past"),
    ],
)
def test_invalid_link_settings_rejected(app, cfg, published, kw, key):
    with pytest.raises(ValidationError) as error:
        make_share(app, cfg, published, **kw)
    assert error.value.key == key
    with app.app_context():
        assert db.scalar(select(Share)) is None


def test_custom_slug_unique_and_normalised(app, cfg, published):
    _id, slug, _ = make_share(app, cfg, published, slug="Client-Review-2026")
    assert slug == "client-review-2026"
    with pytest.raises(ValidationError) as error:
        make_share(app, cfg, published, slug="client-review-2026")
    assert error.value.key == "shares.error.slug_taken"


def test_publisher_cannot_share_or_manage_other_users_files(app, cfg, browser, published, make_user):
    make_user("bob@example.com")
    sid, slug, _ = make_share(app, cfg, published)
    with pytest.raises(PermissionDenied):
        make_share(app, cfg, published, user_email="bob@example.com")
    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.get(f"/admin/files/{published}/shares/new").status_code == 404
    assert bob.get(f"/admin/shares/{sid}").status_code == 404
    assert "Test link" not in bob.get("/admin/shares").get_data(as_text=True)
    for action in ("revoke", "rotate-url", "rotate-pin", "add-recipients"):
        assert bob.post(f"/admin/shares/{sid}/{action}", form_page="/admin/shares").status_code == 404
    with app.app_context():
        share = db.get(Share, sid)
        assert share.revoked_at is None and share.slug == slug


# --- Public links ------------------------------------------------------------------------

def test_public_link_opens_without_sign_in(app, cfg, published, content):
    _sid, slug, _ = make_share(app, cfg, published, mode="public")
    visitor = Browser(app)
    response = open_link(visitor, slug)
    html = response.get_data(as_text=True)
    assert response.status_code == 200 and "Q3 board pack" in html
    assert content.get(frame_path(html), base_url=CONTENT).get_data() == SECRET_PAGE
    opened = events(app, "share.opened")
    assert len(opened) == 1 and '"auth": "public"' in opened[0].metadata_json and opened[0].recipient_id is None
    with app.app_context():
        assert db.scalar(select(User).where(User.role != "owner")) is None, "no account is created"


def test_public_policy_and_restricted_files(app, cfg, browser, published):
    sid, slug, _ = make_share(app, cfg, published, mode="public")
    _pid, pin_slug, pin_reveal = make_share(app, cfg, published)
    visitor = Browser(app)
    assert open_link(visitor, slug).status_code == 200
    with app.app_context():
        assert shares.exposure(db.get(Artifact, published), cfg).level == "public", "a PIN link never hides a public one"

    off = dataclasses.replace(cfg, allow_public=False)
    with app.app_context():
        assert shares.state(db.get(Share, sid), off) == "blocked"
        with pytest.raises(ValidationError):
            shares.create(db.scalar(select(User)), off, shares.ShareInput(label="x", mode="public", confirm_public=True),
                          artifact=db.get(Artifact, published))
        db.rollback()

    browser.post(f"/admin/files/{published}/restrict", form_page=f"/admin/files/{published}")
    assert open_link(visitor, slug).status_code == 404
    with app.app_context():
        assert db.get(Share, sid).revoked_at is not None, "restricting revokes public links"
        assert shares.exposure(db.get(Artifact, published), cfg).level == "protected"
    with pytest.raises(ValidationError) as error:
        make_share(app, cfg, published, mode="public")
    assert error.value.key == "shares.error.restricted"
    browser.post(f"/admin/files/{published}/unrestrict", form_page=f"/admin/files/{published}")
    assert open_link(visitor, slug).status_code == 404, "revoked links do not come back"
    assert enter_pin(Browser(app), pin_slug, pin_reveal.shared_pin).status_code == 302


# --- The gate reveals nothing -----------------------------------------------------------

def test_gate_shows_no_metadata_and_blocks_everything_before_auth(app, cfg, published, content):
    sid, slug, _ = make_share(app, cfg, published, label="Board pack for Acme")
    with app.app_context():
        db.get(Share, sid).show_identity = False   # the owner chose "Protected content" only
        db.commit()
    visitor = Browser(app)
    response = visitor.get(f"/s/{slug}")
    html = response.get_data(as_text=True)
    assert response.status_code == 200 and "Protected content" in html
    for secret in ("Q3 board", "board pack", "Board pack for Acme", "CONFIDENTIAL", ".html", "iframe", published, sid, "owner@"):
        assert secret not in html, secret
    assert visitor.get(f"/s/{slug}/download").status_code == 302
    assert visitor.get(f"/s/{slug}/f/{published}").status_code == 404
    with app.app_context():
        assert db.scalar(select(Session).where(Session.kind == "viewer")) is None


def test_unavailable_links_all_look_the_same(app, cfg, browser, published):
    visitor = Browser(app)
    unknown = visitor.get("/s/this-link-never-existed")
    sid, slug, _ = make_share(app, cfg, published)
    browser.post(f"/admin/shares/{sid}/revoke", form_page=f"/admin/shares/{sid}")
    revoked = visitor.get(f"/s/{slug}")
    assert unknown.status_code == revoked.status_code == 404
    strip = lambda r: re.sub(r'value="[0-9a-f]{64}"', "", r.get_data(as_text=True)).replace("this-link-never-existed", slug)
    assert strip(unknown) == strip(revoked)


# --- PIN ---------------------------------------------------------------------------------

def test_shared_pin(app, cfg, published, content):
    _sid, slug, reveal = make_share(app, cfg, published, show_identity=False)
    visitor = Browser(app)
    wrong = enter_pin(visitor, slug, "00000000")
    assert wrong.status_code == 401 and "CONFIDENTIAL" not in wrong.get_data(as_text=True)
    assert "Q3 board" not in open_link(visitor, slug).get_data(as_text=True)
    assert enter_pin(visitor, slug, reveal.shared_pin[:4] + " " + reveal.shared_pin[4:]).status_code == 302
    html = open_link(visitor, slug).get_data(as_text=True)
    assert "Q3 board pack" in html
    assert content.get(frame_path(html), base_url=CONTENT).status_code == 200
    auth = [e for e in events(app, "share.auth") if e.result == "ok"]
    assert '"auth": "pin_shared"' in auth[0].metadata_json and auth[0].recipient_id is None
    assert all(reveal.shared_pin not in (e.metadata_json or "") for e in events(app, "share.auth"))


def test_pin_guessing_is_rate_limited(app, cfg, published):
    _sid, slug, reveal = make_share(app, cfg, published, show_identity=False)
    attacker = Browser(app)
    for _ in range(5):
        assert enter_pin(attacker, slug, "11111111").status_code == 401
    assert enter_pin(attacker, slug, "11111111").status_code == 429
    assert enter_pin(attacker, slug, reveal.shared_pin).status_code == 429, "no guessing through the limit"
    start = clock.now()
    clock.set_clock(lambda: start + timedelta(minutes=6))
    assert enter_pin(attacker, slug, reveal.shared_pin).status_code == 302, "the lockout is temporary"


def test_personal_pins_are_attributed_and_revocable_one_by_one(app, cfg, browser, published):
    sid, slug, reveal = make_share(app, cfg, published, pin_strategy="individual", recipients="Anna\nBen")
    pins = dict(reveal.recipient_pins)
    assert set(pins) == {"Anna", "Ben"} and pins["Anna"] != pins["Ben"]
    anna, ben = Browser(app), Browser(app)
    assert enter_pin(anna, slug, pins["Anna"]).status_code == 302
    assert enter_pin(ben, slug, pins["Ben"]).status_code == 302
    with app.app_context():
        anna_id = db.scalar(select(Recipient.id).where(Recipient.label == "Anna"))
        sessions = {s.recipient_id: s.auth_method for s in db.scalars(select(Session).where(Session.auth_stage == "full",
                                                                                         Session.kind == "viewer"))}
        assert sessions[anna_id] == "pin_individual"
        assert all(pins["Anna"] not in (r.pin_hash + r.pin_lookup_digest) for r in db.scalars(select(Recipient)))
    assert "not verified" in browser.get(f"/admin/shares/{sid}").get_data(as_text=True)

    browser.post(f"/admin/shares/{sid}/recipients/{anna_id}/revoke", form_page=f"/admin/shares/{sid}")
    assert 'class="gate-title' in open_link(anna, slug).get_data(as_text=True), "open session ends on revoke"
    assert enter_pin(Browser(app), slug, pins["Anna"]).status_code == 401
    assert "Q3 board pack" in open_link(ben, slug).get_data(as_text=True), "other grants are unaffected"


def test_rotating_a_pin_ends_old_access(app, cfg, browser, published):
    sid, slug, reveal = make_share(app, cfg, published)
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    response = browser.post(f"/admin/shares/{sid}/rotate-pin", form_page=f"/admin/shares/{sid}")
    new_pin = re.search(r'id="shared-pin" value="(\d{8})"', response.get_data(as_text=True)).group(1)
    assert new_pin != reveal.shared_pin
    assert 'class="gate-title' in open_link(visitor, slug).get_data(as_text=True)
    assert enter_pin(Browser(app), slug, reveal.shared_pin).status_code == 401
    assert enter_pin(Browser(app), slug, new_pin).status_code == 302


# --- Email code ----------------------------------------------------------------------------

def request_code(visitor, slug, email):
    return visitor.post(f"/s/{slug}/email", {"email": email}, form_page=f"/s/{slug}", follow_redirects=True)


def enter_code(visitor, slug, code):
    return visitor.post(f"/s/{slug}/code", {"code": code}, form_page=f"/s/{slug}")


def test_email_code_grants_verified_access(app, cfg, published, outbox, content):
    _sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="Anna@Example.com", show_identity=False)
    visitor = Browser(app)
    page = request_code(visitor, slug, " anna@example.COM ")
    assert "code is on its way" in page.get_data(as_text=True)
    assert len(outbox) == 1 and outbox[0][0] == "Anna@Example.com"
    assert "Q3 board" not in outbox[0][2] and "board" not in outbox[0][1], "the email never names the content"
    code = code_from(outbox)
    with app.app_context():
        challenge = db.scalar(select(OtpChallenge))
        assert code not in challenge.code_digest and len(challenge.code_digest) == 64
    assert enter_code(visitor, slug, code).status_code == 302
    html = open_link(visitor, slug).get_data(as_text=True)
    assert "Q3 board pack" in html and content.get(frame_path(html), base_url=CONTENT).status_code == 200
    with app.app_context():
        session = db.scalar(select(Session).where(Session.auth_stage == "full", Session.kind == "viewer"))
        assert session.auth_method == "email_otp" and session.recipient.email_norm == "anna@example.com"
        assert db.scalar(select(User).where(User.email_norm == "anna@example.com")) is None
        assert all(code not in (e.metadata_json or "") for e in db.scalars(select(ActivityEvent)))


def test_unlisted_email_gets_the_same_answer_and_no_mail(app, cfg, published, outbox):
    _sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com", show_identity=False)
    listed, stranger = Browser(app), Browser(app)
    a = request_code(listed, slug, "anna@example.com")
    b = request_code(stranger, slug, "mallory@example.com")
    strip = lambda r: re.sub(r'value="[0-9a-f]{64}"', "", r.get_data(as_text=True))
    assert a.status_code == b.status_code == 200 and strip(a) == strip(b)
    assert [m[0] for m in outbox] == ["anna@example.com"]
    assert enter_code(stranger, slug, code_from(outbox)).status_code == 401, "a code is bound to the browser that asked"
    assert "Q3 board" not in open_link(stranger, slug).get_data(as_text=True)


def test_code_expiry_replay_resend_and_attempt_cap(app, cfg, published, outbox):
    _sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com\nben@example.com")
    start = clock.now()
    clock.set_clock(lambda: start)

    late = Browser(app)
    request_code(late, slug, "anna@example.com")
    expired = code_from(outbox)
    clock.set_clock(lambda: start + timedelta(minutes=5, seconds=1))
    assert enter_code(late, slug, expired).status_code == 401, "expired"

    # Resend (after the cooldown) invalidates the earlier code.
    visitor = Browser(app)
    request_code(visitor, slug, "anna@example.com")
    first = code_from(outbox)
    count = len(outbox)
    request_code(visitor, slug, "anna@example.com")
    assert len(outbox) == count, "no second email inside the 60 second cooldown"
    clock.set_clock(lambda: start + timedelta(minutes=7))
    request_code(visitor, slug, "anna@example.com")
    second = code_from(outbox)
    if first != second:
        assert enter_code(visitor, slug, first).status_code == 401, "old code is dead after a resend"
    assert enter_code(visitor, slug, second).status_code == 302

    # Replay in the same browser and in another one.
    assert enter_code(visitor, slug, second).status_code in (302, 401)
    other = Browser(app)
    request_code(other, slug, "mallory@example.com")
    assert enter_code(other, slug, second).status_code == 401

    # Five wrong attempts burn the challenge, even if the sixth guess is right.
    guesser = Browser(app)
    request_code(guesser, slug, "ben@example.com")
    good = code_from(outbox)
    wrong = "000000" if good != "000000" else "111111"
    for _ in range(5):
        assert enter_code(guesser, slug, wrong).status_code == 401
    assert enter_code(guesser, slug, good).status_code == 401


def test_stranger_cannot_cancel_someones_pending_code(app, cfg, published, outbox):
    _sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com", show_identity=False)
    anna = Browser(app)
    request_code(anna, slug, "anna@example.com")
    annas_code = code_from(outbox)
    stranger = Browser(app)
    stranger.client.post(f"/s/{slug}/email", base_url=APP, headers={"Origin": APP},
                         environ_base={"REMOTE_ADDR": "203.0.113.9"},
                         data={"email": "anna@example.com", "csrf_token": stranger.token(f"/s/{slug}")})
    assert len(outbox) == 2, "the stranger's request is from another address, so it is not in Anna's cooldown"
    assert enter_code(anna, slug, annas_code).status_code == 302, "Anna's own code still works"


def test_code_from_one_link_does_not_open_another(app, cfg, published, outbox):
    _a, slug_a, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com", label="A")
    _b, slug_b, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com", label="B")
    visitor = Browser(app)
    request_code(visitor, slug_a, "anna@example.com")
    code = code_from(outbox)
    request_code(visitor, slug_b, "mallory@example.com")
    assert enter_code(visitor, slug_b, code).status_code == 401
    assert enter_code(visitor, slug_a, code).status_code == 302
    assert 'class="gate-title' in open_link(visitor, slug_b).get_data(as_text=True), "a session is for one link only"


def test_email_plus_pin_needs_both_for_the_same_person(app, cfg, published, outbox):
    _sid, slug, reveal = make_share(app, cfg, published, mode="email_pin", pin_strategy="individual", show_identity=False,
                                    recipients="anna@example.com\nben@example.com")
    pins = dict(reveal.recipient_pins)
    visitor = Browser(app)
    # The PIN alone does nothing; the PIN step is not reachable before the email step.
    assert enter_pin(visitor, slug, pins["anna@example.com"]).status_code == 302
    assert "Enter your email" in open_link(visitor, slug).get_data(as_text=True)

    request_code(visitor, slug, "anna@example.com")
    assert enter_code(visitor, slug, code_from(outbox)).status_code == 302
    page = open_link(visitor, slug).get_data(as_text=True)
    assert "Enter the PIN" in page and "Q3 board" not in page, "email alone is not enough"
    assert visitor.get(f"/s/{slug}/download").status_code == 302
    assert enter_pin(visitor, slug, pins["ben@example.com"]).status_code == 401, "someone else's PIN is refused"
    assert enter_pin(visitor, slug, pins["anna@example.com"]).status_code == 302
    assert "Q3 board pack" in open_link(visitor, slug).get_data(as_text=True)
    with app.app_context():
        session = db.scalar(select(Session).where(Session.auth_stage == "full", Session.kind == "viewer"))
        assert session.auth_method == "email_otp+pin_individual"


# --- Time, revocation, versions ---------------------------------------------------------------

def test_schedule_and_expiry(app, cfg, published):
    start = clock.now()
    _sid, slug, reveal = make_share(app, cfg, published, starts_at=start + timedelta(hours=1),
                                    expires_at=start + timedelta(hours=2))
    visitor = Browser(app)
    assert visitor.get(f"/s/{slug}").status_code == 404, "not started"
    with app.app_context():
        assert shares.exposure(db.get(Artifact, published), cfg).level == "private"
    clock.set_clock(lambda: start + timedelta(hours=1, seconds=1))
    assert enter_pin(visitor, slug, reveal.shared_pin).status_code == 302
    assert open_link(visitor, slug).status_code == 200
    clock.set_clock(lambda: start + timedelta(hours=2))
    assert open_link(visitor, slug).status_code == 404, "expired exactly at the boundary"


def test_recipient_expiry_is_independent(app, cfg, published):
    _sid, slug, reveal = make_share(app, cfg, published, pin_strategy="individual", recipients="Anna\nBen")
    pins = dict(reveal.recipient_pins)
    with app.app_context():
        anna = db.scalar(select(Recipient).where(Recipient.label == "Anna"))
        anna.expires_at = clock.now() + timedelta(hours=1)
        db.commit()
    anna_browser = Browser(app)
    enter_pin(anna_browser, slug, pins["Anna"])
    start = clock.now()
    clock.set_clock(lambda: start + timedelta(hours=1, minutes=1))
    assert 'class="gate-title' in open_link(anna_browser, slug).get_data(as_text=True)
    assert enter_pin(Browser(app), slug, pins["Anna"]).status_code == 401
    assert enter_pin(Browser(app), slug, pins["Ben"]).status_code == 302


@pytest.mark.parametrize("how", ["revoke", "rotate-url", "suspend", "logout"])
def test_access_ends_on_the_next_request(app, cfg, browser, published, content, how):
    sid, slug, reveal = make_share(app, cfg, published, viewing_mode="preview_download", show_identity=False)
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    path = frame_path(open_link(visitor, slug).get_data(as_text=True))
    assert content.get(path, base_url=CONTENT).status_code == 200
    assert visitor.get(f"/s/{slug}/download").status_code == 200

    if how == "suspend":
        browser.post(f"/admin/files/{published}/suspend", form_page=f"/admin/files/{published}")
    elif how == "logout":
        visitor.post(f"/s/{slug}/exit", form_page=f"/s/{slug}")
    else:
        browser.post(f"/admin/shares/{sid}/{how}", form_page=f"/admin/shares/{sid}")

    assert content.get(path, base_url=CONTENT).status_code == 404
    assert content.head(path, base_url=CONTENT).status_code == 404
    assert content.get(path, base_url=CONTENT, headers={"Range": "bytes=0-5"}).status_code == 404
    assert visitor.get(f"/s/{slug}/download").status_code in (302, 404)
    assert "Q3 board" not in open_link(visitor, slug).get_data(as_text=True)
    if how == "rotate-url":
        with app.app_context():
            new_slug = db.get(Share, sid).slug
        assert new_slug != slug and visitor.get(f"/s/{slug}").status_code == 404, "no redirect from the old address"
        assert enter_pin(Browser(app), new_slug, reveal.shared_pin).status_code == 302
    if how == "suspend":
        browser.post(f"/admin/files/{published}/resume", form_page=f"/admin/files/{published}")
        assert "Q3 board pack" in open_link(visitor, slug).get_data(as_text=True)


def test_links_are_independent(app, cfg, browser, published):
    a_id, a_slug, a = make_share(app, cfg, published, label="A")
    _b_id, b_slug, b = make_share(app, cfg, published, label="B")
    assert a.shared_pin != b.shared_pin or a_slug != b_slug
    visitor = Browser(app)
    assert enter_pin(visitor, b_slug, a.shared_pin).status_code == (302 if a.shared_pin == b.shared_pin else 401)
    enter_pin(visitor, a_slug, a.shared_pin)
    enter_pin(visitor, b_slug, b.shared_pin)
    browser.post(f"/admin/shares/{a_id}/revoke", form_page=f"/admin/shares/{a_id}")
    assert open_link(visitor, a_slug).status_code == 404
    assert "Q3 board pack" in open_link(visitor, b_slug).get_data(as_text=True)


def test_fixed_and_latest_links_and_public_publish_confirmation(app, cfg, browser, published, content):
    _f, fixed_slug, _ = make_share(app, cfg, published, mode="public", label="Fixed public")
    _l, latest_slug, latest = make_share(app, cfg, published, version_policy="latest", label="Latest PIN")
    fixed_visitor, latest_visitor = Browser(app), Browser(app)
    enter_pin(latest_visitor, latest_slug, latest.shared_pin)

    def body(visitor, slug):
        return content.get(frame_path(open_link(visitor, slug).get_data(as_text=True)), base_url=CONTENT).get_data()

    assert body(fixed_visitor, fixed_slug) == body(latest_visitor, latest_slug) == SECRET_PAGE
    browser.post(f"/admin/files/{published}/versions", {"file": (io.BytesIO(b"<h1>VERSION-TWO</h1>"), "v2.html")},
                 form_page=f"/admin/files/{published}", content_type="multipart/form-data")
    with app.app_context():
        v2 = db.get(Artifact, published).versions[0].id
        assert db.get(Artifact, published).current_version_id == v2, "a new version is live at once"
    assert body(latest_visitor, latest_slug) == b"<h1>VERSION-TWO</h1>"
    assert body(fixed_visitor, fixed_slug) == SECRET_PAGE, "fixed links keep their version"

    # Behind a public link that follows the latest version, a new version is a public act.
    make_share(app, cfg, published, mode="public", version_policy="latest", label="Latest public")
    page = browser.get(f"/admin/files/{published}").get_data(as_text=True)
    assert "Show it straight away through the public links: Latest public" in page
    refused = browser.post(f"/admin/files/{published}/versions", {"file": (io.BytesIO(b"<h1>VERSION-THREE</h1>"), "v3.html")},
                           form_page=f"/admin/files/{published}", content_type="multipart/form-data", follow_redirects=True)
    assert "Latest public" in refused.get_data(as_text=True)
    with app.app_context():
        artifact = db.get(Artifact, published)
        assert artifact.current_version_id == v2 and len(artifact.versions) == 2, "refused: nothing stored"
        assert len(list((cfg.data_dir / "blobs").rglob("original"))) == 2
    browser.post(f"/admin/files/{published}/versions", {"file": (io.BytesIO(b"<h1>VERSION-THREE</h1>"), "v3.html"),
                                                         "confirm_public": "1"},
                 form_page=f"/admin/files/{published}", content_type="multipart/form-data")
    assert body(latest_visitor, latest_slug) == b"<h1>VERSION-THREE</h1>"
    with app.app_context():
        v3 = db.get(Artifact, published).versions[0]
        assert v3.number == 3 and db.get(Artifact, published).current_version_id == v3.id
        # Putting an older version back through a public link still asks first.
        with pytest.raises(ValidationError) as error:
            artifacts.publish(db.scalar(select(User)), db.get(Artifact, published), db.get(Version, v2), cfg=cfg)
        assert error.value.key == "files.error.public_confirm" and "Latest public" in error.value.params["links"]
        db.rollback()


# --- Viewing modes -------------------------------------------------------------------------------

def test_preview_only_has_no_download(app, cfg, published):
    _sid, slug, reveal = make_share(app, cfg, published, viewing_mode="preview")
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    html = open_link(visitor, slug).get_data(as_text=True)
    assert frame_path(html) and "/download" not in html
    assert visitor.get(f"/s/{slug}/download").status_code == 403
    denied = [e for e in events(app, "share.download") if e.result == "denied"]
    assert denied and denied[0].reason_code == "preview_only"


def test_download_only_never_renders(app, cfg, published, content):
    _sid, slug, reveal = make_share(app, cfg, published, viewing_mode="download")
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    html = open_link(visitor, slug).get_data(as_text=True)
    assert frame_path(html) is None and "<iframe" not in html
    response = visitor.get(f"/s/{slug}/download")
    assert response.get_data() == SECRET_PAGE and response.headers["Content-Disposition"].startswith("attachment")
    assert response.headers["Content-Type"] == "application/octet-stream"


def test_unpreviewable_file_does_not_fall_back_to_download(app, cfg, browser, owner):
    browser.login("owner@example.com")
    from .test_files import make_zip

    aid = artifact_id(upload(browser, "contract.docx", make_zip({"[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>"})))
    with app.app_context():
        artifact = db.get(Artifact, aid)
        artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()
    with pytest.raises(ValidationError):
        make_share(app, cfg, aid, viewing_mode="preview")   # a view-only link would open onto nothing
    # A link made before that rule, or one whose file later got a version that cannot be shown:
    sid, slug, reveal = make_share(app, cfg, aid, viewing_mode="preview_download")
    with app.app_context():
        db.get(Share, sid).viewing_mode = "preview"
        db.commit()
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    html = open_link(visitor, slug).get_data(as_text=True)
    assert "cannot be shown here" in html and "/download" not in html
    assert visitor.get(f"/s/{slug}/download").status_code == 403


# --- Folder links -----------------------------------------------------------------------------------

@pytest.fixture()
def folder(app, cfg, browser, owner):
    """A folder with one published file, one draft and one file left outside."""
    browser.login("owner@example.com")
    ids = {}
    for name, body in (("inside.html", b"<h1>INSIDE</h1>"), ("outside.html", b"<h1>OUTSIDE</h1>")):
        ids[name] = artifact_id(upload(browser, name, body))   # published at upload
    with app.app_context():
        actor = db.merge(owner)
        f = folders.create(actor, "Client pack")
        # A draft, as an upload through the API or into a shared folder is.
        draft = artifacts.create(actor, "draft", uploads.ingest(cfg, "draft.html", io.BytesIO(b"<h1>DRAFT</h1>")))
        ids["draft.html"] = draft.id
        for name in ("inside.html", "draft.html"):
            folders.move(actor, cfg, db.get(Artifact, ids[name]), f)
        db.commit()
        ids["folder"] = f.id
    return ids


def test_folder_link_lists_only_published_files_after_auth(app, cfg, folder, content):
    _sid, slug, reveal = make_share(app, cfg, folder_id=folder["folder"], label="Folder link", show_identity=False)
    visitor = Browser(app)
    gate = visitor.get(f"/s/{slug}").get_data(as_text=True)
    assert "Client pack" not in gate and "inside" not in gate
    assert visitor.get(f"/s/{slug}/f/{folder['inside.html']}").status_code == 302

    enter_pin(visitor, slug, reveal.shared_pin)
    index = open_link(visitor, slug).get_data(as_text=True)
    assert "Client pack" in index and "inside" in index
    assert "draft" not in index and "outside" not in index

    page = visitor.get(f"/s/{slug}/f/{folder['inside.html']}").get_data(as_text=True)
    assert content.get(frame_path(page), base_url=CONTENT).get_data() == b"<h1>INSIDE</h1>"
    for other in ("draft.html", "outside.html"):
        assert visitor.get(f"/s/{slug}/f/{folder[other]}").status_code == 404, other
        assert visitor.get(f"/s/{slug}/f/{folder[other]}/download").status_code == 404
    assert visitor.get(f"/s/{slug}/f/does-not-exist").status_code == 404
    assert len(events(app, "share.folder_opened")) == 1
    assert [e.artifact_id for e in events(app, "share.opened")] == [folder["inside.html"]]


def test_folder_membership_is_checked_on_every_request(app, cfg, browser, owner, folder, content):
    sid, slug, reveal = make_share(app, cfg, folder_id=folder["folder"])
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    inside = folder["inside.html"]
    path = frame_path(visitor.get(f"/s/{slug}/f/{inside}").get_data(as_text=True))
    assert content.get(path, base_url=CONTENT).status_code == 200

    # Moving the file out removes it at once, including assets already being viewed.
    response = browser.post(f"/admin/files/{inside}/move", {"folder_id": ""}, form_page=f"/admin/files/{inside}")
    assert response.status_code == 302
    assert content.get(path, base_url=CONTENT).status_code == 404
    assert visitor.get(f"/s/{slug}/f/{inside}").status_code == 404
    assert "inside" not in open_link(visitor, slug).get_data(as_text=True)

    # Moving a published file in makes it visible, and the publisher is told so.
    outside = folder["outside.html"]
    moved = browser.post(f"/admin/files/{outside}/move", {"folder_id": folder["folder"]},
                         form_page=f"/admin/files/{outside}", follow_redirects=True).get_data(as_text=True)
    assert "now visible through these folder links: Test link" in moved
    assert "outside" in open_link(visitor, slug).get_data(as_text=True)

    browser.post(f"/admin/files/{outside}/suspend", form_page=f"/admin/files/{outside}")
    assert "outside" not in open_link(visitor, slug).get_data(as_text=True)

    browser.post(f"/admin/shares/{sid}/revoke", form_page=f"/admin/shares/{sid}")
    assert open_link(visitor, slug).status_code == 404


def test_public_folder_links_need_confirmation_and_skip_restricted_files(app, cfg, browser, owner, folder):
    with pytest.raises(ValidationError):
        make_share(app, cfg, folder_id=folder["folder"], mode="public", confirm_public=False)
    _sid, slug, _ = make_share(app, cfg, folder_id=folder["folder"], mode="public", label="Public folder")
    visitor = Browser(app)
    assert "inside" in open_link(visitor, slug).get_data(as_text=True)
    with app.app_context():
        assert shares.exposure(db.get(Artifact, folder["inside.html"]), cfg).level == "public"
        assert shares.exposure(db.get(Artifact, folder["draft.html"]), cfg).level == "private"

    outside = folder["outside.html"]
    refused = browser.post(f"/admin/files/{outside}/move", {"folder_id": folder["folder"]},
                           form_page=f"/admin/files/{outside}", follow_redirects=True).get_data(as_text=True)
    assert "shared publicly through: Public folder" in refused
    assert "outside" not in open_link(visitor, slug).get_data(as_text=True)

    # Publishing a draft that sits in a public folder is also a public act.
    draft = folder["draft.html"]
    with app.app_context():
        artifact = db.get(Artifact, draft)
        with pytest.raises(ValidationError) as error:
            artifacts.publish(db.merge(owner), artifact, artifact.versions[0], cfg=cfg)
        assert error.value.key == "files.error.public_confirm"
        db.rollback()

    browser.post(f"/admin/files/{outside}/restrict", form_page=f"/admin/files/{outside}")
    browser.post(f"/admin/files/{outside}/move", {"folder_id": folder["folder"]}, form_page=f"/admin/files/{outside}")
    assert "outside" not in open_link(visitor, slug).get_data(as_text=True), "restricted files never appear publicly"
    assert visitor.get(f"/s/{slug}/f/{outside}").status_code == 404


def test_folder_pages_are_owner_scoped(app, cfg, browser, folder, make_user):
    make_user("bob@example.com")
    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.get(f"/admin/folders/{folder['folder']}").status_code == 404
    assert bob.get(f"/admin/folders/{folder['folder']}/shares/new").status_code == 404
    with pytest.raises(PermissionDenied):
        make_share(app, cfg, folder_id=folder["folder"], user_email="bob@example.com")
    aid = artifact_id(upload(bob, "bob.html", b"<h1>bob</h1>"))
    assert bob.post(f"/admin/files/{aid}/move", {"folder_id": folder["folder"]},
                    form_page=f"/admin/files/{aid}").status_code == 404
    page = browser.get(f"/admin/folders/{folder['folder']}").get_data(as_text=True)
    assert "Client pack" in page and "inside" in page
