import re
from datetime import timedelta

import pyotp
import pytest
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import ActivityEvent, Artifact, IdempotencyKey, Recipient, Session, Share, SharingPreset, User
from easyshare.security import decrypt
from easyshare.services import PermissionDenied, ValidationError, users

from .conftest import PASSWORD, Browser
from .test_api import Api, make_token, new_file
from .test_files import PAGE, artifact_id, upload
from .test_shares import cfg, content, enter_pin, make_share, open_link, outbox, published  # noqa: F401


def role_of(app, email):
    with app.app_context():
        return db.scalar(select(User.role).where(User.email_norm == email))


# --- Ownership transfer --------------------------------------------------------------------

def test_ownership_transfer_needs_reauth_and_an_active_admin(app, cfg, browser, owner, make_user):
    admin = make_user("admin@example.com", role="admin")
    pub = make_user("pub@example.com")
    suspended = make_user("gone@example.com", role="admin")
    browser.login("owner@example.com")
    browser.post(f"/admin/users/{suspended.id}/suspend", form_page="/admin/users")

    wrong = browser.post(f"/admin/users/{admin.id}/transfer", {"current_password": "not my password"})
    assert wrong.status_code == 422 and role_of(app, "owner@example.com") == "owner"
    for target in (pub, suspended):
        refused = browser.post(f"/admin/users/{target.id}/transfer", {"current_password": PASSWORD})
        assert refused.status_code == 422 and "only go to an active admin" in refused.get_data(as_text=True)
    assert browser.post(f"/admin/users/{owner.id}/transfer", {"current_password": PASSWORD}).status_code == 422

    # Only the owner can start it.
    other = Browser(app)
    other.login("admin@example.com")
    assert other.get(f"/admin/users/{admin.id}/transfer").status_code == 403
    assert other.post(f"/admin/users/{admin.id}/transfer", {"current_password": PASSWORD},
                      form_page="/admin/profile").status_code == 403

    done = browser.post(f"/admin/users/{admin.id}/transfer", {"current_password": PASSWORD})
    assert done.status_code == 302
    assert role_of(app, "admin@example.com") == "owner" and role_of(app, "owner@example.com") == "admin"
    assert browser.get("/admin/").status_code == 302 and other.get("/admin/").status_code == 302, "both are signed out"
    with app.app_context():
        assert db.scalar(select(User).where(User.role == "owner")).email_norm == "admin@example.com"
        assert len(list(db.scalars(select(User).where(User.role == "owner")))) == 1
        assert db.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "owner.transferred")) is not None
    browser.login("owner@example.com")
    limited = browser.get("/admin/settings").get_data(as_text=True)
    assert 'id="site_name"' not in limited and "/admin/languages" in limited, "the former owner is an admin now"


def test_ownership_transfer_asks_for_the_second_factor(app, cfg, browser, owner, make_user):
    admin = make_user("admin@example.com", role="admin")
    browser.login("owner@example.com")
    browser.post("/admin/profile/two-factor", {"action": "start", "current_password": PASSWORD}, form_page="/admin/profile")
    with app.app_context():
        secret = decrypt(cfg.encryption_key, db.scalar(select(User).where(User.role == "owner")).totp_pending_enc)
    start = clock.now()
    browser.post("/admin/profile/two-factor", {"action": "confirm", "code": pyotp.TOTP(secret).at(clock.timestamp())})
    assert "Verification code" in browser.get(f"/admin/users/{admin.id}/transfer").get_data(as_text=True)
    assert browser.post(f"/admin/users/{admin.id}/transfer", {"current_password": PASSWORD, "code": "000000"}).status_code == 422
    assert browser.post(f"/admin/users/{admin.id}/transfer", {"current_password": PASSWORD}).status_code == 422
    assert role_of(app, "owner@example.com") == "owner"
    clock.set_clock(lambda: start + timedelta(minutes=2))
    code = pyotp.TOTP(secret).at(clock.timestamp())
    assert browser.post(f"/admin/users/{admin.id}/transfer", {"current_password": PASSWORD, "code": code}).status_code == 302
    assert role_of(app, "admin@example.com") == "owner"


def test_transfer_service_rules(app, owner, make_user):
    admin = make_user("admin@example.com", role="admin")
    with app.app_context():
        with pytest.raises(PermissionDenied):
            users.transfer_ownership(db.merge(admin), db.merge(owner))
        with pytest.raises(ValidationError):
            users.transfer_ownership(db.merge(owner), db.merge(owner))
        db.rollback()


