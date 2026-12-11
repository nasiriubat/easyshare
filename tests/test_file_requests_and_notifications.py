"""Sending files in through a link, reminders, summary emails and the webhook."""
import hashlib
import hmac
import io
import json
import sqlite3
from datetime import timedelta

import pytest
from alembic import command
from sqlalchemy import select

from easyshare import clock, migrate
from easyshare.cli import notify
from easyshare.db import db
from easyshare.models import Artifact, ErrorLog, Folder, Share, User
from easyshare.services import ValidationError, folders, shares, webhooks

from .conftest import APP, Browser
from .test_api import Api, api, make_token  # noqa: F401
from .test_shares import cfg, content, enter_pin, events, frame_path, make_share, open_link, outbox, published  # noqa: F401
from .test_file_types_and_folder_links import XLSX, add_file


@pytest.fixture()
def inbox(app, owner):
    """An empty folder of the owner's, to receive files."""
    with app.app_context():
        folder = folders.create(db.merge(owner), "From customers")
        db.commit()
        return folder.id


def send(visitor, slug, files):
    data = {"files": [(io.BytesIO(body), name) for name, body in files]}
    return visitor.post(f"/s/{slug}/upload", data, form_page=f"/s/{slug}", content_type="multipart/form-data")


def through(app, slug, pin):
    visitor = Browser(app)
    assert enter_pin(visitor, slug, pin).status_code == 302
    return visitor


# --- Sending files in -----------------------------------------------------------------------

def test_recipient_sends_files_that_arrive_as_drafts_only_the_owner_sees(app, cfg, outbox, inbox):
    sid, slug, reveal = make_share(app, cfg, folder_id=inbox, allow_upload=True, viewing_mode="preview_download")
    visitor = through(app, slug, reveal.shared_pin)
    page = open_link(visitor, slug).get_data(as_text=True)
    assert "Send files" in page and f"/s/{slug}/upload" in page

    done = send(visitor, slug, [("offer.html", b"<h1>OFFER</h1>"), ("numbers.xlsx", XLSX)])
    assert done.status_code == 302
    after = open_link(visitor, slug).get_data(as_text=True)
    assert "Files sent: 2" in after and "offer" not in after.split("Send files")[0], "what was sent is listed to nobody"
    with app.app_context():
        got = sorted(db.scalars(select(Artifact)), key=lambda a: a.name)
        assert [(a.name, a.folder_id, a.current_version_id) for a in got] == [("numbers", inbox, None), ("offer", inbox, None)]
        assert all(a.owner.email_norm == "owner@example.com" and "Test link" in a.description for a in got)
        assert db.get(Share, sid).uploads_count == 2
    assert visitor.get(f"/s/{slug}/download-all").status_code == 404, "drafts are not in the download either"
    assert outbox[-1][0] == "owner@example.com" and "Files received" in outbox[-1][1] and "2 file" in outbox[-1][2]
    assert [e.result for e in events(app, "share.upload")] == ["ok", "ok"]


def test_only_people_through_the_link_can_send_and_only_where_it_is_allowed(app, cfg, inbox):
    _sid, slug, reveal = make_share(app, cfg, folder_id=inbox, allow_upload=True)
    stranger = Browser(app)
    assert send(stranger, slug, [("x.html", b"<p>x</p>")]).status_code == 302, "sent back to the PIN page"
    _sid2, plain, plain_reveal = make_share(app, cfg, folder_id=inbox)
    inside = through(app, plain, plain_reveal.shared_pin)
    assert "Send files" not in open_link(inside, plain).get_data(as_text=True)
    assert send(inside, plain, [("x.html", b"<p>x</p>")]).status_code == 404
    with app.app_context():
        assert db.scalar(select(Artifact)) is None


def test_bad_files_are_refused_and_good_ones_in_the_same_batch_still_arrive(app, cfg, inbox):
    _sid, slug, reveal = make_share(app, cfg, folder_id=inbox, allow_upload=True)
    visitor = through(app, slug, reveal.shared_pin)
    send(visitor, slug, [("virus.exe", b"MZ..."), ("fake.pdf", b"not a pdf"), ("ok.txt", b"hello")])
    page = open_link(visitor, slug).get_data(as_text=True)
    assert "Files sent: 1" in page and "virus.exe" in page and "fake.pdf" in page
    with app.app_context():
        assert [a.name for a in db.scalars(select(Artifact))] == ["ok"]


