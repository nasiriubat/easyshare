"""More file types, the text viewer, folder links with subfolders, and "download all"."""
import io
import zipfile

import pytest
from sqlalchemy import select

from easyshare.content import render_text
from easyshare.db import db
from easyshare.models import Artifact, Folder, Share
from easyshare.services import ValidationError, artifacts, folders, shares, uploads

from .conftest import Browser
from .test_api import Api, api, new_file  # noqa: F401
from .test_files import CONTENT, artifact_id, make_zip, upload
from .test_shares import cfg, content, enter_pin, events, frame_path, make_share, open_link, outbox  # noqa: F401

XLSX = make_zip({"[Content_Types].xml": "<Types/>", "xl/workbook.xml": "<workbook/>"})
PPTX = make_zip({"[Content_Types].xml": "<Types/>", "ppt/presentation.xml": "<p/>"})


def add_file(app, cfg, owner, name, data, folder_id=None, publish=True):
    with app.app_context():
        actor = db.merge(owner)
        artifact = artifacts.create(actor, name.rsplit(".", 1)[0], uploads.ingest(cfg, name, io.BytesIO(data)))
        if folder_id:
            folders.move(actor, cfg, artifact, db.get(Folder, folder_id))
        if publish:
            artifacts.publish(actor, artifact, artifact.versions[0])
        db.commit()
        return artifact.id


# --- File types ---------------------------------------------------------------------------

def test_office_files_upload_as_download_only(app, cfg, browser, owner):
    browser.login("owner@example.com")
    for name, data in (("budget.xlsx", XLSX), ("deck.pptx", PPTX)):
        aid = artifact_id(upload(browser, name, data))
        with app.app_context():
            artifact = db.get(Artifact, aid)
            assert artifact.kind == "office" and artifact.versions[0].preview_state == "unsupported"
    page = browser.get(f"/admin/files/{aid}").get_data(as_text=True)
    assert "viewer-frame" not in page and "preview-frame" not in page


@pytest.mark.parametrize("name,data", [
    ("fake.xlsx", b"just text, not a spreadsheet"),
    ("word-as-excel.xlsx", make_zip({"[Content_Types].xml": "<Types/>", "word/document.xml": "<w/>"})),
    ("macro.xlsx", make_zip({"[Content_Types].xml": "<Types/>", "xl/workbook.xml": "<w/>", "xl/vbaProject.bin": "x"})),
    ("binary.csv", b"a,b\n1,\x00\x00"),
    ("pdf-as-text.txt", b"%PDF-1.7 not text"),
    ("program.exe", b"MZ..."),
])
def test_bad_files_of_the_new_types_are_refused(app, cfg, name, data):
    with app.app_context(), pytest.raises(ValidationError):
        uploads.ingest(cfg, name, io.BytesIO(data))


def test_view_only_link_to_a_download_only_file_is_refused_and_the_form_offers_download(app, cfg, browser, owner):
    browser.login("owner@example.com")
    aid = add_file(app, cfg, owner, "budget.xlsx", XLSX)
    with pytest.raises(ValidationError):
        make_share(app, cfg, aid, viewing_mode="preview")
    form = browser.get(f"/admin/files/{aid}/shares/new").get_data(as_text=True)
    assert '<option value="preview_download" selected>' in form

    _sid, slug, reveal = make_share(app, cfg, aid, viewing_mode="preview_download")
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    page = open_link(visitor, slug).get_data(as_text=True)
    assert frame_path(page) is None and f"/s/{slug}/download" in page
    got = visitor.get(f"/s/{slug}/download")
    assert got.status_code == 200 and got.data == XLSX
    assert got.headers["Content-Type"] == "application/octet-stream" and "attachment" in got.headers["Content-Disposition"]
    assert got.headers["X-Content-Type-Options"] == "nosniff", "sent as a download, never rendered on the app's address"


def test_text_and_csv_are_shown_escaped_by_the_content_host(app, cfg, owner, content):
    hostile = b'name;note\n<script>alert(1)</script>;"<img src=x onerror=alert(2)>"\nAnna;\xe4iti\n'
    aid = add_file(app, cfg, owner, "people.csv", hostile)
    _sid, slug, reveal = make_share(app, cfg, aid)
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    path = frame_path(open_link(visitor, slug).get_data(as_text=True))
    assert path and "/__text" in path
    shown = content.get(path, base_url=CONTENT)
    body = shown.get_data(as_text=True)
    assert shown.status_code == 200 and "sandbox" in shown.headers["Content-Security-Policy"]
    assert "<script>alert" not in body and "<img src=x" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body and "<th>name</th>" in body and "äiti" in body
    assert content.get(path.replace("__text", "file"), base_url=CONTENT).status_code == 404, "the raw file is never served inline"


