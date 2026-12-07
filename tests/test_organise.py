import io
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from easyshare import clock
from easyshare.db import db
from easyshare.models import Artifact, Folder, Share, Tag
from easyshare.services import PermissionDenied, ValidationError, artifacts, folders, shares

from .conftest import Browser
from .test_api import Api, make_token, new_file
from .test_files import PAGE, artifact_id, upload


def ids(browser, *names):
    return [artifact_id(upload(browser, f"{name}.html", PAGE)) for name in names]


# --- Tags, favourites, sorting -------------------------------------------------------------

def test_tags_are_per_owner_searchable_and_cleaned_up(app, browser, owner, make_user):
    make_user("bob@example.com")
    browser.login("owner@example.com")
    alpha, beta = ids(browser, "alpha", "beta")
    browser.post(f"/admin/files/{alpha}/tags", {"tags": " Report , client-A, report,  "}, form_page=f"/admin/files/{alpha}")
    with app.app_context():
        assert [t.name for t in db.get(Artifact, alpha).tags] == ["client-A", "Report"], "trimmed, de-duplicated ignoring case"
    listing = browser.get("/admin/files/?tag=report").get_data(as_text=True)
    assert "alpha" in listing and ">beta<" not in listing
    assert "alpha" in browser.get("/admin/files/?q=client-a").get_data(as_text=True), "search finds tags"

    too_many = browser.post(f"/admin/files/{alpha}/tags", {"tags": ",".join(f"t{i}" for i in range(11))},
                            form_page=f"/admin/files/{alpha}", follow_redirects=True)
    assert "at most 10 tags" in too_many.get_data(as_text=True)

    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.post(f"/admin/files/{alpha}/tags", {"tags": "mine"}, form_page="/admin/files/").status_code == 404
    assert "client-A" not in bob.get("/admin/files/").get_data(as_text=True), "other people's tags are not listed"

    browser.post(f"/admin/files/{alpha}/tags", {"tags": ""}, form_page=f"/admin/files/{alpha}")
    with app.app_context():
        assert db.scalar(select(Tag)) is None, "unused tags are removed"


def test_favourites_are_personal(app, browser, owner, make_user):
    make_user("admin@example.com", role="admin")
    browser.login("owner@example.com")
    alpha, beta = ids(browser, "alpha", "beta")
    browser.post(f"/admin/files/{alpha}/favorite", form_page="/admin/files/")
    favourites = browser.get("/admin/files/?fav=1").get_data(as_text=True)
    assert "alpha" in favourites and ">beta<" not in favourites
    admin = Browser(app)
    admin.login("admin@example.com")
    assert ">alpha<" not in admin.get("/admin/files/?fav=1").get_data(as_text=True), "another user's favourites are their own"
    browser.post(f"/admin/files/{alpha}/favorite", form_page="/admin/files/")
    assert ">alpha<" not in browser.get("/admin/files/?fav=1").get_data(as_text=True)
    evil = browser.post(f"/admin/files/{alpha}/favorite", {"next": "https://evil.test/"}, form_page="/admin/files/")
    assert evil.headers["Location"].startswith("/admin/files/"), "no open redirect"


def test_sort_by_name(app, browser, owner):
    browser.login("owner@example.com")
    ids(browser, "banana", "Apple", "cherry")
    by_name = browser.get("/admin/files/?sort=name").get_data(as_text=True)
    order = [by_name.index(f">{n}<") for n in ("Apple", "banana", "cherry")]
    assert order == sorted(order)
    newest = browser.get("/admin/files/").get_data(as_text=True)
    assert newest.index(">cherry<") < newest.index(">banana<")


# --- Bulk actions ----------------------------------------------------------------------------

def test_bulk_actions_check_every_file(app, cfg, browser, owner, make_user):
    make_user("bob@example.com")
    bob = Browser(app)
    bob.login("bob@example.com")
    bobs = artifact_id(upload(bob, "bobs.html", PAGE))
    browser.login("owner@example.com")
    alpha, beta = ids(browser, "alpha", "beta")
    with app.app_context():
        folder = folders.create(db.merge(owner), "Pack")
        db.commit()
        folder_id = folder.id

    # Bob tries to sweep the owner's files into the trash along with his own.
    result = bob.post("/admin/files/bulk", {"ids": [alpha, beta, bobs, "nope"], "action": "trash"},
                      form_page="/admin/files/", follow_redirects=True).get_data(as_text=True)
    assert "Done: 1. Skipped: 3." in result
    with app.app_context():
        assert db.get(Artifact, alpha).trashed_at is None and db.get(Artifact, bobs).trashed_at is not None
    assert bob.post("/admin/files/bulk", {"ids": [alpha], "action": "move", "folder_id": folder_id},
                    form_page="/admin/files/").status_code == 404, "another user's folder"

    moved = browser.post("/admin/files/bulk", {"ids": [alpha, beta], "action": "move", "folder_id": folder_id},
                         form_page="/admin/files/", follow_redirects=True).get_data(as_text=True)
    assert "Done: 2. Skipped: 0." in moved
    browser.post("/admin/files/bulk", {"ids": [alpha, beta], "action": "tag", "tag": "batch"}, form_page="/admin/files/")
    with app.app_context():
        assert {db.get(Artifact, a).folder_id for a in (alpha, beta)} == {folder_id}
        assert all("batch" in [t.name for t in db.get(Artifact, a).tags] for a in (alpha, beta))
    nothing = browser.post("/admin/files/bulk", {"action": "trash"}, form_page="/admin/files/", follow_redirects=True)
    assert "Select at least one file" in nothing.get_data(as_text=True)


