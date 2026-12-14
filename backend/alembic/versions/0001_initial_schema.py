"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-11 16:55:16
"""
from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UTC_DT = sqlmodel.sql.sqltypes.UTCDateTime
STR = sqlmodel.sql.sqltypes.AutoString


def upgrade() -> None:
    op.create_table(
        "activities",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", STR(), nullable=True),
        sa.Column("sport", STR(), nullable=False),
        sa.Column("sport_type", STR(), nullable=True),
        sa.Column("start_time_utc", UTC_DT(), nullable=False),
        sa.Column("start_time_local", sa.DateTime(), nullable=True),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("moving_s", sa.Float(), nullable=True),
        sa.Column("elapsed_s", sa.Float(), nullable=True),
        sa.Column("distance_m", sa.Float(), nullable=True),
        sa.Column("avg_hr", sa.Float(), nullable=True),
        sa.Column("max_hr", sa.Float(), nullable=True),
        sa.Column("avg_speed_mps", sa.Float(), nullable=True),
        sa.Column("avg_pace_s_per_km", sa.Float(), nullable=True),
        sa.Column("elevation_gain_m", sa.Float(), nullable=True),
        sa.Column("elevation_loss_m", sa.Float(), nullable=True),
        sa.Column("avg_cadence_spm", sa.Float(), nullable=True),
        sa.Column("avg_power_w", sa.Float(), nullable=True),
        sa.Column("te_aerobic", sa.Float(), nullable=True),
        sa.Column("te_anaerobic", sa.Float(), nullable=True),
        sa.Column("training_load", sa.Float(), nullable=True),
        sa.Column("vo2max", sa.Float(), nullable=True),
        sa.Column("hr_zones_s", sa.JSON(), nullable=True),
        sa.Column("lap_count", sa.Integer(), nullable=True),
        sa.Column("garmin_workout_id", sa.Integer(), nullable=True),
        sa.Column("device_id", sa.Integer(), nullable=True),
        sa.Column("fit_path", STR(), nullable=True),
        sa.Column("source", STR(), nullable=False),
        sa.Column("raw_json", sa.Text(), nullable=True),
        sa.Column("updated_at", UTC_DT(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("activities", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_activities_local_date"), ["local_date"], unique=False)
        batch_op.create_index(batch_op.f("ix_activities_sport"), ["sport"], unique=False)
        batch_op.create_index(batch_op.f("ix_activities_start_time_utc"), ["start_time_utc"], unique=False)

    op.create_table(
        "athlete_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("max_hr", sa.Integer(), nullable=True),
        sa.Column("rest_hr", sa.Integer(), nullable=True),
        sa.Column("lthr", sa.Integer(), nullable=True),
        sa.Column("hr_zones", sa.JSON(), nullable=True),
        sa.Column("pace_zones", sa.JSON(), nullable=True),
        sa.Column("race_date", sa.Date(), nullable=True),
        sa.Column("race_goal_time_s", sa.Integer(), nullable=True),
        sa.Column("training_days", sa.JSON(), nullable=True),
        sa.Column("long_run_day", sa.Integer(), nullable=True),
        sa.Column("preferences", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "daily_health",
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("resting_hr", sa.Integer(), nullable=True),
        sa.Column("hrv_night_avg", sa.Float(), nullable=True),
        sa.Column("hrv_weekly_avg", sa.Float(), nullable=True),
        sa.Column("hrv_status", STR(), nullable=True),
        sa.Column("sleep_s", sa.Integer(), nullable=True),
        sa.Column("sleep_deep_s", sa.Integer(), nullable=True),
        sa.Column("sleep_light_s", sa.Integer(), nullable=True),
        sa.Column("sleep_rem_s", sa.Integer(), nullable=True),
        sa.Column("sleep_awake_s", sa.Integer(), nullable=True),
        sa.Column("sleep_score", sa.Integer(), nullable=True),
        sa.Column("sleep_start_utc", UTC_DT(), nullable=True),
        sa.Column("sleep_end_utc", UTC_DT(), nullable=True),
        sa.Column("body_battery_max", sa.Integer(), nullable=True),
        sa.Column("body_battery_min", sa.Integer(), nullable=True),
        sa.Column("stress_avg", sa.Integer(), nullable=True),
        sa.Column("steps", sa.Integer(), nullable=True),
        sa.Column("respiration_avg", sa.Float(), nullable=True),
        sa.Column("updated_at", UTC_DT(), nullable=False),
        sa.PrimaryKeyConstraint("date"),
    )
    op.create_table(
        "fit_files",
        sa.Column("name", STR(), nullable=False),
        sa.Column("path", STR(), nullable=False),
        sa.Column("file_type", STR(), nullable=True),
        sa.Column("start_time_utc", UTC_DT(), nullable=True),
        sa.Column("activity_id", sa.Integer(), nullable=True),
        sa.Column("laps_parsed", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("name"),
    )
    with op.batch_alter_table("fit_files", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_fit_files_activity_id"), ["activity_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_fit_files_start_time_utc"), ["start_time_utc"], unique=False)

    op.create_table(
        "garmin_readiness",
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.Column("level", STR(), nullable=True),
        sa.Column("feedback", STR(), nullable=True),
        sa.Column("recovery_time_min", sa.Integer(), nullable=True),
        sa.Column("acute_load", sa.Float(), nullable=True),
        sa.Column("chronic_load", sa.Float(), nullable=True),
        sa.Column("acwr", sa.Float(), nullable=True),
        sa.Column("acwr_status", STR(), nullable=True),
        sa.Column("updated_at", UTC_DT(), nullable=False),
        sa.PrimaryKeyConstraint("date"),
    )
    op.create_table(
        "metrics",
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("vo2max_running", sa.Float(), nullable=True),
        sa.Column("vo2max_cycling", sa.Float(), nullable=True),
        sa.Column("race_pred_5k_s", sa.Integer(), nullable=True),
        sa.Column("race_pred_10k_s", sa.Integer(), nullable=True),
        sa.Column("race_pred_hm_s", sa.Integer(), nullable=True),
        sa.Column("race_pred_m_s", sa.Integer(), nullable=True),
        sa.Column("training_status", STR(), nullable=True),
        sa.Column("lactate_threshold_hr", sa.Integer(), nullable=True),
        sa.Column("lactate_threshold_speed_mps", sa.Float(), nullable=True),
        sa.Column("updated_at", UTC_DT(), nullable=False),
        sa.PrimaryKeyConstraint("date"),
    )
    op.create_table(
        "raw_payloads",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("endpoint", STR(), nullable=False),
        sa.Column("key", STR(), nullable=False),
        sa.Column("fetched_at", UTC_DT(), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("endpoint", "key"),
    )
    op.create_table(
        "sync_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", STR(), nullable=False),
        sa.Column("started_at", UTC_DT(), nullable=False),
        sa.Column("finished_at", UTC_DT(), nullable=True),
        sa.Column("status", STR(), nullable=False),
        sa.Column("message", STR(), nullable=True),
        sa.Column("stats", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "activity_laps",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("activity_id", sa.Integer(), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("start_time_utc", UTC_DT(), nullable=True),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("distance_m", sa.Float(), nullable=True),
        sa.Column("avg_hr", sa.Float(), nullable=True),
        sa.Column("max_hr", sa.Float(), nullable=True),
        sa.Column("avg_speed_mps", sa.Float(), nullable=True),
        sa.Column("avg_pace_s_per_km", sa.Float(), nullable=True),
        sa.Column("avg_cadence_spm", sa.Float(), nullable=True),
        sa.Column("trigger", STR(), nullable=True),
        sa.ForeignKeyConstraint(["activity_id"], ["activities.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("activity_id", "idx"),
    )
    with op.batch_alter_table("activity_laps", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_activity_laps_activity_id"), ["activity_id"], unique=False)


def downgrade() -> None:
    op.drop_table("activity_laps")
    op.drop_table("sync_runs")
    op.drop_table("raw_payloads")
    op.drop_table("metrics")
    op.drop_table("garmin_readiness")
    op.drop_table("fit_files")
    op.drop_table("daily_health")
    op.drop_table("athlete_settings")
    op.drop_table("activities")
