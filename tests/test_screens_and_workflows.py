"""The regrouped screens: link page tabs, share form, link filters, navigation, settings tabs."""
import io
import re
from datetime import timedelta

from PIL import Image
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import Share
from easyshare.services import settings

from .conftest import APP, Browser
from .test_shares import cfg, make_share, open_link, outbox, published  # noqa: F401


# --- Link page --------------------------------------------------------------------------------------

def test_link_page_has_people_settings_and_activity_tabs(app, cfg, browser, published):
    sid, slug, _reveal = make_share(app, cfg, published, mode="email", recipients="anna@example.com", label="Board")
    open_link(Browser(app), slug)   # writes an event for this link
    page = browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    for pane in ("pane-people", "pane-settings", "pane-activity"):
        assert f'id="{pane}"' in page
    assert 'role="tablist" data-tabs' in page
    head = page.split('class="nav page-tabs"')[0]
    assert 'id="share-url"' in head and "Ends " in head, "address, state and end date sit above the tabs"
    assert "Save as preset" in head and 'data-bs-target="#qr-dialog"' in head, "QR code and preset are in the More menu"
    assert 'id="qr-dialog"' in page and "qr.svg" in page and "qr.png?download=1" in page
    assert '<details class="inline-edit">' in page, "a person's end date opens with Edit on the row"
    assert page.count('type="date"') == 2, "one date for the link's end and one per person, no separate expiry field"
    settings_pane = page.split('id="pane-settings"')[1].split('id="pane-activity"')[0]
    assert "New address" in settings_pane and "Revoke link" in settings_pane, "the danger zone ends the Settings tab"
    assert f'href="/admin/activity?link={sid}"' in page.split('id="pane-activity"')[1]
    assert "Opened the link" in page.split('id="pane-activity"')[1] or "event." not in page


def test_public_link_page_starts_on_settings(app, cfg, browser, published):
    sid, _slug, _ = make_share(app, cfg, published, mode="public", label="Open")
    page = browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    assert 'id="pane-people"' not in page
    assert re.search(r'class="tab-pane show active" id="pane-settings"', page)


def test_link_end_date_is_one_control(app, cfg, browser, published):
    sid, _slug, _ = make_share(app, cfg, published)
    browser.post(f"/admin/shares/{sid}/edit", {"label": "Dated", "viewing_mode": "preview", "expiry": "custom",
                                              "expires_on": "2031-05-04"}, form_page=f"/admin/shares/{sid}")
    with app.app_context():
        assert db.get(Share, sid).expires_at.strftime("%Y-%m-%d %H:%M") == "2031-05-04 23:59"
    browser.post(f"/admin/shares/{sid}/edit", {"label": "Dated", "viewing_mode": "preview", "expiry": "keep",
                                              "expires_on": "2040-01-01"}, form_page=f"/admin/shares/{sid}")
    with app.app_context():
        assert db.get(Share, sid).expires_at.year == 2031, "the date counts only with 'On a date'"


# --- Share form and creating -----------------------------------------------------------------------

def test_form_has_three_choices_and_the_date_next_to_the_end(app, browser, published):
    form = browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert re.findall(r'name="mode" value="(\w+)"', form) == ["pin", "email", "public"]
    assert 'name="also_pin" value="1"' in form
    advanced = form.split('<details class="advanced')[1].split("</details>")[0]
    assert 'name="expires_on"' not in advanced, "the date is right under the end choice"
    assert 'name="pin_strategy"' in advanced, "personal PINs are an advanced choice"
    assert "form-wide" in form and form.count('class="fgroup"') == 4, "grouped sections with their explanation beside them"


def test_also_require_a_pin_makes_the_combined_mode(app, browser, published, outbox):
    response = browser.post(f"/admin/files/{published}/shares/new",
                            {"label": "Both", "mode": "email", "also_pin": "1", "pin_strategy": "shared",
                             "recipients": "anna@example.com", "viewing_mode": "preview", "expiry": "30",
                             "version_policy": "fixed"})
    assert response.status_code == 200
    with app.app_context():
        share = db.scalar(select(Share).where(Share.label == "Both"))
        assert share.mode == "email_pin" and share.pin_strategy == "shared"
    assert re.search(r'id="shared-pin" value="\d{8}"', response.get_data(as_text=True))

    browser.post(f"/admin/files/{published}/shares/new",
                 {"label": "Email only", "mode": "email", "recipients": "anna@example.com", "viewing_mode": "preview",
                  "expiry": "30", "version_policy": "fixed"})
    with app.app_context():
        assert db.scalar(select(Share).where(Share.label == "Email only")).mode == "email"


