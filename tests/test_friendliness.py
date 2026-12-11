"""Pass 2 of the UI plan: confirm dialog and Undo, time zones, readable dates, the gate that
says who shared what, file types, empty states, Markdown, owner alerts and the self-check."""
import re
import sqlite3
from datetime import datetime, timedelta

from alembic import command
from sqlalchemy import select

from easyshare import clock, migrate, timezones
from easyshare.content import render_text
from easyshare.db import db
from easyshare.markdown import render
from easyshare.models import Artifact, Setting, Share, User
from easyshare.services import notifications, settings

from .conftest import APP, PASSWORD, Browser
from .test_api import Api, make_token, new_file  # noqa: F401
from .test_shares import (cfg, code_from, content, enter_pin, folder, make_share, open_link, outbox,  # noqa: F401
                          published)


def _set(app, **values):
    with app.app_context():
        owner = db.scalar(select(User).where(User.role == "owner"))
        settings.store(owner, values)
        db.commit()


# --- Confirm dialog, trash and Undo -----------------------------------------------------------------

def test_pages_carry_the_confirm_dialog_and_trash_asks_nothing(app, browser, published):
    files = browser.get("/admin/files/").get_data(as_text=True)
    assert 'id="confirm-dialog"' in files and "data-confirm-ok" in files
    trash_form = files.split(f'action="/admin/files/{published}/trash"')[1].split("</form>")[0]
    assert "data-confirm" not in files.split(f'action="/admin/files/{published}/trash"')[0][-200:]
    assert 'name="next"' in trash_form
    assert "data-confirm-trash" not in files, "the bulk trash asks nothing either"
    detail = browser.get(f"/admin/files/{published}").get_data(as_text=True)
    form_open = detail.split(f'action="/admin/files/{published}/trash"')[0].rsplit("<form", 1)[1]
    assert "data-confirm" not in form_open


def test_trash_at_once_then_undo_brings_back_folder_and_links(app, cfg, browser, folder):
    inside = folder["inside.html"]
    sid, slug, reveal = make_share(app, cfg, inside, label="Inside link")
    moved = browser.post(f"/admin/files/{inside}/trash", {"next": f"/admin/folders/{folder['folder']}"},
                         form_page="/admin/files/", follow_redirects=True)
    page = moved.get_data(as_text=True)
    assert "is in the trash" in page and ">Undo</button>" in page and 'name="undo" value="1"' in page
    assert f'action="/admin/trash/{inside}/restore"' in page
    with app.app_context():
        assert db.get(Artifact, inside).trashed_at is not None and db.get(Share, sid).revoked_at is not None
    undone = browser.post(f"/admin/trash/{inside}/restore", {"undo": "1", "next": "/admin/files/"}, form_page="/admin/files/")
    assert undone.status_code == 302 and undone.headers["Location"].endswith("/admin/files/")
    with app.app_context():
        artifact = db.get(Artifact, inside)
        assert artifact.trashed_at is None and artifact.folder_id == folder["folder"], "back in its folder"
        assert db.get(Share, sid).revoked_at is None, "its links work again"
    assert enter_pin(Browser(app), slug, reveal.shared_pin).status_code == 302


def test_a_plain_restore_later_does_not_bring_links_back(app, cfg, browser, published):
    sid, _slug, _ = make_share(app, cfg, published)
    browser.post(f"/admin/files/{published}/trash", form_page="/admin/files/")
    with app.app_context():   # the move was two hours ago
        artifact, share = db.get(Artifact, published), db.get(Share, sid)
        artifact.trashed_at = share.revoked_at = artifact.trashed_at - timedelta(hours=2)
        db.commit()
    browser.post(f"/admin/trash/{published}/restore", {"undo": "1"}, form_page="/admin/trash")
    with app.app_context():
        assert db.get(Artifact, published).trashed_at is None and db.get(Share, sid).revoked_at is not None


