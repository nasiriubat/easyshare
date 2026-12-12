import csv
import io
import json
import re
from datetime import timedelta

import pytest
import yaml
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import API_SCOPES, ActivityEvent, ApiToken, Artifact, Share, User
from easyshare.openapi import build
from easyshare.services import artifacts, tokens

from .conftest import APP, PASSWORD, Browser
from .test_files import PAGE, artifact_id, upload

API = "/api/v1"


def make_token(app, email="owner@example.com", scopes=API_SCOPES, days=90):
    with app.app_context():
        user = db.scalar(select(User).where(User.email_norm == email))
        _token, raw = tokens.create(user, "test", list(scopes), days)
        db.commit()
        return raw


class Api:
    def __init__(self, app, token):
        self.client, self.token = app.test_client(), token

    def call(self, method, path, **kw):
        headers = kw.pop("headers", {})
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return self.client.open(API + path, method=method, base_url=APP, headers=headers, **kw)

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, **kw):
        return self.call("POST", path, **kw)


@pytest.fixture()
def api(app, owner):
    return Api(app, make_token(app))


def new_file(api, html="<h1>api</h1>", name="From API", publish=True):
    """An upload is live at once; `publish` is kept so older calls read the same."""
    created = api.post("/files", json={"name": name, "html": html})
    assert created.status_code == 201, created.get_data(as_text=True)
    data = created.get_json()
    assert data["file"]["published"] is True and data["version"]["current"] is True
    return data["file"]["id"], data["version"]["id"]


# --- Authentication ---------------------------------------------------------------------

def test_api_needs_a_token_and_never_accepts_a_browser_session(app, browser, owner):
    browser.login("owner@example.com")
    assert browser.get("/admin/files/").status_code == 200
    response = browser.get(API + "/files")
    assert response.status_code == 401 and response.get_json()["error"]["code"] == "unauthorized"
    created = browser.client.post(API + "/files", base_url=APP, json={"name": "x", "html": "<p>x</p>"})
    assert created.status_code == 401
    with app.app_context():
        assert db.scalar(select(Artifact)) is None

    anonymous = Api(app, None)
    for bad in (None, "es_wrong", "not-a-token"):
        anonymous.token = bad
        assert anonymous.get("/files").status_code == 401
    assert anonymous.get("/nope").status_code in (401, 404)
    assert anonymous.get("/files").headers["Content-Type"].startswith("application/json")


def test_expired_revoked_and_suspended_tokens(app, browser, owner, make_user):
    raw = make_token(app, days=1)
    api = Api(app, raw)
    assert api.get("/files").status_code == 200
    with app.app_context():
        row = db.scalar(select(ApiToken))
        assert raw not in (row.token_hash + row.token_prefix + row.scopes_json), "only a digest and a short prefix are stored"
    start = clock.now()
    clock.set_clock(lambda: start + timedelta(days=1, seconds=1))
    assert api.get("/files").status_code == 401
    clock.set_clock(None)

    pub = make_user("pub@example.com")
    pub_api = Api(app, make_token(app, "pub@example.com"))
    assert pub_api.get("/files").status_code == 200
    browser.login("owner@example.com")
    browser.post(f"/admin/users/{pub.id}/suspend", form_page="/admin/users")
    assert pub_api.get("/files").status_code == 401, "suspension ends API access at once"

    browser.post(f"/admin/api/tokens/{row.id}/revoke", form_page="/admin/api")
    assert Api(app, make_token(app)).get("/files").status_code == 200
    with app.app_context():
        assert db.get(ApiToken, row.id).revoked_at is not None


