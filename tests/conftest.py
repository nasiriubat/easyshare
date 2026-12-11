import re
import secrets

import pytest
from cryptography.fernet import Fernet

from easyshare import clock, create_app, migrate
from easyshare.config import Config
from easyshare.db import db
from easyshare.services import users

APP = "https://app.test"
PASSWORD = "correct horse battery"


@pytest.fixture()
def cfg(tmp_path):
    return Config(
        app_url=APP,
        content_url="https://content.test",
        data_dir=tmp_path / "data",
        secret_key=secrets.token_urlsafe(48).encode(),
        encryption_key=Fernet.generate_key().decode(),
        credential_pepper=secrets.token_urlsafe(48).encode(),
    )


@pytest.fixture()
def app(cfg):
    migrate.upgrade(cfg.db_path)
    application = create_app(cfg)
    application.config["TESTING"] = True
    yield application
    clock.set_clock(None)
    db.remove()
    application.extensions["engine"].dispose()


@pytest.fixture()
def owner(app):
    with app.app_context():
        user = users.create_owner("owner@example.com", "Olivia Owner", PASSWORD)
        db.commit()
        return user


class Browser:
    """Test client that behaves like a browser: keeps cookies and submits CSRF tokens."""

    def __init__(self, app):
        self.client = app.test_client()

    def get(self, path, **kw):
        return self.client.get(path, base_url=APP, **kw)

    def token(self, path="/login"):
        html = self.get(path).get_data(as_text=True)
        match = re.search(r'name="csrf_token" value="([0-9a-f]+)"', html)
        assert match, f"no CSRF token on {path}"
        return match.group(1)

    def post(self, path, data=None, form_page=None, csrf=True, **kw):
        data = dict(data or {})
        if csrf:
            data["csrf_token"] = self.token(form_page or path)
        kw.setdefault("headers", {"Origin": APP})  # browsers send Origin on form posts
        return self.client.post(path, data=data, base_url=APP, **kw)

    def login(self, email, password=PASSWORD):
        return self.post("/login", {"email": email, "password": password})


@pytest.fixture()
def browser(app):
    return Browser(app)


@pytest.fixture()
def make_user(app, owner):
    """Create an active account with a known password and return it."""

    def _make(email, role="publisher", name=None):
        with app.app_context():
            actor = db.merge(owner)
            user, token = users.create_user(actor, email, name or email.split("@")[0], role)
            if token is not None:   # a guest has no password
                users.consume_account_token(token, PASSWORD)
            db.commit()
            return user

    return _make
