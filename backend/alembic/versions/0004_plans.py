"""plans: план подготовки и тренировки плана

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-11 19:30:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UTC_DT = sqlmodel.sql.sqltypes.UTCDateTime
STR = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "plans",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", STR(), nullable=False),
        sa.Column("race_date", sa.Date(), nullable=False),
        sa.Column("goal_time_s", sa.Integer(), nullable=True),
        sa.Column("created_at", UTC_DT(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("inputs", sa.JSON(), nullable=True),
        sa.Column("weeks", sa.JSON(), nullable=True),
        sa.Column("warnings", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("plans", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_plans_active"), ["active"], unique=False)

    op.create_table(
        "planned_workouts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("plan_id", sa.Integer(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("week", sa.Integer(), nullable=False),
        sa.Column("phase", STR(), nullable=False),
        sa.Column("type", STR(), nullable=False),
        sa.Column("title", STR(), nullable=False),
        sa.Column("description", STR(), nullable=True),
        sa.Column("structure", sa.JSON(), nullable=True),
        sa.Column("target_distance_m", sa.Float(), nullable=True),
        sa.Column("target_duration_s", sa.Float(), nullable=True),
        sa.Column("hard", sa.Boolean(), nullable=False),
        sa.Column("status", STR(), nullable=False),
        sa.Column("garmin_workout_id", sa.Integer(), nullable=True),
        sa.Column("matched_activity_id", sa.Integer(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["plan_id"], ["plans.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("planned_workouts", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_planned_workouts_date"), ["date"], unique=False)
        batch_op.create_index(batch_op.f("ix_planned_workouts_plan_id"), ["plan_id"], unique=False)


def downgrade() -> None:
    op.drop_table("planned_workouts")
    op.drop_table("plans")
