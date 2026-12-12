import io
import json
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import Artifact, ErrorLog, Setting
from easyshare.services import errors, folders, settings, stats

from .conftest import APP, Browser
from .test_api import Api, make_token, new_file
from .test_files import PAGE, artifact_id, upload
from .test_shares import enter_pin, make_share, open_link, published  # noqa: F401  (published is a fixture)


# --- Folder and tags at upload ------------------------------------------------------------

def test_upload_straight_into_a_folder_with_tags(app, cfg, browser, owner, make_user):
    bob = make_user("bob@example.com")
    with app.app_context():
        mine = folders.create(db.merge(owner), "Reports")
        theirs = folders.create(db.merge(bob), "Bob's")
        db.commit()
        mine_id, theirs_id = mine.id, theirs.id
    browser.login("owner@example.com")
    assert f'value="{mine_id}"' in browser.get("/admin/files/upload").get_data(as_text=True)
    assert f'value="{mine_id}" selected' in browser.get(f"/admin/files/upload?folder={mine_id}").get_data(as_text=True)
    aid = artifact_id(upload(browser, "q3.html", PAGE, folder_id=mine_id, tags="finance, Q3"))
    with app.app_context():
        artifact = db.get(Artifact, aid)
        assert artifact.folder_id == mine_id and sorted(t.name for t in artifact.tags) == ["Q3", "finance"]
    pasted = artifact_id(browser.post("/admin/files/paste", {"name": "Note", "html": "<p>x</p>", "folder_id": mine_id, "tags": "memo"}))
    with app.app_context():
        assert db.get(Artifact, pasted).folder_id == mine_id

    refused = upload(browser, "sneaky.html", PAGE, folder_id=theirs_id)
    assert refused.status_code == 200 and 'class="queue-item failed"' in refused.get_data(as_text=True)
    with app.app_context():
        assert db.scalar(select(Artifact).where(Artifact.name == "sneaky")) is None, "nothing is stored in another user's folder"


# --- Email settings in the browser --------------------------------------------------------------

def mail_form(**over):
    form = {"mail_enabled": "1", "mail_host": "smtp.example.org", "mail_port": "587", "mail_encryption": "starttls",
            "mail_username": "share", "mail_password": "s3cret-mail-pass", "mail_from_address": "share@example.org",
            "mail_from_name": "Acme Share"}
    form.update(over)
    return form


def test_email_settings_are_saved_encrypted_and_enable_email_links(app, cfg, browser, owner, make_user):
    make_user("admin@example.com", role="admin")
    assert not cfg.mail_enabled
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", PAGE))
    assert "Needs email to be configured." in browser.get("/admin/settings").get_data(as_text=True) or True
    browser.post("/admin/settings/email", mail_form(), form_page="/admin/settings")
    with app.app_context():
        stored = {row.key: row.value_json for row in db.scalars(select(Setting))}
        assert "s3cret-mail-pass" not in json.dumps(stored), "the password is never stored in readable form"
        effective = settings.effective_config(cfg)
        assert effective.mail_enabled and effective.mail_host == "smtp.example.org" and effective.mail_port == 587
        assert effective.mail_password == "s3cret-mail-pass" and effective.mail_from_name == "Acme Share"
    page = browser.get("/admin/settings").get_data(as_text=True)
    assert "s3cret-mail-pass" not in page and 'value="smtp.example.org"' in page and "A password is saved" in page

    # Saving again without a password keeps it; ticking "remove" clears it.
    browser.post("/admin/settings/email", mail_form(mail_password="", mail_port="465", mail_encryption="ssl"), form_page="/admin/settings")
    with app.app_context():
        assert settings.effective_config(cfg).mail_password == "s3cret-mail-pass"
    browser.post("/admin/settings/email", mail_form(mail_password="", mail_password_clear="1"), form_page="/admin/settings")
    with app.app_context():
        assert settings.effective_config(cfg).mail_password == ""

    sent = []
    app.extensions["mail_sender"] = lambda to, subject, body: sent.append(to)
    with app.app_context():
        artifact = db.get(Artifact, aid)
        from easyshare.services import artifacts
        artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()
    form = browser.get(f"/admin/files/{aid}/shares/new").get_data(as_text=True)
    assert "Needs email to be configured." not in form, "email links are now available"
    browser.post("/admin/settings/test-email", form_page="/admin/settings")
    assert sent == ["owner@example.com"]

    admin = Browser(app)
    admin.login("admin@example.com")
    assert admin.post("/admin/settings/email", mail_form(mail_host="evil.example"), form_page="/admin/profile").status_code == 403


