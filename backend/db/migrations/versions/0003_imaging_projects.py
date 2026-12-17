"""Multi-night imaging projects (v1.10): tables imaging_projects and
imaging_project_filter_goals, and the project_id column of observation_entries.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0003'
down_revision: str | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        'imaging_projects',
        sa.Column('pk', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.String(length=64), nullable=False),
        sa.Column('doc_key', sa.String(length=128), server_default='', nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('id', sa.String(length=128), nullable=True),
        sa.Column('name', sa.String(length=255), nullable=True),
        sa.Column('catalogue', sa.String(length=64), nullable=True),
        sa.Column('catalogue_group_id', sa.String(length=128), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=True),
        sa.Column('combination_id', sa.String(length=64), nullable=True),
        sa.Column('created_at', sa.String(length=40), nullable=True),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ['user_id'], ['users.user_id'], name=op.f('fk_imaging_projects_user_id_users'), ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('pk', name=op.f('pk_imaging_projects')),
        sa.UniqueConstraint('user_id', 'doc_key', 'id', name=op.f('uq_imaging_projects_user_id')),
    )
    with op.batch_alter_table('imaging_projects', schema=None) as batch_op:
        batch_op.create_index('ix_imaging_projects_combination_id', ['combination_id'], unique=False)
        batch_op.create_index('ix_imaging_projects_owner', ['user_id', 'doc_key'], unique=False)

    op.create_table(
        'imaging_project_filter_goals',
        sa.Column('pk', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('user_id', sa.String(length=64), nullable=False),
        sa.Column('doc_key', sa.String(length=128), server_default='', nullable=False),
        sa.Column('parent_pk', sa.Integer(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('id', sa.String(length=128), nullable=True),
        sa.Column('filter', sa.String(length=64), nullable=True),
        sa.Column('filter_id', sa.String(length=64), nullable=True),
        sa.Column('goal_minutes', sa.Float(), nullable=True),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ['parent_pk'],
            ['imaging_projects.pk'],
            name=op.f('fk_imaging_project_filter_goals_parent_pk_imaging_projects'),
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['user_id'],
            ['users.user_id'],
            name=op.f('fk_imaging_project_filter_goals_user_id_users'),
            ondelete='CASCADE',
        ),
        sa.PrimaryKeyConstraint('pk', name=op.f('pk_imaging_project_filter_goals')),
    )
    with op.batch_alter_table('imaging_project_filter_goals', schema=None) as batch_op:
        batch_op.create_index('ix_imaging_project_filter_goals_filter_id', ['filter_id'], unique=False)
        batch_op.create_index('ix_imaging_project_filter_goals_owner', ['user_id', 'doc_key'], unique=False)
        batch_op.create_index('ix_imaging_project_filter_goals_parent', ['parent_pk'], unique=False)

    with op.batch_alter_table('observation_entries', schema=None) as batch_op:
        batch_op.add_column(sa.Column('project_id', sa.String(length=64), nullable=True))
        batch_op.create_index('ix_observation_entries_project_id', ['project_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('observation_entries', schema=None) as batch_op:
        batch_op.drop_index('ix_observation_entries_project_id')
        batch_op.drop_column('project_id')

    with op.batch_alter_table('imaging_project_filter_goals', schema=None) as batch_op:
        batch_op.drop_index('ix_imaging_project_filter_goals_parent')
        batch_op.drop_index('ix_imaging_project_filter_goals_owner')
        batch_op.drop_index('ix_imaging_project_filter_goals_filter_id')
    op.drop_table('imaging_project_filter_goals')

    with op.batch_alter_table('imaging_projects', schema=None) as batch_op:
        batch_op.drop_index('ix_imaging_projects_owner')
        batch_op.drop_index('ix_imaging_projects_combination_id')
    op.drop_table('imaging_projects')
