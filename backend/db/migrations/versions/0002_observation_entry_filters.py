"""Per-filter breakdown of Observation Log entries (v1.10): table observation_entry_filters.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-16 11:26:41.824832
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0002'
down_revision: str | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'observation_entry_filters',
        sa.Column('pk', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.String(length=64), nullable=False),
        sa.Column('doc_key', sa.String(length=128), server_default='', nullable=False),
        sa.Column('parent_pk', sa.Integer(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('id', sa.String(length=128), nullable=True),
        sa.Column('filter', sa.String(length=64), nullable=True),
        sa.Column('filter_id', sa.String(length=64), nullable=True),
        sa.Column('frame_count', sa.Integer(), nullable=True),
        sa.Column('sub_exposure_seconds', sa.Float(), nullable=True),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ['parent_pk'],
            ['observation_entries.pk'],
            name=op.f('fk_observation_entry_filters_parent_pk_observation_entries'),
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.user_id'], name=op.f('fk_observation_entry_filters_user_id_users'), ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('pk', name=op.f('pk_observation_entry_filters')),
    )
    with op.batch_alter_table('observation_entry_filters', schema=None) as batch_op:
        batch_op.create_index('ix_observation_entry_filters_filter_id', ['filter_id'], unique=False)
        batch_op.create_index('ix_observation_entry_filters_owner', ['user_id', 'doc_key'], unique=False)
        batch_op.create_index('ix_observation_entry_filters_parent', ['parent_pk'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('observation_entry_filters', schema=None) as batch_op:
        batch_op.drop_index('ix_observation_entry_filters_parent')
        batch_op.drop_index('ix_observation_entry_filters_owner')
        batch_op.drop_index('ix_observation_entry_filters_filter_id')

    op.drop_table('observation_entry_filters')