def test_bulk_move_never_makes_files_public(app, cfg, browser, owner):
    browser.login("owner@example.com")
    alpha, beta = ids(browser, "alpha", "beta")
    with app.app_context():
        actor = db.merge(owner)
        folder = folders.create(actor, "Public pack")
        for aid in (alpha, beta):
            artifact = db.get(Artifact, aid)
            artifacts.publish(actor, artifact, artifact.versions[0])
        shares.create(actor, cfg, shares.ShareInput(label="Open", mode="public", confirm_public=True), folder=folder)
        db.commit()
        folder_id = folder.id
    result = browser.post("/admin/files/bulk", {"ids": [alpha, beta], "action": "move", "folder_id": folder_id},
                          form_page="/admin/files/", follow_redirects=True).get_data(as_text=True)
    assert "Done: 0. Skipped: 2." in result
    with app.app_context():
        assert db.get(Artifact, alpha).folder_id is None and shares.exposure(db.get(Artifact, alpha), cfg).level == "private"


# --- Nested folders --------------------------------------------------------------------------

def test_nested_folders_depth_names_and_delete(app, cfg, browser, owner, make_user):
    bob = make_user("bob@example.com")
    with app.app_context():
        actor = db.merge(owner)
        chain = [folders.create(actor, "Level 1")]
        for level in range(2, 6):
            chain.append(folders.create(actor, f"Level {level}", parent=chain[-1]))
        db.commit()
        assert folders.depth(chain[-1]) == 5
        with pytest.raises(ValidationError) as error:
            folders.create(actor, "Level 6", parent=chain[-1])
        assert error.value.key == "folders.error.too_deep"
        with pytest.raises(ValidationError):
            folders.create(actor, "level 2", parent=chain[0])  # same name in the same place, ignoring case
        folders.create(actor, "Level 2")  # the same name elsewhere is fine
        with pytest.raises(PermissionDenied):
            folders.create(db.merge(bob), "Sneaky", parent=chain[0])
        with pytest.raises(ValidationError) as error:
            folders.delete(actor, cfg, chain[0])
        assert error.value.key == "folders.error.not_empty", "a folder with folders inside is not empty"
        assert [(f.name, level) for f, level in folders.tree_for(actor)][:3] == [("Level 1", 0), ("Level 2", 1), ("Level 3", 2)]
        db.commit()
        top, second = chain[0].id, chain[1].id

    browser.login("owner@example.com")
    page = browser.get(f"/admin/folders/{second}").get_data(as_text=True)
    assert "Level 3" in page and f'href="/admin/folders/{top}"' in page, "subfolder and breadcrumb"
    created = browser.post("/admin/folders", {"name": "Sibling", "parent_id": top}, form_page="/admin/files/")
    assert created.status_code == 302
    browser.post(f"/admin/folders/{second}/rename", {"name": "Renamed"}, form_page=f"/admin/folders/{second}")
    clash = browser.post(f"/admin/folders/{second}/rename", {"name": "sibling"}, form_page=f"/admin/folders/{second}",
                         follow_redirects=True).get_data(as_text=True)
    assert "already have a folder with this name" in clash
    with app.app_context():
        assert db.get(Folder, second).name == "Renamed"

    stranger = Browser(app)
    stranger.login("bob@example.com")
    assert stranger.post(f"/admin/folders/{second}/rename", {"name": "x"}, form_page="/admin/files/").status_code == 404
    assert stranger.post("/admin/folders", {"name": "x", "parent_id": top}, form_page="/admin/files/").status_code == 404


