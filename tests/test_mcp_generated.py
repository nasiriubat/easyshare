"""The MCP tools that are generated from the OpenAPI document."""
import asyncio
import inspect
import os
import sys
import typing

import pytest

from easyshare import mcp_server as mcp
from easyshare import openapi

from .test_api import make_token
from .test_mcp import InProcess

HAND_WRITTEN = {"upload_html", "upload_artifact", "get_artifact", "create_version", "create_share_link",
                "list_share_links", "get_access_logs"}


class Recorder(mcp.Client):
    """Answers nothing; remembers each request."""

    def __init__(self):
        super().__init__("https://app.example.org", "es_test")
        self.seen = []

    def _send(self, method, url, headers, data):
        self.seen.append((method, url[len(self.base):], data.decode() if data else None))
        return 200, b"{}"


def documented(method, path):
    """What the document says a call takes: {name: (schema, required)}."""
    operation = openapi.operations()[(method, path)]
    found = {p["name"]: (p["schema"], p.get("required", False)) for p in operation.get("parameters", [])}
    body = openapi.body_schema(operation)
    for key, schema in (body or {}).get("properties", {}).items():
        found[key] = (openapi.resolve(schema), key in body.get("required", []))
    return found


def test_every_listed_tool_exists_with_the_documented_parameters():
    assert {f.__name__ for f in mcp.TOOLS} == set(mcp.GENERATED) | HAND_WRITTEN and len(mcp.TOOLS) == 30
    for name, (method, path, *rest) in mcp.GENERATED.items():
        overrides = rest[0] if rest else {}
        rename = {**mcp.RENAME, **overrides.get("rename", {})}
        tool = getattr(mcp, name)
        parameters = dict(inspect.signature(tool).parameters)
        assert parameters.pop("client").annotation is mcp.Client and tool.__name__ == name and tool.__doc__
        expected = documented(method, path)
        assert set(parameters) == {rename.get(key, key) for key in expected}, name
        for key, (schema, required) in expected.items():
            parameter = parameters[rename.get(key, key)]
            assert (parameter.default is inspect.Parameter.empty) == required, (name, key)
            kind = parameter.annotation
            if typing.get_origin(kind) is typing.Union:   # Optional[...]: left out unless given
                assert parameter.default is None
                kind = typing.get_args(kind)[0]
            if "enum" in schema:
                assert typing.get_args(kind) == tuple(schema["enum"]), (name, key)
            else:
                python = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}[schema["type"]]
                assert (typing.get_origin(kind) or kind) is python, (name, key)
            if schema.get("description"):
                assert tool.parameter_help[rename.get(key, key)] == schema["description"]
        required_first = [p.default is inspect.Parameter.empty for p in parameters.values()]
        assert required_first == sorted(required_first, reverse=True), name


def test_descriptions_and_defaults_come_from_the_document_unless_overridden():
    assert mcp.copy_artifact.__doc__.startswith("Make a copy of a file. The copy has the current version")
    assert "Required scope: `files:write`." in mcp.copy_artifact.__doc__
    assert mcp.update_artifact.__doc__.startswith("Rename a file"), "an override replaces the document's text"
    defaults = {name: {k: p.default for k, p in inspect.signature(getattr(mcp, name)).parameters.items()} for name in mcp.GENERATED}
    assert defaults["list_artifacts"]["limit"] == 25 and defaults["list_folders"]["limit"] == 100
    assert defaults["publish_version"]["confirm_public"] is False and defaults["add_user"]["role"] == "guest"
    assert "query" in defaults["list_artifacts"] and "q" not in defaults["list_artifacts"]