def test_bulk_trash_offers_undo_for_all(app, cfg, browser, folder):
    ids = [folder["inside.html"], folder["outside.html"]]
    done = browser.post("/admin/files/bulk", {"ids": ids, "action": "trash"}, form_page="/admin/files/", follow_redirects=True)
    page = done.get_data(as_text=True)
    assert 'action="/admin/trash/undo"' in page and page.count('name="ids"') >= 2
    browser.post("/admin/trash/undo", {"ids": ids, "undo": "1"}, form_page="/admin/files/")
    with app.app_context():
        assert all(db.get(Artifact, i).trashed_at is None for i in ids)
        assert db.get(Artifact, folder["inside.html"]).folder_id == folder["folder"]


def test_destructive_row_actions_sit_apart(app, cfg, browser, published):
    make_share(app, cfg, published, label="Row")
    links = browser.get("/admin/shares").get_data(as_text=True)
    menu = links.split('class="dropdown-menu dropdown-menu-end"')[1].split("</div>")[0]
    assert '<div class="dropdown-divider"></div>' in links and "dropdown-item-danger" in links
    assert "badge-status-active" not in links, "the normal state is quiet text, not a green badge"
    assert menu


# --- Time zones ----------------------------------------------------------------------------------------

def test_end_of_day_is_in_the_readers_zone_on_both_sides_of_summer_time():
    helsinki = timezones.zone("Europe/Helsinki")
    assert timezones.end_of_day(datetime(2026, 1, 10).date(), helsinki) == datetime(2026, 1, 10, 21, 59, 59)
    assert timezones.end_of_day(datetime(2026, 7, 10).date(), helsinki) == datetime(2026, 7, 10, 20, 59, 59)
    # 29 March 2026: clocks go forward at 03:00 local. The day still ends at 23:59:59 local (EEST).
    assert timezones.end_of_day(datetime(2026, 3, 29).date(), helsinki) == datetime(2026, 3, 29, 20, 59, 59)
    assert timezones.end_of_day(datetime(2026, 3, 28).date(), helsinki) == datetime(2026, 3, 28, 21, 59, 59)
    assert timezones.stamp(datetime(2026, 7, 10, 20, 59), helsinki) == "2026-07-10 23:59 EEST"
    assert timezones.zone("Not/AZone") == timezones.zone("UTC") and not timezones.valid("../../etc/passwd")


def test_link_dates_follow_the_site_zone_and_a_personal_zone(app, cfg, browser, published):
    sid, _slug, _ = make_share(app, cfg, published)
    form = {"label": "Dated", "viewing_mode": "preview", "expiry": "custom", "expires_on": "2031-01-10",
            "starts_on": "2031-01-01T09:00"}
    browser.post(f"/admin/shares/{sid}/edit", form, form_page=f"/admin/shares/{sid}")
    with app.app_context():
        share = db.get(Share, sid)
        assert share.expires_at == datetime(2031, 1, 10, 23, 59, 59), "the default zone is UTC, as before"
    _set(app, timezone="Europe/Helsinki")
    browser.post(f"/admin/shares/{sid}/edit", form, form_page=f"/admin/shares/{sid}")
    with app.app_context():
        share = db.get(Share, sid)
        assert share.expires_at == datetime(2031, 1, 10, 21, 59, 59) and share.starts_at == datetime(2031, 1, 1, 7, 0)
    page = browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    assert 'value="2031-01-10"' in page and 'value="2031-01-01T09:00"' in page, "fields show the local values back"
    assert "2031-01-10 23:59 EET" in page and "Time zone: EET." in page

    browser.post("/admin/profile", {"name": "Olivia Owner", "digest": "off", "timezone": "America/New_York"})
    browser.post(f"/admin/shares/{sid}/edit", form, form_page=f"/admin/shares/{sid}")
    with app.app_context():
        assert db.get(Share, sid).expires_at == datetime(2031, 1, 11, 4, 59, 59), "a person's own zone wins"
    refused = browser.post("/admin/profile", {"name": "Olivia Owner", "digest": "off", "timezone": "Mars/Base"},
                           follow_redirects=True)
    assert "time zone is not known" in refused.get_data(as_text=True)


