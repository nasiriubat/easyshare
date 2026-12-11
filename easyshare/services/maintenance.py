"""Housekeeping and backups. Safe to run at any time, as often as you like."""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tarfile
import tempfile
import time
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, or_, select

from .. import __version__, clock
from ..config import Config
from ..db import db
from ..models import AccountToken, Artifact, IdempotencyKey, LoginLink, OtpChallenge, Session
from . import artifacts, audit, errors, leases, ratelimit, settings

MANIFEST = "manifest.json"


def cleanup(cfg: Config) -> dict[str, int]:
    """Remove what has expired: trash past 30 days, dead sessions, old codes, and activity and
    errors older than the retention chosen in Settings."""
    now = clock.now()
    day_ago = now - timedelta(days=1)
    counts: dict[str, int] = {}

    due = list(db.scalars(select(Artifact).where(Artifact.trashed_at.is_not(None), Artifact.purge_after <= now)))
    for artifact in due:
        artifacts.purge(None, artifact, cfg)
    counts["trashed files removed"] = len(due)

    counts["expired sessions"] = db.execute(delete(Session).where(
        or_(Session.expires_at < day_ago, Session.revoked_at < day_ago))).rowcount or 0
    counts["content leases"] = leases.cleanup()
    counts["email codes"] = db.execute(delete(OtpChallenge).where(OtpChallenge.expires_at < day_ago)).rowcount or 0
    counts["account links"] = db.execute(delete(AccountToken).where(
        AccountToken.expires_at < now - timedelta(days=7))).rowcount or 0
    counts["sign-in links"] = db.execute(delete(LoginLink).where(LoginLink.expires_at < day_ago)).rowcount or 0
    counts["rate limit counters"] = ratelimit.cleanup()
    counts["API retry keys"] = db.execute(delete(IdempotencyKey).where(IdempotencyKey.expires_at < now)).rowcount or 0
    # How long activity and the error log are kept is the owner's choice in Settings.
    counts["old activity"] = audit.apply_retention(settings.retention_days("activity_retention"))
    counts["old error log entries"] = errors.apply_retention(settings.retention_days("error_retention"))
    db.commit()

    stale = 0
    staging = cfg.data_dir / "staging"
    if staging.is_dir():
        for child in staging.iterdir():
            if time.time() - child.stat().st_mtime > 3600:  # leave uploads in progress alone
                shutil.rmtree(child, ignore_errors=True)
                stale += 1
    counts["abandoned uploads"] = stale
    return counts


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def backup(cfg: Config, out_dir: Path) -> Path:
    """Write one archive with a consistent copy of the database and every stored file.

    Secret keys are deliberately not included: keep them separately. The archive holds
    your content, so store it somewhere private."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"easyshare-backup-{clock.now():%Y%m%d-%H%M%S}.tar.gz"
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        snapshot = Path(work) / "easyshare.db"
        source = sqlite3.connect(cfg.db_path)
        try:
            copy = sqlite3.connect(snapshot)
            with copy:
                source.backup(copy)  # consistent even while the app is running
            copy.close()
        finally:
            source.close()

        files = {"easyshare.db": snapshot}
        for folder in ("blobs", "locales"):
            root = cfg.data_dir / folder
            if root.is_dir():
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        files[str(path.relative_to(cfg.data_dir))] = path
        manifest = {"easyshare_version": __version__, "created_utc": clock.now().isoformat(timespec="seconds"),
                    "files": {name: _sha256(path) for name, path in files.items()}}
        manifest_path = Path(work) / MANIFEST
        manifest_path.write_text(json.dumps(manifest, indent=1))

        fd = target.open("xb")
        target.chmod(0o600)
        with fd, tarfile.open(fileobj=fd, mode="w:gz") as archive:
            archive.add(manifest_path, arcname=MANIFEST)
            for name, path in files.items():
                archive.add(path, arcname=name)
    return target


def restore(cfg: Config, archive_path: Path, force: bool = False) -> int:
    """Restore an archive into the data directory after verifying every checksum.
    Stop the application first. Refuses to replace existing data unless forced."""
    if cfg.db_path.exists() and not force:
        raise RuntimeError("The data directory already has a database. Use --force to replace it.")
    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Unpack inside the data directory: it is the only writable place in the container.
    with tempfile.TemporaryDirectory(dir=cfg.data_dir, prefix=".restore-") as work:
        staging = Path(work)
        with tarfile.open(archive_path, "r:gz") as archive:
            archive.extractall(staging, filter="data")  # no links, devices or paths outside the folder
        manifest_path = staging / MANIFEST
        if not manifest_path.is_file():
            raise RuntimeError("Not an Easy Share backup: the manifest is missing.")
        manifest = json.loads(manifest_path.read_text())
        for name, expected in manifest["files"].items():
            path = (staging / name).resolve()
            if staging.resolve() not in path.parents or not path.is_file() or _sha256(path) != expected:
                raise RuntimeError(f"Backup is damaged: {name} does not match its checksum.")
        check = sqlite3.connect(staging / "easyshare.db")
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Backup is damaged: the database failed its integrity check.")
        finally:
            check.close()

        cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for leftover in ("easyshare.db", "easyshare.db-wal", "easyshare.db-shm"):
            (cfg.data_dir / leftover).unlink(missing_ok=True)
        for folder in ("blobs", "locales"):
            shutil.rmtree(cfg.data_dir / folder, ignore_errors=True)
            if (staging / folder).is_dir():
                shutil.move(str(staging / folder), cfg.data_dir / folder)
        shutil.move(str(staging / "easyshare.db"), cfg.db_path)
    for path in [cfg.data_dir, *cfg.data_dir.rglob("*")]:
        path.chmod(0o700 if path.is_dir() else 0o600)
    return len(manifest["files"])


def diagnostics(cfg: Config) -> list[tuple[str, str]]:
    """(level, text) pairs: PASS, WARN or FAIL. A quick self-check, not a security audit."""
    import stat

    out: list[tuple[str, str]] = [("PASS", "Configuration loaded; application and content addresses differ")]
    out.append(("WARN", "Development mode is on; do not store real data") if cfg.dev else ("PASS", "HTTPS addresses configured"))
    if cfg.data_dir.is_dir():
        mode = stat.S_IMODE(cfg.data_dir.stat().st_mode)
        out.append(("FAIL", f"Data directory permissions are {oct(mode)} (must be 0700)") if mode & 0o077
                   else ("PASS", f"Data directory permissions are {oct(mode)}"))
        usage = shutil.disk_usage(cfg.data_dir)
        free_gb = usage.free / 1024 ** 3
        out.append(("WARN" if free_gb < 1 else "PASS", f"Free disk space: {free_gb:.1f} GB"))
    else:
        out.append(("FAIL", "Data directory does not exist; run `easyshare migrate`"))
    if cfg.db_path.is_file():
        conn = sqlite3.connect(cfg.db_path)
        try:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            owners = conn.execute("SELECT count(*) FROM users WHERE role='owner'").fetchone()[0]
            without = conn.execute("SELECT count(*) FROM users WHERE status='active' AND totp_secret_enc IS NULL").fetchone()[0]
            # Email can also be set up on the Settings page; .env wins where both exist.
            try:
                stored = dict(conn.execute("SELECT key, value_json FROM settings WHERE key IN ('mail_enabled', 'mail_host')").fetchall())
            except sqlite3.OperationalError:   # a database from before the settings table
                stored = {}
            mail_in_settings = stored.get("mail_enabled") == "true" and stored.get("mail_host", '""') not in ('""', "")
        finally:
            conn.close()
        out.append(("PASS" if result == "ok" else "FAIL", f"Database integrity: {result}"))
        out.append(("PASS", "Owner account exists") if owners else ("WARN", "No owner yet; set EASYSHARE_ADMIN_* or run `easyshare user create-owner`"))
        out.append(("WARN", f"Active accounts without two-factor sign-in: {without}") if without
                   else ("PASS", "Every active account uses two-factor sign-in"))
        if mail_in_settings and not cfg.mail_enabled:
            out.append(("PASS", "Email is configured (on the Settings page)"))
            return out
    else:
        out.append(("FAIL", "Database not found; run `easyshare migrate`"))
    out.append(("PASS", "Email is configured") if cfg.mail_enabled else ("WARN", "Email is off; links for specific people are unavailable"))
    return out
