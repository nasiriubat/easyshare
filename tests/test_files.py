import io
import re
import stat
import zipfile
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy import select

from easyshare import clock
from easyshare.content import create_content_app
from easyshare.db import db
from easyshare.models import ActivityEvent, Artifact, Version
from easyshare.services import ValidationError, uploads

from .conftest import APP, Browser

CONTENT = "https://content.test"
PAGE = b"<!doctype html><title>Demo</title><h1>Hello</h1><script>document.title='ran'</script><p>{{ 7*7 }}</p>"


@pytest.fixture()
def content(app, cfg):
    return create_content_app(cfg).test_client()


def make_zip(entries, modes=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if modes and name in modes:
                info.external_attr = modes[name] << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def png_bytes(size=(4, 4)):
    buffer = io.BytesIO()
    Image.new("RGB", size, "teal").save(buffer, "PNG")
    return buffer.getvalue()


def upload(browser, name, data, **extra):
    form = {"files": (io.BytesIO(data), name), **extra}
    return browser.post("/admin/files/upload", form, content_type="multipart/form-data")


def artifact_id(response):
    assert response.status_code == 302, response.get_data(as_text=True)[:400]
    location = response.headers["Location"]
    assert "/upload" not in location
    # A single upload goes straight on to the share form: /files/<id>/shares/new
    if location.endswith("/shares/new"):
        location = location[: -len("/shares/new")]
    return location.rsplit("/", 1)[1]


def frame_url(browser, aid, version=None):
    path = f"/admin/files/{aid}/preview" + (f"?version={version}" if version else "")
    html = browser.get(path).get_data(as_text=True)
    match = re.search(r'<iframe class="viewer-frame" src="https://content\.test(/c/[^"]+)" sandbox="([^"]*)"', html)
    assert match, html[:600]
    assert match.group(2) == "allow-scripts"
    return match.group(1)


def storage_is_clean(cfg):
    staging = cfg.data_dir / "staging"
    blobs = cfg.data_dir / "blobs"
    return (not staging.exists() or not any(staging.iterdir())) and (not blobs.exists() or not any(blobs.rglob("original")))


# --- Upload ---------------------------------------------------------------------

def test_upload_html_is_published_but_private(app, cfg, browser, owner):
    """A fresh upload can be shared at once; it is still private, because only links expose a file."""
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "Report Q3.html", PAGE))
    with app.app_context():
        artifact = db.get(Artifact, aid)
        version = artifact.versions[0]
        assert artifact.name == "Report Q3" and artifact.kind == "html"
        assert artifact.current_version_id == version.id and version.state == "published"
        assert version.size_bytes == len(PAGE) and len(version.sha256) == 64
        stored = uploads.version_dir(cfg, version.storage_key)
        assert (stored / "original").read_bytes() == PAGE
        assert "Report" not in str(stored), "user file names never become storage paths"
    assert stat.S_IMODE((cfg.data_dir / "blobs").stat().st_mode) & 0o077 == 0
    page = browser.get(f"/admin/files/{aid}").get_data(as_text=True)
    assert "is a draft" not in page and "Private" in page
    assert page.count(f'href="/admin/files/{aid}/shares/new"') == 2, "share button in the page head and on the links tab"
    assert "<title>Report Q3 · Easy Share</title>" in page and page.count('id="settings-heading"') == 1


def test_upload_each_supported_type(app, browser, owner):
    browser.login("owner@example.com")
    docx = make_zip({"[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>"})
    site = make_zip({"index.html": "<h1>site</h1>", "css/app.css": "h1{color:red}"})
    kinds = {
        "a.html": (PAGE, "html"), "b.zip": (site, "site"), "c.pdf": (b"%PDF-1.7\n%%EOF", "pdf"),
        "d.docx": (docx, "docx"), "e.png": (png_bytes(), "image"),
    }
    for name, (data, kind) in kinds.items():
        aid = artifact_id(upload(browser, name, data))
        with app.app_context():
            assert db.get(Artifact, aid).kind == kind
    assert "<h1>pasted</h1>" not in browser.get("/admin/files/").get_data(as_text=True)
    aid = artifact_id(browser.post("/admin/files/paste", {"name": "Pasted", "html": "<h1>pasted</h1>"}))
    with app.app_context():
        assert db.get(Artifact, aid).kind == "html"


