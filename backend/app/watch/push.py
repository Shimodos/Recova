"""Отправка тренировок плана в календарь Garmin Connect (спека, раздел 7; роадмап M5).

Правила:
- на часах только ближайшие WINDOW_DAYS дней активного плана, только беговые тренировки;
- тренировка уже на часах и не менялась (garmin_pushed_version == version) — не трогаем;
- изменилась (перенос, корректировка) — убираем старую из календаря и библиотеки, загружаем заново;
- прошедшие удаляем через CLEANUP_AFTER_DAYS дня после даты, тренировки старых планов и ушедшие
  за окно — сразу;
- удаляем в Garmin только то, что сами загрузили: id берутся из planned_workouts;
- наложения: если в этот день в календаре Garmin уже есть чужая тренировка или забег (план Garmin Coach,
  поставленное руками), наша не отправляется, а уже отправленная убирается — чтобы на часах не было двух
  тренировок на день. Календарь перечитывается перед каждой отправкой (app.garmin.calendar).
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.garmin.calendar import foreign_items
from app.garmin.client import GarminClient, GarminError
from app.models import PlannedWorkout
from app.planner.service import active_plan, today
from app.watch.workout_json import PUSH_TYPES, WorkoutBuildError, build_workout

log = logging.getLogger(__name__)

WINDOW_DAYS = 7
CLEANUP_AFTER_DAYS = 2
FINAL_STATUSES = ("done", "changed", "skipped")


def _id(resp: Any, *keys: str) -> int | None:
    if isinstance(resp, dict):
        for k in keys:
            if resp.get(k):
                return int(resp[k])
    return None


def _gone(e: GarminError) -> bool:
    """Garmin ответил 404: запись уже удалили руками в Garmin Connect."""
    return "404" in str(e)


def remove_from_garmin(session: Session, client: GarminClient, w: PlannedWorkout) -> None:
    """Убрать тренировку из календаря и библиотеки Garmin. При ошибке связка остаётся, чтобы повторить позже."""
    if w.garmin_schedule_id:
        try:
            client.unschedule_workout(w.garmin_schedule_id)
        except GarminError as e:
            if not _gone(e):
                raise
    if w.garmin_workout_id:
        try:
            client.delete_workout(w.garmin_workout_id)
        except GarminError as e:
            if not _gone(e):
                raise
    w.garmin_workout_id = w.garmin_schedule_id = w.garmin_pushed_version = None
    if w.status == "pushed":
        w.status = "planned"
    session.add(w)
    session.commit()


def upload_and_schedule(session: Session, client: GarminClient, w: PlannedWorkout) -> None:
    body = build_workout(w)
    created = client.upload_workout(body)
    workout_id = _id(created, "workoutId")
    if workout_id is None:
        raise GarminError(f"Garmin не вернул workoutId: {str(created)[:200]}")
    # сразу запоминаем id, чтобы при сбое постановки в календарь не оставить сироту в библиотеке
    w.garmin_workout_id = workout_id
    session.add(w)
    session.commit()
    scheduled = client.schedule_workout(workout_id, w.date.isoformat())
    w.garmin_schedule_id = _id(scheduled, "workoutScheduleId", "scheduleId", "id")
    w.garmin_pushed_version = w.version
    if w.status in ("planned", "modified"):
        w.status = "pushed"
    session.add(w)
    session.commit()


def _should_stay(w: PlannedWorkout, plan_id: int | None, t: date, days: int) -> bool:
    if w.plan_id != plan_id or w.type not in PUSH_TYPES:
        return False
    if w.date >= t + timedelta(days=days):
        return False
    return w.date > t - timedelta(days=CLEANUP_AFTER_DAYS)


def push_upcoming(session: Session, client: GarminClient, on: date | None = None, days: int = WINDOW_DAYS) -> dict[str, Any]:
    t = on or today()
    plan = active_plan(session)
    plan_id = plan.id if plan else None
    stats: dict[str, Any] = {"uploaded": 0, "replaced": 0, "removed": 0, "unchanged": 0, "conflicts": 0, "errors": []}
    # дни, занятые чужим в календаре Garmin: тренировки и забеги
    busy = {i.date: i for i in foreign_items(session, t - timedelta(days=CLEANUP_AFTER_DAYS), t + timedelta(days=days)) if i.item_type == "workout" or i.is_race}

    def clash(w: PlannedWorkout) -> str:
        i = busy[w.date]
        return f"{w.date} {w.title}: в этот день в календаре Garmin уже «{i.title}» — не отправляю, чтобы не было двух тренировок"

    # 1. убрать лишнее: прошедшие, старые планы, ушедшие за окно, наложившиеся на чужое в Garmin
    pushed = session.exec(select(PlannedWorkout).where(col(PlannedWorkout.garmin_workout_id).is_not(None))).all()
    for w in pushed:
        if _should_stay(w, plan_id, t, days) and w.date not in busy:
            continue
        try:
            remove_from_garmin(session, client, w)
            stats["removed"] += 1
        except GarminError as e:
            stats["errors"].append(f"{w.date} {w.title}: не удалось удалить ({e})")

    if plan is None:
        return stats

    # 2. залить окно
    window = session.exec(
        select(PlannedWorkout)
        .where(PlannedWorkout.plan_id == plan.id, PlannedWorkout.date >= t, PlannedWorkout.date < t + timedelta(days=days))
        .order_by(PlannedWorkout.date)
    ).all()
    for w in window:
        if w.type not in PUSH_TYPES or w.status in FINAL_STATUSES:
            continue
        if w.date in busy:
            stats["conflicts"] += 1
            stats["errors"].append(clash(w))
            continue
        if w.garmin_workout_id and w.garmin_pushed_version == w.version:
            stats["unchanged"] += 1
            continue
        try:
            replacing = w.garmin_workout_id is not None
            if replacing:
                remove_from_garmin(session, client, w)
            upload_and_schedule(session, client, w)
            stats["replaced" if replacing else "uploaded"] += 1
        except (GarminError, WorkoutBuildError) as e:
            session.rollback()
            stats["errors"].append(f"{w.date} {w.title}: {e}")
    return stats


def workout_fit(session: Session, client: GarminClient, workout_id: int) -> tuple[bytes, str]:
    """Запасной путь: FIT-файл тренировки, чтобы скопировать на часы по USB в GARMIN/NewFiles.

    Если тренировка уже на часах в актуальной версии — скачиваем её. Иначе загружаем временную
    копию, скачиваем FIT и сразу удаляем копию из библиотеки Garmin.
    """
    w = session.get(PlannedWorkout, workout_id)
    if w is None:
        raise WorkoutBuildError("Тренировка не найдена")
    name = f"{w.date.isoformat()}-{w.type}.fit"
    if w.garmin_workout_id and w.garmin_pushed_version == w.version:
        return client.download_workout_fit(w.garmin_workout_id), name
    created = client.upload_workout(build_workout(w))
    tmp_id = _id(created, "workoutId")
    if tmp_id is None:
        raise GarminError(f"Garmin не вернул workoutId: {str(created)[:200]}")
    try:
        return client.download_workout_fit(tmp_id), name
    finally:
        try:
            client.delete_workout(tmp_id)
        except GarminError:
            log.warning("не удалось удалить временную тренировку %s", tmp_id)
