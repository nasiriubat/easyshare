"""error log: who, which file and which link a problem was about

Revision ID: c7d81f2a9e30
Revises: e5a1c9d47b82
"""
from alembic import op
import sqlalchemy as sa


revision = 'c7d81f2a9e30'
down_revision = 'e5a1c9d47b82'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('error_log', schema=None) as batch_op:
        batch_op.add_column(sa.Column('method', sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column('user_id', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('artifact_id', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('share_id', sa.String(length=32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('error_log', schema=None) as batch_op:
        batch_op.drop_column('share_id')
        batch_op.drop_column('artifact_id')
        batch_op.drop_column('user_id')
        batch_op.drop_column('method')
