"""MCP server for Easy Share: lets an AI agent upload, publish and share through the REST API.

Run it on the machine where the agent runs (stdio transport):

    EASYSHARE_URL=https://app.example.org EASYSHARE_API_TOKEN=es_... easyshare-mcp

It holds no privileges of its own. Every tool is one or two REST calls made with the
token you give it, so the server applies the same ownership rules, scopes, rate limits
and audit log as for any other API client. In particular nothing becomes public unless
the call says `confirm_public` AND the token has the `shares:public` scope.

It never fetches a URL on the agent's behalf, and it reads local files only from inside
EASYSHARE_MCP_ROOT (unset = local file upload is off).
"""
from __future__ import annotations

import json
import mimetypes
import os
import secrets
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode, urlsplit

MAX_UPLOAD_BYTES = 100 * 1024 * 1024
INSTRUCTIONS = (
    "Easy Share publishes files behind access-controlled links. Uploads are private drafts: publish a version, "
    "then create a link. Always ask the human to confirm before (1) creating a public link or publishing with "
    "confirm_public, (2) revoking or restoring a link, (3) adding or removing people on a link or emailing them, "
    "(4) moving a file to the trash, (5) adding, suspending or changing a user or removing a person's access, or "
    "(6) anything else that changes who can see content. Prefer mode 'pin' or "
    "'email' over 'public'. PINs are returned once when a link is created: show them to the human and tell them "
    "to send PINs separately from the link. Never put a PIN into an uploaded file or a link label."
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the token to another address, so none is followed."""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class EasyShareError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{code}: {message} (HTTP {status})")
        self.status, self.code = status, code


class Client:
    """Minimal REST client. Tests replace `_send` to talk to an in-process app."""

    def __init__(self, base_url: str, token: str, upload_root: Optional[str] = None):
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("EASYSHARE_URL must be the address of your Easy Share, e.g. https://app.example.org")
        if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("EASYSHARE_URL must use https (plain http is accepted only for this machine)")
        if not token.startswith("es_"):
            raise ValueError("EASYSHARE_API_TOKEN must be an Easy Share API token (starts with es_)")
        self.base = base_url.rstrip("/") + "/api/v1"
        self.token = token
        self.root = Path(upload_root).expanduser().resolve() if upload_root else None

    def _send(self, method: str, url: str, headers: dict[str, str], data: Optional[bytes]) -> tuple[int, bytes]:
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with _OPENER.open(request, timeout=60) as response:  # scheme checked in __init__
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        except urllib.error.URLError as exc:
            raise EasyShareError(0, "unreachable", f"Could not reach Easy Share: {exc.reason}") from exc

    def call(self, method: str, path: str, body: Any = None, query: Optional[dict] = None,
             upload: Optional[tuple[str, bytes, dict[str, str]]] = None) -> Any:
        url = self.base + path
        if query:
            cleaned = {k: v for k, v in query.items() if v not in (None, "")}
            if cleaned:
                url += "?" + urlencode(cleaned)
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json", "X-EasyShare-Client": "mcp"}
        data = None
        if upload is not None:
            filename, content, fields = upload
            boundary = "easyshare" + secrets.token_hex(16)
            chunks = []
            for name, value in fields.items():
                chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
            safe = filename.replace('"', "").replace("\r", "").replace("\n", "")
            kind = mimetypes.guess_type(safe)[0] or "application/octet-stream"
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{safe}"\r\n'
                          f"Content-Type: {kind}\r\n\r\n".encode() + content + b"\r\n")
            chunks.append(f"--{boundary}--\r\n".encode())
            data = b"".join(chunks)
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        status, raw = self._send(method, url, headers, data)
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {}
        if not 200 <= status < 300:
            error = payload.get("error", {}) if isinstance(payload, dict) else {}
            code = error.get("code", "redirect_refused" if 300 <= status < 400 else "error")
            raise EasyShareError(status, code, error.get("message", "Request failed"))
        return payload

    def read_local(self, path: str) -> tuple[str, bytes]:
        """Read a file for upload, only from inside the configured folder."""
        if self.root is None:
            raise EasyShareError(0, "local_files_off", "Local file upload is off. Set EASYSHARE_MCP_ROOT to a folder to allow it.")
        target = (self.root / path).resolve() if not os.path.isabs(path) else Path(path).resolve()
        if self.root != target and self.root not in target.parents:
            raise EasyShareError(0, "outside_root", "That file is outside the folder this server may read.")
        if not target.is_file():
            raise EasyShareError(0, "not_found", "No such file.")
        if target.stat().st_size > MAX_UPLOAD_BYTES:
            raise EasyShareError(0, "too_large", "The file is too large to upload.")
        return target.name, target.read_bytes()


def _seg(value: str) -> str:
    return quote(str(value), safe="")


# --- Tools (plain functions, so they can be tested without the MCP runtime) -------------------

def upload_html(client: Client, name: str, html: str, description: str = "") -> dict:
    """Upload an HTML page from text. The result is a private draft."""
    return client.call("POST", "/files", {"name": name, "html": html, "description": description})


def upload_artifact(client: Client, path: str, name: str = "", description: str = "", entry_path: str = "") -> dict:
    """Upload a local file (HTML, ZIP website, PDF, image, Word, Excel, PowerPoint, CSV, text or Markdown) as a private draft."""
    filename, content = client.read_local(path)
    fields = {k: v for k, v in (("name", name), ("description", description), ("entry_path", entry_path)) if v}
    return client.call("POST", "/files", upload=(filename, content, fields))


def list_artifacts(client: Client, query: str = "", tag: str = "", limit: int = 25, offset: int = 0) -> dict:
    """List files you can manage, newest first."""
    return client.call("GET", "/files", query={"q": query, "tag": tag, "limit": limit, "offset": offset})


def get_artifact(client: Client, artifact_id: str) -> dict:
    """One file with its versions and who can currently reach it."""
    file = client.call("GET", f"/files/{_seg(artifact_id)}")
    versions = client.call("GET", f"/files/{_seg(artifact_id)}/versions", query={"limit": 100})
    return {"file": file, "versions": versions["items"]}


def create_version(client: Client, artifact_id: str, html: str = "", path: str = "") -> dict:
    """Add a new draft version from HTML text or a local file. It is not published."""
    if bool(html) == bool(path):
        raise EasyShareError(0, "bad_input", "Give exactly one of html or path.")
    if html:
        return client.call("POST", f"/files/{_seg(artifact_id)}/versions", {"name": "version", "html": html})
    filename, content = client.read_local(path)
    return client.call("POST", f"/files/{_seg(artifact_id)}/versions", upload=(filename, content, {}))


def publish_version(client: Client, artifact_id: str, version_id: str, confirm_public: bool = False) -> dict:
    """Make a version the published one. Does not create a link. If public links would
    start serving it, the server refuses unless confirm_public is true."""
    return client.call("POST", f"/files/{_seg(artifact_id)}/versions/{_seg(version_id)}/publish",
                       {"confirm_public": bool(confirm_public)})


def create_share_link(client: Client, label: str, mode: str, artifact_id: str = "", folder_id: str = "",
                      pin_strategy: str = "", recipients: Optional[list[str]] = None, viewing_mode: str = "preview",
                      expires_at: str = "", never_expires: bool = False, version_policy: str = "fixed",
                      watermark: bool = False, confirm_public: bool = False, include_subfolders: bool = False,
                      max_opens: int = 0, allow_upload: bool = False) -> dict:
    """Create a link to a file or a folder. mode is explicit: pin, email, email_pin or public.
    A folder link lists the folder's own files; include_subfolders adds everything below it.
    max_opens stops the link after that many people got through its check (0 = no limit).
    allow_upload (folder links, never public) lets recipients send files in; they arrive as drafts.
    Without expires_at or never_expires the link ends after the installation's default period."""
    if bool(artifact_id) == bool(folder_id):
        raise EasyShareError(0, "bad_input", "Give exactly one of artifact_id or folder_id.")
    body: dict[str, Any] = {"label": label, "mode": mode, "viewing_mode": viewing_mode, "watermark": bool(watermark),
                            "never_expires": bool(never_expires), "confirm_public": bool(confirm_public)}
    if pin_strategy:
        body["pin_strategy"] = pin_strategy
    if recipients:
        body["recipients"] = list(recipients)
    if expires_at:
        body["expires_at"] = expires_at
    if max_opens:
        body["max_opens"] = int(max_opens)
    if artifact_id:
        body["version_policy"] = version_policy
        return client.call("POST", f"/files/{_seg(artifact_id)}/shares", body)
    body["include_subfolders"] = bool(include_subfolders)
    body["allow_upload"] = bool(allow_upload)
    return client.call("POST", f"/folders/{_seg(folder_id)}/shares", body)


def list_share_links(client: Client, artifact_id: str = "", limit: int = 25, offset: int = 0) -> dict:
    """Links you manage, or the links of one file. Never includes PINs."""
    path = f"/files/{_seg(artifact_id)}/shares" if artifact_id else "/shares"
    return client.call("GET", path, query={"limit": limit, "offset": offset})


def update_share_link(client: Client, share_id: str, label: str = "", viewing_mode: str = "", expires_at: str = "",
                      never_expires: bool = False, watermark: Optional[bool] = None) -> dict:
    """Change a link's name, viewing rule, expiry or watermark. Who can open it cannot be changed."""
    body: dict[str, Any] = {}
    if label:
        body["label"] = label
    if viewing_mode:
        body["viewing_mode"] = viewing_mode
    if expires_at:
        body["expires_at"] = expires_at
    if never_expires:
        body["never_expires"] = True
    if watermark is not None:
        body["watermark"] = bool(watermark)
    return client.call("PATCH", f"/shares/{_seg(share_id)}", body)


def revoke_share_link(client: Client, share_id: str) -> dict:
    """Stop a link working for everyone. It can be restored later with restore_share_link."""
    return client.call("POST", f"/shares/{_seg(share_id)}/revoke")


def restore_share_link(client: Client, share_id: str, confirm_public: bool = False) -> dict:
    """Make a revoked link work again: same address, same PIN, same people."""
    return client.call("POST", f"/shares/{_seg(share_id)}/restore", {"confirm_public": bool(confirm_public)})


def copy_artifact(client: Client, artifact_id: str) -> dict:
    """Make a separate copy of a file, with its current version and no links."""
    return client.call("POST", f"/files/{_seg(artifact_id)}/copy")


def update_artifact(client: Client, artifact_id: str, name: str = "", description: Optional[str] = None,
                    folder_id: Optional[str] = None, tags: Optional[list[str]] = None, confirm_public: bool = False) -> dict:
    """Rename a file, change its description or tags, or move it. folder_id "" moves it out of
    every folder. Moving into a publicly shared folder needs confirm_public."""
    body: dict[str, Any] = {}
    if name:
        body["name"] = name
    if description is not None:
        body["description"] = description
    if folder_id is not None:
        body["folder_id"] = folder_id or None
        body["confirm_public"] = bool(confirm_public)
    if tags is not None:
        body["tags"] = list(tags)
    if not body:
        raise EasyShareError(0, "bad_input", "Give at least one thing to change.")
    return client.call("PATCH", f"/files/{_seg(artifact_id)}", body)


def trash_artifact(client: Client, artifact_id: str) -> dict:
    """Move a file to the trash. Its links are revoked. It stays in the trash for 30 days."""
    return client.call("DELETE", f"/files/{_seg(artifact_id)}")


def restore_artifact(client: Client, artifact_id: str) -> dict:
    """Take a file out of the trash. Its links stay revoked until each is restored."""
    return client.call("POST", f"/files/{_seg(artifact_id)}/restore")


def list_folders(client: Client, limit: int = 100, offset: int = 0) -> dict:
    """Your folders."""
    return client.call("GET", "/folders", query={"limit": limit, "offset": offset})


def create_folder(client: Client, name: str, parent_id: str = "") -> dict:
    """Create a folder, optionally inside another one."""
    return client.call("POST", "/folders", {"name": name, "parent_id": parent_id or None})


def list_recipients(client: Client, share_id: str, limit: int = 100, offset: int = 0) -> dict:
    """The people on a link's list, and whether each has opened it. Never includes PINs."""
    return client.call("GET", f"/shares/{_seg(share_id)}/recipients", query={"limit": limit, "offset": offset})


def add_recipients(client: Client, share_id: str, recipients: list[str]) -> dict:
    """Add people to a link's list (email addresses, or names for a link with personal PINs)."""
    return client.call("POST", f"/shares/{_seg(share_id)}/recipients", {"recipients": list(recipients)})


def remove_recipient(client: Client, share_id: str, recipient_id: str) -> dict:
    """Take one person off a link. They are signed out of it at once."""
    return client.call("DELETE", f"/shares/{_seg(share_id)}/recipients/{_seg(recipient_id)}")


def send_invitations(client: Client, share_id: str) -> dict:
    """Email the link to the people on its list who have not been invited recently."""
    return client.call("POST", f"/shares/{_seg(share_id)}/invitations")


def list_users(client: Client, limit: int = 100, offset: int = 0) -> dict:
    """Everyone with an account. Needs a token of an owner or admin with the users:manage permission."""
    return client.call("GET", "/users", query={"limit": limit, "offset": offset})


def add_user(client: Client, email: str, name: str, role: str = "guest") -> dict:
    """Add a guest (opens only what is shared with them) or a publisher (can upload and share).
    Both sign in with a link sent to their email. Admins cannot be added this way."""
    return client.call("POST", "/users", {"email": email, "name": name, "role": role})


def update_user(client: Client, user_id: str, name: str = "", role: str = "") -> dict:
    """Rename a user, or switch them between guest and publisher. A role change signs them out."""
    body = {key: value for key, value in (("name", name), ("role", role)) if value}
    if not body:
        raise EasyShareError(0, "bad_input", "Give a name or a role.")
    return client.call("PATCH", f"/users/{_seg(user_id)}", body)


def suspend_user(client: Client, user_id: str) -> dict:
    """Stop a guest or publisher from signing in, and sign them out now."""
    return client.call("POST", f"/users/{_seg(user_id)}/suspend")


def reactivate_user(client: Client, user_id: str) -> dict:
    """Let a suspended user sign in again."""
    return client.call("POST", f"/users/{_seg(user_id)}/reactivate")


def list_user_access(client: Client, user_id: str, limit: int = 100, offset: int = 0) -> dict:
    """The links that name a user's email address: what they can open."""
    return client.call("GET", f"/users/{_seg(user_id)}/access", query={"limit": limit, "offset": offset})


def remove_user_access(client: Client, user_id: str) -> dict:
    """Take a user off every link and sign them out. The links keep working for everyone else."""
    return client.call("DELETE", f"/users/{_seg(user_id)}/access")


def list_shared_with_me(client: Client, limit: int = 25, offset: int = 0) -> dict:
    """What other people shared with this account: links that work right now."""
    return client.call("GET", "/shared", query={"limit": limit, "offset": offset})


def get_access_logs(client: Client, artifact_id: str = "", share_id: str = "", limit: int = 50, offset: int = 0) -> dict:
    """Activity for one file or one link: opens, downloads, denied attempts."""
    if bool(artifact_id) == bool(share_id):
        raise EasyShareError(0, "bad_input", "Give exactly one of artifact_id or share_id.")
    path = f"/files/{_seg(artifact_id)}/activity" if artifact_id else f"/shares/{_seg(share_id)}/activity"
    return client.call("GET", path, query={"limit": limit, "offset": offset})


TOOLS = (upload_html, upload_artifact, list_artifacts, get_artifact, update_artifact, copy_artifact, trash_artifact,
         restore_artifact, create_version, publish_version, list_folders, create_folder,
         create_share_link, list_share_links, update_share_link, revoke_share_link, restore_share_link,
         list_recipients, add_recipients, remove_recipient, send_invitations, list_shared_with_me, get_access_logs,
         list_users, add_user, update_user, suspend_user, reactivate_user, list_user_access, remove_user_access)


def build_server(client: Client):
    """Register the tools with the MCP SDK (imported here so the rest works without it)."""
    import inspect

    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    server = MCPServer("easyshare", instructions=INSTRUCTIONS)
    import typing

    for func in TOOLS:
        # Hand the SDK real types (not the string annotations this module uses) and a
        # signature without the internal `client` argument.
        hints = typing.get_type_hints(func)
        parameters = [p.replace(annotation=hints.get(name, p.annotation))
                      for name, p in inspect.signature(func).parameters.items() if name != "client"]

        def tool(*args, __func=func, **kwargs):
            try:
                return __func(client, *args, **kwargs)
            except (EasyShareError, ValueError) as exc:
                # A refusal the agent should read and act on (missing confirmation, wrong
                # scope, unknown id, local files off). Anything else stays a generic crash.
                raise ToolError(str(exc)) from exc

        tool.__name__ = tool.__qualname__ = func.__name__
        tool.__doc__ = func.__doc__
        tool.__signature__ = inspect.Signature(parameters, return_annotation=dict)
        tool.__annotations__ = {**{p.name: p.annotation for p in parameters}, "return": dict}
        server.tool(name=func.__name__, description=inspect.getdoc(func))(tool)
    return server


def main() -> None:
    try:
        client = Client(os.environ.get("EASYSHARE_URL", ""), os.environ.get("EASYSHARE_API_TOKEN", ""),
                        os.environ.get("EASYSHARE_MCP_ROOT") or None)
    except ValueError as exc:
        raise SystemExit(str(exc))
    try:
        server = build_server(client)
    except ModuleNotFoundError:
        raise SystemExit("The MCP SDK is not installed. From the Easy Share folder run: uv sync --extra mcp")
    server.run("stdio")


if __name__ == "__main__":
    main()
