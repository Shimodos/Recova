"""adjustments

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11 17:40:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UTC_DT = sqlmodel.sql.sqltypes.UTCDateTime
STR = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "adjustments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("created_at", UTC_DT(), nullable=False),
        sa.Column("date", sa.Date(), nullable=True),
        sa.Column("reason", STR(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("readiness_snapshot", sa.JSON(), nullable=True),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column("source", STR(), nullable=False),
        sa.Column("status", STR(), nullable=False),
        sa.Column("decided_at", UTC_DT(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("adjustments", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_adjustments_date"), ["date"], unique=False)


def downgrade() -> None:
    op.drop_table("adjustments")
