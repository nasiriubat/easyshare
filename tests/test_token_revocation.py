"""API tokens do not outlive the credentials or role they were made under."""
import pytest
from sqlalchemy import select

from easyshare.db import db
from easyshare.models import API_SCOPES, ApiToken, User
from easyshare.services import auth, tokens, users

NEW_PASSWORD = "another long passphrase 42"


def token_for(app, email):
    with app.app_context():
        user = db.scalar(select(User).where(User.email_norm == email))
        _token, raw = tokens.create(user, "script", list(API_SCOPES))
        db.commit()
        return raw


def works(app, raw):
    with app.app_context():
        return tokens.authenticate(raw) is not None


def account(email):
    return db.scalar(select(User).where(User.email_norm == email))


def test_revoke_all_tokens_ends_every_live_token_of_one_account(app, owner, make_user):
    make_user("pub@example.com")
    mine, mine_too, theirs = token_for(app, "owner@example.com"), token_for(app, "owner@example.com"), token_for(app, "pub@example.com")
    with app.app_context():
        assert tokens.revoke_all_tokens(account("owner@example.com")) == 2
        db.commit()
    assert not works(app, mine) and not works(app, mine_too)
    assert works(app, theirs), "other accounts keep theirs"
    with app.app_context():
        assert tokens.revoke_all_tokens(account("owner@example.com")) == 0, "already revoked ones are left alone"


def test_changing_the_password_revokes_tokens(app, owner):
    raw = token_for(app, "owner@example.com")
    with app.app_context():
        users.set_password(account("owner@example.com"), NEW_PASSWORD)
        db.commit()
    assert not works(app, raw)


def test_a_password_reset_through_an_emailed_link_revokes_tokens(app, owner):
    raw = token_for(app, "owner@example.com")
    with app.app_context():
        link = users.issue_account_token(account("owner@example.com"), "reset")
        db.commit()
        users.consume_account_token(link, NEW_PASSWORD)
        db.commit()
    assert not works(app, raw)


def test_turning_off_the_second_factor_revokes_tokens(app, owner):
    raw = token_for(app, "owner@example.com")
    with app.app_context():
        auth.disable_totp(account("owner@example.com"))
        db.commit()
    assert not works(app, raw)


@pytest.mark.parametrize("role", ["admin", "guest"])
def test_a_role_change_revokes_tokens_but_a_name_change_does_not(app, owner, make_user, role):
    make_user("pub@example.com")
    raw = token_for(app, "pub@example.com")
    with app.app_context():
        users.update_user(db.merge(owner), account("pub@example.com"), "Renamed", "publisher")
        db.commit()
    assert works(app, raw), "same role: nothing changes"
    with app.app_context():
        users.update_user(db.merge(owner), account("pub@example.com"), "Renamed", role)
        db.commit()
        assert db.scalar(select(ApiToken)).revoked_at is not None
    assert not works(app, raw)


def test_handing_over_ownership_revokes_both_accounts_tokens(app, owner, make_user):
    make_user("admin@example.com", role="admin")
    old, new = token_for(app, "owner@example.com"), token_for(app, "admin@example.com")
    with app.app_context():
        users.transfer_ownership(account("owner@example.com"), account("admin@example.com"))
        db.commit()
    assert not works(app, old) and not works(app, new)
