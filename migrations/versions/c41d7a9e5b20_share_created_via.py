"""where a link was made

Revision ID: c41d7a9e5b20
Revises: 32973397547c
"""
from alembic import op
import sqlalchemy as sa


revision = 'c41d7a9e5b20'
down_revision = '32973397547c'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.add_column(sa.Column('created_via', sa.String(length=8), server_default='app', nullable=False))
        batch_op.create_check_constraint('ck_shares_created_via', "created_via IN ('app', 'api', 'mcp')")
    # Links that already exist: the activity log recorded who made each one.
    op.execute("""
        UPDATE shares SET created_via = (
            SELECT e.actor_type FROM activity_events e
            WHERE e.share_id = shares.id AND e.event_type = 'share.created' AND e.actor_type IN ('api', 'mcp')
            ORDER BY e.occurred_at LIMIT 1)
        WHERE EXISTS (
            SELECT 1 FROM activity_events e
            WHERE e.share_id = shares.id AND e.event_type = 'share.created' AND e.actor_type IN ('api', 'mcp'))
    """)


def downgrade() -> None:
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.drop_constraint('ck_shares_created_via', type_='check')
        batch_op.drop_column('created_via')