def test_scopes_narrow_what_a_token_can_do(app, owner):
    full = Api(app, make_token(app))
    fid, vid = new_file(full, publish=False)
    reader = Api(app, make_token(app, scopes=["files:read"]))
    assert reader.get(f"/files/{fid}").status_code == 200
    denied = [
        reader.post("/files", json={"name": "x", "html": "<p>x</p>"}),
        reader.post(f"/files/{fid}/versions/{vid}/publish", json={}),
        reader.post(f"/files/{fid}/versions", json={"html": "<p>v2</p>"}),
        reader.get("/shares"),
        reader.post(f"/files/{fid}/shares", json={"label": "x", "mode": "pin", "pin_strategy": "shared"}),
        reader.call("DELETE", f"/files/{fid}"),
        reader.get(f"/files/{fid}/activity"),
    ]
    assert all(r.status_code == 403 and r.get_json()["error"]["code"] == "insufficient_scope" for r in denied)
    with app.app_context():
        assert db.get(Artifact, fid).current_version_id == vid and db.get(Artifact, fid).trashed_at is None
        assert len(db.get(Artifact, fid).versions) == 1

    # Replacing a file changes what its links show, so it also needs versions:publish.
    writer = Api(app, make_token(app, scopes=["files:read", "files:write"]))
    refused = writer.post(f"/files/{fid}/versions", json={"html": "<p>v2</p>"})
    assert refused.status_code == 403 and refused.get_json()["error"]["code"] == "insufficient_scope"


def test_token_cannot_exceed_its_owner(app, owner, make_user):
    make_user("pub@example.com")
    owner_api, pub_api = Api(app, make_token(app)), Api(app, make_token(app, "pub@example.com"))
    fid, vid = new_file(owner_api)
    link = owner_api.post(f"/files/{fid}/shares", json={"label": "L", "mode": "pin", "pin_strategy": "shared"}).get_json()["link"]
    for response in (
        pub_api.get(f"/files/{fid}"), pub_api.get(f"/files/{fid}/versions"), pub_api.call("DELETE", f"/files/{fid}"),
        pub_api.post(f"/files/{fid}/versions/{vid}/publish", json={}), pub_api.get(f"/shares/{link['id']}"),
        pub_api.post(f"/shares/{link['id']}/revoke"), pub_api.get(f"/shares/{link['id']}/recipients"),
        pub_api.get(f"/files/{fid}/activity"), pub_api.get(f"/shares/{link['id']}/qr"),
        pub_api.post(f"/files/{fid}/shares", json={"label": "x", "mode": "pin", "pin_strategy": "shared"}),
    ):
        assert response.status_code == 404, response.get_data(as_text=True)
    assert pub_api.get("/files").get_json()["total"] == 0 and pub_api.get("/shares").get_json()["total"] == 0
    with app.app_context():
        assert db.get(Share, link["id"]).revoked_at is None


# --- Files, versions, links ------------------------------------------------------------------

def test_upload_publish_share_revoke_round_trip(app, api):
    upload_response = api.post("/files", data={"file": (io.BytesIO(PAGE), "Report.html"), "description": "from a script"},
                               content_type="multipart/form-data")
    assert upload_response.status_code == 201
    file = upload_response.get_json()["file"]
    # Ready to share at once, and still private: nobody can open it without a link.
    assert file["name"] == "Report" and file["published"] is True and file["exposure"] == "private"
    assert upload_response.get_json()["version"]["current"] is True

    created = api.post(f"/files/{file['id']}/shares", json={
        "label": "Client review", "mode": "pin", "pin_strategy": "individual", "recipients": ["Anna", "Ben"],
        "viewing_mode": "preview_download", "expires_at": "2099-01-07T08:00:00Z"})
    assert created.status_code == 201
    payload = created.get_json()
    link, pins = payload["link"], payload["pins"]
    assert link["state"] == "active" and link["url"].startswith("https://app.test/s/") and link["expires_at"] == "2099-01-07T08:00:00Z"
    assert [p["label"] for p in pins["recipients"]] == ["Anna", "Ben"] and all(re.fullmatch(r"\d{8}", p["pin"]) for p in pins["recipients"])
    assert api.get(f"/files/{file['id']}").get_json()["exposure"] == "protected"

    again = json.dumps(api.get(f"/shares/{link['id']}").get_json()) + json.dumps(api.get(f"/shares/{link['id']}/recipients").get_json())
    assert all(p["pin"] not in again for p in pins["recipients"]), "PINs are returned once and never again"

    visitor = Browser(app)
    slug = link["url"].rsplit("/", 1)[1]
    assert visitor.post(f"/s/{slug}/pin", {"pin": pins["recipients"][0]["pin"]}, form_page=f"/s/{slug}").status_code == 302

    recipients = api.get(f"/shares/{link['id']}/recipients").get_json()["items"]
    assert recipients[0]["identity_verified_by_email"] is False
    assert api.call("DELETE", f"/shares/{link['id']}/recipients/{recipients[0]['id']}").get_json()["active"] is False
    assert 'class="gate-title' in visitor.get(f"/s/{slug}", follow_redirects=True).get_data(as_text=True)

    rotated = api.post(f"/shares/{link['id']}/rotate", json={"what": "url"}).get_json()["link"]
    assert rotated["url"] != link["url"] and visitor.get(f"/s/{slug}").status_code == 404
    assert api.post(f"/shares/{link['id']}/revoke").get_json()["state"] == "revoked"

    events = api.get(f"/files/{file['id']}/activity").get_json()["items"]
    assert {"artifact.created", "version.published", "share.created", "share.revoked"} <= {e["event"] for e in events}
    with app.app_context():
        assert db.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "share.created")).actor_type == "api"