def test_text_renderer_handles_markdown_plain_text_and_long_tables():
    assert render_text(b"# Title\n<b>bold</b>", "notes.md") == '<pre class="prose"># Title\n&lt;b&gt;bold&lt;/b&gt;</pre>'
    assert render_text("päivä".encode("utf-8-sig"), "a.txt") == '<pre class="mono">päivä</pre>'
    big = "a,b\n" + "1,2\n" * 1500
    table = render_text(big.encode(), "big.csv")
    assert table.count("<tr>") == 1001 and "first 1000 rows" in table
    assert "<td>x</td><td>y</td>" in render_text(b"h1\th2\nx\ty\n", "tabs.csv")


def test_very_large_text_is_download_only(app, cfg, owner):
    aid = add_file(app, cfg, owner, "huge.txt", b"x" * (uploads.MAX_TEXT_PREVIEW + 1))
    with app.app_context():
        assert db.get(Artifact, aid).versions[0].preview_state == "unsupported"


# --- Subfolders -----------------------------------------------------------------------------

@pytest.fixture()
def tree(app, cfg, owner):
    """Client pack/ (top.html) with Reports/ (deep.html, budget.xlsx) and Reports/Old/ (older.html)."""
    with app.app_context():
        actor = db.merge(owner)
        top = folders.create(actor, "Client pack")
        reports = folders.create(actor, "Reports", top)
        old = folders.create(actor, "Old", reports)
        db.commit()
        ids = {"top": top.id, "reports": reports.id, "old": old.id}
    ids["top.html"] = add_file(app, cfg, owner, "top.html", b"<h1>TOP</h1>", ids["top"])
    ids["deep.html"] = add_file(app, cfg, owner, "deep.html", b"<h1>DEEP</h1>", ids["reports"])
    ids["budget.xlsx"] = add_file(app, cfg, owner, "budget.xlsx", XLSX, ids["reports"])
    ids["older.html"] = add_file(app, cfg, owner, "older.html", b"<h1>OLDER</h1>", ids["old"])
    return ids


def names(app, share_id):
    with app.app_context():
        return sorted(a.name for a in shares.folder_files(db.get(Share, share_id)))


def test_a_folder_link_lists_subfolders_only_when_asked(app, cfg, tree):
    plain, _slug, _ = make_share(app, cfg, folder_id=tree["top"])
    deep, slug, reveal = make_share(app, cfg, folder_id=tree["top"], include_subfolders=True)
    assert names(app, plain) == ["top"]
    assert names(app, deep) == ["budget", "deep", "older", "top"]

    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    page = open_link(visitor, slug).get_data(as_text=True)
    assert page.index(">top<") < page.index("Reports</span>") < page.index(">deep<") < page.index("Reports/Old</span>") < page.index(">older<")
    assert visitor.get(f"/s/{slug}/f/{tree['older.html']}").status_code == 200

    other = Browser(app)
    _sid, plain_slug, plain_reveal = make_share(app, cfg, folder_id=tree["top"])
    enter_pin(other, plain_slug, plain_reveal.shared_pin)
    assert other.get(f"/s/{plain_slug}/f/{tree['older.html']}").status_code == 404, "a plain folder link never reaches below"


def test_existing_links_do_not_start_showing_subfolders(app, cfg, tree):
    sid, _slug, _ = make_share(app, cfg, folder_id=tree["top"])
    with app.app_context():
        assert db.get(Share, sid).include_subfolders is False


