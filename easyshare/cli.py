"""Operator command line. Account bootstrap and recovery happen here, never over the web."""
from __future__ import annotations

import os
import secrets
import sqlite3
import stat
from pathlib import Path

import click
from cryptography.fernet import Fernet

from . import clock, migrate as migrations
from .config import ConfigError, load_config


def _app():
    from . import create_app

    try:
        return create_app()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc


@click.group()
def main() -> None:
    """Easy Share administration."""


TEMPLATE = Path(__file__).parent / "env.template"
KEY_NAMES = ("EASYSHARE_SECRET_KEY", "EASYSHARE_ENCRYPTION_KEY", "EASYSHARE_CREDENTIAL_PEPPER")
PLACEHOLDER_PASSWORD = "change-me"


def _new_keys() -> dict[str, str]:
    return {
        "EASYSHARE_SECRET_KEY": secrets.token_urlsafe(48),
        "EASYSHARE_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "EASYSHARE_CREDENTIAL_PEPPER": secrets.token_urlsafe(48),
    }


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


@main.command()
@click.option("--env-file", default=".env", show_default=True, type=click.Path(dir_okay=False))
@click.option("--app-url", default=None, help="Defaults to the local testing address.")
@click.option("--content-url", default=None)
@click.option("--data-dir", default=None)
def init(env_file: str, app_url: str | None, content_url: str | None, data_dir: str | None) -> None:
    """Write a configuration file from the template, with freshly generated secret keys."""
    path = Path(env_file)
    if path.exists():
        raise click.ClickException(f"{path} already exists; refusing to overwrite secrets.")
    values = _new_keys()
    if app_url:
        values["EASYSHARE_APP_URL"] = app_url
        values["EASYSHARE_DEV"] = "1" if app_url.startswith("http://") else "0"
    if content_url:
        values["EASYSHARE_CONTENT_URL"] = content_url
    if data_dir:
        values["EASYSHARE_DATA_DIR"] = data_dir
    lines = []
    for line in TEMPLATE.read_text(encoding="utf-8").splitlines():
        key = line.partition("=")[0]
        lines.append(f"{key}={values[key]}" if key in values and "=" in line else line)
    _write_private(path, "\n".join(lines) + "\n")
    click.echo(f"Wrote {path} with new secret keys. Keep it private and back it up.")
    click.echo("Set EASYSHARE_ADMIN_EMAIL and EASYSHARE_ADMIN_PASSWORD in it before the first start.")


@main.command()
@click.option("--file", "key_file", required=True, type=click.Path(dir_okay=False))
def keys(key_file: str) -> None:
    """Create a key file once (used by the Docker setup when .env leaves the keys empty)."""
    path = Path(key_file)
    if path.exists():
        click.echo("Secret keys already exist.")
        return
    _write_private(path, "".join(f"{name}={value}\n" for name, value in _new_keys().items()))
    click.echo(f"Generated secret keys in {path}. Back this file up; the keys cannot be recovered.")


@main.command()
def migrate() -> None:
    """Create or upgrade the database."""
    try:
        cfg = load_config()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    migrations.upgrade(cfg.db_path)
    click.echo("Database is up to date.")


@main.command()
@click.option("--port", default=8000, show_default=True)
def serve(port: int) -> None:
    """Run the development server (local testing only)."""
    app = _app()
    if not app.config["ES"].dev:
        raise click.ClickException("`serve` is for local development. Use gunicorn in production.")
    import threading
    from urllib.parse import urlsplit

    from .content import create_content_app

    content_port = urlsplit(app.config["ES"].content_url).port or 8001
    content_app = create_content_app(app.config["ES"])
    threading.Thread(
        target=lambda: content_app.run(host="127.0.0.1", port=content_port, use_reloader=False), daemon=True
    ).start()
    click.echo(f"Application: {app.config['ES'].app_url}   Content origin: {app.config['ES'].content_url}")
    app.run(host="127.0.0.1", port=port, use_reloader=False)


@main.group()
def user() -> None:
    """Account bootstrap and recovery."""


@user.command("create-owner")
@click.option("--email", prompt=True)
@click.option("--name", prompt=True)
@click.password_option(help="At least 12 characters.")
def create_owner(email: str, name: str, password: str) -> None:
    """Create the single owner account."""
    from .db import db
    from .services import ValidationError, users

    app = _app()
    with app.app_context():
        try:
            owner = users.create_owner(email, name, password)
            db.commit()
        except ValidationError as exc:
            db.rollback()
            message = app.extensions["translator"].translate("en", exc.key, **exc.params)
            raise click.ClickException(message) from exc
        click.echo(f"Owner {owner.email_display} created.")


@user.command("ensure-owner")
def ensure_owner() -> None:
    """Create the owner from EASYSHARE_ADMIN_EMAIL / EASYSHARE_ADMIN_PASSWORD if none exists."""
    from sqlalchemy import select

    from .config import merged_env
    from .db import db
    from .models import User
    from .services import ValidationError, users

    env = merged_env()
    email = env.get("EASYSHARE_ADMIN_EMAIL", "").strip()
    password = env.get("EASYSHARE_ADMIN_PASSWORD", "")
    name = env.get("EASYSHARE_ADMIN_NAME", "").strip() or "Administrator"
    app = _app()
    with app.app_context():
        if db.scalar(select(User.id).where(User.role == "owner")):
            click.echo("Owner account already exists; EASYSHARE_ADMIN_* is not applied again.")
            return
        if not email or not password:
            click.echo("No owner yet. Set EASYSHARE_ADMIN_EMAIL and EASYSHARE_ADMIN_PASSWORD in .env and start again,")
            click.echo("or run `easyshare user create-owner`.")
            return
        if password.startswith(PLACEHOLDER_PASSWORD):
            raise click.ClickException(
                "EASYSHARE_ADMIN_PASSWORD still has the example value. Choose your own password in .env.")
        try:
            owner = users.create_owner(email, name, password)
            db.commit()
        except ValidationError as exc:
            db.rollback()
            message = app.extensions["translator"].translate("en", exc.key, **exc.params)
            raise click.ClickException(f"Could not create the owner from .env: {message}") from exc
        click.echo(f"Owner {owner.email_display} created from .env.")


