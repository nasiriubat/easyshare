"""time zone per user, sender and file name on the gate, refused-attempts alert, video kind

Revision ID: e5a1c9d47b82
Revises: b95e3d7a1f64
"""
from alembic import op
import sqlalchemy as sa


revision = 'e5a1c9d47b82'
down_revision = 'b95e3d7a1f64'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('artifacts', schema=None) as batch_op:
        batch_op.drop_constraint('ck_artifacts_kind', type_='check')
        batch_op.create_check_constraint(
            'ck_artifacts_kind', "kind IN ('html', 'site', 'pdf', 'docx', 'image', 'text', 'office', 'video')")
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.add_column(sa.Column('show_identity', sa.Boolean(), server_default='1', nullable=False))
        batch_op.add_column(sa.Column('attempts_alerted_at', sa.DateTime(), nullable=True))
    # New links show the file name and the sender on the PIN page. Links that were sent before
    # this upgrade keep showing only "Protected content": what they disclose does not change.
    op.execute("UPDATE shares SET show_identity = 0")
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('timezone', sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('timezone')
    with op.batch_alter_table('shares', schema=None) as batch_op:
        batch_op.drop_column('attempts_alerted_at')
        batch_op.drop_column('show_identity')
    with op.batch_alter_table('artifacts', schema=None) as batch_op:
        batch_op.drop_constraint('ck_artifacts_kind', type_='check')
        batch_op.create_check_constraint(
            'ck_artifacts_kind', "kind IN ('html', 'site', 'pdf', 'docx', 'image', 'text', 'office')")