def test_a_link_stops_taking_files_at_its_cap(app, cfg, inbox, monkeypatch):
    monkeypatch.setattr(shares.access, "UPLOADS_PER_LINK", 2)  # claim_upload reads it from shares.access
    _sid, slug, reveal = make_share(app, cfg, folder_id=inbox, allow_upload=True)
    visitor = through(app, slug, reveal.shared_pin)
    send(visitor, slug, [("a.txt", b"a"), ("b.txt", b"b"), ("c.txt", b"c")])
    with app.app_context():
        assert sorted(a.name for a in db.scalars(select(Artifact))) == ["a", "b"]


def test_a_link_stops_taking_files_when_its_byte_budget_is_spent(app, cfg, inbox, monkeypatch):
    monkeypatch.setattr(shares.access, "UPLOAD_BYTES_PER_LINK", 10)
    sid, slug, reveal = make_share(app, cfg, folder_id=inbox, allow_upload=True)
    visitor = through(app, slug, reveal.shared_pin)
    send(visitor, slug, [("a.txt", b"12345678"), ("b.txt", b"12345678"), ("c.txt", b"123")])
    page = visitor.get(f"/s/{slug}").get_data(as_text=True)
    assert "This link cannot take in more files" in page, "the sender sees why"
    with app.app_context():
        assert sorted(a.name for a in db.scalars(select(Artifact))) == ["a"], "each file is checked at its exact size"
        share = db.get(Share, sid)
        assert shares.received_bytes(share, cfg) == 8
        with pytest.raises(ValidationError) as spent:
            shares.check_upload_room(share, cfg, adding=3)
        assert spent.value.key == "upload.error.link_quota"
    send(visitor, slug, [("d.txt", b"12")])
    with app.app_context():
        assert sorted(a.name for a in db.scalars(select(Artifact))) == ["a", "d"], "a file that fits still comes in"


def test_an_unpacked_website_counts_at_its_unpacked_size(app, cfg, inbox):
    from .test_files import make_zip

    sid, slug, reveal = make_share(app, cfg, folder_id=inbox, allow_upload=True)
    page = b"<h1>" + b"x" * 200_000 + b"</h1>"
    send(through(app, slug, reveal.shared_pin), slug, [("site.zip", make_zip({"index.html": page}))])
    with app.app_context():
        version = db.scalar(select(Artifact)).versions[0]
        assert version.size_bytes < 10_000, "compresses well"
        assert shares.received_bytes(db.get(Share, sid), cfg) >= len(page) + version.size_bytes


def test_the_owner_has_one_budget_for_received_files_not_yet_kept(app, cfg, owner, inbox, monkeypatch):
    monkeypatch.setattr(shares.access, "UPLOAD_BYTES_PER_OWNER", 10)
    _sid, first, first_reveal = make_share(app, cfg, folder_id=inbox, allow_upload=True)
    sid, second, second_reveal = make_share(app, cfg, folder_id=inbox, allow_upload=True)
    send(through(app, first, first_reveal.shared_pin), first, [("a.txt", b"12345678")])
    other = through(app, second, second_reveal.shared_pin)
    send(other, second, [("c.txt", b"123")])
    assert "too many unsorted files" in other.get(f"/s/{second}").get_data(as_text=True)
    with app.app_context():
        assert sorted(a.name for a in db.scalars(select(Artifact))) == ["a"]
        with pytest.raises(ValidationError) as spent:
            shares.check_upload_room(db.get(Share, sid), cfg, adding=3)
        assert spent.value.key == "upload.error.owner_quota"
        from easyshare.services import artifacts

        for artifact in db.scalars(select(Artifact)):   # keeping the files frees the room
            artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()
    send(other, second, [("c.txt", b"123")])
    with app.app_context():
        assert sorted(a.name for a in db.scalars(select(Artifact))) == ["a", "c"]