# --- Presets and duplicate -------------------------------------------------------------------

def test_presets_hold_choices_only_and_are_personal(app, cfg, browser, published, make_user):
    make_user("bob@example.com")
    sid, _slug, pins = make_share(app, cfg, published, mode="email_pin", pin_strategy="individual", viewing_mode="preview_download",
                                  recipients="zelda@example.com", watermark=True, label="Client review")
    browser.post(f"/admin/shares/{sid}/preset", {"name": "Client pack"}, form_page=f"/admin/shares/{sid}")
    with app.app_context():
        preset = db.scalar(select(SharingPreset))
        stored = preset.config_json
        pid = preset.id
    assert "zelda" not in stored and pins.recipient_pins[0][1] not in stored and "confirm" not in stored
    form = browser.get(f"/admin/files/{published}/shares/new?preset={pid}").get_data(as_text=True)
    assert re.search(r'name="mode" value="email" checked', form) and re.search(r'name="also_pin" value="1" checked', form) and re.search(r'value="preview_download" selected', form)
    assert re.search(r'id="watermark" name="watermark" value="1" checked', form)
    assert "zelda@example.com" not in form, "recipients are never part of a preset"
    assert "Client pack" in browser.get("/admin/shares").get_data(as_text=True)

    bob = Browser(app)
    bob.login("bob@example.com")
    assert "Client pack" not in bob.get("/admin/shares").get_data(as_text=True)
    assert bob.post(f"/admin/presets/{pid}/delete", form_page="/admin/shares").status_code == 404
    aid = artifact_id(upload(bob, "bob.html", PAGE))
    assert 'value="email_pin" checked' not in bob.get(f"/admin/files/{aid}/shares/new?preset={pid}").get_data(as_text=True) \
        if bob.get(f"/admin/files/{aid}/shares/new?preset={pid}").status_code == 200 else True
    assert bob.post(f"/admin/shares/{sid}/preset", {"name": "Stolen"}, form_page="/admin/shares").status_code == 404
    browser.post(f"/admin/presets/{pid}/delete", form_page="/admin/shares")
    with app.app_context():
        assert db.scalar(select(SharingPreset)) is None


def test_public_preset_still_needs_confirmation(app, cfg, browser, published):
    sid, _slug, _ = make_share(app, cfg, published, mode="public", label="Open")
    browser.post(f"/admin/shares/{sid}/preset", {"name": "Public"}, form_page=f"/admin/shares/{sid}")
    with app.app_context():
        pid = db.scalar(select(SharingPreset.id))
    created = browser.post(f"/admin/files/{published}/shares/new?preset={pid}",
                           {"label": "From preset", "mode": "public", "viewing_mode": "preview", "expiry": "30", "version_policy": "fixed"})
    assert "Confirm that you want to make this public" in created.get_data(as_text=True)
    with app.app_context():
        assert len(list(db.scalars(select(Share)))) == 1


