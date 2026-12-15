"""Таблицы базы: SQLite (data/coach.db) или Postgres (Neon) — см. docs/09-database.md.

Время — aware UTC (тип UTCDateTime в SQLModel требует tzinfo).
Исключение — start_time_local: локальное «настенное» время без пояса.
"""

from datetime import date as Date
from datetime import datetime, timezone
from typing import Any

from pydantic import NaiveDatetime
from sqlalchemy import JSON, BigInteger, Column, Text, UniqueConstraint
from sqlalchemy.orm import deferred
from sqlmodel import Field, SQLModel

# Идентификаторы Garmin (activityId ~2,5·10¹⁰, deviceId ~3,4·10⁹, workoutId ~1,8·10⁹) не помещаются
# в INTEGER Postgres (до 2,1·10⁹). В SQLite INTEGER и так 64-битный; в Postgres их меняет миграция 0008.
GID = BigInteger


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# Сырой ответ Garmin по тренировке: пишется синком и импортом, программой не читается, а весит больше
# всех остальных полей вместе (вся история — ~165 МБ в памяти). Поэтому колонка «отложенная»: обычный
# select(Activity) её не загружает, чтение a.raw_json делает отдельный запрос. Способ — mapper properties
# + deferred() из SQLAlchemy; для SQLModel проверено на 0.0.50 / SQLAlchemy 2.1.10 (2026-12-15).
_ACTIVITY_RAW_JSON = Column("raw_json", Text)


class Activity(SQLModel, table=True):
    __tablename__ = "activities"
    __mapper_args__ = {"properties": {"raw_json": deferred(_ACTIVITY_RAW_JSON)}}

    id: int = Field(primary_key=True, sa_type=GID, sa_column_kwargs={"autoincrement": False}, description="Garmin activityId")
    name: str | None = None
    sport: str = Field(index=True, description="activityType: running, trail_running, cycling…")
    sport_type: str | None = None
    start_time_utc: datetime = Field(index=True)
    start_time_local: NaiveDatetime | None = None
    local_date: Date = Field(index=True)
    duration_s: float | None = None
    moving_s: float | None = None
    elapsed_s: float | None = None
    distance_m: float | None = None
    avg_hr: float | None = None
    max_hr: float | None = None
    avg_speed_mps: float | None = None
    avg_pace_s_per_km: float | None = None
    elevation_gain_m: float | None = None
    elevation_loss_m: float | None = None
    avg_cadence_spm: float | None = None
    avg_power_w: float | None = None
    te_aerobic: float | None = None
    te_anaerobic: float | None = None
    training_load: float | None = None
    trimp: float | None = Field(default=None, description="TRIMP Банистера; считается в app.analytics.load")
    trimp_estimated: bool = Field(default=False, description="True — пульса нет, TRIMP оценён по длительности")
    vo2max: float | None = None
    hr_zones_s: list[float] | None = Field(default=None, sa_column=Column(JSON))
    lap_count: int | None = None
    garmin_workout_id: int | None = Field(default=None, sa_type=GID)
    device_id: int | None = Field(default=None, sa_type=GID)
    fit_path: str | None = None
    source: str = Field(description="export | api")
    raw_json: str | None = Field(default=None, sa_column=_ACTIVITY_RAW_JSON)
    updated_at: datetime = Field(default_factory=utcnow)


class ActivityLap(SQLModel, table=True):
    __tablename__ = "activity_laps"
    __table_args__ = (UniqueConstraint("activity_id", "idx"),)

    id: int | None = Field(default=None, primary_key=True)
    activity_id: int = Field(foreign_key="activities.id", index=True, ondelete="CASCADE", sa_type=GID)
    idx: int
    start_time_utc: datetime | None = None
    duration_s: float | None = None
    distance_m: float | None = None
    avg_hr: float | None = None
    max_hr: float | None = None
    avg_speed_mps: float | None = None
    avg_pace_s_per_km: float | None = None
    avg_cadence_spm: float | None = None
    trigger: str | None = Field(default=None, description="manual | distance | time | …")


class FitFile(SQLModel, table=True):
    """Все FIT из архива и синка; связь с тренировкой ищется по времени старта."""

    __tablename__ = "fit_files"

    name: str = Field(primary_key=True, description="имя файла без логина, напр. 507433526002.fit")
    path: str
    file_type: str | None = Field(default=None, description="activity | monitoring_b | …")
    start_time_utc: datetime | None = Field(default=None, index=True)
    activity_id: int | None = Field(default=None, index=True, sa_type=GID)
    laps_parsed: bool = False


