import asyncio
import inspect
import os
import sys

import pytest
from sqlalchemy import select

from easyshare import mcp_server as mcp
from easyshare.db import db
from easyshare.models import ActivityEvent, Share

from .conftest import APP, Browser
from .test_api import API, make_token


class InProcess(mcp.Client):
    """The real client, with HTTP replaced by calls into the test application."""

    def __init__(self, app, token, root=None):
        super().__init__(APP, token, root)
        self.http = app.test_client()

    def _send(self, method, url, headers, data):
        response = self.http.open(url[len(APP):], method=method, base_url=APP, headers=headers, data=data)
        return response.status_code, response.get_data()


@pytest.fixture()
def agent(app, owner, tmp_path):
    root = tmp_path / "agent-files"
    root.mkdir()
    return InProcess(app, make_token(app), str(root))


def test_upload_publish_share_revoke_through_tools(app, agent):
    created = mcp.upload_html(agent, "Agent report", "<h1>from an agent</h1>")
    fid, vid = created["file"]["id"], created["version"]["id"]
    # Ready to share at once, and private until there is a link.
    assert created["file"]["exposure"] == "private" and created["file"]["published"] is True
    link = mcp.create_share_link(agent, "For the client", "pin", artifact_id=fid, pin_strategy="shared", watermark=True)
    assert link["link"]["state"] == "active" and len(link["pins"]["shared"]) == 8 and link["link"]["watermark"] is True
    assert link["pins"]["shared"] not in str(mcp.list_share_links(agent, artifact_id=fid)), "PINs are never listed"

    slug = link["link"]["url"].rsplit("/", 1)[1]
    visitor = Browser(app)
    assert visitor.post(f"/s/{slug}/pin", {"pin": link["pins"]["shared"]}, form_page=f"/s/{slug}").status_code == 302
    visitor.get(f"/s/{slug}", follow_redirects=True)

    assert mcp.update_share_link(agent, link["link"]["id"], label="Renamed", viewing_mode="download")["label"] == "Renamed"
    detail = mcp.get_artifact(agent, fid)
    assert detail["file"]["exposure"] == "protected" and detail["versions"][0]["id"] == vid
    events = {e["event"] for e in mcp.get_access_logs(agent, share_id=link["link"]["id"])["items"]}
    assert {"share.created", "share.opened", "share.updated"} <= events
    assert mcp.revoke_share_link(agent, link["link"]["id"])["state"] == "revoked"
    assert visitor.get(f"/s/{slug}").status_code == 404
    assert [f["name"] for f in mcp.list_artifacts(agent, query="agent")["items"]] == ["Agent report"]
    with app.app_context():
        assert db.scalar(select(ActivityEvent).where(ActivityEvent.event_type == "share.created")).actor_type == "mcp"


def test_agent_cannot_make_anything_public_without_flag_and_scope(app, owner):
    limited = InProcess(app, make_token(app, scopes=["files:read", "files:write", "versions:publish", "shares:read", "shares:write"]))
    full = InProcess(app, make_token(app))
    created = mcp.upload_html(full, "Page", "<p>x</p>")
    fid, vid = created["file"]["id"], created["version"]["id"]
    mcp.publish_version(full, fid, vid)

    with pytest.raises(mcp.EasyShareError) as no_scope:
        mcp.create_share_link(limited, "Public", "public", artifact_id=fid, confirm_public=True)
    assert no_scope.value.status == 403
    with pytest.raises(mcp.EasyShareError) as no_flag:
        mcp.create_share_link(full, "Public", "public", artifact_id=fid)
    assert no_flag.value.status == 409 and no_flag.value.code == "shares.public_confirm"
    with app.app_context():
        assert db.scalar(select(Share)) is None

    mcp.create_share_link(full, "Public", "public", artifact_id=fid, confirm_public=True, version_policy="latest")
    with pytest.raises(mcp.EasyShareError) as unconfirmed:
        mcp.create_version(full, fid, html="<p>v2</p>")
    assert unconfirmed.value.status == 409, "a new version behind a public link needs its own confirmation"
    with pytest.raises(mcp.EasyShareError):
        mcp.create_version(limited, fid, html="<p>v2</p>", confirm_public=True)
    assert len(mcp.get_artifact(full, fid)["versions"]) == 1
    v2 = mcp.create_version(full, fid, html="<p>v2</p>", confirm_public=True)
    assert v2["current"] is True and v2["number"] == 2
    # Putting the old version back through the public link asks first, too.
    with pytest.raises(mcp.EasyShareError):
        mcp.publish_version(full, fid, vid)
    assert mcp.publish_version(full, fid, vid, confirm_public=True)["current"] is True


def test_agent_reaches_only_its_owners_files(app, owner, make_user):
    make_user("bob@example.com")
    mine = InProcess(app, make_token(app))
    bobs = InProcess(app, make_token(app, "bob@example.com"))
    fid = mcp.upload_html(mine, "Private", "<p>x</p>")["file"]["id"]
    for call in (lambda: mcp.get_artifact(bobs, fid), lambda: mcp.create_version(bobs, fid, html="<p>y</p>"),
                 lambda: mcp.get_access_logs(bobs, artifact_id=fid),
                 lambda: mcp.get_artifact(bobs, "../../admin/users"), lambda: mcp.get_artifact(bobs, f"{fid}/../{fid}")):
        with pytest.raises(mcp.EasyShareError) as error:
            call()
        assert error.value.status == 404
    assert mcp.list_artifacts(bobs)["total"] == 0


