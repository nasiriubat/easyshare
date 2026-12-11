"""Managing guests: what a person can reach, removing it all, the sign-in setting, users in the API and MCP."""
import pytest
from sqlalchemy import select

from easyshare import mcp_server as mcp
from easyshare.db import db
from easyshare.models import Recipient, Share, User
from easyshare.services import PermissionDenied, shares

from .conftest import APP, Browser
from .test_api import Api, api, make_token  # noqa: F401
from .test_guests import ANNA, ask_for_link, link_from, sign_in_by_link, user_by
from .test_mcp import InProcess
from .test_shares import cfg, content, frame_path, make_share, open_link, outbox, published  # noqa: F401


# --- The access page -------------------------------------------------------------------------

def test_admin_sees_what_a_guest_can_open_and_removes_it_all(app, cfg, outbox, browser, published):
    make_share(app, cfg, published, mode="email", recipients=ANNA, label="First")
    make_share(app, cfg, published, mode="email", recipients=f"{ANNA}\nben@example.com", label="Second")
    make_share(app, cfg, published, mode="email", recipients="ben@example.com", label="Not hers")
    guest = sign_in_by_link(app, outbox)
    anna = user_by(app, ANNA)

    page = browser.get(f"/admin/users/{anna.id}/access").get_data(as_text=True)
    assert "First" in page and "Second" in page and "Not hers" not in page
    assert f"/admin/users/{anna.id}/access" in browser.get("/admin/users").get_data(as_text=True)

    done = browser.post(f"/admin/users/{anna.id}/access")
    assert done.status_code == 302
    with app.app_context():
        mine = list(db.scalars(select(Recipient).where(Recipient.email_norm == ANNA)))
        assert len(mine) == 2 and all(r.revoked_at is not None for r in mine)
        ben = list(db.scalars(select(Recipient).where(Recipient.email_norm == "ben@example.com")))
        assert all(r.revoked_at is None for r in ben), "other people on the same links are untouched"
        assert all(s.revoked_at is None for s in db.scalars(select(Share))), "the links themselves keep working"
    assert guest.get("/shared").status_code == 302, "and the guest is signed out"
    assert "No link names" in browser.get(f"/admin/users/{anna.id}/access").get_data(as_text=True)
    before = len(outbox)
    ask_for_link(Browser(app), ANNA)
    assert len(outbox) == before + 1, "the guest account still exists and may sign in, to an empty list"


def test_publisher_cannot_reach_the_access_page_or_remove_access(app, cfg, outbox, published, make_user):
    make_share(app, cfg, published, mode="email", recipients=ANNA)
    sign_in_by_link(app, outbox)
    anna = user_by(app, ANNA)
    make_user("pub@example.com")
    staff = Browser(app)
    staff.login("pub@example.com")
    assert staff.get(f"/admin/users/{anna.id}/access").status_code == 403
    assert staff.post(f"/admin/users/{anna.id}/access", form_page="/admin/files/").status_code == 403
    with app.app_context(), pytest.raises(PermissionDenied):
        shares.revoke_all_for(user_by(app, "pub@example.com"), ANNA)


def test_guest_sees_their_own_recent_activity(app, cfg, outbox, published):
    _sid, slug, _ = make_share(app, cfg, published, mode="email", recipients=ANNA)
    guest = sign_in_by_link(app, outbox)
    assert "Your recent activity" not in guest.get("/shared").get_data(as_text=True)
    open_link(guest, slug)
    page = guest.get("/shared").get_data(as_text=True)
    assert "Your recent activity" in page and "Q3 board pack" in page.split("Your recent activity")[1]


# --- The owner's switch ------------------------------------------------------------------------

