"""The guest-role migration rebuilds the users table. Nothing that points at a user may be lost."""
import sqlite3

from alembic import command

from easyshare import migrate


def test_users_table_rebuild_keeps_every_row_that_references_a_user(tmp_path):
    path = tmp_path / "easyshare.db"
    conf = migrate.alembic_config(path)
    command.upgrade(conf, "c41d7a9e5b20")

    con = sqlite3.connect(path)
    now = "2026-12-01 10:00:00"
    con.execute("INSERT INTO users (id, email_norm, email_display, name, role, status, theme, created_at, updated_at) "
                "VALUES ('u1', 'o@example.com', 'o@example.com', 'Olivia', 'owner', 'active', 'system', ?, ?)", (now, now))
    con.execute("INSERT INTO sessions (id, token_hash, kind, user_id, auth_method, auth_stage, auth_at, last_seen_at, "
                "expires_at, created_at) VALUES ('s1', 'h1', 'admin', 'u1', 'password', 'full', ?, ?, ?, ?)", (now,) * 4)
    con.execute("INSERT INTO account_tokens (id, user_id, purpose, token_hash, expires_at, created_at) "
                "VALUES ('t1', 'u1', 'reset', 'h2', ?, ?)", (now, now))
    con.execute("INSERT INTO artifacts (id, owner_id, name, description, kind, restricted_public, created_at, updated_at) "
                "VALUES ('a1', 'u1', 'Report', '', 'html', 0, ?, ?)", (now, now))
    con.commit()
    con.close()

    migrate.upgrade(path)

    con = sqlite3.connect(path)
    con.execute("PRAGMA foreign_keys=ON")
    for table in ("users", "sessions", "account_tokens", "artifacts"):
        assert con.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1, table
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    con.execute("INSERT INTO users (id, email_norm, email_display, name, role, status, theme, created_at, updated_at) "
                "VALUES ('u2', 'g@example.com', 'g@example.com', 'Guest', 'guest', 'active', 'system', ?, ?)", (now, now))
    try:
        con.execute("INSERT INTO users (id, email_norm, email_display, name, role, status, theme, created_at, updated_at) "
                    "VALUES ('u3', 'x@example.com', 'x@example.com', 'X', 'owner', 'active', 'system', ?, ?)", (now, now))
        raise AssertionError("a second owner was accepted")
    except sqlite3.IntegrityError:
        pass
    con.close()
