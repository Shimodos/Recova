"""garmin ids bigint: идентификаторы Garmin в Postgres — BIGINT

activityId (~2,5·10¹⁰) и deviceId (~3,4·10⁹) не помещаются в INTEGER Postgres (до 2,1·10⁹), workoutId
(~1,8·10⁹) близок к пределу. В SQLite INTEGER и так 64-битный, поэтому там миграция ничего не делает
(и не пересоздаёт таблицы batch-режимом).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-13 16:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = '0008'
down_revision: str | Sequence[str] | None = '0007'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    ("activities", "id"),
    ("activities", "garmin_workout_id"),
    ("activities", "device_id"),
    ("activity_laps", "activity_id"),
    ("fit_files", "activity_id"),
    ("planned_workouts", "garmin_workout_id"),
    ("planned_workouts", "garmin_schedule_id"),
    ("planned_workouts", "matched_activity_id"),
    ("garmin_calendar", "id"),
    ("garmin_calendar", "workout_id"),
    ("garmin_calendar", "plan_id"),
)


# Ключи, которые приходят от Garmin: в Postgres первые миграции создали им счётчик-автоинкремент (SERIAL,
# 32-битный) — он не нужен и мешает (setval на max(id) за пределами INTEGER).
GARMIN_KEYS = (("activities", "id"), ("garmin_calendar", "id"))


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for table, column in COLUMNS:
        op.alter_column(table, column, type_=sa.BigInteger(), existing_type=sa.Integer())
    for table, column in GARMIN_KEYS:
        op.execute(f"ALTER TABLE {table} ALTER COLUMN {column} DROP DEFAULT")
        op.execute(f"DROP SEQUENCE IF EXISTS {table}_{column}_seq")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for table, column in COLUMNS:
        op.alter_column(table, column, type_=sa.Integer(), existing_type=sa.BigInteger())