def test_exposure_rules_see_links_on_folders_above(app, cfg, owner, tree):
    make_share(app, cfg, folder_id=tree["top"], mode="public", include_subfolders=True)
    outside = add_file(app, cfg, owner, "outside.html", b"<h1>OUT</h1>")
    with app.app_context():
        actor = db.merge(owner)
        assert shares.exposure(db.get(Artifact, tree["older.html"]), cfg).level == "public"
        assert shares.exposure(db.get(Artifact, outside), cfg).level == "private"
        with pytest.raises(ValidationError) as moved:
            folders.move(actor, cfg, db.get(Artifact, outside), db.get(Folder, tree["old"]))
        assert moved.value.key == "folders.error.public_confirm", "moving two levels below a public link is a public act"
        assert shares.live_folder_links(tree["old"], cfg), "an upload there stays a draft"
        draft = artifacts.create(actor, "draft", uploads.ingest(cfg, "draft.html", io.BytesIO(b"<h1>D</h1>")))
        folders.move(actor, cfg, draft, db.get(Folder, tree["old"]))   # a draft exposes nothing
        with pytest.raises(ValidationError) as published:
            artifacts.publish(actor, draft, draft.versions[0], cfg=cfg)
        assert published.value.key == "files.error.public_confirm"


def test_duplicate_keeps_the_subfolder_choice_and_the_api_reports_it(app, cfg, api, tree):
    created = api.post(f"/folders/{tree['top']}/shares", json={"mode": "pin", "pin_strategy": "shared", "include_subfolders": True})
    assert created.status_code == 201 and created.get_json()["link"]["include_subfolders"] is True
    copy = api.post(f"/shares/{created.get_json()['link']['id']}/duplicate", json={})
    assert copy.get_json()["link"]["include_subfolders"] is True
    plain = api.post(f"/folders/{tree['top']}/shares", json={"mode": "pin", "pin_strategy": "shared"})
    assert plain.get_json()["link"]["include_subfolders"] is False
    assert api.call("PATCH", f"/shares/{plain.get_json()['link']['id']}", json={"include_subfolders": True}).status_code == 422


# --- Download all ---------------------------------------------------------------------------

def test_download_all_gives_every_listed_file_in_its_subfolder(app, cfg, owner, tree):
    add_file(app, cfg, owner, "secret-draft.html", b"<h1>DRAFT</h1>", tree["reports"], publish=False)
    _sid, slug, reveal = make_share(app, cfg, folder_id=tree["top"], include_subfolders=True, viewing_mode="preview_download")
    visitor = Browser(app)
    assert visitor.get(f"/s/{slug}/download-all").status_code == 302, "not before the PIN"
    enter_pin(visitor, slug, reveal.shared_pin)
    assert "Download all" in open_link(visitor, slug).get_data(as_text=True)
    got = visitor.get(f"/s/{slug}/download-all")
    assert got.status_code == 200 and got.headers["Content-Type"] == "application/zip"
    assert 'filename="Client pack.zip"' in got.headers["Content-Disposition"].replace("%20", " ") or "Client" in got.headers["Content-Disposition"]
    archive = zipfile.ZipFile(io.BytesIO(got.data))
    assert sorted(archive.namelist()) == ["Reports/Old/older.html", "Reports/budget.xlsx", "Reports/deep.html", "top.html"]
    assert archive.read("Reports/deep.html") == b"<h1>DEEP</h1>" and archive.read("Reports/budget.xlsx") == XLSX
    assert [e.result for e in events(app, "share.download_all")] == ["ok"]


def test_download_all_follows_the_links_rule(app, cfg, tree):
    _sid, slug, reveal = make_share(app, cfg, folder_id=tree["top"], viewing_mode="preview")
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    assert "Download all" not in open_link(visitor, slug).get_data(as_text=True)
    assert visitor.get(f"/s/{slug}/download-all").status_code == 403

    file_sid, file_slug, file_reveal = make_share(app, cfg, tree["top.html"], viewing_mode="preview_download")
    single = Browser(app)
    enter_pin(single, file_slug, file_reveal.shared_pin)
    assert single.get(f"/s/{file_slug}/download-all").status_code == 404, "only folder links have it"


def test_files_with_the_same_name_do_not_overwrite_each_other_in_the_zip(app, cfg, owner, tree):
    add_file(app, cfg, owner, "top.html", b"<h1>SECOND</h1>", tree["top"])
    _sid, slug, reveal = make_share(app, cfg, folder_id=tree["top"], viewing_mode="download")
    visitor = Browser(app)
    enter_pin(visitor, slug, reveal.shared_pin)
    archive = zipfile.ZipFile(io.BytesIO(visitor.get(f"/s/{slug}/download-all").data))
    assert sorted(archive.namelist()) == ["top (2).html", "top.html"]
    assert {archive.read(n) for n in archive.namelist()} == {b"<h1>TOP</h1>", b"<h1>SECOND</h1>"}