def test_public_needs_flag_and_scope(app, owner):
    full = Api(app, make_token(app))
    limited = Api(app, make_token(app, scopes=[s for s in API_SCOPES if s != "shares:public"]))
    fid, _vid = new_file(full)
    assert limited.post(f"/files/{fid}/shares", json={"label": "P", "mode": "public", "confirm_public": True}).status_code == 403
    unconfirmed = full.post(f"/files/{fid}/shares", json={"label": "P", "mode": "public"})
    assert unconfirmed.status_code == 409 and unconfirmed.get_json()["error"]["code"] == "shares.public_confirm"
    assert full.post(f"/files/{fid}/shares", json={"label": "x"}).status_code == 422, "mode is always explicit"
    public = full.post(f"/files/{fid}/shares", json={"label": "P", "mode": "public", "confirm_public": True,
                                                    "version_policy": "latest"})
    assert public.status_code == 201 and full.get(f"/files/{fid}").get_json()["exposure"] == "public"

    # A new version goes live at once, so behind a public "latest" link it is a public act.
    unconfirmed = full.post(f"/files/{fid}/versions", json={"name": "ignored", "html": "<h1>v2</h1>"})
    assert unconfirmed.status_code == 409 and unconfirmed.get_json()["error"]["code"] == "files.public_confirm"
    no_scope = limited.post(f"/files/{fid}/versions", json={"html": "<h1>v2</h1>", "confirm_public": True})
    assert no_scope.status_code == 409
    assert len(full.get(f"/files/{fid}/versions").get_json()["items"]) == 1, "a refused version leaves nothing behind"
    confirmed = full.post(f"/files/{fid}/versions", json={"html": "<h1>v2</h1>", "confirm_public": True})
    assert confirmed.status_code == 201
    v2 = confirmed.get_json()
    assert v2["state"] == "published" and v2["current"] is True and v2["number"] == 2
    as_file = full.post(f"/files/{fid}/versions", data={"file": (io.BytesIO(b"<h1>v3</h1>"), "v3.html"), "confirm_public": "1"},
                        content_type="multipart/form-data")
    assert as_file.status_code == 201 and as_file.get_json()["number"] == 3


def test_validation_and_errors_are_uniform(app, api):
    fid, _vid = new_file(api)
    cases = [
        (api.post("/files", json={"name": "x"}), 422),
        (api.post("/files", json={"name": "x", "html": "<p>x</p>", "admin": True}), 422),
        (api.post("/files", data={"file": (io.BytesIO(b"MZ\x90\x00"), "tool.exe")}, content_type="multipart/form-data"), 422),
        (api.post(f"/files/{fid}/shares", json={"label": "x", "mode": "pin", "pin_strategy": "shared", "extra": 1}), 422),
        (api.post(f"/files/{fid}/shares", json={"label": "x", "mode": "pin", "pin_strategy": "shared", "expires_at": "soon"}), 422),
        (api.post(f"/files/{fid}/shares", json={"label": "x", "mode": "email", "recipients": ["a@example.com"]}), 422),
        (api.get("/files/does-not-exist"), 404),
        (api.get("/files?limit=abc"), 422),
        (api.call("PUT", "/files"), 405),
        (api.get("/unknown"), 404),
    ]
    for response, status in cases:
        assert response.status_code == status, response.get_data(as_text=True)
        error = response.get_json()["error"]
        assert set(error) == {"code", "message", "request_id"} and error["request_id"]
    with app.app_context():
        assert db.scalar(select(Share)) is None


