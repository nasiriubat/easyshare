import dataclasses
import os
import time

import pytest
from sqlalchemy import select

from easyshare.content import create_content_app
from easyshare.db import db
from easyshare.models import ActivityEvent, Artifact
from easyshare.services import artifacts, previews, uploads

from .conftest import Browser
from .test_files import CONTENT, artifact_id, frame_url, make_zip, upload
from .test_shares import enter_pin, make_share, open_link

DOCX = make_zip({"[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>"})
PDF = b"%PDF-1.4\n% converted\n%%EOF\n"


@pytest.fixture()
def cfg(cfg):
    return dataclasses.replace(cfg, docx_preview=True)


@pytest.fixture()
def content(app, cfg):
    return create_content_app(cfg).test_client()


def upload_docx(app, cfg, browser):
    aid = artifact_id(upload(browser, "Contract.docx", DOCX))
    with app.app_context():
        key = db.get(Artifact, aid).versions[0].storage_key
    return aid, key


def run_step(app, cfg):
    with app.app_context():
        return previews.step(cfg)


def state(app, aid):
    with app.app_context():
        return db.get(Artifact, aid).versions[0].preview_state


def test_document_is_converted_out_of_process_and_shown_as_pdf(app, cfg, browser, owner, content):
    browser.login("owner@example.com")
    aid, key = upload_docx(app, cfg, browser)
    assert state(app, aid) == "pending"
    waiting = browser.get(f"/admin/files/{aid}/preview").get_data(as_text=True)
    assert "being prepared" in waiting and "<iframe" not in waiting

    assert run_step(app, cfg) == {"submitted": 1, "ready": 0, "failed": 0}
    inbox, outbox = previews.exchange(cfg)
    assert (inbox / f"{key}.docx").read_bytes() == DOCX
    assert sorted(p.name for p in inbox.iterdir()) == [f"{key}.docx"], "the converter sees this one file and nothing else"
    assert run_step(app, cfg) == {"submitted": 0, "ready": 0, "failed": 0}, "waits; does not resubmit"

    (outbox / f"{key}.pdf").write_bytes(PDF)  # what the converter container would produce
    (inbox / f"{key}.docx").unlink()
    assert run_step(app, cfg)["ready"] == 1 and state(app, aid) == "ready"
    assert not any(outbox.iterdir()) and not any(inbox.iterdir()), "exchange folder is emptied"

    path = frame_url(browser, aid)
    assert path.endswith("/__viewer")
    lease = path.rsplit("/", 1)[0]
    viewer = content.get(path, base_url=CONTENT)
    assert viewer.status_code == 200 and "sandbox allow-scripts" in viewer.headers["Content-Security-Policy"]
    shown = content.get(f"{lease}/file", base_url=CONTENT)
    assert shown.get_data() == PDF and shown.headers["Content-Type"] == "application/pdf"
    assert DOCX not in shown.get_data(), "the Word file itself is never served for viewing"
    original = browser.get(f"/admin/files/{aid}/download")
    assert original.get_data() == DOCX, "download still gives the original"


def test_failed_or_bogus_conversion_never_becomes_a_preview_or_a_download(app, cfg, browser, owner, content):
    browser.login("owner@example.com")
    failed_id, failed_key = upload_docx(app, cfg, browser)
    bogus_id, bogus_key = upload_docx(app, cfg, browser)
    slow_id, slow_key = upload_docx(app, cfg, browser)
    run_step(app, cfg)
    inbox, outbox = previews.exchange(cfg)
    (outbox / f"{failed_key}.failed").touch()
    (outbox / f"{bogus_key}.pdf").write_bytes(b"<html><script>alert(1)</script>")  # a tricked converter
    old = time.time() - previews.GIVE_UP_AFTER_S - 5
    os.utime(inbox / f"{slow_key}.docx", (old, old))
    assert run_step(app, cfg) == {"submitted": 0, "ready": 0, "failed": 3}
    assert [state(app, a) for a in (failed_id, bogus_id, slow_id)] == ["failed"] * 3
    with app.app_context():
        reasons = {e.reason_code for e in db.scalars(select(ActivityEvent).where(ActivityEvent.event_type == "version.preview_failed"))}
        assert reasons == {"conversion_failed", "bad_output", "timeout"}
        artifact = db.get(Artifact, bogus_id)
        assert not previews.preview_path(cfg, artifact.versions[0]).exists()
        artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()

    page = browser.get(f"/admin/files/{bogus_id}/preview").get_data(as_text=True)
    assert "could not be converted" in page and "<iframe" not in page
    _sid, slug, reveal = make_share(app, cfg, bogus_id, viewing_mode="preview")
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    html = open_link(visitor, slug).get_data(as_text=True)
    assert "<iframe" not in html and "/download" not in html, "a failed preview does not turn into a download"
    assert visitor.get(f"/s/{slug}/download").status_code == 403