def test_owner_can_switch_emailed_sign_in_off(app, cfg, outbox, browser, published):
    make_share(app, cfg, published, mode="email", recipients=ANNA)
    visitor = Browser(app)
    ask_for_link(visitor, ANNA)
    pending_link = link_from(outbox)
    assert "/login/link" in Browser(app).get("/login").get_data(as_text=True)

    saved = browser.post("/admin/settings/sharing", {"allow_public": "1"}, form_page="/admin/settings")
    assert saved.status_code == 302
    assert "/login/link" not in Browser(app).get("/login").get_data(as_text=True)
    assert Browser(app).get("/login/link").status_code == 404
    assert Browser(app).get(pending_link).status_code == 410, "a link sent before the switch no longer works"
    assert user_by(app, ANNA) is None

    browser.post(f"/admin/files/{published}/shares/new", {"label": "Pack", "mode": "email", "recipients": "ben@example.com",
                                                          "send_invite": "1", "viewing_mode": "preview"})
    assert "https://app.test/login" not in outbox[-1][2], "invitations stop pointing to a sign-in that is off"

    browser.post("/admin/settings/sharing", {"allow_public": "1", "link_signin": "1"}, form_page="/admin/settings")
    assert Browser(app).get("/login/link").status_code == 200


# --- Users through the API and MCP ---------------------------------------------------------------

def test_api_manages_guests_and_publishers_only(app, cfg, api, outbox, make_user):
    made = api.post("/users", json={"email": "kim@example.com", "name": "Kim"})
    assert made.status_code == 201 and made.get_json()["role"] == "guest" and made.get_json()["status"] == "active"
    kim = made.get_json()["id"]
    assert "link" not in str(made.get_json()).lower() and "token" not in str(made.get_json()).lower(), "no credential comes back"
    assert api.post("/users", json={"email": "boss@example.com", "name": "Boss", "role": "admin"}).status_code == 422
    assert api.post("/users", json={"email": "kim@example.com", "name": "Again"}).status_code == 422

    assert {u["email"] for u in api.get("/users").get_json()["items"]} == {"owner@example.com", "kim@example.com"}
    assert api.call("PATCH", f"/users/{kim}", json={"role": "publisher", "name": "Kim P"}).get_json()["role"] == "publisher"
    assert api.call("PATCH", f"/users/{kim}", json={"role": "admin"}).status_code == 422
    assert api.post(f"/users/{kim}/suspend").get_json()["status"] == "suspended"
    assert api.post(f"/users/{kim}/reactivate").get_json()["status"] in ("active", "pending")

    admin = make_user("admin@example.com", role="admin")
    assert api.get(f"/users/{admin.id}").status_code == 200
    assert api.post(f"/users/{admin.id}/suspend").status_code == 403, "the API never touches admins"
    owner_id = next(u["id"] for u in api.get("/users").get_json()["items"] if u["role"] == "owner")
    assert api.call("PATCH", f"/users/{owner_id}", json={"name": "X"}).status_code == 403


def test_api_users_need_the_permission_and_an_admin_account(app, cfg, api, make_user):
    without = Api(app, make_token(app, scopes=["files:read", "shares:read", "shares:write"]))
    assert without.get("/users").status_code == 403
    assert without.post("/users", json={"email": "x@example.com", "name": "X"}).status_code == 403
    make_user("pub@example.com")
    publisher = Api(app, make_token(app, email="pub@example.com"))
    assert publisher.get("/users").status_code == 403
    assert publisher.post("/users", json={"email": "x@example.com", "name": "X"}).status_code == 403
    assert user_by(app, "x@example.com") is None


def test_api_and_mcp_show_and_remove_a_persons_access(app, cfg, api, outbox, published):
    make_share(app, cfg, published, mode="email", recipients=ANNA, label="For Anna")
    sign_in_by_link(app, outbox)
    anna = user_by(app, ANNA).id
    access = api.get(f"/users/{anna}/access").get_json()["items"]
    assert [(a["name"], a["link"]["label"]) for a in access] == [("Q3 board pack", "For Anna")]

    agent = InProcess(app, make_token(app))
    assert [u["email"] for u in mcp.list_users(agent)["items"] if u["role"] == "guest"] == [ANNA]
    assert len(mcp.list_user_access(agent, anna)["items"]) == 1
    assert mcp.remove_user_access(agent, anna) == {"removed": 1}
    assert mcp.list_user_access(agent, anna)["items"] == []
    added = mcp.add_user(agent, "new@example.com", "New Person")
    assert added["role"] == "guest"
    assert mcp.update_user(agent, added["id"], role="publisher")["role"] == "publisher"
    assert mcp.suspend_user(agent, added["id"])["status"] == "suspended"
    assert mcp.reactivate_user(agent, added["id"])["status"] in ("active", "pending")
    with pytest.raises(mcp.EasyShareError):
        mcp.update_user(agent, added["id"])