def test_listing_is_paged_and_searchable(app, api):
    for index in range(5):
        new_file(api, name=f"Report {index}", publish=False)
    new_file(api, name="Budget", publish=False)
    first = api.get("/files?limit=2").get_json()
    assert first["total"] == 6 and len(first["items"]) == 2 and first["limit"] == 2
    assert api.get("/files?limit=500").get_json()["limit"] == 100
    assert [f["name"] for f in api.get("/files?q=budget").get_json()["items"]] == ["Budget"]


def test_trash_restore_and_folders_over_api(app, api):
    fid, _vid = new_file(api)
    link = api.post(f"/files/{fid}/shares", json={"label": "L", "mode": "pin", "pin_strategy": "shared"}).get_json()["link"]
    folder = api.post("/folders", json={"name": "Pack"}).get_json()
    assert api.call("PATCH", f"/files/{fid}", json={"folder_id": folder["id"], "name": "Renamed"}).get_json()["name"] == "Renamed"
    assert api.call("DELETE", f"/folders/{folder['id']}").status_code == 422, "folder is not empty"

    assert api.call("DELETE", f"/files/{fid}").get_json()["trashed"] is True
    assert api.get("/files").get_json()["total"] == 0
    assert api.get(f"/shares/{link['id']}").get_json()["state"] == "revoked"
    assert api.get(f"/files/{fid}/versions").status_code == 404
    assert api.post(f"/files/{fid}/restore").get_json()["trashed"] is False
    assert api.get(f"/shares/{link['id']}").get_json()["state"] == "revoked", "restore never revives links"
    assert api.call("PATCH", f"/files/{fid}", json={"folder_id": None}).status_code == 200
    assert api.call("DELETE", f"/folders/{folder['id']}").status_code == 204


def test_qr_code_holds_only_the_address(app, api):
    fid, _vid = new_file(api)
    created = api.post(f"/files/{fid}/shares", json={"label": "L", "mode": "pin", "pin_strategy": "shared"}).get_json()
    svg = api.get(f"/shares/{created['link']['id']}/qr")
    png = api.get(f"/shares/{created['link']['id']}/qr?format=png")
    assert svg.status_code == 200 and svg.headers["Content-Type"].startswith("image/svg+xml")
    assert png.get_data().startswith(b"\x89PNG") and api.get(f"/shares/{created['link']['id']}/qr?format=exe").status_code == 422
    assert created["pins"]["shared"].encode() not in svg.get_data()
    import segno
    expected = io.BytesIO()
    segno.make(created["link"]["url"], error="m").save(expected, kind="svg", scale=8, border=2)
    assert svg.get_data() == expected.getvalue(), "the code encodes exactly the link address"


def test_requests_are_rate_limited_per_token(app, api, monkeypatch):
    from easyshare.services import ratelimit

    real = ratelimit.blocked
    monkeypatch.setattr(ratelimit, "blocked", lambda pepper, key, limit, window: real(pepper, key, 3 if key.startswith("api:") else limit, window))
    assert [api.get("/files").status_code for _ in range(5)] == [200, 200, 200, 429, 429]
    assert api.get("/files").headers["Retry-After"] == "60"


# --- The document ------------------------------------------------------------------------------

def test_openapi_lists_exactly_the_routes_that_exist(app, api):
    spec = api.get("/openapi.json").get_json()
    documented = {(method.upper(), path) for path, item in spec["paths"].items() for method in item}
    actual = set()
    for rule in app.url_map.iter_rules():
        if rule.endpoint.startswith("api."):
            path = re.sub(r"<(?:[^:>]+:)?([^>]+)>", r"{\1}", rule.rule)[len(API):]
            actual |= {(m, path) for m in rule.methods - {"HEAD", "OPTIONS"}}
    assert documented == actual
    assert yaml.safe_load(api.get("/openapi.yaml").get_data(as_text=True)) == spec == json.loads(json.dumps(build(APP)))
    assert spec["servers"][0]["url"] == "https://app.test/api/v1"
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            assert operation["security"] and "401" in operation["responses"], (method, path)
    refs = set(re.findall(r'"#/components/schemas/([A-Za-z]+)"', json.dumps(spec)))
    assert refs <= set(spec["components"]["schemas"])


