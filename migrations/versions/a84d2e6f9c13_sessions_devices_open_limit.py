"""session device details, known devices, open limit on links

Revision ID: a84d2e6f9c13
Revises: f3c97a1d5b42
"""
from alembic import op
import sqlalchemy as sa


revision = 'a84d2e6f9c13'
down_revision = 'f3c97a1d5b42'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('user_agent', sa.String(length=300), nullable=True))
        batch_op.add_column(sa.Column('ip', sa.String(length=64), nullable=True))
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.add_column(sa.Column('max_opens', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('opens_used', sa.Integer(), server_default='0', nullable=False))
    op.create_table(
        'known_devices',
        sa.Column('id', sa.String(length=32), nullable=False),
        sa.Column('user_id', sa.String(length=32), nullable=False),
        sa.Column('device_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('last_seen_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('uq_known_devices', 'known_devices', ['user_id', 'device_hash'], unique=True)


def downgrade() -> None:
    op.drop_index('uq_known_devices', table_name='known_devices')
    op.drop_table('known_devices')
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.drop_column('opens_used')
        batch_op.drop_column('max_opens')
    with op.batch_alter_table('sessions', schema=None) as batch_op:
        batch_op.drop_column('ip')
        batch_op.drop_column('user_agent')
