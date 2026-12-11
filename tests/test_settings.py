import io
import json
import re

import pyotp
from PIL import Image
from sqlalchemy import select

from easyshare.db import db
from easyshare.models import User
from easyshare.security import decrypt
from easyshare.services import settings

from .conftest import APP, PASSWORD, Browser
from .test_api import Api, make_token, new_file
from .test_files import CONTENT, png_bytes
from .test_shares import cfg, content, make_share, open_link, outbox, published  # noqa: F401


def enable_totp(app, cfg, browser, email):
    browser.post("/admin/profile/two-factor", {"action": "start", "current_password": PASSWORD}, form_page="/admin/profile")
    with app.app_context():
        user = db.scalar(select(User).where(User.email_norm == email))
        secret = decrypt(cfg.encryption_key, user.totp_pending_enc)
    browser.post("/admin/profile/two-factor", {"action": "confirm", "code": pyotp.TOTP(secret).now()})


# --- Who may change what ------------------------------------------------------------------------

def test_settings_are_owner_only_and_languages_owner_and_admin(app, browser, owner, make_user):
    make_user("admin@example.com", role="admin")
    make_user("pub@example.com")
    admin, pub = Browser(app), Browser(app)
    admin.login("admin@example.com")
    pub.login("pub@example.com")
    for user, settings_status, languages_status in ((admin, 200, 200), (pub, 403, 403)):
        assert user.get("/admin/settings").status_code == settings_status
        assert user.post("/admin/settings/general", {"site_name": "Hacked"}, form_page="/admin/profile").status_code == 403
        assert user.post("/admin/settings/sharing", {}, form_page="/admin/profile").status_code == 403
        assert user.post("/admin/settings/logo", {"remove": "1"}, form_page="/admin/profile").status_code == 403
        assert user.post("/admin/settings/test-email", form_page="/admin/profile").status_code == 403
        assert user.get("/admin/languages").status_code == languages_status
    assert pub.post("/admin/languages/fi", {"v:login.title": "x"}, form_page="/admin/profile").status_code == 403
    assert "Hacked" not in browser.get("/login").get_data(as_text=True)
    assert browser.get("/admin/settings").status_code == 302, "signed out"


# --- Branding -------------------------------------------------------------------------------------

def test_site_name_footer_and_accent(app, browser, owner):
    browser.login("owner@example.com")
    browser.post("/admin/settings/general", {"site_name": "Acme <b>Share</b>", "accent_text": "#1D4ED8",
                                            "footer": "Internal use only"}, form_page="/admin/settings")
    guest = Browser(app)
    page = guest.get("/login").get_data(as_text=True)
    assert "Acme &lt;b&gt;Share&lt;/b&gt;" in page and "<b>Share</b>" not in page and "Internal use only" in page
    assert "<title>Sign in · Acme &lt;b&gt;Share&lt;/b&gt;</title>" in page
    css = guest.get("/branding/theme.css")
    assert css.headers["Content-Type"].startswith("text/css") and "--es-accent:#1d4ed8" in css.get_data(as_text=True)
    assert "style=" not in page, "colours come from a stylesheet, never inline styles"

    for bad, message in (("red", "six hex digits"), ("#ffff00", "too light"), ("#12345;}body{display:none", "six hex digits")):
        result = browser.post("/admin/settings/general", {"site_name": "Acme", "accent_text": bad},
                              form_page="/admin/settings", follow_redirects=True)
        assert message in result.get_data(as_text=True)
    assert "--es-accent:#1d4ed8" in guest.get("/branding/theme.css").get_data(as_text=True), "bad input changed nothing"
    browser.post("/admin/settings/general", {"site_name": "Acme", "accent_text": ""}, form_page="/admin/settings")
    assert "--es-accent" not in guest.get("/branding/theme.css").get_data(as_text=True)


def test_logo_is_reencoded_and_bad_files_are_refused(app, cfg, browser, owner):
    browser.login("owner@example.com")
    assert browser.get("/branding/logo.png").status_code == 404
    jpeg = io.BytesIO()
    Image.new("RGB", (900, 300), "navy").save(jpeg, "JPEG")
    browser.post("/admin/settings/logo", {"logo": (io.BytesIO(jpeg.getvalue()), "logo.jpg")},
                 form_page="/admin/settings", content_type="multipart/form-data")
    served = Browser(app).get("/branding/logo.png")
    assert served.status_code == 200 and served.get_data().startswith(b"\x89PNG"), "always stored and served as PNG"
    with Image.open(io.BytesIO(served.get_data())) as image:
        assert max(image.size) <= 512
    assert 'class="brand-logo"' in browser.get("/admin/files/").get_data(as_text=True)

    for name, data in (("logo.svg", b"<svg onload='alert(1)' xmlns='http://www.w3.org/2000/svg'/>"),
                       ("logo.png", b"<html><script>alert(1)</script>"), ("logo.gif", b"GIF89a" + b"\0" * 20),
                       ("big.png", b"\x89PNG" + b"\0" * (600 * 1024))):
        result = browser.post("/admin/settings/logo", {"logo": (io.BytesIO(data), name)}, form_page="/admin/settings",
                              content_type="multipart/form-data", follow_redirects=True).get_data(as_text=True)
        assert "must be a PNG, JPEG or WebP" in result or "at most 512 KB" in result, name
    assert Browser(app).get("/branding/logo.png").get_data() == served.get_data(), "a refused file leaves the logo alone"
    browser.post("/admin/settings/logo", {"remove": "1"}, form_page="/admin/settings")
    assert browser.get("/branding/logo.png").status_code == 404