def test_file_requests_are_never_public_and_only_for_folders(app, cfg, inbox, published):
    with pytest.raises(ValidationError) as public:
        make_share(app, cfg, folder_id=inbox, mode="public", allow_upload=True)
    assert public.value.key == "shares.error.upload_public"
    with pytest.raises(ValidationError) as single:
        make_share(app, cfg, published, allow_upload=True)
    assert single.value.key == "shares.error.upload_folder"


def test_api_creates_a_file_request(app, cfg, api, inbox):
    made = api.post(f"/folders/{inbox}/shares", json={"mode": "pin", "pin_strategy": "shared", "allow_upload": True})
    assert made.status_code == 201
    assert (made.get_json()["link"]["allow_upload"], made.get_json()["link"]["uploads_count"]) == (True, 0)
    assert api.post(f"/folders/{inbox}/shares", json={"mode": "public", "confirm_public": True, "allow_upload": True}).status_code == 422


# --- Reminders ------------------------------------------------------------------------------------

def test_maker_is_reminded_once_before_a_link_ends(app, cfg, outbox, published):
    soon, _s, _ = make_share(app, cfg, published, label="Ends soon", expires_at=clock.now() + timedelta(days=2))
    make_share(app, cfg, published, label="Ends later", expires_at=clock.now() + timedelta(days=20))
    make_share(app, cfg, published, label="Never ends", never_expires=True)
    gone, _s2, _ = make_share(app, cfg, published, label="Revoked", expires_at=clock.now() + timedelta(days=1))
    with app.app_context():
        share = db.get(Share, gone)
        shares.revoke(share.creator, share)
        db.commit()
        assert notify(app)["reminders about links ending soon"] == 1
        assert notify(app)["reminders about links ending soon"] == 0, "once"
    assert [(to, subject) for to, subject, _b in outbox] == [("owner@example.com", 'Your link "Ends soon" ends soon')]
    assert f"/admin/shares/{soon}" in outbox[0][2]

    with app.app_context():
        share = db.get(Share, soon)
        shares.edit(share.creator, share, shares.ShareUpdate(expires_at=clock.now() + timedelta(days=1)))
        db.commit()
        assert notify(app)["reminders about links ending soon"] == 1, "a new end date gets its own reminder"


# --- Summary emails ---------------------------------------------------------------------------------

def test_summary_replaces_the_separate_emails_and_is_sent_once_per_period(app, cfg, outbox, published, inbox):
    sid, slug, reveal = make_share(app, cfg, published, label="Board pack", notify_first=True, viewing_mode="preview_download")
    _rid, req_slug, req_reveal = make_share(app, cfg, folder_id=inbox, label="Inbox", allow_upload=True)
    with app.app_context():
        owner = db.scalar(select(User))
        owner.digest = "daily"
        db.commit()
    visitor = through(app, slug, reveal.shared_pin)
    open_link(visitor, slug)
    visitor.get(f"/s/{slug}/download")
    Browser(app).post(f"/s/{slug}/pin", {"pin": "00000000"}, form_page=f"/s/{slug}")
    send(through(app, req_slug, req_reveal.shared_pin), req_slug, [("a.txt", b"a")])
    assert outbox == [], "no separate first-open or received emails for someone who chose a summary"

    with app.app_context():
        assert notify(app)["activity summaries"] == 1
        assert notify(app)["activity summaries"] == 0, "not twice in one period"
    assert len(outbox) == 1
    body = outbox[0][2]
    assert "Board pack (Q3 board pack): opened 1×; downloaded 1×; refused attempts: 1" in body
    assert "Inbox (From customers): files received: 1" in body

    clock.set_clock(lambda: clock_now_plus(timedelta(days=1, minutes=5)))
    with app.app_context():
        assert notify(app)["activity summaries"] == 0, "nothing new, nothing sent"
    assert len(outbox) == 1


def clock_now_plus(delta):
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(tzinfo=None) + delta


