"""watch push: связка тренировки плана с записью в календаре Garmin

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11 20:17:39.815098
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0005'
down_revision: str | Sequence[str] | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table('planned_workouts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('garmin_schedule_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('garmin_pushed_version', sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('planned_workouts', schema=None) as batch_op:
        batch_op.drop_column('garmin_pushed_version')
        batch_op.drop_column('garmin_schedule_id')