def test_duplicate_gets_new_address_and_pins(app, cfg, browser, published, make_user):
    make_user("bob@example.com")
    sid, slug, pins = make_share(app, cfg, published, pin_strategy="individual", recipients="Anna\nBen", label="Original",
                                 viewing_mode="preview_download", watermark=True)
    old = dict(pins.recipient_pins)
    visitor = Browser(app)
    enter_pin(visitor, slug, old["Anna"])
    with app.app_context():
        ben = db.scalar(select(Recipient).where(Recipient.label == "Ben"))
        ben.revoked_at = clock.now()
        db.commit()

    response = browser.post(f"/admin/shares/{sid}/duplicate", form_page=f"/admin/shares/{sid}")
    html = response.get_data(as_text=True)
    new_slug = re.search(r'value="https://app\.test/s/([A-Za-z0-9_-]+)"', html).group(1)
    new_pins = dict(re.findall(r"<tr><td>([^<]+)</td><td class=\"font-monospace\">(\d{8})</td></tr>", html))
    assert new_slug != slug and set(new_pins) == {"Anna"}, "revoked people are not copied"
    assert new_pins["Anna"] != old["Anna"]
    with app.app_context():
        copy = db.scalar(select(Share).where(Share.slug == new_slug))
        assert copy.label == "Copy of Original" and copy.viewing_mode == "preview_download" and copy.watermark_json
    assert 'class="gate-title' in open_link(visitor, new_slug).get_data(as_text=True), "sessions are not carried over"
    assert enter_pin(Browser(app), new_slug, old["Anna"]).status_code == 401, "old PINs do not open the copy"
    assert enter_pin(Browser(app), new_slug, new_pins["Anna"]).status_code == 302

    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.post(f"/admin/shares/{sid}/duplicate", form_page="/admin/shares").status_code == 404

    public_id, _s, _ = make_share(app, cfg, published, mode="public", label="Open")
    api = Api(app, make_token(app))
    limited = Api(app, make_token(app, scopes=["shares:read", "shares:write"]))
    assert api.post(f"/shares/{public_id}/duplicate", json={}).status_code == 409
    assert limited.post(f"/shares/{public_id}/duplicate", json={"confirm_public": True}).status_code == 403
    assert api.post(f"/shares/{public_id}/duplicate", json={"confirm_public": True}).status_code == 201
    again = api.post(f"/shares/{sid}/duplicate", json={}).get_json()
    assert again["pins"]["recipients"][0]["label"] == "Anna" and again["link"]["label"] == "Copy of Original"


# --- Preview as recipient ------------------------------------------------------------------------

def test_simulation_shows_the_recipient_view_without_real_access(app, cfg, browser, published, outbox, content, make_user):
    make_user("bob@example.com")
    sid, slug, _ = make_share(app, cfg, published, mode="email_pin", pin_strategy="shared", recipients="anna@example.com",
                              watermark=True, viewing_mode="preview_download")
    gate = browser.get(f"/admin/shares/{sid}/preview")
    html = gate.get_data(as_text=True)
    assert gate.status_code == 200 and "It is a simulation" in html and "Enter your email" in html
    assert re.search(r"<button class=\"btn btn-primary w-100\" disabled>", html), "the form cannot be submitted"
    assert "Enter the PIN" in browser.get(f"/admin/shares/{sid}/preview?step=gate&gate=pin").get_data(as_text=True)

    viewer = browser.get(f"/admin/shares/{sid}/preview?step=viewer").get_data(as_text=True)
    frame = re.search(r'src="https://content\.test(/c/[^"]+)" sandbox="allow-scripts"', viewer).group(1)
    assert content.get(frame, base_url="https://content.test").status_code == 200
    assert 'data-watermark="anna@example.com · ' in viewer and "Simulation" in viewer
    assert f"/s/{slug}/download" not in viewer and "aria-disabled" in viewer, "download is shown but inert"

    with app.app_context():
        assert db.scalar(select(Session).where(Session.kind == "viewer")) is None, "no recipient session exists"
        events = {e.event_type for e in db.scalars(select(ActivityEvent))}
        assert "share.simulated" in events and not events & {"share.opened", "share.auth", "share.otp_requested", "share.gate"}
        assert all(r.first_opened_at is None for r in db.get(Share, sid).recipients)
    assert outbox == [], "nothing is emailed"

    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.get(f"/admin/shares/{sid}/preview").status_code == 404
    assert bob.get(f"/admin/shares/{sid}/preview?step=viewer").status_code == 404
    assert Browser(app).get(f"/admin/shares/{sid}/preview?step=viewer").status_code == 302, "signed out"


# --- Grid view and paging ---------------------------------------------------------------------------

def test_grid_view_is_remembered_and_lists_are_paged(app, browser, owner):
    browser.login("owner@example.com")
    api = Api(app, make_token(app))
    for index in range(30):
        new_file(api, name=f"Report {index:02d}", publish=False)
    first = browser.get("/admin/files/?sort=name").get_data(as_text=True)
    assert first.count('class="file-link"') == 24 and "Page 1 of 2" in first and "file-grid" not in first
    second = browser.get("/admin/files/?sort=name&page=2").get_data(as_text=True)
    assert second.count('class="file-link"') == 6 and "Report 29" in second and "Report 00" not in second
    assert "Page 2 of 2" in browser.get("/admin/files/?sort=name&page=999").get_data(as_text=True), "out of range is clamped"
    assert browser.get("/admin/files/?page=abc").status_code == 200
    assert ">All files <span class=\"chip-count\">30<" in first.replace("\n", ""), "counts cover every page"

    grid = browser.get("/admin/files/?view=grid").get_data(as_text=True)
    assert "file-grid" in grid and grid.count('class="file-card"') == 24 and 'class="file-link"' not in grid
    assert "file-grid" in browser.get("/admin/files/").get_data(as_text=True), "the choice is remembered"
    assert "file-grid" not in browser.get("/admin/files/?view=list").get_data(as_text=True)
    assert "file-grid" not in browser.get("/admin/files/?view=<script>").get_data(as_text=True)