class DailyHealth(SQLModel, table=True):
    __tablename__ = "daily_health"

    date: Date = Field(primary_key=True)
    resting_hr: int | None = None
    hrv_night_avg: float | None = None
    hrv_weekly_avg: float | None = None
    hrv_status: str | None = None
    sleep_s: int | None = None
    sleep_deep_s: int | None = None
    sleep_light_s: int | None = None
    sleep_rem_s: int | None = None
    sleep_awake_s: int | None = None
    sleep_score: int | None = None
    sleep_start_utc: datetime | None = None
    sleep_end_utc: datetime | None = None
    body_battery_max: int | None = None
    body_battery_min: int | None = None
    stress_avg: int | None = None
    steps: int | None = None
    respiration_avg: float | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class Metrics(SQLModel, table=True):
    __tablename__ = "metrics"

    date: Date = Field(primary_key=True)
    vo2max_running: float | None = None
    vo2max_cycling: float | None = None
    race_pred_5k_s: int | None = None
    race_pred_10k_s: int | None = None
    race_pred_hm_s: int | None = None
    race_pred_m_s: int | None = None
    training_status: str | None = None
    lactate_threshold_hr: int | None = None
    lactate_threshold_speed_mps: float | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class GarminReadiness(SQLModel, table=True):
    """То, что Garmin посчитал сам: эталон для сверки нашей аналитики."""

    __tablename__ = "garmin_readiness"

    date: Date = Field(primary_key=True)
    score: int | None = None
    level: str | None = None
    feedback: str | None = None
    recovery_time_min: int | None = None
    acute_load: float | None = None
    chronic_load: float | None = None
    acwr: float | None = None
    acwr_status: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class LoadDaily(SQLModel, table=True):
    """Нагрузка по дням: пересчитывается целиком после импорта и синка (app.analytics.load)."""

    __tablename__ = "load_daily"

    date: Date = Field(primary_key=True)
    trimp: float = 0.0
    ctl: float = Field(description="хроническая нагрузка, EWMA 42 дня")
    atl: float = Field(description="острая нагрузка, EWMA 7 дней")
    tsb: float = Field(description="форма: CTL − ATL вчерашнего дня (состояние на утро)")
    acwr: float | None = Field(default=None, description="нагрузка 7 дней / средняя недельная за 28 дней")
    run_km: float = 0.0
    run_km_7d: float = 0.0


class AthleteSettings(SQLModel, table=True):
    __tablename__ = "athlete_settings"

    id: int = Field(default=1, primary_key=True)
    max_hr: int | None = None
    rest_hr: int | None = None
    lthr: int | None = None
    hr_zones: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    pace_zones: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    # race_date и race_goal_time_s — от плана «из настроек» (убран 2026-12-15): не читаются и не пишутся,
    # дата и цель забега живут в Plan. Колонки оставлены, чтобы не делать миграцию ради двух пустых полей.
    race_date: Date | None = None
    race_goal_time_s: int | None = None
    training_days: list[int] | None = Field(default=None, sa_column=Column(JSON))
    long_run_day: int | None = None
    preferences: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))


class Plan(SQLModel, table=True):
    """План подготовки к забегу. Активен один; старые остаются для истории."""

    __tablename__ = "plans"

    id: int | None = Field(default=None, primary_key=True)
    name: str
    race_date: Date
    goal_time_s: int | None = None
    created_at: datetime = Field(default_factory=utcnow)
    active: bool = Field(default=True, index=True)
    inputs: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON), description="форма и настройки на момент генерации")
    weeks: list[dict[str, Any]] | None = Field(default=None, sa_column=Column(JSON), description="недели: фаза, объём, разгрузка")
    warnings: list[str] | None = Field(default=None, sa_column=Column(JSON))


class PlannedWorkout(SQLModel, table=True):
    __tablename__ = "planned_workouts"

    id: int | None = Field(default=None, primary_key=True)
    plan_id: int = Field(foreign_key="plans.id", index=True, ondelete="CASCADE")
    date: Date = Field(index=True)
    week: int = Field(description="номер недели плана с 1")
    phase: str = Field(description="base | build | specific | taper")
    type: str = Field(description="easy | long | tempo | intervals | marathon_pace | recovery | race | rest | cross | strength")
    title: str
    description: str | None = None
    structure: list[dict[str, Any]] | None = Field(default=None, sa_column=Column(JSON), description="шаги для workout на часах")
    target_distance_m: float | None = None
    target_duration_s: float | None = None
    hard: bool = Field(default=False, description="интенсивная тренировка (≤ 2 в неделю)")
    status: str = Field(default="planned", description="planned | pushed | done | changed | skipped | modified")
    garmin_workout_id: int | None = Field(default=None, sa_type=GID)
    garmin_schedule_id: int | None = Field(default=None, sa_type=GID, description="id записи в календаре Garmin")
    garmin_pushed_version: int | None = Field(default=None, description="version, которая сейчас на часах")
    matched_activity_id: int | None = Field(default=None, sa_type=GID)
    version: int = 1


