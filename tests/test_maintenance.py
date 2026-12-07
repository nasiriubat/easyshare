import io
import shutil
import tarfile
from datetime import timedelta

import pytest
from sqlalchemy import select

from easyshare import clock, create_app, migrate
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
    clock.set_clock(lambda: start + timedelta(days=91))
    with app.app_context():
        counts = maintenance.cleanup(cfg)
        assert counts["expired sessions"] >= 1 and counts["activity older than 90 days"] >= 3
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