# --- Sharing and sign-in policy ----------------------------------------------------------------------

def test_turning_public_links_off_blocks_them_everywhere(app, cfg, browser, published, content):
    _sid, slug, _ = make_share(app, cfg, published, mode="public")
    visitor = Browser(app)
    html = open_link(visitor, slug).get_data(as_text=True)
    frame = re.search(r'src="https://content\.test(/c/[^"]+)"', html).group(1)
    assert content.get(frame, base_url=CONTENT).status_code == 200

    browser.post("/admin/settings/sharing", {}, form_page="/admin/settings")  # allow_public unchecked
    assert open_link(visitor, slug).status_code == 404
    assert content.get(frame, base_url=CONTENT).status_code == 404, "the content origin honours the setting too"
    form = browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert "Public links are not allowed here." in form
    refused = browser.post(f"/admin/files/{published}/shares/new", {"label": "x", "mode": "public", "confirm_public": "1",
                                                                  "viewing_mode": "preview", "expiry": "30", "version_policy": "fixed"})
    assert "Public links are turned off" in refused.get_data(as_text=True)
    api = Api(app, make_token(app))
    assert api.post(f"/files/{published}/shares", json={"label": "x", "mode": "public", "confirm_public": True}).status_code == 422

    browser.post("/admin/settings/sharing", {"allow_public": "1"}, form_page="/admin/settings")
    assert open_link(visitor, slug).status_code == 200


def test_requiring_two_factor(app, cfg, browser, owner, make_user):
    make_user("pub@example.com")
    browser.login("owner@example.com")
    refused = browser.post("/admin/settings/sharing", {"allow_public": "1", "require_totp": "1"},
                           form_page="/admin/settings", follow_redirects=True)
    assert "Set up two-factor sign-in on your own account first" in refused.get_data(as_text=True)
    enable_totp(app, cfg, browser, "owner@example.com")
    browser.post("/admin/settings/sharing", {"allow_public": "1", "require_totp": "1"}, form_page="/admin/settings")

    pub_api = Api(app, make_token(app, "pub@example.com"))
    assert pub_api.get("/files").status_code == 403 and pub_api.get("/files").get_json()["error"]["code"] == "two_factor_required"

    pub = Browser(app)
    assert pub.login("pub@example.com").status_code == 302
    blocked = pub.get("/admin/files/")
    assert blocked.status_code == 302 and blocked.headers["Location"].endswith("/admin/profile#two-factor")
    assert pub.post("/admin/files/paste", {"name": "x", "html": "<p>x</p>"}, form_page="/admin/profile").status_code == 403
    assert "requires two-factor verification" in pub.get("/admin/profile").get_data(as_text=True)
    enable_totp(app, cfg, pub, "pub@example.com")
    assert pub.get("/admin/files/").status_code == 200 and pub_api.get("/files").status_code == 200


def test_test_email_and_system_check(app, cfg, browser, owner, outbox):
    browser.login("owner@example.com")
    page = browser.get("/admin/settings").get_data(as_text=True)
    assert "Database integrity: ok" in page and "smtp.test:465" in page and "Set (hidden)" not in page
    sent = browser.post("/admin/settings/test-email", form_page="/admin/settings", follow_redirects=True).get_data(as_text=True)
    assert "accepted a test message for owner@example.com" in sent and outbox[-1][0] == "owner@example.com"

    def broken(to, subject, body):
        raise OSError("connection refused by 10.0.0.5 for secret-user")

    app.extensions["mail_sender"] = broken
    failed = browser.post("/admin/settings/test-email", form_page="/admin/settings", follow_redirects=True).get_data(as_text=True)
    assert "could not be sent: OSError" in failed and "secret-user" not in failed, "server replies are not echoed"


# --- Languages -------------------------------------------------------------------------------------------

