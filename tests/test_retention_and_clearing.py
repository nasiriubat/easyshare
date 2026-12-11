"""Clearing activity by hand, how long activity and the error log are kept, and what an error
entry says about where it happened and for whom."""
from datetime import timedelta

from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import ActivityEvent, ErrorLog, User
from easyshare.services import audit, errors, maintenance, settings

from .conftest import Browser
from .test_files import PAGE, artifact_id, upload


def _event(app, kind, days_ago, actor_id=None):
    with app.app_context():
        event = audit.record(kind, actor_user_id=actor_id)
        db.flush()
        event.occurred_at = clock.now() - timedelta(days=days_ago)
        db.commit()


def _types(app):
    with app.app_context():
        return sorted(e.event_type for e in db.scalars(select(ActivityEvent)))


def test_owner_clears_activity_older_than_a_period_and_the_clear_is_recorded(app, browser, owner):
    for kind, days in (("share.opened", 5), ("share.opened", 45), ("auth.login", 120)):
        _event(app, kind, days)
    browser.login("owner@example.com")
    page = browser.get("/admin/activity").get_data(as_text=True)
    assert 'id="clear-activity"' in page and "Activity is kept for 365 days." in page

    done = browser.post("/admin/activity/clear", {"scope": "90"}, form_page="/admin/activity", follow_redirects=True)
    assert "Entries removed: 1." in done.get_data(as_text=True)
    kinds = _types(app)
    assert "auth.login" in kinds and kinds.count("share.opened") == 2 and "activity.cleared" in kinds

    browser.post("/admin/activity/clear", {"scope": "30"}, form_page="/admin/activity")
    assert _types(app).count("share.opened") == 1

    browser.post("/admin/activity/clear", {"scope": "all"}, form_page="/admin/activity")
    with app.app_context():
        left = list(db.scalars(select(ActivityEvent)))
        assert {e.event_type for e in left} == {"activity.cleared"}, "every clear leaves its own record"
        assert len(left) == 3 and all(e.actor_user_id == owner.id for e in left)
        assert {"scope": "all"}.items() <= __import__("json").loads(
            max(left, key=lambda e: e.occurred_at).metadata_json).items()


def test_only_the_owner_may_clear_and_scope_is_checked(app, browser, owner, make_user):
    make_user("admin@example.com", role="admin")
    admin = Browser(app)
    admin.login("admin@example.com")
    assert 'id="clear-activity"' not in admin.get("/admin/activity").get_data(as_text=True)
    assert admin.post("/admin/activity/clear", {"scope": "all"}, form_page="/admin/activity").status_code == 403
    browser.login("owner@example.com")
    before = len(_types(app))
    refused = browser.post("/admin/activity/clear", {"scope": "everything!"}, form_page="/admin/activity",
                           follow_redirects=True)
    assert "Choose what to remove." in refused.get_data(as_text=True) and len(_types(app)) == before


def test_retention_setting_drives_the_nightly_cleanup(app, cfg, browser, owner):
    _event(app, "share.opened", 40)
    _event(app, "share.opened", 400)
    _event(app, "activity.cleared", 900, owner.id)
    with app.app_context():
        for summary, days in (("old", 100), ("new", 10)):
            row = ErrorLog(source="app", summary=summary)
            db.add(row)
            db.flush()
            row.occurred_at = clock.now() - timedelta(days=days)
        db.commit()
        assert settings.get("activity_retention") == "365" and settings.get("error_retention") == "90"
        counts = maintenance.cleanup(cfg)
        assert counts["old activity"] == 1 and counts["old error log entries"] == 1
        assert [e.summary for e in db.scalars(select(ErrorLog))] == ["new"]
    assert _types(app).count("share.opened") == 1 and "activity.cleared" in _types(app), "the record of a clear stays"

    browser.login("owner@example.com")
    browser.post("/admin/settings/retention", {"activity_retention": "30", "error_retention": "forever"},
                 form_page="/admin/settings")
    with app.app_context():
        assert settings.get("activity_retention") == "30" and settings.get("error_retention") == "forever"
        counts = maintenance.cleanup(cfg)
        assert counts["old activity"] == 1 and counts["old error log entries"] == 0
    page = browser.get("/admin/errors").get_data(as_text=True)
    assert "Entries are kept until you clear them." in page

    browser.post("/admin/settings/retention", {"activity_retention": "forever", "error_retention": "90"},
                 form_page="/admin/settings")
    _event(app, "share.opened", 3000)
    with app.app_context():
        assert maintenance.cleanup(cfg)["old activity"] == 0, "keep forever keeps everything"

    bad = browser.post("/admin/settings/retention", {"activity_retention": "3", "error_retention": "90"},
                       form_page="/admin/settings", follow_redirects=True)
    assert "Choose one of the listed periods." in bad.get_data(as_text=True)
    with app.app_context():
        assert settings.get("activity_retention") == "forever"


def test_error_entry_names_who_where_and_which_file(app, cfg, browser, owner, make_user):
    @app.route("/admin/files/<artifact_id>/explode")
    def explode(artifact_id):
        raise RuntimeError("could not render")

    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "report.html", PAGE))
    app.config["PROPAGATE_EXCEPTIONS"] = False
    app.config["TESTING"] = False

    assert browser.get(f"/admin/files/{aid}/explode").status_code == 500
    with app.app_context():
        row = db.scalar(select(ErrorLog).where(ErrorLog.summary.like("RuntimeError%")))
        assert row.user_id == owner.id and row.artifact_id == aid and row.method == "GET"
        name = db.get(User, owner.id).name
    page = browser.get("/admin/errors").get_data(as_text=True)
    assert name in page and f'href="/admin/files/{aid}"' in page and "report" in page
    assert "Entries are kept for 90 days." in page

    menu = page.split('id="sidebar"')[1].split("</nav>")[0]
    assert 'class="nav-item active" href="/admin/errors"' in menu and "nav-count" in menu

    with app.app_context():
        errors.record("mail", "no request around")
        db.commit()
        quiet = db.scalar(select(ErrorLog).where(ErrorLog.source == "mail"))
        assert quiet.user_id is None and quiet.share_id is None


def test_email_html_part_says_the_same_and_escapes_everything():
    from easyshare.services.mail import render_html

    body = ('Anna shared "<b>Plan</b>" with you.\n\nOpen it here:\nhttps://share.example.org/s/abc?x=1&y=2\n\n'
            'Your code:\n\n483920\n\nMore at https://example.org/a"onmouseover="x\n\nAcme Share')
    page = render_html(body, "Acme Share")
    assert "<b>Plan</b>" not in page and "&lt;b&gt;Plan&lt;/b&gt;" in page
    assert 'href="https://share.example.org/s/abc?x=1&amp;y=2"' in page and ">Open it here</a>" in page
    assert "Open it here:" not in page, "the label became the button"
    assert "483920" in page and 'onmouseover="x' not in page
    assert page.count("Acme Share") == 2, "the name once on top and once below, not again as a paragraph"