def test_a_tool_call_is_the_expected_rest_call():
    client = Recorder()
    calls = [
        (lambda: mcp.list_artifacts(client), ("GET", "/files?limit=25&offset=0", None)),
        (lambda: mcp.list_artifacts(client, query="q3", tag="finance", limit=5), ("GET", "/files?q=q3&tag=finance&limit=5&offset=0", None)),
        (lambda: mcp.publish_version(client, "f1", "v1"), ("POST", "/files/f1/versions/v1/publish", '{"confirm_public": false}')),
        (lambda: mcp.publish_version(client, "f1", "v1", confirm_public=True),
         ("POST", "/files/f1/versions/v1/publish", '{"confirm_public": true}')),
        (lambda: mcp.revoke_share_link(client, "s1"), ("POST", "/shares/s1/revoke", None)),
        (lambda: mcp.restore_share_link(client, "s1"), ("POST", "/shares/s1/restore", '{"confirm_public": false}')),
        (lambda: mcp.trash_artifact(client, "../x"), ("DELETE", "/files/..%2Fx", None)),
        (lambda: mcp.create_folder(client, "Reports"), ("POST", "/folders", '{"name": "Reports"}')),
        (lambda: mcp.create_folder(client, "Inner", parent_id="p1"), ("POST", "/folders", '{"name": "Inner", "parent_id": "p1"}')),
        (lambda: mcp.update_artifact(client, "f1", folder_id="", confirm_public=True),
         ("PATCH", "/files/f1", '{"folder_id": null, "confirm_public": true}')),
        (lambda: mcp.update_artifact(client, "f1", description="", tags=["a"]), ("PATCH", "/files/f1", '{"description": "", "tags": ["a"]}')),
        (lambda: mcp.update_share_link(client, "s1", label="New", watermark=False),
         ("PATCH", "/shares/s1", '{"label": "New", "watermark": false}')),
        (lambda: mcp.add_recipients(client, "s1", ["a@example.com"]), ("POST", "/shares/s1/recipients", '{"recipients": ["a@example.com"]}')),
        (lambda: mcp.remove_recipient(client, "s1", "r1"), ("DELETE", "/shares/s1/recipients/r1", None)),
        (lambda: mcp.add_user(client, "kim@example.com", "Kim"),
         ("POST", "/users", '{"email": "kim@example.com", "name": "Kim", "role": "guest"}')),
        (lambda: mcp.list_user_access(client, "u1"), ("GET", "/users/u1/access?limit=100&offset=0", None)),
    ]
    for call, expected in calls:
        call()
        assert client.seen[-1] == expected

    sent = len(client.seen)
    for call in (lambda: mcp.update_artifact(client, "f1"), lambda: mcp.update_user(client, "u1")):
        with pytest.raises(mcp.EasyShareError) as nothing:
            call()
        assert nothing.value.code == "bad_input"
    with pytest.raises(TypeError):
        mcp.add_user(client, "kim@example.com")   # name is required by the document
    assert len(client.seen) == sent, "nothing was sent"


def test_generated_tools_work_against_the_real_api(app, owner):
    agent = InProcess(app, make_token(app))
    created = mcp.upload_html(agent, "Report", "<h1>x</h1>")
    fid, vid = created["file"]["id"], created["version"]["id"]
    folder = mcp.create_folder(agent, "Clients")
    assert mcp.update_artifact(agent, fid, name="Renamed", folder_id=folder["id"], tags=["q3"])["folder_id"] == folder["id"]
    assert mcp.update_artifact(agent, fid, folder_id="")["folder_id"] is None
    assert mcp.publish_version(agent, fid, vid)["current"] is True
    assert [f["name"] for f in mcp.list_artifacts(agent, tag="q3", sort="name")["items"]] == ["Renamed"]
    link = mcp.create_share_link(agent, "Team", "pin", artifact_id=fid, pin_strategy="individual", recipients=["Anna"])["link"]
    added = mcp.add_recipients(agent, link["id"], ["Ben"])
    assert [r["label"] for r in added["recipients"]] == ["Anna", "Ben"]
    listed = mcp.list_recipients(agent, link["id"])
    assert listed["total"] == 2 and listed["limit"] == 100
    assert mcp.remove_recipient(agent, link["id"], listed["items"][0]["id"])["active"] is False
    assert mcp.update_share_link(agent, link["id"], max_opens=5)["max_opens"] == 5
    assert mcp.revoke_share_link(agent, link["id"])["state"] == "revoked"
    assert mcp.restore_share_link(agent, link["id"])["state"] == "active"
    kim = mcp.add_user(agent, "kim@example.com", "Kim")
    assert kim["role"] == "guest" and mcp.update_user(agent, kim["id"], role="publisher")["role"] == "publisher"
    assert mcp.suspend_user(agent, kim["id"])["status"] == "suspended"
    assert mcp.trash_artifact(agent, fid)["trashed"] is True and mcp.restore_artifact(agent, fid)["trashed"] is False


def test_a_new_tool_is_one_line():
    tool = mcp.make_tool("duplicate_share_link", "POST", "/shares/{share_id}/duplicate")
    assert list(inspect.signature(tool).parameters) == ["client", "share_id", "confirm_public"]
    client = Recorder()
    tool(client, "s1")
    assert client.seen == [("POST", "/shares/s1/duplicate", '{"confirm_public": false}')]


def test_the_real_server_shows_documented_types_and_descriptions():
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-m", "easyshare.mcp_server"], env={
            **os.environ, "EASYSHARE_URL": "https://app.example.org", "EASYSHARE_API_TOKEN": "es_test-token"})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return {tool.name: tool for tool in (await session.list_tools()).tools}

    tools = asyncio.run(asyncio.wait_for(run(), 30))
    add_user = tools["add_user"].input_schema
    assert set(add_user["required"]) == {"email", "name"} and "client" not in add_user["properties"]
    assert add_user["properties"]["role"]["enum"] == ["guest", "publisher"] and add_user["properties"]["role"]["default"] == "guest"
    listing = tools["list_artifacts"].input_schema["properties"]
    assert listing["limit"]["type"] == "integer" and listing["limit"]["default"] == 25
    assert listing["query"]["description"] == "Search name, description and tags"
    assert tools["add_recipients"].input_schema["properties"]["recipients"]["items"] == {"type": "string"}
    assert tools["copy_artifact"].description.startswith("Make a copy of a file.")