def test_api_page_tokens_and_download(app, browser, owner, make_user):
    assert browser.get("/admin/api").status_code == 302
    assert browser.get("/admin/api/openapi.json").status_code == 302, "signed out: no document"
    make_user("pub@example.com")
    for email in ("owner@example.com", "pub@example.com"):
        user = Browser(app)
        user.login(email)
        page = user.get("/admin/api")
        html = page.get_data(as_text=True)
        assert page.status_code == 200 and 'id="swagger"' in html
        assert "//" not in re.sub(r"https://app\.test", "", " ".join(re.findall(r'(?:src|href)="([^"]+)"', html))), "no external assets"
        download = user.get("/admin/api/openapi.json?download=1")
        assert download.headers["Content-Disposition"] == 'attachment; filename="easyshare-openapi.json"'
        assert download.get_json() == build(APP)
        assert yaml.safe_load(user.get("/admin/api/openapi.yaml?download=1").get_data(as_text=True)) == build(APP)

    browser.login("owner@example.com")
    created = browser.post("/admin/api/tokens", {"label": "CI", "days": "30", "scopes": ["files:read", "shares:read"], "current_password": PASSWORD},
                           form_page="/admin/api")
    raw = re.search(r'id="new-token" value="(es_[A-Za-z0-9_-]+)"', created.get_data(as_text=True)).group(1)
    assert Api(app, raw).get("/files").status_code == 200 and Api(app, raw).get("/files/x/activity").status_code == 403
    assert raw not in browser.get("/admin/api").get_data(as_text=True), "the token is shown once"
    assert browser.post("/admin/api/tokens", {"label": "none", "days": "30", "current_password": PASSWORD}, form_page="/admin/api").status_code == 422
    assert browser.post("/admin/api/tokens", {"label": "bad", "days": "30", "scopes": ["root"], "current_password": PASSWORD}, form_page="/admin/api").status_code == 422

    other = Browser(app)
    other.login("pub@example.com")
    with app.app_context():
        token_id = db.scalar(select(ApiToken.id).where(ApiToken.label == "CI"))
    assert other.post(f"/admin/api/tokens/{token_id}/revoke", form_page="/admin/api").status_code == 404
    assert "CI" not in other.get("/admin/api").get_data(as_text=True)


# --- Trash, activity and QR in the browser ----------------------------------------------------

def test_trash_pages(app, cfg, browser, owner, make_user):
    make_user("bob@example.com")
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "zebra-report.html", PAGE))
    with app.app_context():
        artifact = db.get(Artifact, aid)
        artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()
        key = artifact.versions[0].storage_key
    api = Api(app, make_token(app))
    slug = api.post(f"/files/{aid}/shares", json={"label": "L", "mode": "public", "confirm_public": True}).get_json()["link"]["url"].rsplit("/", 1)[1]
    visitor = Browser(app)
    assert visitor.get(f"/s/{slug}", follow_redirects=True).status_code == 200

    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.post(f"/admin/files/{aid}/trash", form_page="/admin/files/").status_code == 404
    browser.post(f"/admin/files/{aid}/trash", form_page=f"/admin/files/{aid}")
    assert visitor.get(f"/s/{slug}", follow_redirects=True).status_code == 404, "links die immediately"
    assert browser.get(f"/admin/files/{aid}").status_code == 404 and browser.get(f"/admin/files/{aid}/preview").status_code == 404
    assert "zebra-report" in browser.get("/admin/trash").get_data(as_text=True) and "zebra-report" not in bob.get("/admin/trash").get_data(as_text=True)
    assert bob.post(f"/admin/trash/{aid}/purge", form_page="/admin/trash").status_code == 404

    browser.post(f"/admin/trash/{aid}/restore", form_page="/admin/trash")
    assert browser.get(f"/admin/files/{aid}").status_code == 200
    assert visitor.get(f"/s/{slug}", follow_redirects=True).status_code == 404, "restored files stay private"
    assert browser.post(f"/admin/trash/{aid}/purge", form_page="/admin/trash").status_code == 404, "only trashed files can be purged"

    browser.post(f"/admin/files/{aid}/trash", form_page=f"/admin/files/{aid}")
    browser.post(f"/admin/trash/{aid}/purge", form_page="/admin/trash")
    with app.app_context():
        assert db.get(Artifact, aid) is None and db.scalar(select(Share)) is None
        assert db.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "artifact.purged")) is not None, "history survives"
    assert not list((cfg.data_dir / "blobs").rglob(key)), "stored bytes are removed"


