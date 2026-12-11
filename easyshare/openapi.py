"""The OpenAPI description of the REST API.

This is the single source: it is served at /api/v1/openapi.json and .yaml, rendered on
the API page, and a test checks that it lists exactly the routes that exist.
"""
from __future__ import annotations

from . import __version__
from .models import API_SCOPES

SCOPE_HELP = {
    "files:read": "List and read files, versions and folders",
    "files:write": "Upload files and versions, edit details, manage folders, restore from trash",
    "files:delete": "Move files to trash",
    "versions:publish": "Publish or roll back a version",
    "shares:read": "Read links and recipients",
    "shares:write": "Create, change and revoke links and recipients; pause sharing",
    "shares:public": "Required in addition for anything that makes content public",
    "activity:read": "Read activity for files and links",
    "users:manage": "List users, add guests and publishers, change their role, suspend them, remove a person's access. "
                    "Works only for a token of an owner or admin.",
}

_ID = {"type": "string", "example": "3f2a9c1e5b7d4e8fa1b2c3d4e5f60718"}
_TIME = {"type": "string", "format": "date-time", "nullable": True, "example": "2027-01-07T08:00:00Z"}

SCHEMAS = {
    "Error": {"type": "object", "properties": {"error": {"type": "object", "properties": {
        "code": {"type": "string", "example": "insufficient_scope"}, "message": {"type": "string"},
        "request_id": {"type": "string"}}}}},
    "File": {"type": "object", "properties": {
        "id": _ID, "name": {"type": "string"}, "description": {"type": "string"},
        "kind": {"type": "string", "enum": ["html", "site", "pdf", "docx", "image", "text", "office"]},
        "owner_id": _ID, "folder_id": {**_ID, "nullable": True}, "published": {"type": "boolean"},
        "current_version_id": {**_ID, "nullable": True},
        "exposure": {"type": "string", "enum": ["public", "protected", "private"],
                     "description": "Public if any active public link reaches the file."},
        "scheduled_public": {"type": "boolean"}, "tags": {"type": "array", "items": {"type": "string"}},
        "restricted_public": {"type": "boolean"},
        "suspended": {"type": "boolean"}, "trashed": {"type": "boolean"}, "created_at": _TIME, "updated_at": _TIME}},
    "Version": {"type": "object", "properties": {
        "id": _ID, "number": {"type": "integer"}, "state": {"type": "string", "enum": ["draft", "published"]},
        "current": {"type": "boolean"}, "original_name": {"type": "string"}, "size_bytes": {"type": "integer"},
        "sha256": {"type": "string"}, "compatibility_notes": {"type": "array", "items": {"type": "string"}},
        "published_at": _TIME, "created_at": _TIME}},
    "Link": {"type": "object", "properties": {
        "id": _ID, "label": {"type": "string"}, "url": {"type": "string", "format": "uri"},
        "state": {"type": "string", "enum": ["active", "scheduled", "expired", "revoked", "suspended", "blocked", "unavailable"]},
        "target": {"type": "object", "properties": {"type": {"type": "string", "enum": ["file", "folder"]}, "id": _ID}},
        "mode": {"type": "string", "enum": ["public", "pin", "email", "email_pin"]},
        "pin_strategy": {"type": "string", "enum": ["shared", "individual"], "nullable": True},
        "version_policy": {"type": "string", "enum": ["fixed", "latest"]}, "fixed_version_id": {**_ID, "nullable": True},
        "viewing_mode": {"type": "string", "enum": ["preview", "preview_download", "download"]},
        "starts_at": _TIME, "expires_at": _TIME, "recipient_count": {"type": "integer"}, "created_at": _TIME,
        "created_via": {"type": "string", "enum": ["app", "api", "mcp"], "description": "Where the link was made."},
        "watermark": {"type": "boolean"}, "notify_first": {"type": "boolean"},
        "include_subfolders": {"type": "boolean", "description": "Folder links only: also lists files in subfolders."},
        "max_opens": {"type": "integer", "nullable": True, "description": "Open limit, or null for none."},
        "opens_used": {"type": "integer", "description": "How many times people got through the link's check."},
        "allow_upload": {"type": "boolean", "description": "Folder links only: recipients may send files in."},
        "uploads_count": {"type": "integer", "description": "Files received through this link."}}},
    "LinkUpdate": {"type": "object", "description": "Send only what should change. Who can open a link is fixed at creation.",
                   "properties": {"label": {"type": "string"},
                                  "viewing_mode": {"type": "string", "enum": ["preview", "preview_download", "download"]},
                                  "expires_at": _TIME, "never_expires": {"type": "boolean"},
                                  "starts_at": {**_TIME, "description": "null removes the start time."},
                                  "watermark": {"type": "boolean"}, "notify_first": {"type": "boolean"},
                                  "confirm_public": {"type": "boolean", "description": "Required to extend the expiry of a public link."}}},
    "LinkCreate": {"type": "object", "required": ["mode"], "properties": {
        "label": {"type": "string", "example": "Client review",
                  "description": "Only its managers see it. Left out, the link is named after the file or folder."},
        "mode": {"type": "string", "enum": ["public", "pin", "email", "email_pin"],
                 "description": "public also needs confirm_public and the shares:public scope."},
        "pin_strategy": {"type": "string", "enum": ["shared", "individual"], "description": "Required for pin and email_pin."},
        "recipients": {"type": "array", "items": {"type": "string"}, "example": ["client@example.com"],
                       "description": "Email addresses for email modes; names or emails for personal PINs."},
        "viewing_mode": {"type": "string", "enum": ["preview", "preview_download", "download"], "default": "preview"},
        "expires_at": {**_TIME, "description": "Defaults to 30 days from now."},
        "never_expires": {"type": "boolean", "default": False}, "starts_at": _TIME,
        "version_policy": {"type": "string", "enum": ["fixed", "latest"], "default": "fixed",
                           "description": "Files only. Folder links always follow the latest published version."},
        "slug": {"type": "string", "description": "Optional custom address. Not a secret."},
        "confirm_public": {"type": "boolean", "default": False},
        "watermark": {"type": "boolean", "default": False, "description": "Show the viewer's email or name across the content."},
        "notify_first": {"type": "boolean", "default": False, "description": "Email the link's creator on each person's first open."},
        "include_subfolders": {"type": "boolean", "default": False,
                               "description": "Folder links only: also list the files in every subfolder. Cannot be changed later."},
        "max_opens": {"type": "integer", "minimum": 1, "maximum": 100000, "nullable": True,
                      "description": "Stop letting people in after this many opens. Each time someone gets through the "
                                     "link's check counts once. Omit for no limit."},
        "allow_upload": {"type": "boolean", "default": False,
                         "description": "Folder links only, never public: people who get through the link may send "
                                        "files into the folder. They arrive as unpublished drafts."}}},
    "Pins": {"type": "object", "description": "Shown once. PINs cannot be read back later; rotate to get new ones.",
             "properties": {"shared": {"type": "string", "nullable": True, "example": "48291735"},
                            "recipients": {"type": "array", "items": {"type": "object", "properties": {
                                "label": {"type": "string"}, "pin": {"type": "string"}}}}}},
    "LinkWithPins": {"type": "object", "properties": {"link": {"$ref": "#/components/schemas/Link"},
                                                      "pins": {"$ref": "#/components/schemas/Pins"}}},
    "Recipient": {"type": "object", "properties": {
        "id": _ID, "label": {"type": "string"}, "email": {"type": "string", "nullable": True},
        "identity_verified_by_email": {"type": "boolean"}, "active": {"type": "boolean"}, "revoked_at": _TIME,
        "invitation": {"type": "string", "enum": ["queued", "sent", "failed"], "nullable": True},
        "invited_at": _TIME, "first_opened_at": _TIME,
        "expires_at": {**_TIME, "description": "This person's own end date. The link's expiry also applies."}}},
    "Folder": {"type": "object", "properties": {"id": _ID, "name": {"type": "string"}, "parent_id": {**_ID, "nullable": True},
                                                "owner_id": _ID, "created_at": _TIME}},
    "Event": {"type": "object", "properties": {
        "id": _ID, "time": _TIME, "event": {"type": "string", "example": "share.opened"},
        "result": {"type": "string", "enum": ["ok", "denied", "error"]}, "reason": {"type": "string", "nullable": True},
        "actor_type": {"type": "string"}, "file_id": {**_ID, "nullable": True}, "version_id": {**_ID, "nullable": True},
        "link_id": {**_ID, "nullable": True}, "recipient_id": {**_ID, "nullable": True},
        "session": {"type": "string", "nullable": True}}},
    "User": {"type": "object", "properties": {
        "id": _ID, "email": {"type": "string"}, "name": {"type": "string"},
        "role": {"type": "string", "enum": ["owner", "admin", "publisher", "guest"]},
        "status": {"type": "string", "enum": ["pending", "active", "suspended"]},
        "two_factor": {"type": "boolean"}, "last_login_at": _TIME, "created_at": _TIME}},
    "Access": {"type": "object", "properties": {
        "link": {"$ref": "#/components/schemas/Link"}, "name": {"type": "string"}, "shared_by": {"type": "string"}, "first_opened_at": _TIME}},
    "SharedItem": {"type": "object", "properties": {
        "name": {"type": "string"}, "kind": {"type": "string", "description": "A file kind, or `folder`."},
        "url": {"type": "string", "format": "uri"}, "shared_by": {"type": "string"}, "shared_at": _TIME, "expires_at": _TIME,
        "viewing_mode": {"type": "string", "enum": ["preview", "preview_download", "download"]},
        "needs_pin": {"type": "boolean"}, "opened": {"type": "boolean"}}},
    "FileCreateHtml": {"type": "object", "required": ["name", "html"], "properties": {
        "name": {"type": "string", "example": "Quarterly report"}, "html": {"type": "string", "example": "<h1>Hello</h1>"},
        "description": {"type": "string"}}},
    "FileCreateUpload": {"type": "object", "required": ["file"], "properties": {
        "file": {"type": "string", "format": "binary", "description": "HTML, ZIP website, PDF, image, Word, Excel, PowerPoint, CSV, text or Markdown."},
        "name": {"type": "string"}, "description": {"type": "string"},
        "entry_path": {"type": "string", "description": "Start page of a ZIP website without a top-level index.html."}}},
}