def test_profile_sets_the_summary_choice(app, cfg, browser, owner):
    browser.login("owner@example.com")
    assert browser.post("/admin/profile", {"name": "Olivia Owner", "digest": "weekly"}).status_code == 302
    assert browser.post("/admin/profile", {"name": "Olivia Owner", "digest": "hourly"}).status_code == 302
    with app.app_context():
        assert db.scalar(select(User)).digest == "weekly"


# --- Webhook ---------------------------------------------------------------------------------------

@pytest.fixture()
def hook(app, cfg, owner):
    """The webhook switched on, with deliveries captured instead of sent."""
    calls = []
    with app.app_context():
        secret = webhooks.save(db.merge(owner), cfg, "https://hooks.example.org/easyshare", True)
        db.commit()
    app.extensions["webhook_sender"] = lambda url, key, payload: calls.append((url, key, payload)) and None
    return calls, secret


def test_webhook_reports_opens_downloads_and_received_files(app, cfg, hook, published, inbox):
    calls, secret = hook
    _sid, slug, reveal = make_share(app, cfg, published, label="Board pack", viewing_mode="preview_download")
    visitor = through(app, slug, reveal.shared_pin)
    open_link(visitor, slug)
    visitor.get(f"/s/{slug}/download")
    _rid, req_slug, req_reveal = make_share(app, cfg, folder_id=inbox, label="Inbox", allow_upload=True)
    send(through(app, req_slug, req_reveal.shared_pin), req_slug, [("a.txt", b"a"), ("b.txt", b"b")])

    assert [c[2]["event"] for c in calls] == ["share.opened", "share.download", "share.upload"]
    assert all(c[0] == "https://hooks.example.org/easyshare" and c[1] == secret for c in calls)
    opened = calls[0][2]
    assert opened["link"]["label"] == "Board pack" and opened["file"]["name"] == "Q3 board pack"
    assert calls[2][2]["files"] == 2
    assert reveal.shared_pin not in json.dumps([c[2] for c in calls]), "no PIN ever leaves in a webhook"
    body = json.dumps(opened, separators=(",", ":")).encode()
    assert webhooks.sign(secret, body) == "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_webhook_off_sends_nothing_and_a_failure_only_lands_in_the_error_log(app, cfg, owner, hook, published):
    calls, _secret = hook
    app.extensions["webhook_sender"] = lambda url, key, payload: "the receiver answered 500"
    _sid, slug, reveal = make_share(app, cfg, published)
    page = open_link(through(app, slug, reveal.shared_pin), slug)
    assert page.status_code == 200 and frame_path(page.get_data(as_text=True)), "the recipient notices nothing"
    with app.app_context():
        logged = [e.summary for e in db.scalars(select(ErrorLog))]
        assert logged == ["The webhook for share.opened the receiver answered 500"]
        webhooks.save(db.merge(owner), cfg, "https://hooks.example.org/easyshare", False)
        db.commit()
    seen = []
    app.extensions["webhook_sender"] = lambda url, key, payload: seen.append(payload) and None
    open_link(through(app, slug, reveal.shared_pin), slug)
    assert seen == []


@pytest.mark.parametrize("url", ["http://hooks.example.org/x", "https://user:pw@hooks.example.org/x", "ftp://example.org",
                                 "https://", "javascript:alert(1)"])
def test_webhook_address_must_be_plain_https(app, cfg, owner, url):
    with app.app_context(), pytest.raises(ValidationError):
        webhooks.save(db.merge(owner), cfg, url, True)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "10.0.0.5", "192.168.1.10", "169.254.169.254", "::1",
                                  "metadata.google.internal", "0.0.0.0"])
def test_webhook_refuses_addresses_that_are_not_on_the_public_internet(host):
    assert webhooks.public_host(host, 443) is False
    assert webhooks.post(f"https://{host}/x" if ":" not in host else f"https://[{host}]/x", "secret", {"event": "x"}) is not None