# --- Idempotency keys ---------------------------------------------------------------------------------

def test_retrying_with_the_same_key_does_not_repeat_the_work(app, owner):
    api = Api(app, make_token(app))
    headers = {"Idempotency-Key": "upload-1"}
    first = api.post("/files", json={"name": "Once", "html": "<p>x</p>"}, headers=dict(headers))
    again = api.post("/files", json={"name": "Once", "html": "<p>x</p>"}, headers=dict(headers))
    assert first.status_code == again.status_code == 201 and first.get_json() == again.get_json()
    assert again.headers["Idempotent-Replay"] == "true" and "Idempotent-Replay" not in first.headers
    assert api.get("/files").get_json()["total"] == 1

    conflict = api.post("/files", json={"name": "Different", "html": "<p>y</p>"}, headers=dict(headers))
    assert conflict.status_code == 409 and conflict.get_json()["error"]["code"] == "idempotency_conflict"
    assert api.post("/files", json={"name": "Once", "html": "<p>x</p>"}).status_code == 201, "no key, no dedupe"
    assert api.get("/files").get_json()["total"] == 2

    fid, vid = first.get_json()["file"]["id"], first.get_json()["version"]["id"]
    api.post(f"/files/{fid}/versions/{vid}/publish", json={}, headers={"Idempotency-Key": "pub-1"})
    body = {"label": "L", "mode": "pin", "pin_strategy": "individual", "recipients": ["Anna"]}
    created = api.post(f"/files/{fid}/shares", json=body, headers={"Idempotency-Key": "share-1"}).get_json()
    replay = api.post(f"/files/{fid}/shares", json=body, headers={"Idempotency-Key": "share-1"})
    pin = created["pins"]["recipients"][0]["pin"]
    assert replay.get_json()["link"]["id"] == created["link"]["id"]
    assert replay.get_json()["pins"] == {"shared": None, "recipients": []} and pin not in replay.get_data(as_text=True), \
        "a replay never repeats the PINs"
    assert api.get(f"/files/{fid}/shares").get_json()["total"] == 1
    with app.app_context():
        assert all(pin not in row.response_json for row in db.scalars(select(IdempotencyKey)))


def test_idempotency_keys_are_per_user_expire_and_skip_failures(app, owner, make_user):
    make_user("bob@example.com")
    mine, bobs = Api(app, make_token(app)), Api(app, make_token(app, "bob@example.com"))
    key = {"Idempotency-Key": "same-key"}
    a = mine.post("/files", json={"name": "Mine", "html": "<p>a</p>"}, headers=dict(key)).get_json()
    b = bobs.post("/files", json={"name": "Mine", "html": "<p>a</p>"}, headers=dict(key))
    assert b.status_code == 201 and b.get_json()["file"]["id"] != a["file"]["id"], "another user's key is unrelated"
    assert "Idempotent-Replay" not in b.headers

    failed = mine.post("/files", json={"name": "", "html": "<p>a</p>"}, headers={"Idempotency-Key": "bad"})
    assert failed.status_code == 422
    assert mine.post("/files", json={"name": "Fixed", "html": "<p>a</p>"}, headers={"Idempotency-Key": "bad"}).status_code == 201, \
        "a failed attempt does not burn the key"
    assert mine.post("/files", json={"name": "x", "html": "<p>a</p>"}, headers={"Idempotency-Key": "k" * 200}).status_code == 400

    start = clock.now()
    clock.set_clock(lambda: start + timedelta(hours=25))
    later = mine.post("/files", json={"name": "Mine", "html": "<p>a</p>"}, headers=dict(key))
    assert later.status_code == 201 and "Idempotent-Replay" not in later.headers and later.get_json()["file"]["id"] != a["file"]["id"]


# --- Per-recipient end date ---------------------------------------------------------------------