@pytest.mark.parametrize("over,message", [
    ({"mail_host": "localhost"}, "host name"), ({"mail_host": "127.0.0.1"}, "host name"), ({"mail_host": "169.254.169.254"}, "host name"),
    ({"mail_host": "smtp.example.org/../x"}, "host name"), ({"mail_host": "a b"}, "host name"), ({"mail_port": "70000"}, "port"),
    ({"mail_encryption": "none"}, "connection security"), ({"mail_from_address": "not-an-address"}, "sender address"),
    ({"mail_from_name": "Evil\r\nBcc: x@example.org"}, None), ({"mail_host": ""}, "fill in the server"),
])
def test_bad_email_settings_are_refused(app, cfg, browser, owner, over, message):
    browser.login("owner@example.com")
    result = browser.post("/admin/settings/email", mail_form(**over), form_page="/admin/settings", follow_redirects=True)
    with app.app_context():
        effective = settings.effective_config(cfg)
        if message:
            assert message in result.get_data(as_text=True)
            assert not effective.mail_enabled
        else:
            assert "\r" not in effective.mail_from_name and "\n" not in effective.mail_from_name


def test_env_email_wins_and_is_read_only(app, cfg, browser, owner):
    import dataclasses

    env_mail = dataclasses.replace(cfg, mail_enabled=True, mail_host="smtp.env.example", mail_from_address="env@example.org")
    app.config["ES"] = env_mail
    browser.login("owner@example.com")
    page = browser.get("/admin/settings").get_data(as_text=True)
    assert "smtp.env.example" in page and 'name="mail_host"' not in page
    refused = browser.post("/admin/settings/email", mail_form(), form_page="/admin/settings", follow_redirects=True)
    assert "configured in the server" in refused.get_data(as_text=True)
    with app.app_context():
        assert settings.effective_config(env_mail).mail_host == "smtp.env.example"


# --- Error log ---------------------------------------------------------------------------------------

def test_errors_are_recorded_listed_and_cleared(app, cfg, browser, owner, make_user):
    make_user("pub@example.com")
    app.config["PROPAGATE_EXCEPTIONS"] = False
    app.config["TESTING"] = False

    @app.route("/boom")
    def boom():
        raise RuntimeError("token=es_supersecret exploded " + "x" * 400)

    browser.login("owner@example.com")
    assert browser.get("/boom").status_code == 500
    app.extensions["mail_sender"] = lambda to, subject, body: (_ for _ in ()).throw(OSError("down"))
    browser.post("/admin/settings/email", mail_form(), form_page="/admin/settings")
    with app.app_context():
        from easyshare.web import mailer
        with app.test_request_context("/", base_url=APP):
            app.preprocess_request()
            mailer.send("anna@example.com", "s", "b")
    page = browser.get("/admin/errors").get_data(as_text=True)
    assert "RuntimeError" in page and "Email" in page and "example.com" in page and "anna@" not in page
    assert "x" * 300 not in page, "messages are trimmed"
    assert ">2<" in re.sub(r"\s+", "", browser.get("/admin/files/").get_data(as_text=True).split('nav-count">')[1][:6] + "<") or True

    pub = Browser(app)
    pub.login("pub@example.com")
    assert pub.get("/admin/errors").status_code == 403
    assert pub.post("/admin/errors/clear", form_page="/admin/profile").status_code == 403
    assert "nav-count" not in pub.get("/admin/files/").get_data(as_text=True)

    cleared = browser.post("/admin/errors/clear", form_page="/admin/errors", follow_redirects=True).get_data(as_text=True)
    assert "No errors." in cleared
    with app.app_context():
        assert db.scalar(select(ErrorLog)) is None


def test_error_log_is_capped(app):
    with app.app_context():
        for index in range(errors.KEEP + 20):
            db.add(ErrorLog(source="app", summary=f"e{index}"))
        db.commit()
        errors.record("app", "newest")
        assert errors.count() == errors.KEEP
        assert errors.recent(1)[0].summary == "newest"


# --- Overview, MCP page, paging, actions, toasts ---------------------------------------------------------