@pytest.mark.parametrize(
    "name,data",
    [
        ("tool.exe", b"MZ\x90\x00"),
        ("page.html", b"MZ\x90\x00\x03\x00\x00\x00"),
        ("page.html", b"PK\x03\x04 not really html"),
        ("doc.pdf", b"<html>not a pdf</html>"),
        ("pic.png", b"<svg onload=alert(1)>"),
        ("pic.jpg", png_bytes()),
        ("vector.svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
        ("site.zip", b"this is not a zip"),
        ("empty.html", b""),
        ("macro.docx", make_zip({"[Content_Types].xml": "x", "word/document.xml": "x", "word/vbaProject.bin": "x"})),
    ],
)
def test_bad_uploads_rejected_without_leftovers(app, cfg, browser, owner, name, data):
    browser.login("owner@example.com")
    response = upload(browser, name, data)
    assert response.status_code == 200
    assert 'class="queue-item failed"' in response.get_data(as_text=True)
    with app.app_context():
        assert db.scalar(select(Artifact)) is None
    assert storage_is_clean(cfg)


def test_oversized_upload_rejected(cfg, monkeypatch):
    monkeypatch.setattr(uploads, "MIB", 10)  # 100 "MB" limit becomes 1000 bytes
    with pytest.raises(ValidationError) as error:
        uploads.ingest(cfg, "big.html", io.BytesIO(b"x" * 2000))
    assert error.value.key == "upload.error.too_large"
    assert storage_is_clean(cfg)


@pytest.mark.parametrize(
    "entries,modes,key",
    [
        ({"index.html": "x", "../escape.html": "x"}, None, "upload.error.zip_path"),
        ({"index.html": "x", "a/../../escape.html": "x"}, None, "upload.error.zip_path"),
        ({"index.html": "x", "/etc/passwd": "x"}, None, "upload.error.zip_path"),
        ({"index.html": "x", "a\\b.html": "x"}, None, "upload.error.zip_path"),
        ({"index.html": "x", "C:/x.html": "x"}, None, "upload.error.zip_path"),
        ({"index.html": "x", "link": "/etc/passwd"}, {"link": stat.S_IFLNK | 0o777}, "upload.error.zip_special"),
        ({"index.html": "x", "fifo": ""}, {"fifo": stat.S_IFIFO | 0o644}, "upload.error.zip_special"),
        ({"index.html": "x", "Index.HTML": "y"}, None, "upload.error.zip_duplicate"),
        ({"index.html": "x", "inner.zip": "PK"}, None, "upload.error.zip_nested"),
        ({"index.html": "x", "a": "file", "a/b.html": "inside"}, None, "upload.error.zip_duplicate"),
        ({"index.html": "x", "shell.php": "<?php ?>"}, None, "upload.error.zip_executable"),
        ({"index.html": "x", ".htaccess": "Options +ExecCGI"}, None, "upload.error.zip_executable"),
        ({"index.html": "x", "bomb.bin": b"\0" * (30 * 1024 * 1024)}, None, "upload.error.zip_bomb"),
        ({"a.html": "x", "b.html": "y"}, None, "upload.error.no_entry"),
        ({"readme.txt": "x"}, None, "upload.error.no_entry"),
    ],
)
def test_hostile_archives_rejected(cfg, tmp_path, entries, modes, key):
    with pytest.raises(ValidationError) as error:
        uploads.ingest(cfg, "site.zip", io.BytesIO(make_zip(entries, modes)))
    assert error.value.key == key
    assert storage_is_clean(cfg)
    assert not (cfg.data_dir.parent / "escape.html").exists()


def test_archive_entry_limit(cfg, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_ZIP_ENTRIES", 5)
    entries = {f"p{i}.txt": "x" for i in range(6)} | {"index.html": "x"}
    with pytest.raises(ValidationError) as error:
        uploads.ingest(cfg, "site.zip", io.BytesIO(make_zip(entries)))
    assert error.value.key == "upload.error.zip_entries"


def test_declared_size_cannot_hide_real_size(cfg, monkeypatch):
    monkeypatch.setattr(uploads, "MAX_UNCOMPRESSED", 1000)
    data = make_zip({"index.html": "x" * 5000})
    with pytest.raises(ValidationError):
        uploads.ingest(cfg, "site.zip", io.BytesIO(data))
    assert storage_is_clean(cfg)


def test_site_archive_with_wrapper_folder_and_entry_choice(cfg):
    wrapped = make_zip({"dist/index.html": "<h1>x</h1>", "dist/assets/app.js": "1", "__MACOSX/dist/._index.html": "junk"})
    result = uploads.ingest(cfg, "site.zip", io.BytesIO(wrapped))
    bundle = uploads.version_dir(cfg, result.storage_key) / "bundle"
    assert result.entry_path == "index.html"
    assert sorted(p.name for p in bundle.rglob("*") if p.is_file()) == ["app.js", "index.html"]

    chosen = uploads.ingest(cfg, "site.zip", io.BytesIO(make_zip({"a.html": "x", "docs/start.html": "y"})),
                            entry_path="docs/start.html")
    assert chosen.entry_path == "docs/start.html"
    with pytest.raises(ValidationError):
        uploads.ingest(cfg, "site.zip", io.BytesIO(make_zip({"a.html": "x", "b.css": "y"})), entry_path="b.css")


def test_compatibility_notes(cfg):
    html = b'<script src="https://cdn.example/x.js"></script><script type="module">fetch("/a");localStorage.x=1</script>'
    result = uploads.ingest(cfg, "page.html", io.BytesIO(html))
    assert {"external", "module", "network", "storage"} <= set(result.warnings)
    assert uploads.ingest(cfg, "plain.html", io.BytesIO(b"<h1>plain</h1>")).warnings == []


# --- Isolation: content origin ------------------------------------------------------

def test_content_requires_valid_lease(app, cfg, browser, owner, content):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", PAGE))
    with app.app_context():
        key = db.get(Artifact, aid).versions[0].storage_key
    guesses = ["/", "/c/", "/c/x/", "/c/x/index.html", f"/c/{key}/index.html", f"/blobs/{key[:2]}/{key}/original",
               f"/static/{key}", f"/{aid}", f"/c/{aid}/index.html"]
    for path in guesses:
        assert content.get(path, base_url=CONTENT).status_code == 404, path
    for path in (f"/blobs/{key[:2]}/{key}/original", f"/static/blobs/{key}", f"/c/{key}/index.html"):
        assert browser.get(path).status_code == 404, "the trusted origin never serves uploaded bytes"


def test_content_served_sandboxed_and_never_evaluated(app, browser, owner, content):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", PAGE))
    path = frame_url(browser, aid)
    response = content.get(path, base_url=CONTENT)
    assert response.status_code == 200
    assert response.get_data() == PAGE, "bytes are served as uploaded; template syntax is not evaluated"
    csp = response.headers["Content-Security-Policy"]
    for directive in ("default-src 'none'", "connect-src 'none'", "form-action 'none'", "base-uri 'none'",
                      "object-src 'none'", "frame-src 'none'", "worker-src 'none'",
                      "frame-ancestors https://app.test", "sandbox allow-scripts"):
        assert directive in csp
    assert "allow-same-origin" not in csp and "unsafe-eval" not in csp
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert "Set-Cookie" not in response.headers


def test_content_origin_has_no_admin_and_checks_host(app, browser, owner, content):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", PAGE))
    path = frame_url(browser, aid)
    for admin_path in ("/login", "/admin/", "/admin/files/", "/static/css/app.css"):
        assert content.get(admin_path, base_url=CONTENT).status_code == 404
    assert content.post(path, base_url=CONTENT).status_code == 404
    assert content.get(path, base_url=APP).status_code == 404, "wrong host"
    assert browser.get(path).status_code == 404, "lease URLs do not work on the trusted origin"


def test_lease_is_scoped_to_one_version(app, browser, owner, content):
    browser.login("owner@example.com")
    site = make_zip({"index.html": "<h1>one</h1>", "assets/app.js": "console.log(1)", "sub/page.html": "sub"})
    first = artifact_id(upload(browser, "one.zip", site))
    second = artifact_id(upload(browser, "secret.html", b"<h1>secret two</h1>"))
    lease_path = frame_url(browser, first)
    base = lease_path.rsplit("/", 1)[0]
    with app.app_context():
        other_key = db.get(Artifact, second).versions[0].storage_key

    assert content.get(f"{base}/assets/app.js", base_url=CONTENT).headers["Content-Type"].startswith("text/javascript")
    assert content.get(f"{base}/sub/page.html", base_url=CONTENT).get_data() == b"sub"
    assert content.get(f"{base}/sub/", base_url=CONTENT).status_code == 404
    for escape in ("../original", "..%2foriginal", "%2e%2e/original", "assets/../../original",
                   f"../../{other_key[:2]}/{other_key}/bundle/index.html",
                   f"..%2f..%2f{other_key[:2]}%2f{other_key}%2fbundle%2findex.html", "assets\\..\\..\\original",
                   "/etc/passwd", "missing.html"):
        response = content.get(f"{base}/{escape}", base_url=CONTENT)
        assert response.status_code == 404, escape
        assert b"secret two" not in response.get_data()


def test_lease_expires_and_heartbeat_extends_it(app, browser, owner, content):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", PAGE))
    start = clock.now()
    clock.set_clock(lambda: start)
    html = browser.get(f"/admin/files/{aid}/preview").get_data(as_text=True)
    path = re.search(r'src="https://content\.test(/c/[^"]+)"', html).group(1)
    renew = re.search(r'data-renew-url="([^"]+)"', html).group(1)
    csrf = re.search(r'data-csrf="([0-9a-f]+)"', html).group(1)

    clock.set_clock(lambda: start + timedelta(minutes=4))
    assert browser.client.post(renew, base_url=APP).status_code == 403, "heartbeat needs the CSRF token"
    assert browser.client.post(renew, base_url=APP, headers={"X-CSRF-Token": csrf, "Origin": APP}).status_code == 200
    clock.set_clock(lambda: start + timedelta(minutes=8))
    assert content.get(path, base_url=CONTENT).status_code == 200, "renewed lease is still valid"
    clock.set_clock(lambda: start + timedelta(minutes=14))
    assert content.get(path, base_url=CONTENT).status_code == 404, "lease expired"
    assert browser.client.post(renew, base_url=APP, headers={"X-CSRF-Token": csrf, "Origin": APP}).status_code == 410


def test_lease_dies_with_session_or_account(app, browser, make_user, content):
    pub = make_user("pub@example.com")
    publisher = Browser(app)
    publisher.login("pub@example.com")
    aid = artifact_id(upload(publisher, "page.html", PAGE))
    path = frame_url(publisher, aid)
    assert content.get(path, base_url=CONTENT).status_code == 200

    publisher.post("/logout", form_page="/admin/")
    assert content.get(path, base_url=CONTENT).status_code == 404
    assert content.head(path, base_url=CONTENT).status_code == 404
    assert content.get(path, base_url=CONTENT, headers={"Range": "bytes=0-10"}).status_code == 404

    publisher.login("pub@example.com")
    path = frame_url(publisher, aid)
    assert content.get(path, base_url=CONTENT).status_code == 200
    browser.login("owner@example.com")
    browser.post(f"/admin/users/{pub.id}/suspend", form_page="/admin/users")
    assert content.get(path, base_url=CONTENT).status_code == 404


def test_image_preview_and_unsupported_preview(app, browser, owner, content):
    browser.login("owner@example.com")
    image = artifact_id(upload(browser, "pic.png", png_bytes()))
    path = frame_url(browser, image)
    wrapper = content.get(path, base_url=CONTENT)
    # Pictures open in our own page that fits them to the frame; the bytes come from "file".
    assert path.endswith("/__image") and wrapper.headers["Content-Type"].startswith("text/html")
    assert '<img src="file" alt="">' in wrapper.get_data(as_text=True)
    assert "sandbox" in wrapper.headers["Content-Security-Policy"]
    assert 'class="dark"' in content.get(path + "?theme=dark", base_url=CONTENT).get_data(as_text=True)
    assert "onerror" not in content.get(path + '?theme="><img onerror=x>', base_url=CONTENT).get_data(as_text=True)
    response = content.get(path.replace("/__image", "/file"), base_url=CONTENT)
    assert response.status_code == 200 and response.headers["Content-Type"] == "image/png"
    assert "sandbox" in response.headers["Content-Security-Policy"]
    preview_page = browser.get(f"/admin/files/{image}/preview").get_data(as_text=True)
    assert "viewer-stage-framed" in preview_page and "data-viewer-fullscreen" in preview_page

    # The file page shows a live preview too, and a folder page has the same action buttons.
    detail = browser.get(f"/admin/files/{image}").get_data(as_text=True)
    assert re.search(r'<iframe class="preview-frame" src="https://content\.test/c/[^"]+/__image" sandbox="allow-scripts"', detail)

    docx = artifact_id(upload(browser, "doc.docx", make_zip({"[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>"})))
    page = browser.get(f"/admin/files/{docx}/preview").get_data(as_text=True)
    assert "<iframe" not in page and "not available" in page
    assert "<iframe" not in browser.get(f"/admin/files/{docx}").get_data(as_text=True)


def test_folder_pages_have_file_action_buttons(app, browser, owner):
    from easyshare.services import folders

    with app.app_context():
        folder = folders.create(db.merge(owner), "Packs")
        sub = folders.create(db.merge(owner), "Inner", parent=folder)
        db.commit()
        folder_id, sub_id = folder.id, sub.id
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", PAGE, folder_id=sub_id))
    top = browser.get(f"/admin/folders/{folder_id}").get_data(as_text=True)
    assert 'aria-label="Share Inner"' in top and "Delete folder</button>" in top, "Share is a button, the rest is in More"
    inner = browser.get(f"/admin/folders/{sub_id}").get_data(as_text=True)
    assert 'aria-label="More actions for ' in inner
    for label in ("Preview</a>", "Download original</a>", "Move to trash</button>"):
        assert label in inner
    assert f"/admin/files/{aid}/preview" in inner


def test_pdf_is_shown_by_a_viewer_inside_the_sandbox(app, browser, owner, content):
    browser.login("owner@example.com")
    pdf = artifact_id(upload(browser, "doc.pdf", b"%PDF-1.7\n%%EOF"))
    path = frame_url(browser, pdf)
    assert path.endswith("/__viewer")
    page = content.get(path, base_url=CONTENT)
    csp = page.headers["Content-Security-Policy"]
    lease = path.rsplit("/", 1)[0]
    assert page.status_code == 200 and "sandbox allow-scripts" in csp and "default-src 'none'" in csp
    assert f"connect-src https://content.test{lease}/file;" in csp, "the viewer may fetch this one document only"
    assert "unsafe-eval" not in csp and "allow-same-origin" not in csp
    assert b"pdf.js" in page.get_data() and b"%PDF" not in page.get_data()
    document = content.get(f"{lease}/file", base_url=CONTENT)
    assert document.headers["Content-Type"] == "application/pdf" and "connect-src 'none'" in document.headers["Content-Security-Policy"]
    for asset in ("/_pdfjs/pdf.min.mjs", "/_pdfjs/pdf.worker.min.mjs", "/_viewer/pdf.js", "/_viewer/pdf.css"):
        response = content.get(asset, base_url=CONTENT)
        assert response.status_code == 200 and "sandbox" in response.headers["Content-Security-Policy"], asset
        assert browser.get(asset).status_code == 404, "viewer assets exist only on the content origin"
    assert content.get("/_pdfjs/../../config.py", base_url=CONTENT).status_code == 404
    assert content.get("/c/not-a-lease/__viewer", base_url=CONTENT).status_code == 404
    html = artifact_id(upload(browser, "page.html", PAGE))
    assert content.get(frame_url(browser, html).rsplit("/", 1)[0] + "/__viewer", base_url=CONTENT).status_code == 404


# --- Ownership -----------------------------------------------------------------------

def test_publisher_cannot_touch_other_users_files(app, browser, make_user, content):
    make_user("alice@example.com")
    make_user("bob@example.com")
    make_user("admin@example.com", role="admin")
    alice, bob, admin = Browser(app), Browser(app), Browser(app)
    alice.login("alice@example.com")
    bob.login("bob@example.com")
    admin.login("admin@example.com")
    aid = artifact_id(upload(alice, "alice.html", PAGE))
    bobs = artifact_id(upload(bob, "bob.html", b"<h1>bob</h1>"))
    with app.app_context():
        vid = db.get(Artifact, aid).versions[0].id
        bob_vid = db.get(Artifact, bobs).versions[0].id

    assert "alice" not in bob.get("/admin/files/").get_data(as_text=True)
    for path in (f"/admin/files/{aid}", f"/admin/files/{aid}/preview", f"/admin/files/{aid}/download",
                 f"/admin/files/{aid}/preview?version={vid}"):
        assert bob.get(path).status_code == 404, path
    assert bob.post(f"/admin/files/{aid}/versions/{vid}/publish", form_page="/admin/files/").status_code == 404
    assert bob.post(f"/admin/files/{aid}/versions", {"file": (io.BytesIO(PAGE), "x.html")},
                    form_page="/admin/files/", content_type="multipart/form-data").status_code == 404
    # A version ID from another file cannot be reached through one's own file.
    assert bob.get(f"/admin/files/{bobs}/preview?version={vid}").status_code == 404
    assert bob.get(f"/admin/files/{bobs}/download?version={vid}").status_code == 404
    assert bob.post(f"/admin/files/{bobs}/versions/{vid}/publish", form_page="/admin/files/").status_code == 404
    assert alice.post(f"/admin/files/{aid}/versions/{bob_vid}/publish", form_page="/admin/files/").status_code == 404
    with app.app_context():
        assert db.get(Artifact, aid).current_version_id == vid, "nothing changed"
        assert len(db.get(Artifact, aid).versions) == 1

    assert admin.get(f"/admin/files/{aid}").status_code == 200
    assert "alice" in admin.get("/admin/files/").get_data(as_text=True)
    assert browser.get(f"/admin/files/{aid}").status_code == 302, "signed out"


def test_renew_is_bound_to_the_issuing_session(app, browser, owner):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", PAGE))
    html = browser.get(f"/admin/files/{aid}/preview").get_data(as_text=True)
    renew = re.search(r'data-renew-url="([^"]+)"', html).group(1)
    other = Browser(app)
    other.login("owner@example.com")
    assert other.post(renew, form_page="/admin/files/").status_code == 404


# --- Versions -------------------------------------------------------------------------

def test_publish_replace_and_rollback(app, cfg, browser, owner, content):
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "page.html", b"<h1>one</h1>"))
    with app.app_context():
        v1 = db.get(Artifact, aid).versions[0].id
        assert db.get(Artifact, aid).current_version_id == v1, "the first upload is published at once"

    browser.post(f"/admin/files/{aid}/versions", {"file": (io.BytesIO(b"<h1>two</h1>"), "new.html")},
                 form_page=f"/admin/files/{aid}", content_type="multipart/form-data")
    with app.app_context():
        artifact = db.get(Artifact, aid)
        v2 = artifact.versions[0]
        assert v2.number == 2 and v2.state == "published"
        assert artifact.current_version_id == v2.id, "a new version is live at once, as in any file drive"
        v1_bytes = (uploads.version_dir(cfg, db.get(Version, v1).storage_key) / "original").read_bytes()
        assert v1_bytes == b"<h1>one</h1>", "older bytes are kept, never overwritten"
        v2 = v2.id
    assert content.get(frame_url(browser, aid, v1), base_url=CONTENT).get_data() == b"<h1>one</h1>"
    assert content.get(frame_url(browser, aid, v2), base_url=CONTENT).get_data() == b"<h1>two</h1>"

    browser.post(f"/admin/files/{aid}/versions/{v1}/publish", form_page=f"/admin/files/{aid}")
    with app.app_context():
        assert db.get(Artifact, aid).current_version_id == v1
        events = [e.event_type for e in db.scalars(select(ActivityEvent).where(ActivityEvent.artifact_id == aid)
                                                   .order_by(ActivityEvent.occurred_at))]
        assert events.count("version.published") == 2 and "version.rolled_back" in events

    response = browser.post(f"/admin/files/{aid}/versions", {"file": (io.BytesIO(png_bytes()), "x.png")},
                            form_page=f"/admin/files/{aid}", content_type="multipart/form-data", follow_redirects=True)
    assert "same type" in response.get_data(as_text=True)
    with app.app_context():
        assert len(db.get(Artifact, aid).versions) == 2
        assert len(list((cfg.data_dir / "blobs").rglob("original"))) == 2, "rejected version left no files"


def test_download_is_attachment_only(app, browser, owner):
    browser.login("owner@example.com")
    assert uploads.clean_name("../../evil\r\nX-Injected: 1.html") == "evilX-Injected: 1.html"
    assert uploads.clean_name("C:\\Users\\x\\report.html") == "report.html"
    aid = artifact_id(upload(browser, 'report ü.html', PAGE))
    with app.app_context():
        version = db.get(Artifact, aid).versions[0]
        version.original_name = "evil\r\nX-Injected: 1.html"  # even a hostile stored name must stay harmless
        db.commit()
    response = browser.get(f"/admin/files/{aid}/download")
    assert response.status_code == 200 and response.get_data() == PAGE
    assert response.headers["Content-Disposition"].startswith("attachment")
    assert response.headers["Content-Type"] == "application/octet-stream"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "X-Injected" not in response.headers
    assert "\r" not in response.headers["Content-Disposition"] and "\n" not in response.headers["Content-Disposition"]