def test_creating_opens_the_link_page_with_the_pin_once(app, browser, published):
    response = browser.post(f"/admin/files/{published}/shares/new",
                            {"label": "Fresh", "mode": "pin", "pin_strategy": "shared", "viewing_mode": "preview",
                             "expiry": "custom", "expires_on": "2031-01-02", "version_policy": "fixed"})
    html = response.get_data(as_text=True)
    pin = re.search(r'id="shared-pin" value="(\d{8})"', html).group(1)
    with app.app_context():
        share = db.scalar(select(Share).where(Share.label == "Fresh"))
        assert share.expires_at.strftime("%Y-%m-%d") == "2031-01-02"
    assert 'id="pane-settings"' in html and "Link created" in html, "this is the link page itself"
    assert f'data-replace-url="/admin/shares/{share.id}"' in html, "reloading goes to the page without the PIN"
    assert response.headers["Cache-Control"] == "no-store"
    assert pin not in browser.get(f"/admin/shares/{share.id}").get_data(as_text=True)


# --- Share links list ------------------------------------------------------------------------------

def test_links_filter_by_state(app, cfg, browser, published):
    live, _s, _ = make_share(app, cfg, published, label="Live one")
    make_share(app, cfg, published, label="Later one", starts_at=clock.now() + timedelta(days=3))
    gone, _s, _ = make_share(app, cfg, published, label="Gone one")
    old, _s, _ = make_share(app, cfg, published, label="Old one")
    full, _s, _ = make_share(app, cfg, published, label="Full one", max_opens=1)
    browser.post(f"/admin/shares/{gone}/revoke", form_page=f"/admin/shares/{gone}")
    with app.app_context():
        db.get(Share, old).expires_at = clock.now() - timedelta(days=1)
        db.get(Share, full).opens_used = 1
        db.commit()
    labels = ("Live one", "Later one", "Gone one", "Old one", "Full one")
    for state, shown in (("active", {"Live one"}), ("scheduled", {"Later one"}), ("revoked", {"Gone one"}),
                         ("ended", {"Old one", "Full one"})):
        page = browser.get(f"/admin/shares?state={state}").get_data(as_text=True)
        assert {name for name in labels if name in page} == shown, state
        assert f'state={state}" aria-current="true"' in page
    everything = browser.get("/admin/shares").get_data(as_text=True)
    assert all(name in everything for name in labels) and "via=" not in everything
    assert "Paused" not in everything.split('class="chips"')[1].split("</nav>")[0], "the paused chip shows only when needed"


# --- Navigation ------------------------------------------------------------------------------------

def test_menu_groups_and_new_folder_dialog(app, browser, owner, make_user):
    browser.login("owner@example.com")
    page = browser.get("/admin/files/").get_data(as_text=True)
    menu = page.split('id="sidebar"')[1].split("</nav>")[0]
    assert "Developers" in menu and menu.index("Developers") > menu.index("Trash") > menu.index("Folders")
    assert "/admin/languages" not in menu, "languages live under Settings"
    admin_part = menu.split("Administration")[1].split("Developers")[0]
    assert 'href="/admin/errors"' in admin_part, "Errors is its own item under Administration again"
    assert 'data-bs-target="#new-folder-dialog"' in menu and 'name="name"' not in menu
    assert 'id="new-folder-dialog"' in page



def test_guest_gets_one_page_without_a_menu(app, cfg, outbox, published):
    from .test_guests import ANNA, sign_in_by_link

    make_share(app, cfg, published, mode="email", recipients=ANNA)
    guest = sign_in_by_link(app, outbox)
    page = guest.get("/shared").get_data(as_text=True)
    assert "Q3 board pack" in page and 'id="sidebar"' not in page and "bottom-nav" not in page


