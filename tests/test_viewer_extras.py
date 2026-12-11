import re

import pytest
from sqlalchemy import select

from easyshare.db import db
from easyshare.models import ActivityEvent, Recipient, Share

from .conftest import APP, Browser
from .test_shares import (cfg, code_from, content, enter_code, enter_pin, make_share, open_link, outbox, published,  # noqa: F401
                          request_code)


def watermark_of(html):
    match = re.search(r'data-watermark="([^"]*)"', html)
    return match.group(1) if match else None


# --- Watermark, focus, fullscreen ------------------------------------------------------------

def test_watermark_names_the_viewer_honestly(app, cfg, published, outbox):
    _a, anon_slug, _ = make_share(app, cfg, published, mode="public", watermark=True, label="Public")
    _b, pin_slug, pins = make_share(app, cfg, published, pin_strategy="individual", recipients="Anna Smith", watermark=True, label="PIN")
    _c, mail_slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com", watermark=True, label="Mail")
    _d, plain_slug, plain = make_share(app, cfg, published, label="No watermark")

    anonymous = watermark_of(open_link(Browser(app), anon_slug).get_data(as_text=True))
    assert re.fullmatch(r"Anonymous [0-9a-f]{8} · \d{4}-\d{2}-\d{2}", anonymous)

    named = Browser(app)
    enter_pin(named, pin_slug, dict(pins.recipient_pins)["Anna Smith"])
    assert watermark_of(open_link(named, pin_slug).get_data(as_text=True)).startswith("Anna Smith (not verified) · ")

    verified = Browser(app)
    request_code(verified, mail_slug, "anna@example.com")
    enter_code(verified, mail_slug, code_from(outbox))
    mark = watermark_of(open_link(verified, mail_slug).get_data(as_text=True))
    assert mark.startswith("anna@example.com · ") and "not verified" not in mark

    none = Browser(app)
    enter_pin(none, plain_slug, plain.shared_pin)
    assert watermark_of(open_link(none, plain_slug).get_data(as_text=True)) is None


def test_watermark_text_is_escaped_and_frame_cannot_go_fullscreen(app, cfg, published):
    _sid, slug, pins = make_share(app, cfg, published, pin_strategy="individual", watermark=True,
                                  recipients='"><script>alert(1)</script>')
    visitor = Browser(app)
    enter_pin(visitor, slug, pins.recipient_pins[0][1])
    html = open_link(visitor, slug).get_data(as_text=True)
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    frame = re.search(r"<iframe[^>]*>", html).group(0)
    assert 'sandbox="allow-scripts"' in frame and "allowfullscreen" not in frame and "allow=" not in frame
    assert "data-viewer-fullscreen" in html and "data-viewer-focus" in html and "data-viewer-stage" in html


def test_download_only_link_has_no_viewer_controls(app, cfg, published):
    _sid, slug, reveal = make_share(app, cfg, published, viewing_mode="download", watermark=True)
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    html = open_link(visitor, slug).get_data(as_text=True)
    assert "data-watermark" not in html and "data-viewer-focus" not in html


# --- Invitations --------------------------------------------------------------------------------

def test_invitations_carry_the_link_and_nothing_else(app, cfg, browser, published, outbox, make_user):
    make_user("bob@example.com")
    sid, slug, pins = make_share(app, cfg, published, mode="email_pin", pin_strategy="individual", label="Board pack for Acme",
                                 recipients="anna@example.com\nben@example.com", show_identity=False)
    result = browser.post(f"/admin/shares/{sid}/invite", form_page=f"/admin/shares/{sid}", follow_redirects=True)
    assert "Invitations queued: 2." in result.get_data(as_text=True)
    assert sorted(m[0] for m in outbox) == ["anna@example.com", "ben@example.com"]
    for _to, subject, body in outbox:
        text = subject + body
        assert f"https://app.test/s/{slug}" in body and "sign-in code" in body and "PIN" in body
        for secret in [p for _l, p in pins.recipient_pins] + ["Q3 board", "board pack", "Board pack for Acme", ".html"]:
            assert secret not in text, secret
    page = browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    assert page.count(">Sent<") == 2 and "Resend" in page

    again = browser.post(f"/admin/shares/{sid}/invite", form_page=f"/admin/shares/{sid}", follow_redirects=True)
    assert "Nobody to invite right now" in again.get_data(as_text=True) and len(outbox) == 2, "no mail flood inside 10 minutes"

    # An invitation does not grant anything by itself: revoked people get nothing.
    with app.app_context():
        ben = db.scalar(select(Recipient).where(Recipient.email_norm == "ben@example.com"))
        ben.invited_at = None
        ben_id = ben.id
        db.commit()
    browser.post(f"/admin/shares/{sid}/recipients/{ben_id}/revoke", form_page=f"/admin/shares/{sid}")
    browser.post(f"/admin/shares/{sid}/invite", {"recipient_id": ben_id}, form_page=f"/admin/shares/{sid}")
    assert len(outbox) == 2

    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.post(f"/admin/shares/{sid}/invite", form_page="/admin/shares").status_code == 404
    with app.app_context():
        assert db.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "share.invited")) is not None