def test_the_owner_sets_the_site_zone_in_branding(app, browser, owner):
    browser.login("owner@example.com")
    page = browser.get("/admin/settings").get_data(as_text=True)
    assert 'name="timezone"' in page.split('id="pane-branding"')[1].split('id="pane-sharing"')[0]
    bad = browser.post("/admin/settings/branding", {"site_name": "Easy Share", "accent_text": "", "timezone": "Nowhere"},
                       form_page="/admin/settings", follow_redirects=True)
    assert "time zone is not known" in bad.get_data(as_text=True)
    browser.post("/admin/settings/branding", {"site_name": "Easy Share", "accent_text": "", "timezone": "Europe/Helsinki"},
                 form_page="/admin/settings")
    with app.app_context():
        assert settings.get("timezone") == "Europe/Helsinki"


def test_dates_ahead_read_like_speech(app, browser, owner):
    browser.login("owner@example.com")
    with app.test_request_context(base_url=APP):
        from flask import g, render_template_string

        g.locale = "en"
        now = clock.now()
        say = lambda value: render_template_string("{{ value|ago }}", value=value)  # noqa: E731
        assert say(now + timedelta(days=3, hours=1)) == "in 3 days"
        assert say(now + timedelta(minutes=10)) == "in 10 min"
        assert say(now + timedelta(days=200)) == (now + timedelta(days=200)).strftime("%Y-%m-%d")
        assert render_template_string("{{ value|dt }}", value=now).endswith(" UTC")


def test_activity_csv_keeps_exact_utc_times(app, cfg, browser, published):
    _set(app, timezone="Europe/Helsinki")
    make_share(app, cfg, published)
    csv_text = browser.get("/admin/activity.csv").get_data(as_text=True)
    assert csv_text.startswith("time_utc,") and re.search(r"\n\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,", csv_text)


# --- The gate says who shared what ----------------------------------------------------------------------

def test_gate_names_sender_and_file_when_allowed(app, cfg, published, outbox):
    _sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com")
    visitor = Browser(app)
    gate = visitor.get(f"/s/{slug}").get_data(as_text=True)
    assert "Olivia Owner shared “Q3 board pack” with you" in gate and "Protected content" not in gate
    assert "anna@example.com" not in gate, "recipients are never shown"
    # An address on the list and one that is not get the same page and the same wording.
    listed = Browser(app)
    a = listed.post(f"/s/{slug}/email", {"email": "anna@example.com"}, form_page=f"/s/{slug}", follow_redirects=True)
    b = visitor.post(f"/s/{slug}/email", {"email": "eve@example.com"}, form_page=f"/s/{slug}", follow_redirects=True)
    strip = lambda html: re.sub(r'value="[0-9a-f]{64}"', "", html)  # noqa: E731
    assert a.status_code == b.status_code == 200 and strip(a.get_data(as_text=True)) == strip(b.get_data(as_text=True))
    assert len(outbox) == 1
    to, subject, body = outbox[0]
    assert to == "anna@example.com" and "Olivia Owner shared “Q3 board pack” with you on Easy Share." in body
    assert subject == "Your code for Easy Share"


def test_gate_stays_neutral_when_off_and_for_links_that_do_not_work(app, cfg, browser, published, outbox):
    sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com", show_identity=False)
    page = Browser(app).get(f"/s/{slug}").get_data(as_text=True)
    assert "Protected content" in page and "Q3 board" not in page and "Olivia" not in page
    Browser(app).post(f"/s/{slug}/email", {"email": "anna@example.com"}, form_page=f"/s/{slug}")
    assert "Q3 board" not in outbox[-1][2] and "Olivia" not in outbox[-1][2]
    sid2, slug2, _ = make_share(app, cfg, published)
    browser.post(f"/admin/shares/{sid2}/revoke", form_page=f"/admin/shares/{sid2}")
    gone = Browser(app).get(f"/s/{slug2}")
    assert gone.status_code == 404 and "Q3 board" not in gone.get_data(as_text=True)


