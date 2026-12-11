"""Share links: policy, credentials and recipient sessions.

Everything that decides whether a recipient may see something lives here, so the web
routes, the content gateway and (later) the API all ask the same questions.

The code is split by concern; every public name is re-exported here, so callers keep
using `from easyshare.services import shares` and `shares.<name>`:

- access: who may manage a link, its state, what it serves, exposure, open/upload counters
- recipients: recipient lists, PINs, guest grants, invitations
- gate: PIN checks, email codes, first open, viewer sessions
- creation: ShareInput, create, duplicate
- manage: edit, revoke, restore, rotate, "never public" and suspend

Module-level settings (UPLOADS_PER_LINK, UPLOAD_BYTES_PER_LINK and the like) are read from the submodule that
defines them, so a test that changes one must patch it there (e.g. `shares.access`).
"""
from .access import (
    UPLOAD_BYTES_PER_LINK,
    UPLOAD_BYTES_PER_OWNER,
    UPLOADS_PER_LINK,
    Exposure,
    can_manage,
    check_upload_room,
    claim_open,
    claim_upload,
    covering_links,
    exposure,
    folder_files,
    folder_paths,
    folder_scope,
    for_artifact,
    for_folder,
    get_for,
    links_reaching,
    list_for,
    live_folder_links,
    pending_received_bytes,
    public_allowed,
    public_folder_links,
    public_latest_links,
    publish_public_impact,
    received_bytes,
    resolve_version,
    servable,
    state,
    subfolder_ids,
    target_owner_id,
    unrestrict_public_impact,
    upload_refusal,
    used_up,
    watermark_on,
)
from .creation import (
    DEFAULT_EXPIRY,
    MAX_OPENS_LIMIT,
    RESERVED_SLUGS,
    SLUG_RE,
    VIA,
    ShareInput,
    create,
    default_expiry,
    default_label,
    duplicate,
    share_input,
)
from .gate import (
    OTP_COOLDOWN_S,
    OTP_FAILS_PER_HOUR,
    OTP_LOCK_S,
    OTP_MAX_ATTEMPTS,
    OTP_TTL,
    VIEWER_ABSOLUTE,
    load_viewer_session,
    note_first_open,
    otp_locked,
    request_otp,
    start_viewer_session,
    verify_otp,
    verify_pin,
    viewer_identity,
    viewer_session_ok,
)
from .manage import (
    ShareUpdate,
    edit,
    restore,
    revoke,
    rotate_shared_pin,
    rotate_url,
    set_restricted,
    set_suspended,
)
from .recipients import (
    INVITE_COOLDOWN,
    MAX_RECIPIENTS,
    Reveal,
    add_recipients,
    get_recipient,
    grants_for,
    invitable,
    mark_invited,
    normalize_pin,
    parse_recipients,
    recent_for,
    recipient_active,
    recipient_for,
    revoke_all_for,
    revoke_recipient,
    rotate_recipient_pin,
    set_recipient_expiry,
    shared_with,
)

__all__ = [
    # access
    "UPLOAD_BYTES_PER_LINK", "UPLOAD_BYTES_PER_OWNER", "UPLOADS_PER_LINK", "Exposure", "can_manage", "check_upload_room", "claim_open", "claim_upload", "covering_links", "exposure",
    "folder_files", "folder_paths", "folder_scope", "for_artifact", "for_folder", "get_for", "links_reaching",
    "list_for", "live_folder_links", "pending_received_bytes", "public_allowed", "public_folder_links", "public_latest_links",
    "publish_public_impact", "received_bytes", "resolve_version", "servable", "state", "subfolder_ids", "target_owner_id",
    "unrestrict_public_impact", "upload_refusal", "used_up", "watermark_on",
    # creation
    "DEFAULT_EXPIRY", "MAX_OPENS_LIMIT", "RESERVED_SLUGS", "SLUG_RE", "VIA", "ShareInput", "create",
    "default_expiry", "default_label", "duplicate", "share_input",
    # gate
    "OTP_COOLDOWN_S", "OTP_FAILS_PER_HOUR", "OTP_LOCK_S", "OTP_MAX_ATTEMPTS", "OTP_TTL", "VIEWER_ABSOLUTE",
    "load_viewer_session", "note_first_open", "otp_locked",
    "request_otp", "start_viewer_session", "verify_otp", "verify_pin", "viewer_identity", "viewer_session_ok",
    # manage
    "ShareUpdate", "edit", "restore", "revoke", "rotate_shared_pin", "rotate_url", "set_restricted", "set_suspended",
    # recipients
    "INVITE_COOLDOWN", "MAX_RECIPIENTS", "Reveal", "add_recipients", "get_recipient", "grants_for", "invitable",
    "mark_invited", "normalize_pin", "parse_recipients", "recent_for", "recipient_active", "recipient_for",
    "revoke_all_for", "revoke_recipient", "rotate_recipient_pin", "set_recipient_expiry", "shared_with",
]
