"""file requests, expiry reminders, summary emails

Revision ID: b95e3d7a1f64
Revises: a84d2e6f9c13
"""
from alembic import op
import sqlalchemy as sa


revision = 'b95e3d7a1f64'
down_revision = 'a84d2e6f9c13'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.add_column(sa.Column('allow_upload', sa.Boolean(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('uploads_count', sa.Integer(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('reminded_at', sa.DateTime(), nullable=True))
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('digest', sa.String(length=8), server_default='off', nullable=False))
        batch_op.add_column(sa.Column('digest_sent_at', sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('digest_sent_at')
        batch_op.drop_column('digest')
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.drop_column('reminded_at')
        batch_op.drop_column('uploads_count')
        batch_op.drop_column('allow_upload')