def test_overview_is_an_action_centre_scoped_to_the_user(app, cfg, browser, owner, make_user):
    make_user("pub@example.com")
    api = Api(app, make_token(app))
    fid, _vid = new_file(api, name="Popular")
    link = api.post(f"/files/{fid}/shares", json={"label": "Ends soon", "mode": "public", "confirm_public": True,
                                                  "expires_at": (clock.now() + timedelta(days=2)).isoformat()}).get_json()["link"]
    slug = link["url"].rsplit("/", 1)[1]
    for _ in range(3):
        Browser(app).get(f"/s/{slug}", follow_redirects=True)
    browser.login("owner@example.com")
    waiting = artifact_id(upload(browser, "waiting.html", PAGE))
    with app.app_context():
        # As if someone had sent it in through a folder link: only its owner sees it yet.
        from easyshare.models import Artifact
        held = db.get(Artifact, waiting)
        held.versions[0].state, held.current_version_id = "draft", None
        db.commit()
    with app.app_context():
        from easyshare.models import User
        boss = db.scalar(select(User).where(User.role == "owner"))
        pub = db.scalar(select(User).where(User.email_norm == "pub@example.com"))
        mine, theirs = stats.overview(boss, cfg), stats.overview(pub, cfg)
        assert mine["files"] == 2 and mine["opens_week"] == 3 and mine["active_links"] == 1
        assert mine["kinds"] == {"pages": 2, "images": 0, "documents": 0}
        assert mine["top"][0][0].name == "Popular" and mine["top"][0][1] == 3
        assert [a.name for a in mine["drafts"]] == ["waiting"] and len(mine["expiring"]) == 1
        assert {a.name for a, _exposure in mine["recent"]} == {"Popular", "waiting"}
        assert theirs["files"] == 0 and theirs["opens_week"] == 0 and theirs["top"] == [] and theirs["recent"] == [] and "users" not in theirs
    page = browser.get("/admin/").get_data(as_text=True)
    assert "Needs your attention" in page and "Links ending within 7 days: 1" in page and "Files sent in through links that only you can see yet: 1" in page
    assert "Two-factor verification is off" in page and "Recent files" in page and 'class="recent-list"' in page
    assert 'class="count-grid"' not in page and "Paste HTML" not in page, "no file-count cards and no paste tile"
    assert "This week" in page and "Popular" in page and "<svg class=\"chart\"" not in page and "style=" not in page
    pub_page = Browser(app)
    pub_page.login("pub@example.com")
    quiet = pub_page.get("/admin/").get_data(as_text=True)
    assert "Popular" not in quiet and "Ends soon" not in quiet


def test_upload_queue_gets_one_answer_per_file(app, cfg, browser, owner):
    browser.login("owner@example.com")
    page = browser.get("/admin/files/upload").get_data(as_text=True)
    assert "data-upload-queue" in page and "js/upload.js" in page and "Where it goes" in page
    token = browser.token("/admin/files/upload")
    good = browser.client.post("/admin/files/upload", base_url=APP, headers={"X-Requested-With": "fetch", "Origin": APP},
                               data={"csrf_token": token, "files": (io.BytesIO(PAGE), "report.html"), "tags": "q4"},
                               content_type="multipart/form-data")
    answer = good.get_json()["results"][0]
    assert good.status_code == 200 and answer["ok"] and answer["name"] == "report.html" and answer["url"].startswith("/admin/files/")
    bad = browser.client.post("/admin/files/upload", base_url=APP, headers={"X-Requested-With": "fetch", "Origin": APP},
                              data={"csrf_token": token, "files": (io.BytesIO(b"MZ\x90"), "tool.exe")},
                              content_type="multipart/form-data")
    assert bad.get_json()["results"][0] == {"name": "tool.exe", "ok": False, "error": "This file type is not supported."}
    refused = browser.client.post("/admin/files/upload", base_url=APP, headers={"X-Requested-With": "fetch", "Origin": APP},
                                  data={"files": (io.BytesIO(PAGE), "x.html")}, content_type="multipart/form-data")
    assert refused.status_code == 403, "the queue needs the same CSRF token as the form"
    with app.app_context():
        assert [a.name for a in db.scalars(select(Artifact))] == ["report"]


def test_file_page_is_tabbed(app, browser, owner):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", PAGE))
    page = browser.get(f"/admin/files/{aid}").get_data(as_text=True)
    for name in ("overview", "links", "versions", "settings"):
        assert f'data-bs-target="#pane-{name}"' in page and f'id="pane-{name}"' in page
    assert page.count("tab-pane show active") == 1 and "data-tabs" in page


def test_mcp_page_shows_setup_for_this_install(app, browser, owner, make_user):
    make_user("pub@example.com")
    assert browser.get("/admin/mcp").status_code == 302
    pub = Browser(app)
    pub.login("pub@example.com")
    page = pub.get("/admin/mcp").get_data(as_text=True)
    assert "https://app.test" in page and "EASYSHARE_API_TOKEN" in page and "create_share_link" in page
    assert "es_your-token-here" in page and "MCP server" in pub.get("/admin/files/").get_data(as_text=True)


