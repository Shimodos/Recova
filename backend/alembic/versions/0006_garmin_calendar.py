"""garmin calendar: запланированное в календаре Garmin (тренировки, забеги)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-12 16:58:15.004415
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op


revision: str = '0006'
down_revision: str | Sequence[str] | None = '0005'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('garmin_calendar',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('date', sa.Date(), nullable=False),
    sa.Column('item_type', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('title', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('sport', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    sa.Column('workout_id', sa.Integer(), nullable=True),
    sa.Column('plan_id', sa.Integer(), nullable=True),
    sa.Column('is_race', sa.Boolean(), nullable=False),
    sa.Column('ours', sa.Boolean(), nullable=False),
    sa.Column('details', sa.JSON(), nullable=True),
    sa.Column('fetched_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('garmin_calendar', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_garmin_calendar_date'), ['date'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('garmin_calendar', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_garmin_calendar_date'))

    op.drop_table('garmin_calendar')