def test_folder_link_does_not_reach_into_subfolders(app, cfg, browser, owner):
    browser.login("owner@example.com")
    top_file, deep_file = ids(browser, "top-file", "deep-file")
    with app.app_context():
        actor = db.merge(owner)
        top = folders.create(actor, "Top")
        inner = folders.create(actor, "Inner", parent=top)
        for aid, folder in ((top_file, top), (deep_file, inner)):
            artifact = db.get(Artifact, aid)
            artifacts.publish(actor, artifact, artifact.versions[0])
            folders.move(actor, cfg, artifact, folder)
        share, reveal = shares.create(actor, cfg, shares.ShareInput(label="L", mode="pin", pin_strategy="shared"), folder=top)
        db.commit()
        slug, pin = share.slug, reveal.shared_pin
    visitor = Browser(app)
    visitor.post(f"/s/{slug}/pin", {"pin": pin}, form_page=f"/s/{slug}")
    index = visitor.get(f"/s/{slug}", follow_redirects=True).get_data(as_text=True)
    assert "top-file" in index and "deep-file" not in index and "Inner" not in index
    assert visitor.get(f"/s/{slug}/f/{deep_file}").status_code == 404


# --- Editing a link ---------------------------------------------------------------------------

def test_edit_link_settings(app, cfg, browser, owner, make_user):
    make_user("bob@example.com")
    api = Api(app, make_token(app))
    fid, _vid = new_file(api)
    created = api.post(f"/files/{fid}/shares", json={"label": "Before", "mode": "pin", "pin_strategy": "shared",
                                                    "viewing_mode": "preview_download"}).get_json()
    link, pin = created["link"], created["pins"]["shared"]
    slug = link["url"].rsplit("/", 1)[1]
    visitor = Browser(app)
    visitor.post(f"/s/{slug}/pin", {"pin": pin}, form_page=f"/s/{slug}")
    assert visitor.get(f"/s/{slug}/download").status_code == 200

    browser.login("owner@example.com")
    browser.post(f"/admin/shares/{link['id']}/edit", {"label": "After", "viewing_mode": "preview", "expiry": "7",
                                                     "watermark": "1"}, form_page=f"/admin/shares/{link['id']}")
    with app.app_context():
        share = db.get(Share, link["id"])
        assert share.label == "After" and shares.watermark_on(share) and (share.expires_at - clock.now()).days in (6, 7)
        assert share.mode == "pin" and share.slug == slug, "who can open it and the address do not change"
    assert visitor.get(f"/s/{slug}/download").status_code == 403, "a tighter viewing rule applies to open sessions at once"

    patched = api.call("PATCH", f"/shares/{link['id']}", json={"expires_at": "2099-06-01T00:00:00Z", "watermark": False}).get_json()
    assert patched["expires_at"] == "2099-06-01T00:00:00Z" and patched["watermark"] is False and patched["label"] == "After"
    assert api.call("PATCH", f"/shares/{link['id']}", json={"mode": "public"}).status_code == 422, "mode is not editable"
    assert api.call("PATCH", f"/shares/{link['id']}", json={"expires_at": "2001-01-01T00:00:00Z"}).status_code == 422
    assert api.call("PATCH", f"/shares/{link['id']}", json={"starts_at": "2100-01-01T00:00:00Z"}).status_code == 422, "start after expiry"

    bob = Browser(app)
    bob.login("bob@example.com")
    assert bob.post(f"/admin/shares/{link['id']}/edit", {"label": "Hijack", "viewing_mode": "download"},
                    form_page="/admin/shares").status_code == 404
    assert Api(app, make_token(app, "bob@example.com")).call("PATCH", f"/shares/{link['id']}", json={"label": "x"}).status_code == 404

    api.post(f"/shares/{link['id']}/revoke")
    assert api.call("PATCH", f"/shares/{link['id']}", json={"label": "Zombie"}).status_code == 422
    with app.app_context():
        assert db.get(Share, link["id"]).label == "After"


def test_tags_and_nested_folders_over_api(app, owner):
    api = Api(app, make_token(app))
    fid, _vid = new_file(api, name="Tagged", publish=False)
    assert api.call("PATCH", f"/files/{fid}", json={"tags": ["Q3", "finance"]}).get_json()["tags"] == ["finance", "Q3"]
    assert [f["name"] for f in api.get("/files?tag=q3").get_json()["items"]] == ["Tagged"]
    assert api.call("PATCH", f"/files/{fid}", json={"tags": "q3"}).status_code == 422
    top = api.post("/folders", json={"name": "Top"}).get_json()
    inner = api.post("/folders", json={"name": "Inner", "parent_id": top["id"]}).get_json()
    assert inner["parent_id"] == top["id"] and top["parent_id"] is None
    assert api.call("DELETE", f"/folders/{top['id']}").status_code == 422
    assert api.post("/folders", json={"name": "x", "parent_id": "nope"}).status_code == 404
