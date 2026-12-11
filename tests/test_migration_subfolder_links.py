"""The subfolder-links migration rebuilds the files and links tables. Existing rows must survive."""
import sqlite3

from alembic import command

from easyshare import migrate


def test_files_and_links_survive_and_old_links_exclude_subfolders(tmp_path):
    path = tmp_path / "easyshare.db"
    command.upgrade(migrate.alembic_config(path), "d2a86f0c7e11")
    con = sqlite3.connect(path)
    now = "2026-12-01 10:00:00"
    con.execute("INSERT INTO users (id, email_norm, email_display, name, role, status, theme, created_at, updated_at) "
                "VALUES ('u1', 'o@example.com', 'o@example.com', 'Olivia', 'owner', 'active', 'system', ?, ?)", (now, now))
    con.execute("INSERT INTO folders (id, owner_id, name, name_norm, created_at, updated_at) VALUES ('f1', 'u1', 'Pack', 'pack', ?, ?)", (now, now))
    con.execute("INSERT INTO artifacts (id, owner_id, folder_id, name, description, kind, restricted_public, created_at, updated_at) "
                "VALUES ('a1', 'u1', 'f1', 'Report', '', 'html', 0, ?, ?)", (now, now))
    con.execute("INSERT INTO versions (id, artifact_id, number, uploader_id, original_name, mime, size_bytes, sha256, storage_key, "
                "state, preview_state, created_at) VALUES ('v1', 'a1', 1, 'u1', 'r.html', 'text/html', 5, 'x', "
                "'0123456789abcdef0123456789abcdef', 'published', 'ready', ?)", (now,))
    con.execute("INSERT INTO shares (id, folder_id, creator_id, label, slug, custom_slug, mode, pin_strategy, version_policy, "
                "viewing_mode, focus_allowed, fullscreen_allowed, direct_focus, generation, notify_first, created_via, "
                "created_at, updated_at) VALUES ('s1', 'f1', 'u1', 'Pack', 'slug-one', 0, 'pin', 'shared', 'latest', "
                "'preview', 1, 1, 0, 1, 0, 'app', ?, ?)", (now, now))
    con.execute("INSERT INTO recipients (id, share_id, label, generation, created_at) VALUES ('r1', 's1', 'Anna', 1, ?)", (now,))
    con.commit()
    con.close()

    migrate.upgrade(path)

    con = sqlite3.connect(path)
    con.execute("PRAGMA foreign_keys=ON")
    for table in ("users", "folders", "artifacts", "versions", "shares", "recipients"):
        assert con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1, table
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("SELECT include_subfolders FROM shares").fetchone()[0] == 0
    con.execute("UPDATE artifacts SET kind = 'office'")
    try:
        con.execute("UPDATE artifacts SET kind = 'program'")
        raise AssertionError("an unknown kind was accepted")
    except sqlite3.IntegrityError:
        pass
    con.close()
