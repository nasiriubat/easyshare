"""Findings of the security review: public links cannot be widened unconfirmed, email codes
cannot be guessed at length, and the webhook connects only to the address it checked."""
import io
import socket
import ssl
from datetime import timedelta

import pytest
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import Session, Share, User
from easyshare.security import hash_token
from easyshare.services import ValidationError, shares, webhooks

from .test_shares import cfg, make_share, published  # noqa: F401


# --- Widening a public link needs the same confirmation as making it ---------------------------

def edit(app, sid, **changes):
    with app.app_context():
        share = db.get(Share, sid)
        owner = db.scalar(select(User).where(User.email_norm == "owner@example.com"))
        shares.edit(owner, share, shares.ShareUpdate(**changes))
        db.commit()
        return share.viewing_mode, share.max_opens


@pytest.mark.parametrize("changes", [
    {"viewing_mode": "preview_download"},
    {"viewing_mode": "download"},
    {"max_opens": 50},
    {"clear_max_opens": True},
])
def test_letting_more_through_a_public_link_needs_confirmation(app, cfg, published, changes):
    sid, _slug, _ = make_share(app, cfg, published, mode="public", viewing_mode="preview", max_opens=10)
    with pytest.raises(ValidationError) as refused:
        edit(app, sid, **changes)
    assert refused.value.key == "shares.error.public_confirm"
    assert edit(app, sid, viewing_mode="preview", max_opens=10) == ("preview", 10), "nothing was changed"
    edit(app, sid, confirm_public=True, **changes)


def test_narrowing_a_public_link_or_widening_a_protected_one_needs_no_confirmation(app, cfg, published):
    sid, _slug, _ = make_share(app, cfg, published, mode="public", viewing_mode="preview_download", max_opens=10)
    assert edit(app, sid, viewing_mode="preview", max_opens=5) == ("preview", 5)
    protected, _slug, _ = make_share(app, cfg, published, viewing_mode="preview", max_opens=10)
    assert edit(app, protected, viewing_mode="download", clear_max_opens=True) == ("download", None)


def test_a_public_link_without_an_open_limit_can_get_one(app, cfg, published):
    sid, _slug, _ = make_share(app, cfg, published, mode="public", viewing_mode="preview")
    assert edit(app, sid, max_opens=10) == ("preview", 10)


# --- Email codes cannot be guessed at length --------------------------------------------------------

def preauth(share):
    token = shares.start_viewer_session(share, "preauth", "email")
    return db.scalar(select(Session).where(Session.token_hash == hash_token(token)))


def ask(cfg, share, number):
    """A fresh browser asks for a code; returns (session, code or None if none was sent)."""
    session, sent = preauth(share), []
    shares.request_otp(cfg, share, session, "anna@example.com", lambda _to, code: sent.append(code), client=f"c{number}")
    return session, (sent[0] if sent else None)


def test_wrong_codes_from_any_browser_lock_code_sign_in_for_an_hour(app, cfg, published):
    sid, _slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com")
    with app.app_context():
        share = db.get(Share, sid)
        waiting, right = ask(cfg, share, 0)
        for number in range(1, 3):   # two browsers, five wrong codes each (each code allows five tries)
            session, code = ask(cfg, share, number)
            wrong = f"{(int(code) + 1) % 10 ** 6:06d}"
            for _ in range(shares.OTP_MAX_ATTEMPTS):
                assert shares.verify_otp(cfg, share, session, wrong) is None
        db.commit()
        assert shares.otp_locked(cfg, share.recipients[0].id)
        assert shares.verify_otp(cfg, share, waiting, right) is None, "even the right code is refused while locked"
        assert ask(cfg, share, 9)[1] is None, "no codes are sent while locked"

        later = clock.now() + timedelta(seconds=2 * shares.OTP_LOCK_S + 1)
        clock.set_clock(lambda: later)
        session, code = ask(cfg, share, 10)
        assert shares.verify_otp(cfg, share, session, code) is not None, "the lock ends"


def test_a_few_typos_do_not_lock_anyone_out(app, cfg, published):
    sid, _slug, _ = make_share(app, cfg, published, mode="email", recipients="anna@example.com")
    with app.app_context():
        share = db.get(Share, sid)
        session, code = ask(cfg, share, 0)
        for _ in range(3):
            shares.verify_otp(cfg, share, session, "000000" if code != "000000" else "111111")
        assert shares.verify_otp(cfg, share, session, code) is not None


# --- The webhook connects to the address it checked ----------------------------------------------------

class FakeSocket:
    def __init__(self):
        self.sent = b""

    def sendall(self, data):
        self.sent += data

    def makefile(self, mode):
        return io.BytesIO(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")

    def close(self):
        pass


def test_webhook_connects_to_the_checked_address_not_a_second_lookup(monkeypatch):
    """A rebinding DNS server answers a public address for the check and a private one
    after. Only one lookup happens, and the connection goes to the checked address while
    TLS still verifies the certificate for the host name and the Host header carries it."""
    answers = iter(["93.184.215.14", "127.0.0.1", "127.0.0.1"])
    lookups, connected, wrapped = [], [], []

    def resolver(host, port, *args, **kwargs):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]

    def connect(address, timeout=None, *args):
        connected.append(address)
        return object()

    real_context = ssl.create_default_context

    class Context:
        def __init__(self):
            self.real = real_context()

        def wrap_socket(self, sock, server_hostname=None):
            wrapped.append((self.real, server_hostname))
            return fake

    fake = FakeSocket()
    monkeypatch.setattr(webhooks.socket, "getaddrinfo", resolver)
    monkeypatch.setattr(webhooks.socket, "create_connection", connect)
    monkeypatch.setattr(webhooks.ssl, "create_default_context", Context)

    assert webhooks.post("https://hooks.example.org/in?x=1", "secret", {"event": "share.opened"}) is None
    assert lookups == ["hooks.example.org"], "looked up once"
    assert connected == [("93.184.215.14", 443)], "connected to the address that was checked"
    context, server_name = wrapped[0]
    assert server_name == "hooks.example.org" and context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    request = fake.sent.decode("latin-1")
    assert request.startswith("POST /in?x=1 HTTP/1.1\r\n") and "\r\nHost: hooks.example.org\r\n" in request
    assert "X-EasyShare-Signature: sha256=" in request


def test_webhook_refuses_a_name_that_resolves_to_a_private_address(monkeypatch):
    connected = []
    monkeypatch.setattr(webhooks.socket, "getaddrinfo",
                        lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))])
    monkeypatch.setattr(webhooks.socket, "create_connection", lambda *a, **k: connected.append(a))
    assert webhooks.post("https://hooks.example.org/in", "secret", {"event": "x"}) is not None
    assert connected == []


def test_webhook_reports_the_receivers_error_status(monkeypatch):
    class Refusing(FakeSocket):
        def makefile(self, mode):
            return io.BytesIO(b"HTTP/1.1 500 Oops\r\nContent-Length: 0\r\n\r\n")

    monkeypatch.setattr(webhooks.socket, "getaddrinfo",
                        lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))])
    monkeypatch.setattr(webhooks.socket, "create_connection", lambda *a, **k: object())
    monkeypatch.setattr(webhooks.ssl, "create_default_context",
                        lambda: type("C", (), {"wrap_socket": lambda self, sock, server_hostname=None: Refusing()})())
    assert webhooks.post("https://hooks.example.org/in", "secret", {"event": "x"}) == "the receiver answered 500"
