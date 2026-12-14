"""load: TRIMP у тренировок и таблица нагрузки по дням

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11 18:10:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "load_daily",
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("trimp", sa.Float(), nullable=False),
        sa.Column("ctl", sa.Float(), nullable=False),
        sa.Column("atl", sa.Float(), nullable=False),
        sa.Column("tsb", sa.Float(), nullable=False),
        sa.Column("acwr", sa.Float(), nullable=True),
        sa.Column("run_km", sa.Float(), nullable=False),
        sa.Column("run_km_7d", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("date"),
    )
    with op.batch_alter_table("activities", schema=None) as batch_op:
        batch_op.add_column(sa.Column("trimp", sa.Float(), nullable=True))
        # в таблице уже есть строки — NOT NULL колонке нужно значение по умолчанию
        batch_op.add_column(sa.Column("trimp_estimated", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("activities", schema=None) as batch_op:
        batch_op.drop_column("trimp_estimated")
        batch_op.drop_column("trimp")
    op.drop_table("load_daily")
