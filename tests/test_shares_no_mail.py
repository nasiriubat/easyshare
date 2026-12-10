"""Installs without SMTP: public and PIN links work, email modes fail closed."""
import dataclasses

import pytest
from sqlalchemy import select

from easyshare.db import db
from easyshare.models import Artifact, Share, User
from easyshare.services import ValidationError, artifacts, shares

from .conftest import Browser
from .test_files import artifact_id, upload


@pytest.fixture()
def published(app, browser, owner):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", b"<h1>NO-MAIL-SECRET</h1>"))
    with app.app_context():
        artifact = db.get(Artifact, aid)
        artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()
    return aid


def test_no_forgot_password_without_mail(app, owner):
    visitor = Browser(app)
    page = visitor.get("/login").get_data(as_text=True)
    assert "/login/forgot" not in page and "Ask a workspace administrator" in page
    assert visitor.get("/login/forgot").status_code == 404


def test_email_modes_unavailable_without_mail(app, cfg, browser, published):
    assert not cfg.mail_enabled
    page = browser.get(f"/admin/files/{published}/shares/new").get_data(as_text=True)
    assert "Needs email to be configured." in page
    for mode in ("email", "email_pin"):
        response = browser.post(f"/admin/files/{published}/shares/new",
                                {"label": "x", "mode": mode, "pin_strategy": "shared", "recipients": "a@example.com",
                                 "viewing_mode": "preview", "expiry": "30", "version_policy": "fixed"})
        assert "Email is not configured" in response.get_data(as_text=True)
    with app.app_context():
        assert db.scalar(select(Share)) is None, "no link is created and nothing is downgraded to a weaker mode"


def test_pin_and_public_work_without_mail(app, cfg, browser, published):
    with app.app_context():
        actor = db.scalar(select(User))
        artifact = db.get(Artifact, published)
        pin_share, reveal = shares.create(actor, cfg, shares.ShareInput(label="p", mode="pin", pin_strategy="shared"),
                                          artifact=artifact)
        public, _ = shares.create(actor, cfg, shares.ShareInput(label="q", mode="public", confirm_public=True),
                                  artifact=artifact)
        db.commit()
        pin_slug, public_slug = pin_share.slug, public.slug
    visitor = Browser(app)
    assert visitor.post(f"/s/{pin_slug}/pin", {"pin": reveal.shared_pin}, form_page=f"/s/{pin_slug}").status_code == 302
    assert visitor.get(f"/s/{public_slug}", follow_redirects=True).status_code == 200


def test_existing_email_link_fails_closed_when_mail_goes_away(app, cfg, browser, published):
    with_mail = dataclasses.replace(cfg, mail_enabled=True, mail_host="smtp.test", mail_from_address="a@example.org")
    with app.app_context():
        share, _ = shares.create(db.scalar(select(User)), with_mail,
                                 shares.ShareInput(label="e", mode="email", recipients="anna@example.com"),
                                 artifact=db.get(Artifact, published))
        db.commit()
        slug = share.slug
    visitor = Browser(app)
    gate = visitor.get(f"/s/{slug}").get_data(as_text=True)
    assert "not available right now" in gate and 'name="email"' not in gate
    response = visitor.post(f"/s/{slug}/email", {"email": "anna@example.com"}, form_page="/login")
    assert response.status_code == 503
    assert "NO-MAIL-SECRET" not in visitor.get(f"/s/{slug}", follow_redirects=True).get_data(as_text=True)
    with pytest.raises(ValidationError):
        with app.app_context():
            shares.create(db.scalar(select(User)), cfg, shares.ShareInput(label="e2", mode="email", recipients="b@example.com"),
                          artifact=db.get(Artifact, published))