class Adjustment(SQLModel, table=True):
    """Корректировка плана: предложенная правилами, LLM, Claude через MCP или вручную."""

    __tablename__ = "adjustments"

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)
    date: Date | None = Field(default=None, index=True, description="первый день, которого касается")
    reason: str
    changes: list[dict[str, Any]] = Field(sa_column=Column(JSON, nullable=False))
    readiness_snapshot: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    before: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    after: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))
    source: str = Field(description="rule | llm | mcp | manual")
    status: str = Field(default="proposed", description="proposed | accepted | rejected | applied | undone | expired")
    decided_at: datetime | None = None


class GarminCalendarItem(SQLModel, table=True):
    """Запланированное в календаре Garmin Connect: тренировки (планы Garmin Coach, свои) и события (забеги).
    Обновляется каждым синком; нужно, чтобы видеть чужой план и не ставить наши тренировки поверх."""

    __tablename__ = "garmin_calendar"

    id: int = Field(primary_key=True, sa_type=GID, sa_column_kwargs={"autoincrement": False}, description="id записи календаря Garmin")
    date: Date = Field(index=True)
    item_type: str = Field(description="workout | event")
    title: str
    sport: str | None = None
    workout_id: int | None = Field(default=None, sa_type=GID, description="workoutId в библиотеке Garmin (для тренировок)")
    plan_id: int | None = Field(default=None, sa_type=GID, description="план Garmin Coach (atpPlanId / trainingPlanId)")
    is_race: bool = False
    ours: bool = Field(default=False, description="тренировку загрузило это приложение (см. PlannedWorkout.garmin_workout_id)")
    details: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON), description="описание и шаги тренировки, дистанция и время старта забега")
    fetched_at: datetime = Field(default_factory=utcnow)


class SyncRun(SQLModel, table=True):
    __tablename__ = "sync_runs"

    id: int | None = Field(default=None, primary_key=True)
    kind: str = Field(description="api | export | watch")
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    status: str = Field(default="running", description="running | ok | error | auth_required")
    message: str | None = None
    stats: dict[str, Any] | None = Field(default=None, sa_column=Column(JSON))


# Раздел «Алкоголь» убран 2026-12-15 (docs/08-alcohol.md). Две таблицы ниже больше не пишутся и не
# читаются; модели оставлены, чтобы накопленные данные жили в базе и попадали в резервные копии.


class SleepNight(SQLModel, table=True):
    """Профиль ночи из подробных данных сна Garmin (пульс каждые 2 мин, HRV каждые 5 мин).

    Алкоголь сильнее всего бьёт по первым часам сна, поэтому пульс и HRV считаются отдельно
    за первые 3 ч (с 30-й минуты, как у Pietilä 2018) и за остаток ночи. Дата — день пробуждения,
    как у DailyHealth. Строка без значений = Garmin ночь не отдал (чтобы не запрашивать снова)."""

    __tablename__ = "sleep_nights"

    date: Date = Field(primary_key=True)
    sleep_start_utc: datetime | None = None
    sleep_start_local: NaiveDatetime | None = Field(default=None, description="время засыпания, местное")
    sleep_s: int | None = None
    early_hr: float | None = Field(default=None, description="средний пульс в первые 3 ч сна (с 30-й мин)")
    late_hr: float | None = Field(default=None, description="средний пульс в остаток ночи")
    early_hrv: float | None = Field(default=None, description="средний HRV (RMSSD, мс) в первые 3 ч сна")
    late_hrv: float | None = None
    bb_change: int | None = Field(default=None, description="заряд Body Battery за ночь")
    sleep_stress: float | None = Field(default=None, description="средний стресс во сне")
    resting_hr: int | None = None
    fetched_at: datetime = Field(default_factory=utcnow)


class AlcoholLog(SQLModel, table=True):
    """Отметка атлета: сколько выпил вечером перед ночью `date` (дата пробуждения). 0 — не пил."""

    __tablename__ = "alcohol_log"

    date: Date = Field(primary_key=True)
    drinks: float = Field(description="порций по 12 г спирта: бокал вина ≈ 1, бутылка сухого ≈ 6")
    note: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class Wellness(SQLModel, table=True):
    """Утренний опрос (M6/M8): есть ли боль и где. Учитывают корректировки любого тренера."""

    __tablename__ = "wellness"

    date: Date = Field(primary_key=True)
    pain: int = Field(description="боль 0–10, 0 — нет")
    location: str | None = Field(default=None, description="где болит: колено, ахилл, стопа…")
    note: str | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class RawPayload(SQLModel, table=True):
    """Сырые ответы Garmin API: для отладки и повторного разбора."""

    __tablename__ = "raw_payloads"
    __table_args__ = (UniqueConstraint("endpoint", "key"),)

    id: int | None = Field(default=None, primary_key=True)
    endpoint: str
    key: str
    fetched_at: datetime = Field(default_factory=utcnow)
    payload: str = Field(sa_column=Column(Text, nullable=False))
