"""guest role and one-time sign-in links

Revision ID: d2a86f0c7e11
Revises: c41d7a9e5b20
"""
from alembic import op
import sqlalchemy as sa


revision = 'd2a86f0c7e11'
down_revision = 'c41d7a9e5b20'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_constraint('ck_users_role', type_='check')
        batch_op.create_check_constraint('ck_users_role', "role IN ('owner', 'admin', 'publisher', 'guest')")
    op.create_table(
        'login_links',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('email_norm', sa.String(length=320), nullable=False),
        sa.Column('email_display', sa.String(length=320), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
        sa.Column('used_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token_hash'),
    )
    op.create_index('ix_login_links_email', 'login_links', ['email_norm'])
    op.create_index('ix_login_links_expires', 'login_links', ['expires_at'])


def downgrade() -> None:
    op.drop_index('ix_login_links_expires', table_name='login_links')
    op.drop_index('ix_login_links_email', table_name='login_links')
    op.drop_table('login_links')
    op.execute("DELETE FROM users WHERE role = 'guest'")
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_constraint('ck_users_role', type_='check')
        batch_op.create_check_constraint('ck_users_role', "role IN ('owner', 'admin', 'publisher')")
