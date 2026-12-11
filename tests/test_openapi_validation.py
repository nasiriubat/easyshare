"""Every API request is checked against its entry in the OpenAPI document."""
import io

import pytest

from easyshare.openapi import from_text, invalid, operations

from .test_api import Api, api, make_token, new_file  # noqa: F401  (api is a fixture)


def refused(response, code):
    assert response.status_code == 422, response.get_data(as_text=True)
    error = response.get_json()["error"]
    assert set(error) == {"code", "message", "request_id"} and error["request_id"]
    assert error["code"] == code, error
    return error["message"]


def test_missing_required_field(app, api):
    fid, _vid = new_file(api)
    assert refused(api.post(f"/files/{fid}/shares", json={"label": "No mode"}), "missing_field") == "mode is required"
    assert refused(api.post("/folders", json={}), "missing_field") == "name is required"
    assert refused(api.post("/users", json={"email": "kim@example.com"}), "missing_field") == "name is required"
    assert refused(api.post("/files", json={"name": "x"}), "missing_field") == "html is required"
    link = api.post(f"/files/{fid}/shares", json={"mode": "pin", "pin_strategy": "shared"}).get_json()["link"]
    assert refused(api.post(f"/shares/{link['id']}/rotate", json={}), "missing_field") == "what is required"
    assert refused(api.post(f"/shares/{link['id']}/rotate"), "missing_field"), "no body at all counts as an empty one"


def test_wrong_type(app, api):
    fid, _vid = new_file(api)
    share = {"mode": "pin", "pin_strategy": "shared"}
    assert refused(api.post("/folders", json={"name": 3}), "invalid_type") == "name must be a string"
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "watermark": "yes"}), "invalid_type") == "watermark must be true or false"
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "max_opens": "3"}), "invalid_type") == "max_opens must be a whole number"
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "max_opens": True}), "invalid_type")
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "recipients": "a@example.com"}), "invalid_type") == "recipients must be a list"
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "recipients": [5]}), "invalid_type") == "recipients[0] must be a string"
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "label": None}), "invalid_type") == "label must not be null"
    assert refused(api.call("PATCH", f"/files/{fid}", json={"tags": ["ok", 7]}), "invalid_type") == "tags[1] must be a string"
    assert refused(api.get("/files?limit=abc"), "invalid_type") == "limit must be a whole number"
    assert api.post("/folders", json=["name"]).status_code == 400, "a body that is not an object is a bad request"
    # null is fine where the document says so
    assert api.call("PATCH", f"/files/{fid}", json={"folder_id": None}).status_code == 200
    assert api.post(f"/files/{fid}/shares", json={**share, "expires_at": None, "max_opens": None}).status_code == 201


def test_bad_enum_and_range(app, api):
    fid, _vid = new_file(api)
    share = {"mode": "pin", "pin_strategy": "shared"}
    assert refused(api.post(f"/files/{fid}/shares", json={"mode": "fax"}), "invalid_value") == "mode must be one of: public, pin, email, email_pin"
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "viewing_mode": "print"}), "invalid_value")
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "max_opens": 0}), "invalid_value") == "max_opens must be at least 1"
    assert refused(api.post(f"/files/{fid}/shares", json={**share, "max_opens": 100001}), "invalid_value") == "max_opens must be at most 100000"
    assert refused(api.post("/users", json={"email": "b@example.com", "name": "B", "role": "admin"}), "invalid_value")
    assert refused(api.get("/shares?created_via=fax"), "invalid_value") == "created_via must be one of: app, api, mcp"
    assert refused(api.get("/files?sort=size"), "invalid_value")
    link = api.post(f"/files/{fid}/shares", json=share).get_json()["link"]
    assert refused(api.post(f"/shares/{link['id']}/rotate", json={"what": "everything"}), "invalid_value")
    assert refused(api.get(f"/shares/{link['id']}/qr?format=exe"), "invalid_value")


def test_unknown_fields_are_refused_and_unknown_query_parameters_ignored(app, api):
    fid, _vid = new_file(api)
    assert refused(api.post("/folders", json={"name": "x", "colour": "red", "admin": True}), "unknown_field") == "Unknown field: admin, colour"
    assert refused(api.call("PATCH", f"/files/{fid}", json={"owner_id": "x"}), "unknown_field")
    listed = api.get("/files?utm_source=mail&limit=1&created_via=fax&q=")
    assert listed.status_code == 200 and listed.get_json()["limit"] == 1, "created_via is not a parameter of this call"
    assert api.get("/files?limit=500").get_json()["limit"] == 100, "a large limit is still clamped, as documented"


def test_scope_is_checked_before_the_input(app, owner):
    reader = Api(app, make_token(app, scopes=["files:read"]))
    wrong = reader.post("/folders", json={"name": 3})
    assert wrong.status_code == 403 and wrong.get_json()["error"]["code"] == "insufficient_scope"


def test_multipart_uploads_check_form_fields_and_leave_the_file_alone(app, api):
    sent = api.post("/files", data={"file": (io.BytesIO(b"<h1>up</h1>"), "page.html"), "name": "Uploaded", "extra": "ignored"},
                    content_type="multipart/form-data")
    assert sent.status_code == 201 and sent.get_json()["file"]["name"] == "Uploaded"
    no_file = api.post("/files", data={"name": "No file"}, content_type="multipart/form-data")
    assert refused(no_file, "missing_file"), "the handler, not the shared check, answers for the file"


def test_every_request_body_names_its_fields(app):
    """A body in the document lists its fields and refuses others, so a typo is never silently dropped."""
    for (method, path), operation in operations().items():
        content = operation.get("requestBody", {}).get("content", {})
        if "application/json" in content:
            from easyshare.openapi import resolve

            schema = resolve(content["application/json"]["schema"])
            assert schema["type"] == "object" and schema["additionalProperties"] is False, (method, path)


@pytest.mark.parametrize("schema, value, code", [
    ({"type": "string", "maxLength": 3}, "abcd", "invalid_value"),
    ({"type": "string", "minLength": 2}, "a", "invalid_value"),
    ({"type": "integer"}, 1.5, "invalid_type"),
    ({"type": "integer"}, True, "invalid_type"),
    ({"type": "object", "properties": {"a": {"type": "object", "required": ["b"]}}}, {"a": {}}, "missing_field"),
    ({"oneOf": [{"type": "string"}, {"type": "integer"}]}, [], "invalid_type"),
    ({"type": "string", "nullable": True}, None, None),
    ({"oneOf": [{"type": "string"}, {"type": "integer"}]}, 4, None),
    ({"$ref": "#/components/schemas/LinkCreate"}, {"mode": "pin", "extra": 1}, "unknown_field"),
    ({"type": "object", "properties": {"x": {"type": "string"}}}, {"x": "1", "other": 2}, None),
])
def test_the_checker(schema, value, code):
    problem = invalid(schema, value, "")
    assert (problem[0] if problem else None) == code


def test_query_text_is_read_as_its_type():
    assert from_text({"type": "integer"}, "12") == 12 and from_text({"type": "integer"}, "x") == "x"
    assert from_text({"type": "boolean"}, "True") is True and from_text({"type": "string"}, "12") == "12"