def test_admin_reaches_languages_and_errors_through_settings(app, browser, owner, make_user):
    make_user("admin@example.com", role="admin")
    admin = Browser(app)
    admin.login("admin@example.com")
    menu = admin.get("/admin/files/").get_data(as_text=True).split('id="sidebar"')[1].split("</nav>")[0]
    assert 'href="/admin/settings"' in menu
    page = admin.get("/admin/settings").get_data(as_text=True)
    assert 'href="/admin/languages"' in page and 'href="/admin/errors"' in page
    assert 'id="site_name"' not in page and "pane-email" not in page, "only what an admin may use"
    assert admin.post("/admin/settings/branding", {"site_name": "Nope"}, form_page="/admin/settings").status_code == 403


# --- Files ----------------------------------------------------------------------------------------

def test_only_drafts_get_a_badge_and_rows_have_share_and_more(app, browser, published):
    files = browser.get("/admin/files/").get_data(as_text=True)
    assert "Published" not in files and "</svg>Share</a>" in files and "More</span>" in files
    assert "data-bulk-bar" in files
    detail = browser.get(f"/admin/files/{published}").get_data(as_text=True)
    assert "Open full preview" not in detail
    versions = detail.split('id="pane-versions"')[1].split('id="pane-settings"')[0]
    assert "<details class=\"version-details" in versions and ">SHA-256<" not in versions.split("<tbody>")[0]


# --- Settings -------------------------------------------------------------------------------------

def test_settings_tabs_save_once_per_tab(app, browser, owner):
    browser.login("owner@example.com")
    page = browser.get("/admin/settings").get_data(as_text=True)
    for pane in ("branding", "sharing", "email", "integrations", "system"):
        assert f'id="pane-{pane}"' in page
    panes = page.split('id="pane-')[1:]
    assert all(pane.count(">Save</button>") <= 1 for pane in panes), "one Save per tab"
    assert sum(pane.count(">Save</button>") for pane in panes) >= 3
    assert 'type="color"' in page and 'name="accent_text"' in page

    png = io.BytesIO()
    Image.new("RGB", (40, 20), "navy").save(png, "PNG")
    saved = browser.post("/admin/settings/branding", {"site_name": "Acme", "accent_text": "#1d4ed8", "footer": "",
                                                      "logo": (io.BytesIO(png.getvalue()), "logo.png")},
                         form_page="/admin/settings", content_type="multipart/form-data")
    assert saved.status_code == 302 and saved.headers["Location"].endswith("/admin/settings#branding")
    assert Browser(app).get("/branding/logo.png").status_code == 200
    with app.app_context():
        assert settings.get("site_name") == "Acme" and settings.get("accent") == "#1d4ed8"

    refused = browser.post("/admin/settings/branding", {"site_name": "Other", "accent_text": "",
                                                        "logo": (io.BytesIO(b"not an image"), "logo.png")},
                           form_page="/admin/settings", content_type="multipart/form-data", follow_redirects=True)
    assert "must be a PNG, JPEG or WebP" in refused.get_data(as_text=True)
    with app.app_context():
        assert settings.get("site_name") == "Acme", "nothing on the tab is kept when one part is refused"

    browser.post("/admin/settings/branding", {"site_name": "Acme", "accent_text": "", "remove_logo": "1"},
                 form_page="/admin/settings")
    assert Browser(app).get("/branding/logo.png").status_code == 404
    with app.app_context():
        assert not settings.get("accent"), "empty means the built-in teal"


def test_dates_read_like_speech(app, browser, owner):
    browser.login("owner@example.com")
    with app.test_request_context(base_url=APP):
        from flask import g, render_template_string

        g.locale = "en"
        now = clock.now()
        say = lambda value: render_template_string("{{ value|ago }}", value=value)  # noqa: E731
        assert say(now) == "just now" and say(now - timedelta(minutes=5)) == "5 min ago"
        assert say(now - timedelta(days=3)) == "3 days ago"
        assert say(now - timedelta(days=30)) == (now - timedelta(days=30)).strftime("%Y-%m-%d")
