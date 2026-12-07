import secrets

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from cryptography.fernet import Fernet

from easyshare.config import ConfigError, load_config
from easyshare.db import Base


def env(**overrides):
    values = {
        "EASYSHARE_APP_URL": "https://app.example.org",
        "EASYSHARE_CONTENT_URL": "https://content.example.net",
        "EASYSHARE_DATA_DIR": "/tmp/easyshare-test",
        "EASYSHARE_SECRET_KEY": secrets.token_urlsafe(48),
        "EASYSHARE_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "EASYSHARE_CREDENTIAL_PEPPER": secrets.token_urlsafe(48),
    }
    values.update(overrides)
    return {k: v for k, v in values.items() if v is not None}


def test_valid_config_loads():
    cfg = load_config(env())
    assert cfg.app_origin == "https://app.example.org"
    assert cfg.content_host == "content.example.net"
    assert not cfg.mail_enabled


@pytest.mark.parametrize(
    "overrides",
    [
        {"EASYSHARE_SECRET_KEY": None},
        {"EASYSHARE_SECRET_KEY": "short"},
        {"EASYSHARE_ENCRYPTION_KEY": "not-a-key"},
        {"EASYSHARE_CONTENT_URL": "https://app.example.org"},
        {"EASYSHARE_CONTENT_URL": "https://app.example.org:8443"},
        {"EASYSHARE_APP_URL": "http://app.example.org"},
        {"EASYSHARE_APP_URL": "https://app.example.org/path"},
        {"EASYSHARE_APP_URL": "http://app.example.org", "EASYSHARE_DEV": "1"},
        {"EASYSHARE_DEV": "1"},
    ],
)
def test_unsafe_config_fails_closed(overrides):
    with pytest.raises(ConfigError):
        load_config(env(**overrides))


def test_dev_mode_allows_loopback_http_on_two_origins():
    cfg = load_config(env(EASYSHARE_APP_URL="http://localhost:8000",
                          EASYSHARE_CONTENT_URL="http://127.0.0.1:8001", EASYSHARE_DEV="1"))
    assert cfg.dev


def test_migrations_match_models(app):
    with app.extensions["engine"].connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_sqlite_pragmas(app):
    with app.extensions["engine"].connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"


def test_security_headers_and_no_external_assets(browser):
    response = browser.get("/login")
    assert response.status_code == 200
    csp = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert "frame-src https://content.test" in csp
    assert "unsafe-inline" not in csp
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "same-origin"
    assert "Strict-Transport-Security" in response.headers
    html = response.get_data(as_text=True)
    assert "//cdn" not in html and 'src="http' not in html and 'href="http' not in html


def test_unknown_host_rejected(app):
    assert app.test_client().get("/login", base_url="https://evil.test").status_code == 400


def test_finnish_and_fallback(app, browser):
    response = browser.client.get("/login", base_url="https://app.test", headers={"Accept-Language": "fi"})
    assert "Kirjaudu sisään" in response.get_data(as_text=True)
    translator = app.extensions["translator"]
    assert translator.translate("fi", "missing.key") == "missing.key"
    en = translator.catalogs["en"]
    assert set(en) == set(translator.catalogs["fi"])


def test_no_default_login(browser):
    response = browser.login("admin@example.com", "admin")
    assert response.status_code == 401
    assert browser.get("/admin/").status_code == 302


def test_env_example_matches_template_and_init_output(tmp_path, monkeypatch):
    from pathlib import Path

    from click.testing import CliRunner

    from easyshare import cli
    from easyshare.config import read_env_file

    root = Path(__file__).parent.parent
    template = (root / "easyshare" / "env.template").read_text()
    assert (root / ".env.example").read_text() == template, ".env.example must be the template"

    target = tmp_path / ".env"
    result = CliRunner().invoke(cli.main, ["init", "--env-file", str(target)])
    assert result.exit_code == 0, result.output
    written, example = read_env_file(target), read_env_file(root / ".env.example")
    assert list(written) == list(example), "same settings in the same order"
    differing = {key for key in example if written[key] != example[key]}
    assert differing == set(cli.KEY_NAMES), "init only fills in the secret keys"
    assert len({written[key] for key in cli.KEY_NAMES}) == 3
    assert (target.stat().st_mode & 0o077) == 0
    assert CliRunner().invoke(cli.main, ["init", "--env-file", str(target)]).exit_code != 0, "never overwrites"


def test_empty_process_variables_do_not_hide_file_values(tmp_path, monkeypatch):
    from easyshare.config import merged_env

    env_file = tmp_path / "keys.env"
    env_file.write_text("EASYSHARE_SECRET_KEY=from-file\nEASYSHARE_APP_URL=https://file.example\n")
    monkeypatch.setenv("EASYSHARE_ENV_FILE", str(env_file))
    monkeypatch.setenv("EASYSHARE_SECRET_KEY", "")
    monkeypatch.setenv("EASYSHARE_APP_URL", "https://process.example")
    merged = merged_env()
    assert merged["EASYSHARE_SECRET_KEY"] == "from-file" and merged["EASYSHARE_APP_URL"] == "https://process.example"


def test_owner_from_env(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from cryptography.fernet import Fernet

    from easyshare import cli, migrate
    from easyshare.db import db

    values = {
        "EASYSHARE_APP_URL": "https://app.example.org", "EASYSHARE_CONTENT_URL": "https://content.example.net",
        "EASYSHARE_DATA_DIR": str(tmp_path / "data"), "EASYSHARE_SECRET_KEY": secrets.token_urlsafe(48),
        "EASYSHARE_ENCRYPTION_KEY": Fernet.generate_key().decode(), "EASYSHARE_CREDENTIAL_PEPPER": secrets.token_urlsafe(48),
        "EASYSHARE_ENV_FILE": str(tmp_path / "none.env"), "EASYSHARE_ADMIN_EMAIL": "boss@example.org",
        "EASYSHARE_ADMIN_PASSWORD": "change-me-use-at-least-12-characters",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    migrate.upgrade(tmp_path / "data" / "easyshare.db")
    runner = CliRunner()
    try:
        refused = runner.invoke(cli.main, ["user", "ensure-owner"])
        assert refused.exit_code != 0 and "example value" in refused.output, "the placeholder password is never accepted"
        monkeypatch.setenv("EASYSHARE_ADMIN_PASSWORD", "short")
        assert runner.invoke(cli.main, ["user", "ensure-owner"]).exit_code != 0
        monkeypatch.setenv("EASYSHARE_ADMIN_PASSWORD", "a real long password")
        created = runner.invoke(cli.main, ["user", "ensure-owner"])
        assert created.exit_code == 0 and "boss@example.org created" in created.output
        monkeypatch.setenv("EASYSHARE_ADMIN_PASSWORD", "another password entirely")
        again = runner.invoke(cli.main, ["user", "ensure-owner"])
        assert again.exit_code == 0 and "already exists" in again.output
        assert "a real long password" not in created.output
    finally:
        db.remove()