def _ref(name: str) -> dict:
    return {"$ref": f"#/components/schemas/{name}"}


def _list(name: str) -> dict:
    return {"type": "object", "properties": {"items": {"type": "array", "items": _ref(name)}, "total": {"type": "integer"},
                                             "limit": {"type": "integer"}, "offset": {"type": "integer"}}}


def _json(schema: dict) -> dict:
    return {"content": {"application/json": {"schema": schema}}}


def _op(summary: str, scope: str, ok: dict | None = None, status: str = "200", body: dict | None = None,
        params: list | None = None, tag: str = "Files", paged: bool = False, description: str = "") -> dict:
    operation: dict = {
        "summary": summary, "tags": [tag], "security": [{"bearer": [scope]}],
        "description": (description + "\n\n" if description else "") + f"Required scope: `{scope}`.",
        "responses": {
            status: {"description": "Success", **(_json(ok) if ok else {})},
            "401": {"description": "Missing, expired or revoked token", **_json(_ref("Error"))},
            "403": {"description": "Token lacks the scope, or the action is not allowed", **_json(_ref("Error"))},
            "404": {"description": "Not found, or not yours", **_json(_ref("Error"))},
            "422": {"description": "Invalid input", **_json(_ref("Error"))},
            "429": {"description": "Too many requests", **_json(_ref("Error"))},
        },
    }
    parameters = list(params or [])
    if paged:
        parameters += [{"name": "limit", "in": "query", "schema": {"type": "integer", "default": 25, "maximum": 100}},
                       {"name": "offset", "in": "query", "schema": {"type": "integer", "default": 0}}]
    if parameters:
        operation["parameters"] = parameters
    if body:
        operation["requestBody"] = body
    return operation