def test_identity_option_in_the_form_and_on_the_link_page(app, browser, published):
    form = browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert 'id="show_identity" name="show_identity" value="1" checked' in form
    assert "How recipients get in" in form and "Code by email" in form and "Sign-in link" in form
    made = browser.post(f"/admin/files/{published}/shares/new", {"label": "Quiet", "mode": "pin", "pin_strategy": "shared",
                                                                  "viewing_mode": "preview", "expiry": "30",
                                                                  "version_policy": "fixed"})
    assert made.status_code == 200
    with app.app_context():
        share = db.scalar(select(Share).where(Share.label == "Quiet"))
        assert share.show_identity is False, "unticked in the form means off"
        sid = share.id
    browser.post(f"/admin/shares/{sid}/edit", {"label": "Quiet", "viewing_mode": "preview", "expiry": "keep",
                                               "show_identity": "1"}, form_page=f"/admin/shares/{sid}")
    with app.app_context():
        assert db.get(Share, sid).show_identity is True


def test_invitation_names_the_file_only_when_the_gate_does(app, cfg, browser, published, outbox):
    sid, _slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com")
    browser.post(f"/admin/shares/{sid}/invite", form_page=f"/admin/shares/{sid}")
    _to, subject, body = outbox[-1]
    assert subject == "Olivia Owner shared “Q3 board pack” with you on Easy Share"
    assert body.startswith("Olivia Owner shared “Q3 board pack” with you")


def test_api_sets_and_reports_show_identity(app, owner):
    api = Api(app, make_token(app))
    fid, _ = new_file(api)
    made = api.post(f"/files/{fid}/shares", json={"mode": "pin", "pin_strategy": "shared"}).get_json()["link"]
    assert made["show_identity"] is True
    off = api.post(f"/files/{fid}/shares", json={"mode": "pin", "pin_strategy": "shared", "show_identity": False})
    assert off.get_json()["link"]["show_identity"] is False
    changed = api.call("PATCH", f"/shares/{made['id']}", json={"show_identity": False}).get_json()
    assert changed["show_identity"] is False
    assert api.call("PATCH", f"/shares/{made['id']}", json={"show_identity": "yes"}).status_code == 422


def test_migration_keeps_old_links_quiet(tmp_path):
    path = tmp_path / "easyshare.db"
    command.upgrade(migrate.alembic_config(path), "b95e3d7a1f64")
    con = sqlite3.connect(path)
    now = "2026-12-01 10:00:00"
    con.execute("INSERT INTO users (id, email_norm, email_display, name, role, status, theme, created_at, updated_at) "
                "VALUES ('u1', 'o@example.com', 'o@example.com', 'Olivia', 'owner', 'active', 'system', ?, ?)", (now, now))
    con.execute("INSERT INTO folders (id, owner_id, name, name_norm, created_at, updated_at) VALUES ('f1', 'u1', 'P', 'p', ?, ?)",
                (now, now))
    con.execute("INSERT INTO shares (id, folder_id, creator_id, label, slug, custom_slug, mode, pin_strategy, version_policy, "
                "viewing_mode, focus_allowed, fullscreen_allowed, direct_focus, generation, notify_first, created_via, "
                "created_at, updated_at) VALUES ('s1', 'f1', 'u1', 'P', 'slug-one', 0, 'pin', 'shared', 'latest', "
                "'preview', 1, 1, 0, 1, 0, 'app', ?, ?)", (now, now))
    con.commit()
    con.close()
    migrate.upgrade(path)
    con = sqlite3.connect(path)
    assert con.execute("SELECT show_identity, attempts_alerted_at FROM shares").fetchone() == (0, None)
    assert con.execute("SELECT timezone FROM users").fetchone() == (None,)
    con.execute("INSERT INTO artifacts (id, owner_id, name, description, kind, restricted_public, created_at, updated_at) "
                "VALUES ('a1', 'u1', 'Clip', '', 'video', 0, ?, ?)", (now, now))
    con.close()