def test_failed_delivery_is_shown_and_can_be_retried(app, cfg, browser, published):
    def broken(to, subject, body):
        raise OSError("mail server down")

    app.extensions["mail_sender"] = broken
    sid, _slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com")
    browser.post(f"/admin/shares/{sid}/invite", form_page=f"/admin/shares/{sid}")
    assert ">Failed<" in browser.get(f"/admin/shares/{sid}").get_data(as_text=True)
    sent = []
    app.extensions["mail_sender"] = lambda to, subject, body: sent.append(to)
    browser.post(f"/admin/shares/{sid}/invite", form_page=f"/admin/shares/{sid}")
    assert sent == ["anna@example.com"], "a failed invitation can be retried at once"


def test_invitations_only_for_email_links(app, cfg, browser, published, outbox):
    sid, _slug, _ = make_share(app, cfg, published, pin_strategy="individual", recipients="anna@example.com")
    result = browser.post(f"/admin/shares/{sid}/invite", form_page=f"/admin/shares/{sid}", follow_redirects=True)
    assert "Invitations need email" in result.get_data(as_text=True) and outbox == []


def test_invitations_over_api(app, cfg, published, outbox):
    from .test_api import Api, make_token

    api = Api(app, make_token(app))
    sid, _slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com")
    queued = api.post(f"/shares/{sid}/invitations")
    assert queued.status_code == 202 and queued.get_json() == {"queued": 1} and len(outbox) == 1
    recipient = api.get(f"/shares/{sid}/recipients").get_json()["items"][0]
    assert recipient["invitation"] == "sent" and recipient["invited_at"] and recipient["first_opened_at"] is None
    pin_share, _s, _ = make_share(app, cfg, published)
    assert api.post(f"/shares/{pin_share}/invitations").status_code == 422


# --- First-open notification ------------------------------------------------------------------------

def test_first_open_notifies_the_creator_once_per_person(app, cfg, browser, published, outbox):
    sid, slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com\nben@example.com",
                              notify_first=True, label="Client review")

    from datetime import timedelta

    from easyshare import clock

    start, minutes = clock.now(), [0]

    def sign_in(email):
        minutes[0] += 2  # step past the 60 second resend cooldown
        clock.set_clock(lambda m=minutes[0]: start + timedelta(minutes=m))
        visitor = Browser(app)
        request_code(visitor, slug, email)
        enter_code(visitor, slug, code_from(outbox))
        return visitor

    anna = sign_in("anna@example.com")
    before = len(outbox)
    open_link(anna, slug)
    notices = [m for m in outbox[before:] if m[0] == "owner@example.com"]
    assert len(notices) == 1 and "Client review" in notices[0][1]
    assert "anna@example.com (email verified)" in notices[0][2] and "Q3 board" not in notices[0][2]
    open_link(anna, slug)
    open_link(sign_in("anna@example.com"), slug)
    assert len([m for m in outbox if m[0] == "owner@example.com"]) == 1, "only the first open of each person"
    open_link(sign_in("ben@example.com"), slug)
    assert len([m for m in outbox if m[0] == "owner@example.com"]) == 2
    with app.app_context():
        assert all(r.first_opened_at for r in db.get(Share, sid).recipients)


def test_no_notification_unless_asked(app, cfg, published, outbox):
    _sid, slug, reveal = make_share(app, cfg, published)
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    open_link(visitor, slug)
    assert outbox == []
    sid, slug, reveal = make_share(app, cfg, published, notify_first=True, label="Shared PIN link")
    for _ in range(2):
        visitor = Browser(app)
        enter_pin(visitor, slug, reveal.shared_pin)
        open_link(visitor, slug)
    assert len(outbox) == 1 and "anonymous" in outbox[0][2], "shared PIN viewers are one anonymous group: one notice per link"


def test_invitation_volume_is_capped(app, cfg, browser, published, outbox, monkeypatch):
    from easyshare.services import ratelimit

    real = ratelimit.blocked
    monkeypatch.setattr(ratelimit, "blocked",
                        lambda pepper, key, limit, window: real(pepper, key, 3 if key.startswith("invite-user:") else limit, window))
    people = "\n".join(f"person{i}@example.com" for i in range(3))
    first, _s, _ = make_share(app, cfg, published, mode="email", recipients=people, label="One")
    second, _s, _ = make_share(app, cfg, published, mode="email", recipients=people, label="Two")
    browser.post(f"/admin/shares/{first}/invite", form_page=f"/admin/shares/{first}")
    assert len(outbox) == 3
    browser.post(f"/admin/shares/{second}/invite", form_page=f"/admin/shares/{second}")
    assert len(outbox) == 3, "the hourly cap per person stops a second batch"
