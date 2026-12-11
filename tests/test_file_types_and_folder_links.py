"""More file types, the text viewer, folder links with subfolders, and "download all"."""
import dataclasses
import io
import struct
import time
import zipfile

import pytest
from sqlalchemy import select

from easyshare.content import render_text
from easyshare.db import db
from easyshare.models import ARTIFACT_KINDS, Artifact, Folder, Share
from easyshare.services import ValidationError, artifacts, folders, previews, shares, uploads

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
    assert render_text(b"# Title\n<b>bold</b>", "notes.md") == '<article class="md"><h1>Title</h1>\n<p>&lt;b&gt;bold&lt;/b&gt;</p></article>'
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


# --- Older Office, OpenDocument and video (download only) -------------------------------------

def make_ole(*entries):
    """A minimal OLE2 compound file (the container of .doc, .xls and .ppt) whose directory
    holds the given (name, type) entries: type 1 is a storage, 2 a stream. Sector 0 is the
    allocation table, sector 1 the directory."""
    free, end, fat_sect = -1, -2, -3
    header = bytearray(512)
    header[:8] = uploads.OLE_MAGIC
    struct.pack_into("<HHHHH", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<iiiiiii", header, 44, 1, 1, 0, 4096, end, 0, end)
    struct.pack_into("<i", header, 72, 0)
    struct.pack_into("<109i", header, 76, 0, *([free] * 108))
    fat = struct.pack("<128i", fat_sect, end, *([free] * 126))
    directory = bytearray(512)
    for index, (name, kind) in enumerate([("Root Entry", 5), *entries][:4]):
        raw = (name + "\0").encode("utf-16-le")
        directory[index * 128:index * 128 + len(raw)] = raw
        struct.pack_into("<HB", directory, index * 128 + 64, len(raw), kind)
    return bytes(header) + fat + bytes(directory)


DOC = make_ole(("WordDocument", 2), ("1Table", 2))
XLS = make_ole(("Workbook", 2))
PPT = make_ole(("PowerPoint Document", 2), ("Current User", 2))
MIMETYPES = {"odt": "application/vnd.oasis.opendocument.text", "ods": "application/vnd.oasis.opendocument.spreadsheet",
             "odp": "application/vnd.oasis.opendocument.presentation"}


def make_odf(mimetype, extra=None):
    return make_zip({"mimetype": mimetype, "content.xml": "<office:document-content/>",
                     "META-INF/manifest.xml": "<manifest:manifest/>", **(extra or {})})


def ftyp(major, *compatible):
    body = major + b"\0\0\0\0" + b"".join(compatible)
    return struct.pack(">I", 8 + len(body)) + b"ftyp" + body + b"\0\0\0\x08free" + b"\0" * 64


MP4 = ftyp(b"isom", b"isom", b"iso2", b"avc1", b"mp41")
MOV = ftyp(b"qt  ", b"qt  ")
WEBM = bytes.fromhex("1a45dfa3") + b"\x9f\x42\x86\x81\x01\x42\x82\x84webm\x42\x87\x81\x04" + b"\0" * 64
MKV = bytes.fromhex("1a45dfa3") + b"\xa3\x42\x86\x81\x01\x42\x82\x88matroska" + b"\0" * 64
needs_video_kind = pytest.mark.skipif("video" not in ARTIFACT_KINDS, reason="the video kind is not in models.py yet")


def test_older_office_and_opendocument_files_upload_as_download_only(app, cfg, browser, owner):
    browser.login("owner@example.com")
    files = [("letter.doc", DOC, "application/msword"), ("budget.xls", XLS, "application/vnd.ms-excel"),
             ("deck.ppt", PPT, "application/vnd.ms-powerpoint")]
    files += [(f"file.{ext}", make_odf(mime), mime) for ext, mime in MIMETYPES.items()]
    for name, data, mime in files:
        aid = artifact_id(upload(browser, name, data))
        with app.app_context():
            artifact = db.get(Artifact, aid)
            version = artifact.versions[0]
            assert (artifact.kind, version.mime, version.preview_state) == ("office", mime, "unsupported"), name
        page = browser.get(f"/admin/files/{aid}").get_data(as_text=True)
        assert "viewer-frame" not in page and "preview-frame" not in page


def test_a_doc_is_never_sent_to_the_word_converter(app, cfg, owner):
    """The converter only takes .docx, so an older .doc stays download only even when
    Word previews are switched on, and a view-only link to it is refused like Excel's."""
    on = dataclasses.replace(cfg, docx_preview=True)
    aid = add_file(app, on, owner, "letter.doc", DOC)
    with app.app_context():
        assert db.get(Artifact, aid).versions[0].preview_state == "unsupported"
        assert previews.step(on) == {"submitted": 0, "ready": 0, "failed": 0}
    inbox, _outbox = previews.exchange(on)
    assert list(inbox.iterdir()) == []
    with pytest.raises(ValidationError):
        make_share(app, cfg, aid, viewing_mode="preview")


def test_older_office_files_are_read_from_the_compound_file_directory(tmp_path):
    for data, expected in ((DOC, {"WordDocument", "1Table"}), (PPT, {"PowerPoint Document", "Current User"})):
        path = tmp_path / "file"
        path.write_bytes(data)
        assert uploads.ole_stream_names(path) == expected


@pytest.mark.parametrize("name,data,key", [
    ("text.doc", b"just text, not a document", "upload.error.mismatch"),
    ("program.doc", b"MZ\x90\x00" + b"\0" * 600, "upload.error.mismatch"),
    ("magic-only.doc", uploads.OLE_MAGIC + b"\0" * 100, "upload.error.mismatch"),
    ("broken-directory.doc", DOC[:600], "upload.error.mismatch"),
    ("word-as-excel.xls", DOC, "upload.error.mismatch"),
    ("excel-as-powerpoint.ppt", XLS, "upload.error.mismatch"),
    ("docx-as-doc.doc", XLSX, "upload.error.mismatch"),
    ("macro.doc", make_ole(("WordDocument", 2), ("Macros", 1)), "upload.error.macros"),
    ("macro.xls", make_ole(("Workbook", 2), ("_VBA_PROJECT_CUR", 1)), "upload.error.macros"),
    ("text.odt", b"not a zip", "upload.error.mismatch"),
    ("spreadsheet-as-text.odt", make_odf(MIMETYPES["ods"]), "upload.error.mismatch"),
    ("no-mimetype.ods", make_zip({"content.xml": "<c/>", "META-INF/manifest.xml": "<m/>"}), "upload.error.mismatch"),
    ("word-as-odt.odt", make_zip({"[Content_Types].xml": "<Types/>", "word/document.xml": "<w/>"}), "upload.error.mismatch"),
    ("macro.odp", make_odf(MIMETYPES["odp"], {"Basic/Standard/Module1.xml": "<m/>"}), "upload.error.macros"),
    ("ole-as-text.txt", DOC, "upload.error.mismatch"),
])
def test_bad_office_and_opendocument_files_are_refused(app, cfg, name, data, key):
    with app.app_context(), pytest.raises(ValidationError) as refused:
        uploads.ingest(cfg, name, io.BytesIO(data))
    assert refused.value.key == key


@needs_video_kind
def test_videos_upload_as_download_only(app, cfg, browser, owner):
    browser.login("owner@example.com")
    for name, data, mime in (("clip.mp4", MP4, "video/mp4"), ("clip.mov", MOV, "video/quicktime"),
                             ("clip.webm", WEBM, "video/webm")):
        aid = artifact_id(upload(browser, name, data))
        with app.app_context():
            artifact = db.get(Artifact, aid)
            version = artifact.versions[0]
            assert (artifact.kind, version.mime, version.preview_state) == ("video", mime, "unsupported"), name


@needs_video_kind
@pytest.mark.parametrize("name,data", [
    ("program.mp4", b"MZ\x90\x00" + b"\0" * 200),
    ("program.webm", b"\x7fELF" + b"\0" * 200),
    ("text.mov", b"just some text that is not a film"),
    ("webm-as-mp4.mp4", WEBM),
    ("mp4-as-webm.webm", MP4),
    ("matroska-as-webm.webm", MKV),
    ("mp4-as-mov.mov", MP4),
    ("photo-as-mp4.mp4", ftyp(b"heic", b"mif1", b"heic")),
    ("truncated.mp4", MP4[:10]),
])
def test_files_that_are_not_the_video_they_claim_are_refused(app, cfg, name, data):
    with app.app_context(), pytest.raises(ValidationError) as refused:
        uploads.ingest(cfg, name, io.BytesIO(data))
    assert refused.value.key == "upload.error.mismatch"


@needs_video_kind
def test_a_video_over_the_upload_limit_is_refused(app, cfg):
    small = dataclasses.replace(cfg, max_upload_mb=1)
    with app.app_context(), pytest.raises(ValidationError) as refused:
        uploads.ingest(small, "big.mp4", io.BytesIO(MP4 + b"\0" * uploads.MIB))
    assert refused.value.key == "upload.error.too_large"


@pytest.mark.skipif("video" in ARTIFACT_KINDS, reason="the video kind exists")
def test_videos_are_refused_cleanly_until_the_video_kind_exists(app, cfg):
    with app.app_context(), pytest.raises(ValidationError) as refused:
        uploads.ingest(cfg, "clip.mp4", io.BytesIO(MP4))
    assert refused.value.key == "upload.error.type"


# --- The compatibility scan cannot be made slow --------------------------------------------------

PATHOLOGICAL = ["src" + " " * 300_000 + "x", "<script " * 40_000, "@import" + " " * 300_000, "url(" + " " * 300_000,
                "src=" + " " * 300_000, "<script type" + " " * 300_000, "new" + " " * 300_000, "fetch" + " " * 300_000,
                ("<script" + " a" * 500) * 300]


@pytest.mark.parametrize("text", PATHOLOGICAL, ids=lambda t: repr(t[:10]))
def test_warning_patterns_stay_fast_on_hostile_text(text):
    started = time.perf_counter()
    for _code, pattern in uploads.WARNING_PATTERNS:
        pattern.search(text)
    assert time.perf_counter() - started < 0.5


def test_five_megabytes_of_hostile_html_scan_in_well_under_a_second(tmp_path):
    for index, text in enumerate(PATHOLOGICAL[:4]):
        page = (text * (5 * uploads.MIB // len(text) + 1))[:5 * uploads.MIB - 1]
        (tmp_path / f"page{index}.html").write_text(page)
    started = time.perf_counter()
    uploads.scan_compatibility(tmp_path)
    assert time.perf_counter() - started < 1


def test_the_scan_still_finds_what_it_looks_for(tmp_path):
    (tmp_path / "index.html").write_text('<script src = "https://cdn.example/x.js" type="module"></script>'
                                         '<style>@import url("//fonts.example/a.css")</style><script>fetch ("/a")</script>')
    assert set(uploads.scan_compatibility(tmp_path)) == {"external", "module", "network"}