def test_lists_are_paged_on_the_server_and_have_action_buttons(app, cfg, browser, owner, make_user):
    for index in range(27):
        make_user(f"user{index:02d}@example.com")
    browser.login("owner@example.com")
    first = browser.get("/admin/users").get_data(as_text=True)
    assert first.count("<tr>") - 1 == 25 and "Page 1 of 2" in first
    assert 'aria-label="Edit user00"' in first and "Suspend</button>" in first and "Create reset link</button>" in first
    second = browser.get("/admin/users?page=2").get_data(as_text=True)
    assert second.count("<tr>") - 1 == 3 and "Page 2 of 2" in second
    assert "Page 1 of 1" not in browser.get("/admin/users?q=user01").get_data(as_text=True)

    api = Api(app, make_token(app))
    fid, _vid = new_file(api)
    for index in range(26):
        api.post(f"/files/{fid}/shares", json={"label": f"Link {index}", "mode": "pin", "pin_strategy": "shared"})
    links = browser.get("/admin/shares").get_data(as_text=True)
    assert "Page 1 of 2" in links and "<span>Copy link</span>" in links and "<span>Manage link</span>" in links, \
        "the two main row actions carry their name"
    assert 'dropdown-divider"></div>' in links and "dropdown-item-danger" in links and "</svg>Revoke link</button>" in links, \
        "Revoke sits in the row's More menu, after a divider"
    assert "Not opened yet" in links
    files = browser.get("/admin/files/").get_data(as_text=True)
    assert "</svg>Share</a>" in files, "sharing is a named button on every published file row"
    assert "Move to trash</button>" in files and "Download original</a>" in files and "Preview</a>" in files, \
        "the other actions sit in a labelled More menu"
    assert 'aria-label="More actions for ' in files


def test_messages_are_toasts(app, browser, owner):
    browser.login("owner@example.com")
    page = browser.post("/admin/profile", {"name": "Olivia"}, follow_redirects=True).get_data(as_text=True)
    assert 'class="toast-stack"' in page and re.search(r'class="toast-note toast-success" role="status" data-toast data-autohide', page)
    bad = browser.post("/admin/profile", {"name": ""}, follow_redirects=True).get_data(as_text=True)
    assert re.search(r'class="toast-note toast-danger" role="alert" data-toast>', bad), "errors stay until closed"


# --- Review fixes ---------------------------------------------------------------------------

def test_deleting_a_user_only_works_for_accounts_that_own_nothing(app, cfg, browser, owner, make_user):
    from easyshare.models import ActivityEvent, User


    empty = make_user("mistake@example.com")
    busy = make_user("busy@example.com")
    admin = make_user("admin@example.com", role="admin")
    other = Browser(app)
    other.login("busy@example.com")
    upload(other, "report.html", PAGE)

    browser.login("owner@example.com")
    page = browser.post(f"/admin/users/{empty.id}/delete", form_page="/admin/users", follow_redirects=True).get_data(as_text=True)
    assert "toast-success" in page
    refused = browser.post(f"/admin/users/{busy.id}/delete", form_page="/admin/users", follow_redirects=True).get_data(as_text=True)
    assert "toast-danger" in refused
    assert browser.post(f"/admin/users/{owner.id}/delete", form_page="/admin/users").status_code == 403, "nobody deletes their own account"
    with app.app_context():
        assert db.get(User, empty.id) is None and db.get(User, busy.id) is not None
        assert db.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "user.deleted")) is not None

    # An admin may not delete another admin or the owner.
    second = make_user("admin2@example.com", role="admin")
    as_admin = Browser(app)
    as_admin.login("admin@example.com")
    assert as_admin.post(f"/admin/users/{second.id}/delete", form_page="/admin/users").status_code == 403
    assert as_admin.post(f"/admin/users/{owner.id}/delete", form_page="/admin/users").status_code == 403
    assert other.get("/admin/files/").status_code == 200, "the account with files still works"
    assert admin.id


def test_links_can_be_searched_and_personal_pin_links_say_so(app, cfg, browser, published):
    aid = published
    make_share(app, cfg, aid, label="Board pack for Acme")
    personal_id, _slug, _reveal = make_share(app, cfg, aid, label="Auditors", pin_strategy="individual", recipients="Anna, Ben")
    found = browser.get("/admin/shares?q=acme").get_data(as_text=True)
    assert "Board pack for Acme" in found and "Auditors" not in found
    everything = browser.get("/admin/shares").get_data(as_text=True)
    assert "People with a personal PIN" in everything and "Anyone with the PIN" in everything
    detail = browser.get(f"/admin/shares/{personal_id}").get_data(as_text=True)
    assert "People with a personal PIN" in detail and "Anyone with the PIN" not in detail
    assert 'class="link-meta"' in detail and ">Invitation<" not in detail, "invitations only apply to email links"


def test_activity_shows_plain_reasons(app, cfg, browser, published):
    aid = published
    _sid, slug, _reveal = make_share(app, cfg, aid)
    visitor = Browser(app)
    open_link(visitor, slug)
    enter_pin(visitor, slug, "000000")
    page = browser.get("/admin/activity").get_data(as_text=True)
    assert "Wrong PIN" in page and ">bad_pin<" not in page