def test_one_recipient_can_get_an_earlier_end_date(app, cfg, browser, published, make_user):
    make_user("bob@example.com")
    sid, slug, pins = make_share(app, cfg, published, pin_strategy="individual", recipients="Anna\nBen")
    codes = dict(pins.recipient_pins)
    with app.app_context():
        anna_id = db.scalar(select(Recipient.id).where(Recipient.label == "Anna"))
    anna, ben = Browser(app), Browser(app)
    enter_pin(anna, slug, codes["Anna"])
    enter_pin(ben, slug, codes["Ben"])
    tomorrow = (clock.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    browser.post(f"/admin/shares/{sid}/recipients/{anna_id}/expiry", {"expires_on": tomorrow}, form_page=f"/admin/shares/{sid}")
    assert f'value="{tomorrow}"' in browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    past = browser.post(f"/admin/shares/{sid}/recipients/{anna_id}/expiry", {"expires_on": "2001-01-01"},
                        form_page=f"/admin/shares/{sid}", follow_redirects=True)
    assert "must be in the future" in past.get_data(as_text=True)

    start = clock.now()
    clock.set_clock(lambda: start + timedelta(days=2))
    assert 'class="gate-title' in open_link(anna, slug).get_data(as_text=True), "ends an open session too"
    assert enter_pin(Browser(app), slug, codes["Anna"]).status_code == 401
    assert enter_pin(Browser(app), slug, codes["Ben"]).status_code == 302, "others are unaffected"
    clock.set_clock(None)

    api = Api(app, make_token(app))
    cleared = api.call("PATCH", f"/shares/{sid}/recipients/{anna_id}", json={"expires_at": None}).get_json()
    assert cleared["expires_at"] is None and cleared["active"] is True
    assert api.call("PATCH", f"/shares/{sid}/recipients/{anna_id}", json={}).status_code == 422
    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.post(f"/admin/shares/{sid}/recipients/{anna_id}/expiry", {"expires_on": tomorrow}, form_page="/admin/shares").status_code == 404
    assert Api(app, make_token(app, "bob@example.com")).call("PATCH", f"/shares/{sid}/recipients/{anna_id}", json={"expires_at": None}).status_code == 404


# --- Third review round -------------------------------------------------------------------------

def test_duplicate_keeps_the_version_and_refuses_revoked_links(app, cfg, browser, published, content):
    import io

    sid, slug, _ = make_share(app, cfg, published, mode="public", label="Fixed to v1")
    browser.post(f"/admin/files/{published}/versions", {"file": (io.BytesIO(b"<h1>VERSION-TWO</h1>"), "v2.html")},
                 form_page=f"/admin/files/{published}", content_type="multipart/form-data")
    with app.app_context():
        v2 = db.get(Artifact, published).versions[0].id
    browser.post(f"/admin/files/{published}/versions/{v2}/publish", form_page=f"/admin/files/{published}")
    html = browser.post(f"/admin/shares/{sid}/duplicate", {"confirm_public": "1"}, form_page=f"/admin/shares/{sid}").get_data(as_text=True)
    copy_slug = re.search(r'value="https://app\.test/s/([A-Za-z0-9_-]+)"', html).group(1)
    page = open_link(Browser(app), copy_slug).get_data(as_text=True)
    frame = re.search(r'src="https://content\.test(/c/[^"]+)"', page).group(1)
    assert b"VERSION-TWO" not in content.get(frame, base_url="https://content.test").get_data(), \
        "the copy serves the same version as the original, not a newer one"

    browser.post(f"/admin/shares/{sid}/revoke", form_page=f"/admin/shares/{sid}")
    refused = browser.post(f"/admin/shares/{sid}/duplicate", {"confirm_public": "1"}, form_page=f"/admin/shares/{sid}",
                           follow_redirects=True)
    assert "revoked link cannot be changed" in refused.get_data(as_text=True)
    with app.app_context():
        assert len(list(db.scalars(select(Share)))) == 2


def test_expired_public_link_is_not_revived_without_confirmation(app, cfg, browser, published):
    start = clock.now()
    sid, slug, _ = make_share(app, cfg, published, mode="public", expires_at=start + timedelta(hours=1))
    clock.set_clock(lambda: start + timedelta(hours=2))
    browser.login("owner@example.com")  # the admin's own session idled out during those two hours
    visitor = Browser(app)
    assert visitor.get(f"/s/{slug}").status_code == 404
    refused = browser.post(f"/admin/shares/{sid}/edit", {"label": "x", "viewing_mode": "preview", "expiry": "30"},
                           form_page=f"/admin/shares/{sid}", follow_redirects=True)
    assert "Confirm that you want to make this public" in refused.get_data(as_text=True)
    assert visitor.get(f"/s/{slug}").status_code == 404
    browser.post(f"/admin/shares/{sid}/edit", {"label": "x", "viewing_mode": "preview", "expiry": "30", "confirm_public": "1"},
                 form_page=f"/admin/shares/{sid}")
    assert open_link(visitor, slug).status_code == 200
    # Shortening or renaming needs no confirmation.
    assert browser.post(f"/admin/shares/{sid}/edit", {"label": "Renamed", "viewing_mode": "preview", "expiry": "1"},
                        form_page=f"/admin/shares/{sid}", follow_redirects=True).status_code == 200
    with app.app_context():
        assert db.get(Share, sid).label == "Renamed"


def test_blocked_public_folder_links_still_count_as_public(app, cfg, browser, owner):
    import dataclasses

    from easyshare.models import Folder
    from easyshare.services import artifacts, folders, settings, shares

    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "report.html", PAGE))
    with app.app_context():
        actor = db.merge(owner)
        folder = folders.create(actor, "Pack")
        artifact = db.get(Artifact, aid)
        artifacts.publish(actor, artifact, artifact.versions[0])
        shares.create(actor, cfg, shares.ShareInput(label="Open", mode="public", confirm_public=True), folder=folder)
        db.commit()
        off = dataclasses.replace(cfg, allow_public=False)  # public sharing switched off for now
        with pytest.raises(ValidationError) as error:
            folders.move(actor, off, artifact, folder)
        assert error.value.key == "folders.error.public_confirm", "it would become public when sharing is switched back on"
        db.rollback()