def test_previews_are_off_unless_enabled(app, cfg, browser, owner):
    off = dataclasses.replace(cfg, docx_preview=False)
    import io

    result = uploads.ingest(off, "x.docx", io.BytesIO(DOCX))
    assert result.preview_state == "unsupported"
    assert uploads.ingest(cfg, "x.docx", io.BytesIO(DOCX)).preview_state == "pending"
    assert uploads.ingest(cfg, "x.pdf", io.BytesIO(b"%PDF-1.4\n")).preview_state == "ready"


def test_a_hostile_converter_cannot_make_the_worker_read_or_write_elsewhere(app, cfg, browser, owner, content):
    """The converter can write anything into the exchange folder. Links to secrets, planted
    temporary names and odd file types must never be followed."""
    browser.login("owner@example.com")
    secret = cfg.data_dir / "easyshare.env"
    secret.write_text("EASYSHARE_SECRET_KEY=TOP-SECRET-VALUE\n")
    victim = cfg.data_dir / "victim.txt"
    victim.write_text("do not overwrite")
    inbox, outbox = previews.exchange(cfg)

    # Three documents are waiting; the converter answers each with something hostile.
    link_id, link_key = upload_docx(app, cfg, browser)
    hard_id, hard_key = upload_docx(app, cfg, browser)
    dir_id, dir_key = upload_docx(app, cfg, browser)
    assert run_step(app, cfg)["submitted"] == 3
    pdf_like_secret = cfg.data_dir / "looks-like.pdf"
    pdf_like_secret.write_bytes(b"%PDF-1.4 TOP-SECRET-VALUE")
    (outbox / f"{link_key}.pdf").symlink_to(pdf_like_secret)   # 1. a link to another file, dressed up as a PDF
    os.link(pdf_like_secret, outbox / f"{hard_key}.pdf")        # 2. a hard link to another file
    (outbox / f"{dir_key}.pdf").mkdir()                         # 3. a directory
    assert run_step(app, cfg)["failed"] == 3
    assert [state(app, a) for a in (link_id, hard_id, dir_id)] == ["failed"] * 3
    with app.app_context():
        for aid in (link_id, hard_id, dir_id):
            assert not previews.preview_path(cfg, db.get(Artifact, aid).versions[0]).exists()
    assert not any(outbox.iterdir()) and pdf_like_secret.read_bytes() == b"%PDF-1.4 TOP-SECRET-VALUE"

    # 4. A link planted where the worker writes its temporary copy, and at the final name.
    planted_id, planted_key = upload_docx(app, cfg, browser)
    (inbox / f".{planted_key}.part").symlink_to(victim)
    run_step(app, cfg)
    assert victim.read_text() == "do not overwrite"
    assert (inbox / f"{planted_key}.docx").read_bytes() == DOCX and not (inbox / f"{planted_key}.docx").is_symlink()
    (inbox / f"{planted_key}.docx").unlink()
    (inbox / f"{planted_key}.docx").symlink_to(victim)
    run_step(app, cfg)
    assert victim.read_text() == "do not overwrite" and state(app, planted_id) == "failed"
    assert secret.read_text() == "EASYSHARE_SECRET_KEY=TOP-SECRET-VALUE\n"

    # 5. A directory where a document should be does not stall the worker.
    stuck_id, stuck_key = upload_docx(app, cfg, browser)
    (inbox / f"{stuck_key}.docx").mkdir()
    assert run_step(app, cfg)["failed"] == 1 and state(app, stuck_id) == "failed"
    fine_id, fine_key = upload_docx(app, cfg, browser)
    assert run_step(app, cfg)["submitted"] == 1, "later documents still go through"