def test_only_the_owner_sets_the_webhook_and_the_secret_is_shown_once(app, cfg, browser, owner, make_user):
    make_user("admin@example.com", role="admin")
    admin = Browser(app)
    admin.login("admin@example.com")
    assert admin.post("/admin/settings/webhook", {"webhook_url": "https://evil.example.org/x", "webhook_enabled": "1"},
                      form_page="/admin/").status_code == 403
    browser.login("owner@example.com")
    saved = browser.post("/admin/settings/webhook", {"webhook_url": "https://hooks.example.org/x", "webhook_enabled": "1"},
                         form_page="/admin/settings")
    page = saved.get_data(as_text=True)
    assert saved.status_code == 200 and "Copy it now" in page
    with app.app_context():
        _url, secret = webhooks.target(cfg)
    assert secret in page
    assert secret not in browser.get("/admin/settings").get_data(as_text=True), "never shown again"
    again = browser.post("/admin/settings/webhook", {"webhook_url": "https://hooks.example.org/x", "webhook_enabled": "1"},
                         form_page="/admin/settings")
    assert again.status_code == 302, "saving again keeps the same secret"
    with app.app_context():
        assert webhooks.target(cfg)[1] == secret


# --- Who opened ---------------------------------------------------------------------------------------

def test_link_page_says_how_many_of_the_named_people_opened_it(app, cfg, browser, outbox, published):
    sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com\nben@example.com")
    assert "opened by 0 of 2" in browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    with app.app_context():
        share = db.get(Share, sid)
        share.recipients[0].first_opened_at = clock.now()
        db.commit()
    assert "opened by 1 of 2" in browser.get(f"/admin/shares/{sid}").get_data(as_text=True)


# --- Migration -----------------------------------------------------------------------------------------

def test_migration_keeps_users_and_links(tmp_path):
    path = tmp_path / "easyshare.db"
    command.upgrade(migrate.alembic_config(path), "a84d2e6f9c13")
    con = sqlite3.connect(path)
    now = "2026-12-01 10:00:00"
    con.execute("INSERT INTO users (id, email_norm, email_display, name, role, status, theme, created_at, updated_at) "
                "VALUES ('u1', 'o@example.com', 'o@example.com', 'Olivia', 'owner', 'active', 'system', ?, ?)", (now, now))
    con.execute("INSERT INTO sessions (id, token_hash, kind, user_id, auth_method, auth_stage, auth_at, last_seen_at, "
                "expires_at, created_at) VALUES ('s1', 'h1', 'admin', 'u1', 'password', 'full', ?, ?, ?, ?)", (now,) * 4)
    con.execute("INSERT INTO folders (id, owner_id, name, name_norm, created_at, updated_at) VALUES ('f1', 'u1', 'Pack', 'pack', ?, ?)", (now, now))
    con.execute("INSERT INTO shares (id, folder_id, creator_id, label, slug, custom_slug, mode, pin_strategy, version_policy, "
                "viewing_mode, focus_allowed, fullscreen_allowed, direct_focus, generation, notify_first, created_via, "
                "include_subfolders, opens_used, max_opens, created_at, updated_at) VALUES ('l1', 'f1', 'u1', 'Pack', 'slug-one', 0, "
                "'pin', 'shared', 'latest', 'preview', 1, 1, 0, 1, 0, 'app', 1, 4, 9, ?, ?)", (now, now))
    con.commit()
    con.close()
    migrate.upgrade(path)
    con = sqlite3.connect(path)
    assert con.execute("SELECT role, digest, digest_sent_at FROM users").fetchall() == [("owner", "off", None)]
    assert con.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
    assert con.execute("SELECT allow_upload, uploads_count, reminded_at, opens_used, max_opens, include_subfolders "
                       "FROM shares").fetchone() == (0, 0, None, 4, 9, 1)
    con.execute("PRAGMA foreign_keys=ON")
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    try:
        con.execute("INSERT INTO users (id, email_norm, email_display, name, role, status, theme, created_at, updated_at) "
                    "VALUES ('u2', 'x@example.com', 'x@example.com', 'X', 'owner', 'active', 'system', ?, ?)", (now, now))
        raise AssertionError("a second owner was accepted")
    except sqlite3.IntegrityError:
        pass
    con.close()
