import io
import shutil
import subprocess
import tarfile
from datetime import timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy import select

from easyshare import cli, clock, create_app, migrate
from easyshare.content import create_content_app
from easyshare.db import db
from easyshare.models import ActivityEvent, Artifact, Session
from easyshare.services import artifacts, maintenance

from .conftest import Browser
from .test_files import CONTENT, PAGE, artifact_id, frame_url, upload


def test_cleanup_purges_old_trash_and_expired_rows(app, cfg, browser, owner):
    browser.login("owner@example.com")
    keep = artifact_id(upload(browser, "keep.html", PAGE))
    gone = artifact_id(upload(browser, "gone.html", PAGE))
    recent = artifact_id(upload(browser, "recent.html", PAGE))
    for aid in (gone, recent):
        browser.post(f"/admin/files/{aid}/trash", form_page=f"/admin/files/{aid}")
    with app.app_context():
        db.get(Artifact, gone).purge_after = clock.now() - timedelta(seconds=1)
        db.commit()
        first = maintenance.cleanup(cfg)
        assert first["trashed files removed"] == 1
        assert db.get(Artifact, gone) is None and db.get(Artifact, recent) is not None and db.get(Artifact, keep) is not None
        assert len(list((cfg.data_dir / "blobs").rglob("original"))) == 2

    start = clock.now()
    clock.set_clock(lambda: start + timedelta(days=366))
    with app.app_context():
        counts = maintenance.cleanup(cfg)
        assert counts["expired sessions"] >= 1 and counts["old activity"] >= 3, "activity is kept 365 days by default"
        assert counts["trashed files removed"] == 1, "the second trashed file is past 30 days now"
        assert db.scalar(select(Session)) is None
        assert {e.event_type for e in db.scalars(select(ActivityEvent))} == {"artifact.purged"}, "only the purge it just did"
        assert db.get(Artifact, keep) is not None
        assert maintenance.cleanup(cfg)["expired sessions"] == 0, "running it again is harmless"


def test_backup_and_restore_into_a_fresh_install(app, cfg, browser, owner, tmp_path):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "kept.html", PAGE))
    with app.app_context():
        artifact = db.get(Artifact, aid)
        artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()
    archive = maintenance.backup(cfg, tmp_path / "backups")
    assert (archive.stat().st_mode & 0o077) == 0
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert "manifest.json" in names and "easyshare.db" in names and any(n.endswith("/original") for n in names)
    assert not any("env" in n or "key" in n for n in names), "secret keys are never in the archive"

    with pytest.raises(RuntimeError):
        maintenance.restore(cfg, archive)  # refuses to overwrite live data

    db.remove()
    app.extensions["engine"].dispose()
    shutil.rmtree(cfg.data_dir)
    assert maintenance.restore(cfg, archive) >= 3
    migrate.upgrade(cfg.db_path)
    restored = create_app(cfg)
    restored.config["TESTING"] = True
    try:
        again = Browser(restored)
        assert again.login("owner@example.com").status_code == 302, "accounts survive"
        assert "kept" in again.get("/admin/files/").get_data(as_text=True)
        content = create_content_app(cfg).test_client()
        assert content.get(frame_url(again, aid), base_url=CONTENT).get_data() == PAGE, "stored bytes survive"
        assert (cfg.data_dir.stat().st_mode & 0o077) == 0
    finally:
        db.remove()
        restored.extensions["engine"].dispose()


def test_damaged_or_hostile_backup_is_refused(app, cfg, tmp_path):
    archive = maintenance.backup(cfg, tmp_path / "backups")
    db.remove()
    app.extensions["engine"].dispose()
    shutil.rmtree(cfg.data_dir)

    tampered = tmp_path / "tampered.tar.gz"
    with tarfile.open(archive) as source, tarfile.open(tampered, "w:gz") as out:
        for member in source.getmembers():
            data = source.extractfile(member).read()
            if member.name == "easyshare.db":
                data = data[:-8] + b"tampered"
            member.size = len(data)
            out.addfile(member, io.BytesIO(data))
    with pytest.raises(RuntimeError, match="checksum"):
        maintenance.restore(cfg, tampered)

    escape = tmp_path / "escape.tar.gz"
    with tarfile.open(escape, "w:gz") as out:
        info = tarfile.TarInfo("../outside.txt")
        info.size = 4
        out.addfile(info, io.BytesIO(b"evil"))
    with pytest.raises(Exception):
        maintenance.restore(cfg, escape)
    assert not (cfg.data_dir.parent / "outside.txt").exists() and not (tmp_path / "outside.txt").exists()
    assert not cfg.db_path.exists(), "nothing was restored from a bad archive"


class FakeRun:
    """Stands in for subprocess.run: records each command, and makes a real backup for `backup`."""

    def __init__(self, cfg, fail=()):
        self.cfg, self.fail, self.calls = cfg, fail, []

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        if "backup" in command:
            maintenance.backup(self.cfg, Path(command[-1]))
        if command[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(command, 0, stdout="abc123\n")
        return subprocess.CompletedProcess(command, 1 if any(word in command for word in self.fail) else 0)


def test_upgrade_outside_git_backs_up_migrates_and_only_prints_the_restart(app, cfg, tmp_path, monkeypatch):
    run = FakeRun(cfg)
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(cli, "INSTALL_DIR", tmp_path)          # no .git here
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    monkeypatch.setattr(cli.subprocess, "run", run)
    result = CliRunner().invoke(cli.main, ["upgrade"])
    assert result.exit_code == 0, result.output
    assert [c[-1] if c[-1] in ("migrate", "doctor") else c[-3] for c in run.calls] == ["backup", "migrate", "doctor"]
    assert len(list((cfg.data_dir / "backups").glob("easyshare-backup-*.tar.gz"))) == 1
    assert "not a git checkout" in result.output and "uv was not found" in result.output
    assert "sudo systemctl restart easyshare-web easyshare-content" in result.output and "Not done" in result.output

    run.calls.clear()
    assert CliRunner().invoke(cli.main, ["upgrade", "--restart", "--backup-dir", str(tmp_path / "b")]).exit_code == 0
    assert ["systemctl", "restart", "easyshare-web", "easyshare-content"] in run.calls
    assert list((tmp_path / "b").glob("*.tar.gz"))


def test_upgrade_in_a_checkout_pulls_and_says_how_to_go_back_when_the_database_fails(app, cfg, tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "uv.lock").touch()
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(cli, "INSTALL_DIR", tmp_path)
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}")

    run = FakeRun(cfg, fail=("migrate",))
    monkeypatch.setattr(cli.subprocess, "run", run)
    result = CliRunner().invoke(cli.main, ["upgrade", "--restart"])
    assert result.exit_code == 1
    assert ["git", "pull", "--ff-only"] in run.calls and ["uv", "sync", "--frozen", "--no-dev"] in run.calls
    archive = next((cfg.data_dir / "backups").glob("*.tar.gz"))
    assert f"easyshare restore {archive} --force --yes" in result.output and "git checkout abc123" in result.output
    assert not any("systemctl" in c or "doctor" in c for c in run.calls), "nothing is restarted after a failed upgrade"

    later = clock.now() + timedelta(minutes=1)       # backups are named to the second
    clock.set_clock(lambda: later)
    run = FakeRun(cfg, fail=("pull",))
    monkeypatch.setattr(cli.subprocess, "run", run)
    result = CliRunner().invoke(cli.main, ["upgrade"])
    assert result.exit_code == 1 and "were not changed" in result.output
    assert not any("uv" in c or "migrate" in c for c in run.calls), "a failed pull stops the upgrade"