def test_local_files_only_from_the_allowed_folder(app, agent, tmp_path):
    (agent.root / "report.html").write_text("<h1>local</h1>")
    (agent.root / "site").mkdir()
    (tmp_path / "secret.html").write_text("<h1>outside</h1>")
    (agent.root / "link.html").symlink_to(tmp_path / "secret.html")

    uploaded = mcp.upload_artifact(agent, "report.html", name="Local report")
    assert uploaded["file"]["name"] == "Local report" and uploaded["file"]["kind"] == "html"
    for path in ("../secret.html", str(tmp_path / "secret.html"), "/etc/passwd", "link.html", "site", "missing.html"):
        with pytest.raises(mcp.EasyShareError) as error:
            mcp.upload_artifact(agent, path)
        assert error.value.code in ("outside_root", "not_found"), path

    off = InProcess(app, agent.token)  # no folder configured
    with pytest.raises(mcp.EasyShareError) as error:
        mcp.upload_artifact(off, "report.html")
    assert error.value.code == "local_files_off"
    assert "url" not in " ".join(p for f in mcp.TOOLS for p in inspect.signature(f).parameters), \
        "no tool takes a URL to fetch"


def test_configuration_is_checked():
    for url, token in (("", "es_x"), ("ftp://x", "es_x"), ("file:///etc/passwd", "es_x"), ("https://app.example.org", "wrong")):
        with pytest.raises(ValueError):
            mcp.Client(url, token)


def test_real_stdio_server_lists_its_tools():
    """Starts the actual server process and speaks MCP to it."""
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-m", "easyshare.mcp_server"], env={
            **os.environ, "EASYSHARE_URL": "https://app.example.org", "EASYSHARE_API_TOKEN": "es_test-token"})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                refused = await session.call_tool("upload_artifact", {"path": "/etc/hosts"})
                return {tool.name: tool for tool in listed.tools}, refused

    tools, refused = asyncio.run(asyncio.wait_for(run(), 30))
    # A refusal reaches the agent with its reason, not as a bare "error executing tool".
    reason = "".join(getattr(part, "text", "") for part in refused.content)
    assert getattr(refused, "is_error", getattr(refused, "isError", False)) and "Local file upload is off" in reason, reason
    assert set(tools) == {f.__name__ for f in mcp.TOOLS}
    schema = tools["create_share_link"].input_schema
    assert {"label", "mode"} <= set(schema["required"]) and "client" not in schema["properties"]
    assert schema["properties"]["confirm_public"]["default"] is False


def test_client_refuses_plain_http_elsewhere_and_never_follows_redirects():
    with pytest.raises(ValueError):
        mcp.Client("http://easyshare.example.org", "es_x")
    assert mcp.Client("http://localhost:8000", "es_x") and mcp.Client("http://127.0.0.1:8000", "es_x")

    import http.server
    import threading

    seen = []

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/stolen")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    threading.Thread(target=server.handle_request, daemon=True).start()
    client = mcp.Client(f"http://127.0.0.1:{server.server_address[1]}", "es_secret-token")
    with pytest.raises(mcp.EasyShareError) as error:
        mcp.list_artifacts(client)
    server.server_close()
    assert error.value.status == 302
    assert [path for path, _auth in seen] == ["/api/v1/files?limit=25&offset=0"], "the redirect target was never requested"


def test_links_remember_where_they_were_made_and_the_list_filters_on_it(app, cfg, agent, browser):
    from .test_api import Api, new_file
    from .test_shares import make_share

    api = Api(app, agent.token)
    fid, _ = new_file(api)
    make_share(app, cfg, aid=fid, label="Made in the app")
    by_api = api.post(f"/files/{fid}/shares", json={"label": "Made by a script", "mode": "pin", "pin_strategy": "shared"})
    assert by_api.status_code == 201 and by_api.get_json()["link"]["created_via"] == "api"
    by_agent = mcp.create_share_link(agent, "Made by an agent", "pin", artifact_id=fid, pin_strategy="shared")
    assert by_agent["link"]["created_via"] == "mcp"
    copy = api.post(f"/shares/{by_agent['link']['id']}/duplicate", json={})
    assert copy.get_json()["link"]["created_via"] == "api", "a copy belongs to whoever made the copy"

    listed = api.get("/shares?created_via=mcp").get_json()["items"]
    assert [link["label"] for link in listed] == ["Made by an agent"]
    assert api.get("/shares?created_via=fax").status_code == 422

    browser.login("owner@example.com")
    everything = browser.get("/admin/shares").get_data(as_text=True)
    assert all(name in everything for name in ("Made in the app", "Made by a script", "Made by an agent"))
    assert "made with API" in everything and "made with MCP" in everything, "where a link was made stays as a note"
    # The list filters on state (Active, Scheduled, Ended, Revoked), not on where a link was made.
    assert "?via=" not in everything and 'href="/admin/shares?state=active"' in everything
    assert "Made in the app" in browser.get("/admin/shares?via=api").get_data(as_text=True), "the old filter is ignored"
    searched = browser.get("/admin/shares?q=script").get_data(as_text=True)
    assert "Made by a script" in searched and "Copy of" not in searched