# --- Plain words, empty states, first run -------------------------------------------------------------

def test_file_types_in_plain_words(app):
    from easyshare.web.hooks import file_type_label

    class V:
        def __init__(self, name):
            self.original_name = name

    class A:
        def __init__(self, kind, name):
            self.kind, self.versions = kind, [V(name)]

    words = {"kind.office": "Office document", "kind.text": "Text"}
    say = lambda key, **p: {"filetype.excel": "Excel workbook", "filetype.image": "Image ({format})".format(**p) if p else "",  # noqa: E731
                            "filetype.powerpoint_old": "PowerPoint presentation (old format)", "filetype.csv": "CSV table",
                            "filetype.markdown": "Markdown", "filetype.site": "Website (ZIP)"}.get(key, words.get(key, key))
    assert file_type_label(A("office", "Budget.xlsx"), say) == "Excel workbook"
    assert file_type_label(A("office", "old.ppt"), say) == "PowerPoint presentation (old format)"
    assert file_type_label(A("image", "photo.png"), say) == "Image (PNG)"
    assert file_type_label(A("text", "data.csv"), say) == "CSV table"
    assert file_type_label(A("text", "notes.md"), say) == "Markdown"
    assert file_type_label(A("site", "site.zip"), say) == "Website (ZIP)"
    assert file_type_label(A("office", "odd.xyz"), say) == "Office document"


def test_empty_lists_say_what_to_do_next(app, browser, owner):
    browser.login("owner@example.com")
    for path, button in (("/admin/files/", "Upload your first file"), ("/admin/shares", "Pick a file to share"),
                         ("/admin/trash", "All files"), ("/admin/activity?result=error", "Show all activity"),
                         ("/admin/users", "Add user")):
        page = browser.get(path).get_data(as_text=True)
        assert '<div class="empty">' in page, path
        empty = page.split('<div class="empty">')[1].split("</div>")[0]
        assert button in empty and 'class="btn btn-primary"' in empty, path


def test_first_run_checklist_until_done_or_hidden(app, browser, owner):
    browser.login("owner@example.com")
    page = browser.get("/admin/").get_data(as_text=True)
    assert 'id="setup-heading"' in page and "Set up email" in page and "Upload a file" in page and "Create a link" in page
    browser.post("/admin/setup/hide", form_page="/admin/")
    assert 'id="setup-heading"' not in browser.get("/admin/").get_data(as_text=True)


def test_markdown_is_formatted_and_safe():
    html = render("# Plan\n\nSome **bold** and *em*.\n\n- one\n- two\n\n<script>x()</script>\n\n"
                  "[ok](https://example.org/a_b_c) [bad](javascript:alert(1)) `<b>`")
    assert "<h1>Plan</h1>" in html and "<strong>bold</strong>" in html and "<em>em</em>" in html
    assert "<ul><li>" in html and "<script>" not in html and "&lt;script&gt;" in html
    assert 'href="https://example.org/a_b_c" rel="noopener noreferrer nofollow"' in html
    assert "javascript:" not in html.split("href=")[-1].split(">")[0] and "[bad](javascript:alert(1))" in html
    assert "<code>&lt;b&gt;</code>" in html
    assert render_text(b"plain <i>", "a.txt") == '<pre class="mono">plain &lt;i&gt;</pre>'


# --- Owner alerts and the self-check --------------------------------------------------------------------

