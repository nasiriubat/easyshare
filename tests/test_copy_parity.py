"""File copy, and the API and MCP calls that match what the browser can do."""
import pytest
from sqlalchemy import select

from easyshare import mcp_server as mcp
from easyshare.db import db
from easyshare.models import Artifact, Share
from easyshare.services import uploads

from .conftest import Browser
from .test_api import Api, api, make_token, new_file  # noqa: F401
from .test_mcp import agent  # noqa: F401
from .test_shares import cfg, content, folder, frame_path, make_share, open_link, outbox, published  # noqa: F401


def test_copy_is_a_separate_published_file_without_links(app, cfg, browser, published):
    make_share(app, cfg, published, mode="pin")
    done = browser.post(f"/admin/files/{published}/copy", form_page=f"/admin/files/{published}")
    assert done.status_code == 302
    twin_id = done.headers["Location"].rsplit("/", 1)[1]
    assert twin_id != published
    with app.app_context():
        source, twin = db.get(Artifact, published), db.get(Artifact, twin_id)
        assert twin.name == "Q3 board pack (copy)" and twin.owner_id == source.owner_id and twin.kind == source.kind
        assert twin.current_version_id and len(twin.versions) == 1
        assert twin.versions[0].storage_key != source.versions[0].storage_key
        assert twin.versions[0].sha256 == source.versions[0].sha256
        assert db.scalar(select(Share).where(Share.artifact_id == twin.id)) is None, "links are not copied"
        original = uploads.version_dir(cfg, twin.versions[0].storage_key) / "original"
        assert original.read_bytes().startswith(b"<!doctype html>")
        # The two files are independent: removing the copy leaves the source's bytes alone.
        uploads.remove_version_files(cfg, twin.versions[0].storage_key)
        assert (uploads.version_dir(cfg, source.versions[0].storage_key) / "original").is_file()


def test_copy_in_a_shared_folder_is_live_like_its_source(app, cfg, browser, folder):
    """The copy holds the same bytes as a file the folder's link already shows."""
    make_share(app, cfg, folder_id=folder["folder"], mode="pin")
    done = browser.post(f"/admin/files/{folder['inside.html']}/copy", form_page=f"/admin/files/{folder['inside.html']}")
    twin_id = done.headers["Location"].rsplit("/", 1)[1]
    with app.app_context():
        twin = db.get(Artifact, twin_id)
        assert twin.folder_id == folder["folder"] and twin.current_version_id == twin.versions[0].id


def test_cannot_copy_someone_elses_file(app, cfg, published, make_user):
    make_user("pub@example.com")
    other = Browser(app)
    other.login("pub@example.com")
    assert other.post(f"/admin/files/{published}/copy", form_page="/admin/files/").status_code == 404
    with app.app_context():
        assert db.scalar(select(Artifact).where(Artifact.id != published)) is None


def test_bulk_copy(app, cfg, browser, published):
    done = browser.post("/admin/files/bulk", {"ids": published, "action": "copy"}, form_page="/admin/files/")
    assert done.status_code == 302
    with app.app_context():
        assert sorted(a.name for a in db.scalars(select(Artifact))) == ["Q3 board pack", "Q3 board pack (copy)"]


def test_api_copy_restore_and_shared_with_me(app, cfg, api):
    fid, _vid = new_file(api)
    copied = api.post(f"/files/{fid}/copy")
    assert copied.status_code == 201
    twin = copied.get_json()["file"]
    assert twin["name"] == "From API (copy)" and twin["published"] is True and twin["id"] != fid

    link = api.post(f"/files/{fid}/shares", json={"label": "L", "mode": "email", "recipients": ["owner@example.com"]}).get_json()["link"]
    assert api.post(f"/shares/{link['id']}/revoke").get_json()["state"] == "revoked"
    assert api.get("/shared").get_json()["items"] == []
    assert api.post(f"/shares/{link['id']}/restore").get_json()["state"] == "active"
    mine = api.get("/shared").get_json()["items"]
    assert [(i["name"], i["url"], i["opened"]) for i in mine] == [("From API", link["url"], False)]

    read_only = Api(app, make_token(app, scopes=["files:read", "shares:read"]))
    assert read_only.post(f"/files/{fid}/copy").status_code == 403
    assert read_only.post(f"/shares/{link['id']}/restore").status_code == 403


def test_api_restoring_a_public_link_needs_the_flag_and_the_scope(app, cfg, api):
    fid, _vid = new_file(api)
    link = api.post(f"/files/{fid}/shares", json={"label": "P", "mode": "public", "confirm_public": True}).get_json()["link"]
    api.post(f"/shares/{link['id']}/revoke")
    assert api.post(f"/shares/{link['id']}/restore", json={}).status_code == 409
    limited = Api(app, make_token(app, scopes=["shares:read", "shares:write"]))
    assert limited.post(f"/shares/{link['id']}/restore", json={"confirm_public": True}).status_code == 403
    assert api.post(f"/shares/{link['id']}/restore", json={"confirm_public": True}).get_json()["state"] == "active"


def test_mcp_tools_cover_files_folders_people_and_restore(app, cfg, agent, outbox):
    created = mcp.upload_html(agent, "Agent report", "<h1>from an agent</h1>")
    fid, vid = created["file"]["id"], created["version"]["id"]
    mcp.publish_version(agent, fid, vid)

    box = mcp.create_folder(agent, "Reports")
    assert box["name"] == "Reports" and [f["name"] for f in mcp.list_folders(agent)["items"]] == ["Reports"]
    moved = mcp.update_artifact(agent, fid, name="Renamed report", folder_id=box["id"], tags=["q3"])
    assert moved["name"] == "Renamed report" and moved["folder_id"] == box["id"]
    twin = mcp.copy_artifact(agent, fid)["file"]
    assert twin["name"] == "Renamed report (copy)"
    with pytest.raises(mcp.EasyShareError):
        mcp.update_artifact(agent, fid)

    link = mcp.create_share_link(agent, "For Anna", "email", artifact_id=fid, recipients=["anna@example.com"])["link"]
    people = mcp.add_recipients(agent, link["id"], ["ben@example.com"])["recipients"]
    assert sorted(p["email"] for p in people) == ["anna@example.com", "ben@example.com"]
    listed = mcp.list_recipients(agent, link["id"])["items"]
    ben = next(p for p in listed if p["email"] == "ben@example.com")
    assert mcp.send_invitations(agent, link["id"])["queued"] == 2
    assert mcp.remove_recipient(agent, link["id"], ben["id"])["active"] is False

    assert mcp.revoke_share_link(agent, link["id"])["state"] == "revoked"
    assert mcp.restore_share_link(agent, link["id"])["state"] == "active"
    assert mcp.list_shared_with_me(agent)["items"] == []

    assert mcp.trash_artifact(agent, twin["id"])["trashed"] is True
    assert mcp.restore_artifact(agent, twin["id"])["trashed"] is False