def test_idempotency_claims_the_key_before_working(app, owner):
    """Simulates the second of two simultaneous retries: it must not run the work again."""
    api = Api(app, make_token(app))
    with app.app_context():
        user = db.scalar(select(User))
        db.add(IdempotencyKey(user_id=user.id, operation="files.create", key="racing", request_digest="other",
                              response_status=0, response_json="{}", expires_at=clock.now() + timedelta(hours=1)))
        db.commit()
    different = api.post("/files", json={"name": "A", "html": "<p>a</p>"}, headers={"Idempotency-Key": "racing"})
    assert different.status_code == 409 and different.get_json()["error"]["code"] == "idempotency_conflict"
    with app.app_context():
        row = db.scalar(select(IdempotencyKey))
        import hashlib
        row.request_digest = hashlib.sha256(b"POST\x1f/api/v1/files\x1f" + b'{"html": "<p>a</p>", "name": "A"}').hexdigest()
        db.commit()
    running = api.post("/files", data='{"html": "<p>a</p>", "name": "A"}', content_type="application/json",
                       headers={"Idempotency-Key": "racing"})
    assert running.status_code == 409 and running.get_json()["error"]["code"] == "idempotency_in_progress"
    assert api.get("/files").get_json()["total"] == 0, "nothing was created by the second request"


def test_idempotent_upload_retry_and_scope_check(app, owner):
    import io

    api = Api(app, make_token(app))
    reader = Api(app, make_token(app, scopes=["files:read"]))

    def send(client):
        return client.post("/files", data={"file": (io.BytesIO(PAGE), "Report.html"), "name": "Report"},
                           content_type="multipart/form-data", headers={"Idempotency-Key": "up-1"})

    first, again = send(api), send(api)  # the test client uses a new multipart boundary each time
    assert first.status_code == again.status_code == 201 and again.headers.get("Idempotent-Replay") == "true"
    assert first.get_json()["file"]["id"] == again.get_json()["file"]["id"] and api.get("/files").get_json()["total"] == 1
    assert send(reader).status_code == 403, "a token without the scope cannot read the earlier result"
    changed = api.post("/files", data={"file": (io.BytesIO(PAGE + b"!"), "Report.html"), "name": "Report"},
                       content_type="multipart/form-data", headers={"Idempotency-Key": "up-1"})
    assert changed.status_code == 409