@user.command("recover")
@click.option("--email", prompt=True)
@click.option("--disable-two-factor", is_flag=True, help="Also remove the second factor.")
def recover(email: str, disable_two_factor: bool) -> None:
    """Print a one-time password reset link for an account."""
    from sqlalchemy import select

    from .db import db
    from .models import User
    from .services import audit, auth, users

    app = _app()
    with app.app_context():
        account = db.scalar(select(User).where(User.email_norm == auth.normalize_email(email)))
        if account is None:
            raise click.ClickException("No such account.")
        if disable_two_factor:
            auth.disable_totp(account)
        token = users.issue_account_token(account, "reset")
        auth.revoke_user_sessions(account.id)
        audit.record("user.cli_recovery", actor_type="cli", actor_user_id=account.id,
                     metadata={"two_factor_removed": disable_two_factor})
        db.commit()
        click.echo("One-time link (valid 24 hours):")
        click.echo(f"{app.config['ES'].app_url}/account/{token}")


@main.command()
@click.option("--once", is_flag=True, help="Do one pass and exit.")
def worker(once: bool) -> None:
    """Hand Word documents to the converter and collect the finished previews."""
    import time

    from .db import db
    from .services import previews

    app = _app()
    if not app.config["ES"].docx_preview:
        raise click.ClickException("Word previews are off. Set EASYSHARE_DOCX_PREVIEW=1.")
    click.echo("Preview worker started.")
    while True:
        with app.app_context():
            try:
                counts = previews.step(app.config["ES"])
                if any(counts.values()):
                    click.echo(", ".join(f"{name}: {count}" for name, count in counts.items() if count))
            except Exception as exc:  # keep running; the next pass retries
                db.rollback()
                click.echo(f"worker error: {type(exc).__name__}")
        if once:
            return
        time.sleep(2)


@main.command()
def cleanup() -> None:
    """Remove expired data: old trash, dead sessions, used codes, activity past 90 days."""
    from .services import maintenance

    app = _app()
    with app.app_context():
        for label, count in maintenance.cleanup(app.config["ES"]).items():
            click.echo(f"{count:>6}  {label}")
        for label, count in notify(app).items():
            click.echo(f"{count:>6}  {label}")


def notify(app) -> dict[str, int]:
    """The daily emails: links about to end, and activity summaries. Sent one by one, in this
    process, so the command does not exit before they have gone out."""
    from .services import mail, notifications, settings

    conf = settings.effective_config(app.config["ES"])
    if not conf.mail_enabled:
        return {}
    custom = app.extensions.get("mail_sender")
    translator = app.extensions["translator"]

    def send(to: str, subject: str, body: str) -> bool:
        try:
            custom(to, subject, body) if custom is not None else mail.send_mail(conf, to, subject, body)
            return True
        except Exception:
            return False

    site = settings.get("site_name")
    return {"reminders about links ending soon": notifications.send_reminders(conf, send, translator.translate, site),
            "activity summaries": notifications.send_digests(conf, send, translator.translate, site)}


@main.command()
@click.option("--out", "out_dir", default="./backups", show_default=True, type=click.Path(file_okay=False))
def backup(out_dir: str) -> None:
    """Write a backup archive of the database and all stored files."""
    from .services import maintenance

    try:
        cfg = load_config()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    target = maintenance.backup(cfg, Path(out_dir))
    click.echo(f"Backup written to {target}")
    click.echo("It contains your content but not the secret keys. Keep a copy of the keys separately.")


@main.command()
@click.argument("archive", type=click.Path(exists=True, dir_okay=False))
@click.option("--force", is_flag=True, help="Replace existing data.")
@click.option("--yes", is_flag=True, help="Do not ask for confirmation.")
def restore(archive: str, force: bool, yes: bool) -> None:
    """Restore a backup archive. Stop Easy Share first."""
    from .services import maintenance

    try:
        cfg = load_config()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    if not yes:
        click.confirm(f"Restore {archive} into {cfg.data_dir}?", abort=True)
    try:
        count = maintenance.restore(cfg, Path(archive), force=force)
    except (RuntimeError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    migrations.upgrade(cfg.db_path)
    click.echo(f"Restored {count} files. Use the same secret keys as the install the backup came from.")
    click.echo("Existing sessions and links from the backup are active again: review them, then run `easyshare doctor`.")


@main.command()
def doctor() -> None:
    """Check configuration, storage permissions and database integrity."""
    from .services import maintenance

    try:
        cfg = load_config()
    except ConfigError as exc:
        click.echo(f"[FAIL] Configuration: {exc}")
        raise SystemExit(1)
    checks = maintenance.diagnostics(cfg)
    for level, text in checks:
        click.echo(f"[{level}] {text}")
    click.echo(f"Checked at {clock.now():%Y-%m-%d %H:%M} UTC")
    raise SystemExit(1 if any(level == "FAIL" for level, _ in checks) else 0)
