"""Календарь Garmin Connect: тренировки (планы Garmin Coach и свои) и события (забеги).

Синкается при каждом синке, чтобы приложение видело чужой план и не ставило свои тренировки поверх
(docs/07-garmin-calendar.md). Месяц обновляется целиком: удалённое в Garmin исчезает и у нас.
"""

import logging
from datetime import date, datetime, timedelta
from typing import Any

from sqlmodel import Session, col, delete, select

from app.garmin.client import GarminAuthRequired, GarminClient, GarminError
from app.models import GarminCalendarItem, PlannedWorkout

log = logging.getLogger(__name__)

MONTHS_BACK = 1  # прошлый месяц — для отметок «выполнена» на стыке месяцев
MONTHS_AHEAD = 12  # планы Garmin Coach и забеги — до года вперёд
DETAILS_DAYS = (-1, 14)  # шаги тренировок читаем для этого окна вокруг сегодня (одна тренировка — один запрос)


def months(today: date, back: int = MONTHS_BACK, ahead: int = MONTHS_AHEAD) -> list[tuple[int, int]]:
    y, m = today.year, today.month
    out = []
    for k in range(-back, ahead + 1):
        mm = m - 1 + k
        out.append((y + mm // 12, mm % 12 + 1))
    return out


def month_range(year: int, month: int) -> tuple[date, date]:
    first = date(year, month, 1)
    nxt = date(year + month // 12, month % 12 + 1, 1)
    return first, nxt - timedelta(days=1)


# ---------------------------------------------------------------- шаги тренировки

_STEP_RU = {"warmup": "Разминка", "cooldown": "Заминка", "interval": "Бег", "recovery": "Восстановление", "rest": "Отдых", "repeat": "Повтор", "other": "Шаг"}


def _mmss(sec: float) -> str:
    s = int(round(sec))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _pace(mps: float) -> str:
    return _mmss(1000 / mps) if mps else "—"


def _end(step: dict[str, Any]) -> str | None:
    kind = (step.get("endCondition") or {}).get("conditionTypeKey")
    v = step.get("endConditionValue")
    if kind == "time" and v:
        return _mmss(v)
    if kind == "distance" and v:
        return f"{v / 1000:g} км"
    if kind == "lap.button":
        return "до нажатия кнопки"
    if kind == "iterations" and v:
        return f"{int(v)} раз"
    return None


def _target(step: dict[str, Any]) -> str | None:
    kind = (step.get("targetType") or {}).get("workoutTargetTypeKey")
    lo, hi = step.get("targetValueOne"), step.get("targetValueTwo")
    if kind == "pace.zone" and lo and hi:
        return f"темп {_pace(max(lo, hi))}–{_pace(min(lo, hi))}/км"
    if kind == "heart.rate.zone":
        if lo and hi:
            return f"пульс {int(lo)}–{int(hi)}"
        if step.get("zoneNumber"):
            return f"пульс в зоне {step['zoneNumber']}"
    if kind == "speed.zone" and lo and hi:
        return f"темп {_pace(max(lo, hi))}–{_pace(min(lo, hi))}/км"
    if kind == "cadence" and lo and hi:
        return f"каденс {int(lo)}–{int(hi)}"
    return None


def parse_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Шаги Garmin → [{kind, label, end, target, note, steps?}] для показа."""
    out = []
    for s in sorted(steps or [], key=lambda x: x.get("stepOrder") or 0):
        kind = (s.get("stepType") or {}).get("stepTypeKey") or "other"
        item: dict[str, Any] = {"kind": kind, "label": _STEP_RU.get(kind, "Шаг"), "end": _end(s), "target": _target(s), "note": s.get("description")}
        if s.get("type") == "RepeatGroupDTO" or kind == "repeat":
            item["label"] = f"Повторить {int(s.get('numberOfIterations') or 0)} раз"
            item["steps"] = parse_steps(s.get("workoutSteps") or [])
        out.append({k: v for k, v in item.items() if v not in (None, "", [])})
    return out


def workout_details(w: dict[str, Any]) -> dict[str, Any]:
    steps = [st for seg in w.get("workoutSegments") or [] for st in parse_steps(seg.get("workoutSteps") or [])]
    return {
        "description": w.get("description"),
        "estimated_duration_s": w.get("estimatedDurationInSecs"),
        "estimated_distance_m": w.get("estimatedDistanceInMeters"),
        "steps": steps,
    }


def event_details(e: dict[str, Any]) -> dict[str, Any]:
    target = e.get("completionTarget") or {}
    km = None
    if target.get("unitType") == "distance" and target.get("value"):
        factor = {"kilometer": 1, "meter": 0.001, "mile": 1.609344}.get(target.get("unit"), None)
        km = round(target["value"] * factor, 2) if factor else None
    start = (e.get("eventTimeLocal") or {}).get("startTimeHhMm")
    return {k: v for k, v in {"distance_km": km, "start_time": start, "primary": e.get("primaryEvent") or None}.items() if v is not None}


# ---------------------------------------------------------------- синк


def sync_calendar(session: Session, client: GarminClient, today: date, stats: dict[str, Any], ahead: int = MONTHS_AHEAD) -> None:
    """Перечитать календарь Garmin за окно месяцев (прошлый и `ahead` вперёд — каждый месяц это запрос
    к Garmin). Ошибка одного месяца не трогает его записи в базе; месяцы вне окна остаются как были."""
    ours = {w for w in session.exec(select(PlannedWorkout.garmin_workout_id).where(col(PlannedWorkout.garmin_workout_id).is_not(None))).all()}
    cached = {r.workout_id: r.details for r in session.exec(select(GarminCalendarItem).where(col(GarminCalendarItem.workout_id).is_not(None))).all() if r.details}
    lo, hi = today + timedelta(days=DETAILS_DAYS[0]), today + timedelta(days=DETAILS_DAYS[1])
    counts = {"workouts": 0, "events": 0, "details": 0}
    for year, month in months(today, ahead=ahead):
        try:
            data = client.calendar_month(year, month)
        except GarminAuthRequired:
            raise
        except GarminError as e:
            stats["errors"].append(f"календарь {year}-{month:02d}: {e}")
            continue
        first, last = month_range(year, month)
        session.exec(delete(GarminCalendarItem).where(col(GarminCalendarItem.date) >= first, col(GarminCalendarItem.date) <= last))
        for it in data.get("calendarItems") or []:
            kind = it.get("itemType")
            if kind not in ("workout", "event") or not it.get("id") or not it.get("date"):
                continue
            d = date.fromisoformat(it["date"])
            if not first <= d <= last:  # в ответ попадают хвосты соседних месяцев — их запишет свой месяц
                continue
            row = GarminCalendarItem(
                id=it["id"], date=d, item_type=kind, title=it.get("title") or "", sport=it.get("sportTypeKey"),
                workout_id=it.get("workoutId"), plan_id=it.get("atpPlanId") or it.get("trainingPlanId") or None,
                is_race=bool(it.get("isRace")), ours=bool(it.get("workoutId") and it["workoutId"] in ours),
            )
            if kind == "event":
                row.details = event_details(it)
                counts["events"] += 1
            else:
                counts["workouts"] += 1
                if row.workout_id in cached:
                    row.details = cached[row.workout_id]
                elif lo <= d <= hi and not row.ours:
                    try:
                        row.details = workout_details(client.workout(row.workout_id))
                        counts["details"] += 1
                    except GarminAuthRequired:
                        raise
                    except GarminError as e:
                        stats["errors"].append(f"тренировка Garmin {row.workout_id}: {e}")
            session.merge(row)
        session.commit()
    stats["calendar"] = counts


# ---------------------------------------------------------------- чтение для приложения


def foreign_items(session: Session, start: date, end: date) -> list[GarminCalendarItem]:
    """Чужое в календаре Garmin (не наши загрузки) за период: тренировки и события."""
    return list(
        session.exec(
            select(GarminCalendarItem)
            .where(col(GarminCalendarItem.date) >= start, col(GarminCalendarItem.date) <= end, GarminCalendarItem.ours == False)  # noqa: E712
            .order_by(col(GarminCalendarItem.date), col(GarminCalendarItem.item_type))
        ).all()
    )


RECOVERY_AFTER_RACE_DAYS = 7


def busy_until(session: Session, today: date) -> tuple[date | None, str | None]:
    """До какого дня календарь Garmin занят чужими тренировками и забегами (с неделей восстановления после забега).
    Возвращает (последний занятый день, пояснение) или (None, None)."""
    items = [i for i in foreign_items(session, today, today + timedelta(days=400)) if i.item_type == "workout" or i.is_race]
    if not items:
        return None, None
    last = max(items, key=lambda i: (i.date, i.is_race))
    if last.is_race:
        return last.date + timedelta(days=RECOVERY_AFTER_RACE_DAYS), f"в календаре Garmin забег «{last.title}» {last.date:%d.%m}, после него неделя восстановления"
    return last.date, f"в календаре Garmin тренировки до {last.date:%d.%m} («{last.title}»)"


def item_view(i: GarminCalendarItem, done_activity: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": i.id,
        "date": i.date.isoformat(),
        "type": i.item_type,
        "title": i.title,
        "sport": i.sport,
        "is_race": i.is_race,
        "from_plan": i.plan_id is not None,
        "details": i.details,
        "done": done_activity,
        "fetched_at": i.fetched_at.isoformat() if isinstance(i.fetched_at, datetime) else None,
    }