def test_activity_page_scope_filters_and_safe_csv(app, cfg, browser, owner, make_user):
    make_user("bob@example.com")
    browser.login("owner@example.com")
    aid = artifact_id(upload(browser, "=HYPERLINK(evil).html", PAGE))
    with app.app_context():
        artifact = db.get(Artifact, aid)
        artifacts.publish(db.merge(owner), artifact, artifact.versions[0])
        db.commit()
    api = Api(app, make_token(app))
    created = api.post(f"/files/{aid}/shares", json={"label": "+SUM(1)", "mode": "pin", "pin_strategy": "individual",
                                                    "recipients": ["@anna"]}).get_json()
    slug = created["link"]["url"].rsplit("/", 1)[1]
    visitor = Browser(app)
    visitor.post(f"/s/{slug}/pin", {"pin": "00000000"}, form_page=f"/s/{slug}")
    visitor.post(f"/s/{slug}/pin", {"pin": created["pins"]["recipients"][0]["pin"]}, form_page=f"/s/{slug}")
    visitor.get(f"/s/{slug}", follow_redirects=True)

    page = browser.get("/admin/activity").get_data(as_text=True)
    assert "share.opened" in page and "name not verified" in page and "email verified" not in page
    denied = browser.get("/admin/activity?result=denied").get_data(as_text=True)
    assert "bad_pin" in denied and "share.opened" not in denied
    assert "auth.login" not in browser.get(f"/admin/activity?file={aid}&event=share.").get_data(as_text=True)

    bob = Browser(app)
    bob.login("bob@example.com")
    bobs = bob.get("/admin/activity").get_data(as_text=True)
    assert "share.opened" not in bobs and "HYPERLINK" not in bobs and "auth.login" in bobs
    assert "share.opened" not in bob.get(f"/admin/activity?file={aid}").get_data(as_text=True), "filters cannot widen scope"
    assert "share." not in bob.get("/admin/activity.csv").get_data(as_text=True)

    export = browser.get(f"/admin/activity.csv?file={aid}")
    assert export.headers["Content-Disposition"].startswith("attachment") and export.headers["Content-Type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(export.get_data(as_text=True))))
    assert rows[0][:3] == ["time_utc", "event", "result"]
    cells = [cell for row in rows[1:] for cell in row]
    assert "'=HYPERLINK(evil)" in cells and "'+SUM(1)" in cells and "'@anna" in cells
    assert not any(cell.startswith(("=", "+", "-", "@")) for cell in cells), "no cell can run as a formula"
    assert created["pins"]["recipients"][0]["pin"] not in export.get_data(as_text=True)
    with app.app_context():
        assert db.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "activity.exported")) is not None


def test_qr_download_in_the_browser(app, browser, owner, make_user):
    make_user("bob@example.com")
    api = Api(app, make_token(app))
    fid, _vid = new_file(api)
    link = api.post(f"/files/{fid}/shares", json={"label": "L", "mode": "pin", "pin_strategy": "shared"}).get_json()["link"]
    browser.login("owner@example.com")
    assert browser.get(f"/admin/shares/{link['id']}/qr.svg").headers["Content-Type"].startswith("image/svg+xml")
    png = browser.get(f"/admin/shares/{link['id']}/qr.png?download=1")
    assert png.get_data().startswith(b"\x89PNG") and "attachment" in png.headers["Content-Disposition"]
    assert "qr.svg" in browser.get(f"/admin/shares/{link['id']}").get_data(as_text=True)
    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.get(f"/admin/shares/{link['id']}/qr.svg").status_code == 404


# --- Review round two: public exposure always needs the flag and the public scope ------------