def test_edit_text_add_language_and_fallback(app, cfg, browser, owner):
    browser.login("owner@example.com")
    browser.post("/admin/languages/en", {"v:login.title": "Welcome back", "v:login.submit": "Sign in"},
                 form_page="/admin/languages/en")
    assert "Welcome back" in Browser(app).get("/login").get_data(as_text=True)
    assert json.loads((cfg.data_dir / "locales" / "en.json").read_text()) == {"login.title": "Welcome back"}, \
        "only real changes are stored"

    browser.post("/admin/languages", {"code": "sv", "name": "Svenska"}, form_page="/admin/languages")
    browser.post("/admin/languages/sv", {"v:login.title": "Logga in", "v:overview.welcome": "Välkommen, {name}"},
                 form_page="/admin/languages/sv")
    swedish = Browser(app)
    swedish.post("/prefs/language", {"locale": "sv"}, form_page="/login")
    page = swedish.get("/login").get_data(as_text=True)
    assert "Logga in" in page and 'lang="sv"' in page and "Email" in page, "untranslated texts fall back to English"
    listing = browser.get("/admin/languages").get_data(as_text=True)
    assert "Svenska" in listing and "added here" in listing and "incomplete" in listing

    # Clearing a text returns to the built-in wording; removing the language returns people to English.
    browser.post("/admin/languages/en", {"v:login.title": ""}, form_page="/admin/languages/en")
    assert "Welcome back" not in Browser(app).get("/login").get_data(as_text=True)
    browser.post("/admin/languages/sv/delete", form_page="/admin/languages/sv")
    assert "Logga in" not in swedish.get("/login").get_data(as_text=True)
    assert browser.get("/admin/languages/sv").status_code == 404


def test_translations_cannot_inject_markup_placeholders_or_paths(app, cfg, browser, owner):
    browser.login("owner@example.com")
    browser.post("/admin/languages/en", {"v:login.title": "<script>alert(1)</script><img src=x onerror=alert(2)>"},
                 form_page="/admin/languages/en")
    page = Browser(app).get("/login").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page

    rejected = browser.post("/admin/languages/en", {"v:overview.welcome": "Hi {name} {password} {0.__class__}",
                                                    "v:not.a.real.key": "x", "v:login.submit": "ok\x00"},
                            form_page="/admin/languages/en", follow_redirects=True).get_data(as_text=True)
    assert "Not saved" in rejected
    stored = json.loads((cfg.data_dir / "locales" / "en.json").read_text())
    assert set(stored) == {"login.title"}, "nothing with unknown placeholders, unknown keys or control characters is stored"

    for code in ("../../etc/passwd", "..", "en/../x", "EN", "a" * 30):
        assert browser.post("/admin/languages", {"code": code, "name": "Evil"}, form_page="/admin/languages").status_code == 302
    assert sorted(p.name for p in (cfg.data_dir / "locales").iterdir()) == ["en.json"]
    assert browser.get("/admin/languages/..%2f..%2fetc").status_code == 404


def test_import_export_round_trip(app, cfg, browser, owner):
    browser.login("owner@example.com")
    exported = browser.get("/admin/languages/fi/export")
    assert "attachment" in exported.headers["Content-Disposition"]
    data = json.loads(exported.get_data(as_text=True))
    assert data["login.title"] == "Kirjaudu sisään"
    data["login.title"] = "Tervetuloa"
    data["overview.welcome"] = "Hei {name} {secret}"
    data["made.up"] = "x"
    result = browser.post("/admin/languages/fi/import", {"file": (io.BytesIO(json.dumps(data).encode()), "fi.json")},
                          form_page="/admin/languages/fi", content_type="multipart/form-data", follow_redirects=True)
    assert "Phrases changed: 1. Rejected: 2." in result.get_data(as_text=True)
    assert json.loads((cfg.data_dir / "locales" / "fi.json").read_text()) == {"login.title": "Tervetuloa"}
    for bad in (b"not json", b"[1, 2]", json.dumps({"login.title": {"nested": 1}}).encode()):
        refused = browser.post("/admin/languages/fi/import", {"file": (io.BytesIO(bad), "x.json")},
                               form_page="/admin/languages/fi", content_type="multipart/form-data", follow_redirects=True)
        assert "Choose a JSON file" in refused.get_data(as_text=True)
    browser.post("/admin/languages/fi/delete", form_page="/admin/languages/fi")
    assert "Kirjaudu sisään" in browser.get("/admin/languages/fi?q=login.title").get_data(as_text=True), "built-in language keeps its texts"


def test_translation_braces_cannot_reach_attributes_or_break_pages(app, cfg, browser, owner):
    browser.login("owner@example.com")
    for value in ("{name.__class__}", "{name!r}", "{name:>99999}", "{0}", "{", "}{name}{", "{{name}}", "{name[0]}"):
        result = browser.post("/admin/languages/en", {"v:overview.welcome": "Hi " + value}, form_page="/admin/languages/en",
                              follow_redirects=True).get_data(as_text=True)
        assert "Not saved" in result, value
    assert not (cfg.data_dir / "locales" / "en.json").exists() or \
        "overview.welcome" not in json.loads((cfg.data_dir / "locales" / "en.json").read_text())

    # Even a file edited by hand on the server cannot make a page fail or evaluate anything.
    (cfg.data_dir / "locales").mkdir(parents=True, exist_ok=True)
    (cfg.data_dir / "locales" / "en.json").write_text(json.dumps(
        {"overview.welcome": "Hi {name} {name.__class__} {name:>30} {missing}", "login.title": "Sign in {x.y}"}))
    assert Browser(app).get("/login").status_code == 200
    page = browser.get("/admin/").get_data(as_text=True)
    assert "Hi Olivia Owner {name.__class__} {name:&gt;30} {missing}" in page