def _guess(app, slug, times):
    """Wrong PINs from many addresses, as a spread-out guesser would send them."""
    for number in range(times):
        visitor = Browser(app)
        visitor.post(f"/s/{slug}/pin", {"pin": "00000000"}, form_page=f"/s/{slug}",
                     environ_base={"REMOTE_ADDR": f"203.0.113.{number + 1}"})


def test_many_wrong_pins_alert_the_owner_once_an_hour(app, cfg, browser, published, outbox):
    sid, slug, _ = make_share(app, cfg, published, label="Board")
    _guess(app, slug, 12)
    alerts = [m for m in outbox if "wrong PINs or codes" in m[1]]
    assert len(alerts) == 1 and alerts[0][0] == "owner@example.com" and "Board" in alerts[0][1]
    assert "refused 10 wrong PINs" in alerts[0][2]
    overview = browser.get("/admin/").get_data(as_text=True)
    assert "Many wrong PINs or codes in a short time" in overview


def test_a_summary_reader_gets_the_alert_in_the_summary(app, cfg, browser, published, outbox):
    with app.app_context():
        db.scalar(select(User).where(User.role == "owner")).digest = "daily"
        db.commit()
    _sid, slug, _ = make_share(app, cfg, published, label="Board")
    _guess(app, slug, 10)
    assert not [m for m in outbox if "wrong PINs" in m[1]]
    with app.app_context():
        user = db.scalar(select(User).where(User.role == "owner"))
        lines = notifications.digest_lines(user, clock.now() - timedelta(hours=1), app.extensions["translator"].translate)
        assert any("many wrong PINs or codes" in line for line in lines)


def test_weekly_self_check_only_when_something_fails(app, cfg, owner):
    sent = []
    send = lambda to, subject, body: sent.append((to, subject, body)) or True  # noqa: E731
    t = app.extensions["translator"].translate
    with app.app_context():
        assert not notifications.send_selfcheck(cfg, send, t, "Easy Share", [("PASS", "fine"), ("WARN", "Development mode")])
        failing = [("FAIL", "Database integrity: bad")]
        assert notifications.send_selfcheck(cfg, send, t, "Easy Share", failing)
        assert not notifications.send_selfcheck(cfg, send, t, "Easy Share", failing), "once a week"
        assert db.get(Setting, "selfcheck_sent_at") is not None
        later = clock.now() + timedelta(days=8)
        clock.set_clock(lambda: later)
        assert notifications.send_selfcheck(cfg, send, t, "Easy Share", failing)
    assert len(sent) == 2 and sent[0][0] == "owner@example.com" and "Database integrity: bad" in sent[0][2]


def test_errors_page_says_what_to_do(app, browser, owner):
    from easyshare.services import errors

    with app.app_context():
        errors.record("mail", "An email could not be sent")
        errors.record("preview", "A Word document could not be converted")
        db.commit()
    browser.login("owner@example.com")
    page = browser.get("/admin/errors").get_data(as_text=True)
    assert 'href="/admin/settings#email">Settings, Email</a>' in page
    assert "deployment.md#word-document-previews-optional" in page


# --- Home screen --------------------------------------------------------------------------------------

def test_web_app_manifest_and_no_offline_cache(app, browser, owner):
    _set(app, site_name="Acme Share", accent="#1d4ed8")
    page = Browser(app).get("/login").get_data(as_text=True)
    assert 'rel="manifest" href="/branding/manifest.webmanifest"' in page and 'name="theme-color" content="#1d4ed8"' in page
    assert 'rel="apple-touch-icon"' in page and "serviceWorker" not in page
    manifest = Browser(app).get("/branding/manifest.webmanifest")
    data = manifest.get_json(force=True)
    assert manifest.mimetype == "application/manifest+json" and data["name"] == "Acme Share"
    assert data["theme_color"] == "#1d4ed8" and data["display"] == "standalone"
    for icon in data["icons"]:
        assert Browser(app).get(icon["src"]).status_code == 200
    assert browser.get("/admin/files/").headers["Cache-Control"] == "no-store", "signed-in pages are never cached"