def test_no_public_exposure_without_the_public_scope(app, cfg, owner):
    full = Api(app, make_token(app))
    limited = Api(app, make_token(app, scopes=[s for s in API_SCOPES if s != "shares:public"]))
    fid, _vid = new_file(full, name="Sensitive")
    folder = full.post("/folders", json={"name": "Public pack"}).get_json()
    public = full.post(f"/folders/{folder['id']}/shares", json={"label": "Open", "mode": "public", "confirm_public": True}).get_json()["link"]

    # Lifting "never public" on a file that sits in a public folder.
    assert full.call("PATCH", f"/files/{fid}", json={"restricted_public": True}).status_code == 200
    assert full.call("PATCH", f"/files/{fid}", json={"folder_id": folder["id"]}).get_json()["exposure"] == "private"
    for api, body in ((limited, {"restricted_public": False}), (limited, {"restricted_public": False, "confirm_public": True}),
                      (full, {"restricted_public": False})):
        refused = api.call("PATCH", f"/files/{fid}", json=body)
        assert refused.status_code == 409 and refused.get_json()["error"]["code"] == "files.public_confirm"
    assert full.get(f"/files/{fid}").get_json()["exposure"] == "private"
    assert full.call("PATCH", f"/files/{fid}", json={"restricted_public": False, "confirm_public": True}).get_json()["exposure"] == "public"

    # Trash and restore: the file comes back private and outside the folder.
    limited.call("DELETE", f"/files/{fid}")
    restored = limited.post(f"/files/{fid}/restore").get_json()
    assert restored["exposure"] == "private" and restored["folder_id"] is None

    # Extending or widening a public link.
    for body in ({"never_expires": True}, {"viewing_mode": "download"}, {"label": "Renamed"}):
        assert limited.call("PATCH", f"/shares/{public['id']}", json=body).status_code == 403
    unconfirmed = full.call("PATCH", f"/shares/{public['id']}", json={"never_expires": True})
    assert unconfirmed.status_code == 409, "keeping something public for longer needs the flag as well as the scope"
    assert full.call("PATCH", f"/shares/{public['id']}", json={"never_expires": True, "confirm_public": True}).get_json()["expires_at"] is None


def test_wrong_json_types_are_422_not_500(app, api):
    fid, _vid = new_file(api)
    link = api.post(f"/files/{fid}/shares", json={"label": "L", "mode": "pin", "pin_strategy": "shared"}).get_json()["link"]
    cases = [
        api.call("PATCH", f"/files/{fid}", json={"name": 5}), api.call("PATCH", f"/files/{fid}", json={"description": ["x"]}),
        api.call("PATCH", f"/files/{fid}", json={"folder_id": {"a": 1}}), api.call("PATCH", f"/shares/{link['id']}", json={"label": 7}),
        api.call("PATCH", f"/shares/{link['id']}", json={"viewing_mode": []}), api.post("/folders", json={"name": 3}),
        api.post("/files", json={"name": 1, "html": "<p>x</p>"}),
    ]
    assert [r.status_code for r in cases] == [422] * len(cases)


def test_one_function_builds_a_share_input_from_an_api_body_or_a_form():
    from datetime import datetime

    from easyshare.services import ValidationError, shares

    when = datetime(2030, 1, 1)
    from_api = shares.share_input({"label": "L", "mode": "email", "recipients": ["a@example.com", {"email": "b@example.com"}],
                                   "watermark": True, "max_opens": 3, "expires_at": when, "unknown": 1})
    from_form = shares.share_input({"label": " L ", "mode": "email", "pin_strategy": "", "recipients": "a@example.com\nb@example.com",
                                    "viewing_mode": "", "version_policy": "", "watermark": "1", "confirm_public": False,
                                    "max_opens": " 3 ", "expires_at": when, "expiry": "custom"})
    assert from_api == from_form == shares.ShareInput(label="L", mode="email", recipients="a@example.com\nb@example.com",
                                                      watermark=True, max_opens=3, expires_at=when)
    assert shares.share_input({"mode": "pin", "max_opens": ""}).max_opens is None
    with pytest.raises(ValidationError):
        shares.share_input({"mode": "pin", "max_opens": "many"})