def _path(name: str) -> dict:
    return {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}


FILE, VERSION, SHARE, RECIPIENT, FOLDER = (_path("file_id"), _path("version_id"), _path("share_id"),
                                           _path("recipient_id"), _path("folder_id"))
USER = _path("user_id")
_UPLOAD = {"required": True, "content": {"multipart/form-data": {"schema": _ref("FileCreateUpload")},
                                         "application/json": {"schema": _ref("FileCreateHtml")}}}
_PUBLIC_NOTE = "Returns 409 if this would expose content publicly without `confirm_public` and the `shares:public` scope."


def build(server_url: str) -> dict:
    paths = {
        "/files": {
            "get": _op("List files", "files:read", _list("File"), paged=True,
                       params=[{"name": "q", "in": "query", "schema": {"type": "string"}, "description": "Search name, description and tags"},
                               {"name": "tag", "in": "query", "schema": {"type": "string"}},
                               {"name": "sort", "in": "query", "schema": {"type": "string", "enum": ["updated", "name"], "default": "updated"}}]),
            "post": _op("Upload a file or HTML", "files:write", {"type": "object", "properties": {
                "file": _ref("File"), "version": _ref("Version")}}, status="201", body=_UPLOAD,
                description="The upload is a private draft. Nothing is shared until you publish and create a link."),
        },
        "/files/{file_id}": {
            "get": _op("Get a file", "files:read", _ref("File"), params=[FILE]),
            "patch": _op("Edit details, move, or mark never-public", "files:write", _ref("File"), params=[FILE],
                         description=_PUBLIC_NOTE, body=_json({"type": "object", "properties": {
                             "name": {"type": "string"}, "description": {"type": "string"},
                             "folder_id": {**_ID, "nullable": True}, "tags": {"type": "array", "items": {"type": "string"}},
                             "restricted_public": {"type": "boolean"},
                             "confirm_public": {"type": "boolean"}}})),
            "delete": _op("Move a file to trash", "files:delete", _ref("File"), params=[FILE],
                          description="All links to the file are revoked. Restoring it does not bring them back."),
        },
        "/files/{file_id}/restore": {"post": _op("Restore from trash", "files:write", _ref("File"), params=[FILE])},
        "/files/{file_id}/copy": {"post": _op(
            "Make a copy of a file", "files:write", {"type": "object", "properties": {
                "file": _ref("File"), "version": _ref("Version")}}, status="201", params=[FILE],
            description="The copy has the current version, the same folder, tags and description, and no links. It is "
                        "published when the source is, except in a folder that a link already shares, where it is a draft.")},
        "/files/{file_id}/suspend": {"post": _op("Pause or resume all sharing of a file", "shares:write", _ref("File"),
                                                 params=[FILE], tag="Links", body=_json({"type": "object", "properties": {
                                                     "suspended": {"type": "boolean", "default": True}}}))},
        "/files/{file_id}/versions": {
            "get": _op("List versions", "files:read", _list("Version"), params=[FILE], paged=True),
            "post": _op("Upload a new draft version", "files:write", _ref("Version"), status="201", params=[FILE], body=_UPLOAD,
                        description="Never replaces the published version by itself."),
        },
        "/files/{file_id}/versions/{version_id}/publish": {
            "post": _op("Publish or roll back to a version", "versions:publish", _ref("Version"), params=[FILE, VERSION],
                        description=_PUBLIC_NOTE, body=_json({"type": "object", "properties": {
                            "confirm_public": {"type": "boolean", "default": False}}}))},
        "/files/{file_id}/activity": {"get": _op("Activity for a file", "activity:read", _list("Event"), params=[FILE],
                                                 paged=True, tag="Activity")},
        "/files/{file_id}/shares": {
            "get": _op("List links to a file", "shares:read", _list("Link"), params=[FILE], paged=True, tag="Links"),
            "post": _op("Create a link to a file", "shares:write", _ref("LinkWithPins"), status="201", params=[FILE],
                        tag="Links", body=_json(_ref("LinkCreate")), description="The file must have a published version."),
        },
        "/folders/{folder_id}/shares": {
            "get": _op("List links to a folder", "shares:read", _list("Link"), params=[FOLDER], paged=True, tag="Links"),
            "post": _op("Create a link to a folder", "shares:write", _ref("LinkWithPins"), status="201", params=[FOLDER],
                        tag="Links", body=_json(_ref("LinkCreate")),
                        description="Shows every published file in the folder, including files added later."),
        },
        "/shares": {"get": _op("List all links you manage", "shares:read", _list("Link"), paged=True, tag="Links", params=[
            {"name": "created_via", "in": "query", "required": False, "schema": {"type": "string", "enum": ["app", "api", "mcp"]},
             "description": "Only links made in the web app, by the REST API, or by an agent through MCP."}])},
        "/shares/{share_id}": {
            "get": _op("Get a link", "shares:read", _ref("Link"), params=[SHARE], tag="Links"),
            "patch": _op("Change a link's settings", "shares:write", _ref("Link"), params=[SHARE], tag="Links",
                         body=_json(_ref("LinkUpdate"))),
        },
        "/shares/{share_id}/duplicate": {"post": _op(
            "Duplicate a link", "shares:write", _ref("LinkWithPins"), status="201", params=[SHARE], tag="Links",
            description="Same target, settings and recipient list; a new address and new PINs. " + _PUBLIC_NOTE,
            body=_json({"type": "object", "properties": {"confirm_public": {"type": "boolean", "default": False}}}))},
        "/shares/{share_id}/revoke": {"post": _op("Revoke a link", "shares:write", _ref("Link"), params=[SHARE], tag="Links")},
        "/shares/{share_id}/restore": {"post": _op(
            "Restore a revoked link", "shares:write", _ref("Link"), params=[SHARE], tag="Links",
            body=_json({"type": "object", "properties": {"confirm_public": {"type": "boolean"}}}),
            description="The same address, PIN and people work again. A public link also needs `confirm_public` and "
                        "the `shares:public` scope. A link whose file is in the trash cannot be restored.")},
        "/shared": {"get": _op(
            "List what is shared with you", "shares:read", _list("SharedItem"), paged=True, tag="Links",
            description="Links that name your account's email address and work right now.")},
        "/shares/{share_id}/rotate": {"post": _op("Change the address or the shared PIN", "shares:write", _ref("LinkWithPins"),
                                                  params=[SHARE], tag="Links", body=_json({"type": "object", "required": ["what"],
                                                  "properties": {"what": {"type": "string", "enum": ["url", "pin"]}}}),
                                                  description="The old value stops working and current viewers are signed out.")},
        "/shares/{share_id}/recipients": {
            "get": _op("List recipients", "shares:read", _list("Recipient"), params=[SHARE], paged=True, tag="Links"),
            "post": _op("Add recipients", "shares:write", {"type": "object", "properties": {
                "recipients": {"type": "array", "items": _ref("Recipient")}, "pins": _ref("Pins")}}, status="201",
                params=[SHARE], tag="Links", body=_json({"type": "object", "properties": {
                    "recipients": {"type": "array", "items": {"type": "string"}}}})),
        },
        "/shares/{share_id}/invitations": {"post": _op(
            "Email the link to listed recipients", "shares:write", {"type": "object", "properties": {"queued": {"type": "integer"}}},
            status="202", params=[SHARE], tag="Links",
            description="Email-based links only. The message holds the link, never a PIN or the file name. "
                        "\"sent\" means the mail server accepted it, not that it reached the inbox.")},
        "/shares/{share_id}/recipients/{recipient_id}": {
            "patch": _op("Set or clear one recipient's end date", "shares:write", _ref("Recipient"), params=[SHARE, RECIPIENT],
                         tag="Links", body=_json({"type": "object", "required": ["expires_at"], "properties": {"expires_at": _TIME}})),
            "delete": _op("Revoke one recipient", "shares:write", _ref("Recipient"), params=[SHARE, RECIPIENT], tag="Links")},
        "/shares/{share_id}/qr": {"get": _op("QR code of the link address", "shares:read", params=[SHARE], tag="Links",
                                             description="Contains the address only, never a PIN.") | {"parameters": [
                                                 SHARE, {"name": "format", "in": "query", "schema": {"type": "string", "enum": ["svg", "png"], "default": "svg"}}]}},
        "/shares/{share_id}/activity": {"get": _op("Activity for a link", "activity:read", _list("Event"), params=[SHARE],
                                                   paged=True, tag="Activity")},
        "/users": {
            "get": _op("List users", "users:manage", _list("User"), paged=True, tag="Users"),
            "post": _op("Add a guest or a publisher", "users:manage", _ref("User"), status="201", tag="Users",
                        description="A guest signs in with an emailed link. A publisher added here has no password and "
                                    "signs in the same way; no setup link is returned. Admins cannot be added through the API.",
                        body=_json({"type": "object", "required": ["email", "name"], "properties": {
                            "email": {"type": "string"}, "name": {"type": "string"},
                            "role": {"type": "string", "enum": ["guest", "publisher"], "default": "guest"}}})),
        },
        "/users/{user_id}": {
            "get": _op("Get a user", "users:manage", _ref("User"), params=[USER], tag="Users"),
            "patch": _op("Rename a user or switch between guest and publisher", "users:manage", _ref("User"), params=[USER],
                         tag="Users", description="Changing the role signs the account out. An account that owns files "
                                                  "cannot become a guest.",
                         body=_json({"type": "object", "properties": {
                             "name": {"type": "string"}, "role": {"type": "string", "enum": ["guest", "publisher"]}}})),
        },
        "/users/{user_id}/suspend": {"post": _op("Suspend a user", "users:manage", _ref("User"), params=[USER], tag="Users")},
        "/users/{user_id}/reactivate": {"post": _op("Reactivate a user", "users:manage", _ref("User"), params=[USER], tag="Users")},
        "/users/{user_id}/access": {
            "get": _op("List the links that name a user's address", "users:manage", _list("Access"), params=[USER],
                       paged=True, tag="Users"),
            "delete": _op("Take a user off every link", "users:manage", {"type": "object", "properties": {
                "removed": {"type": "integer"}}}, params=[USER], tag="Users",
                description="The person is also signed out. Links themselves keep working for everyone else."),
        },
        "/folders": {
            "get": _op("List your folders", "files:read", _list("Folder"), paged=True, tag="Folders"),
            "post": _op("Create a folder", "files:write", _ref("Folder"), status="201", tag="Folders",
                        description="Folders nest up to five levels.",
                        body=_json({"type": "object", "required": ["name"], "properties": {
                            "name": {"type": "string"}, "parent_id": {**_ID, "nullable": True}}})),
        },
        "/folders/{folder_id}": {"delete": _op("Delete an empty folder", "files:write", status="204", params=[FOLDER], tag="Folders",
                                               description="The folder must be empty and its links revoked.")},
        "/openapi.json": {"get": _op("This document as JSON", "files:read", tag="Documentation") | {
            "security": [{"bearer": []}], "description": "Any valid token."}},
        "/openapi.yaml": {"get": _op("This document as YAML", "files:read", tag="Documentation") | {
            "security": [{"bearer": []}], "description": "Any valid token."}},
    }
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "Easy Share API", "version": __version__,
            "description": (
                "Upload files, publish versions, create and revoke share links.\n\n"
                "Authenticate with a personal token: `Authorization: Bearer es_...`. Create tokens on the API page. "
                "A token can never do more than its owner can do in the browser, and its scopes narrow that further. "
                "Browser sessions are not accepted here.\n\n"
                "Nothing becomes public by default. Public links, and publishing into them, need an explicit "
                "`confirm_public: true` and the `shares:public` scope.\n\n"
                "Creating calls (upload, new version, publish, new link, duplicate, invitations) accept an "
                "`Idempotency-Key` header. Repeating a call with the same key within 24 hours returns the first result "
                "(marked `Idempotent-Replay: true`, without PINs) instead of doing it again; reusing a key for a "
                "different request returns 409.\n\n"
                "Lists accept `limit` (max 100) and `offset`. Errors use one shape: `{\"error\": {\"code\", \"message\", \"request_id\"}}`."
            ),
            "license": {"name": "MIT"},
        },
        "servers": [{"url": f"{server_url}/api/v1"}],
        "tags": [{"name": "Files"}, {"name": "Links"}, {"name": "Folders"}, {"name": "Users"}, {"name": "Activity"}, {"name": "Documentation"}],
        "components": {
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer", "description": "Personal API token"}},
            "schemas": SCHEMAS,
        },
        "x-scopes": {scope: SCOPE_HELP[scope] for scope in API_SCOPES},
        "paths": paths,
    }
