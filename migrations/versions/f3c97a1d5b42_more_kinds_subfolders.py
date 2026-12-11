"""text and office file kinds; folder links that include subfolders

Revision ID: f3c97a1d5b42
Revises: d2a86f0c7e11
"""
from alembic import op
import sqlalchemy as sa


revision = 'f3c97a1d5b42'
down_revision = 'd2a86f0c7e11'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('artifacts', schema=None) as batch_op:
        batch_op.drop_constraint('ck_artifacts_kind', type_='check')
        batch_op.create_check_constraint(
            'ck_artifacts_kind', "kind IN ('html', 'site', 'pdf', 'docx', 'image', 'text', 'office')")
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.add_column(sa.Column('include_subfolders', sa.Boolean(), server_default='0', nullable=False))


def downgrade() -> None:
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.drop_column('include_subfolders')
    with op.batch_alter_table('artifacts', schema=None) as batch_op:
        batch_op.drop_constraint('ck_artifacts_kind', type_='check')
        batch_op.create_check_constraint('ck_artifacts_kind', "kind IN ('html', 'site', 'pdf', 'docx', 'image')")
