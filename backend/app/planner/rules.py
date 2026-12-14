"""Правила безопасности плана (спека 9.1). Ими проверяется генератор, перенос тренировок,
а на этапе M6 — предложения LLM."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from app.planner import generator as g

if TYPE_CHECKING:
    from app.planner.generator import GeneratedPlan

TOLERANCE_KM = 0.6  # округления дистанций
MIN_EASY_SHARE = 0.75  # спека: «около 80%» лёгкого — ниже 75% считаем нарушением


def easy_share(weeks: list["g.Week"]) -> float:
    total = sum(w.total_min for wk in weeks for w in wk.workouts if w.type not in ("race", "cross", "strength"))
    hard = sum(w.main_min for wk in weeks for w in wk.workouts if w.type != "race")
    return 1.0 if total == 0 else 1 - hard / total


def validate_plan(plan: "GeneratedPlan", long_share: float) -> list[str]:
    problems: list[str] = []
    build = [w for w in plan.weeks if w.phase != "taper"]
    level = None  # объём последней обычной (не разгрузочной) недели
    streak = 0
    for w in build:
        km = w.run_km
        if level is not None and not w.deload and km > level * (1 + g.WEEKLY_GROWTH) + TOLERANCE_KM:
            problems.append(f"неделя {w.n}: рост объёма {km:g} км после {level:g} км — больше 10%")
        if not w.deload:
            level = km
            streak += 1
        else:
            streak = 0
        if streak > g.DELOAD_EVERY - 1:
            problems.append(f"неделя {w.n}: {streak} недели подряд без разгрузки")
    for w in plan.weeks:
        longs = [x for x in w.workouts if x.type == "long"]
        for x in longs:
            if x.distance_km > max(long_share * w.run_km, g.MIN_RUN_KM) + TOLERANCE_KM:
                problems.append(f"неделя {w.n}: длинная {x.distance_km:g} км > {long_share:.0%} от {w.run_km:g} км")
            if x.distance_km > 35:
                problems.append(f"неделя {w.n}: длинная больше 35 км")
        hard = sum(1 for x in w.workouts if x.hard)
        if hard > g.MAX_HARD_PER_WEEK:
            problems.append(f"неделя {w.n}: {hard} интенсивных тренировок (максимум {g.MAX_HARD_PER_WEEK})")
    share = easy_share(plan.weeks)
    if share < MIN_EASY_SHARE:
        problems.append(f"лёгкого бега {share:.0%} времени — меньше {MIN_EASY_SHARE:.0%}")
    return problems


# ---------------------------------------------------------------- перенос одной тренировки


@dataclass
class DayItem:
    id: int
    date: date
    type: str
    hard: bool


def validate_move(items: list[DayItem], moving_id: int, new_date: date, today: date) -> list[str]:
    """Можно ли перенести тренировку на new_date. items — тренировки плана вокруг (±7 дней)."""
    moving = next(x for x in items if x.id == moving_id)
    problems = []
    if new_date < today:
        problems.append("нельзя переносить в прошлое")
    if moving.type == "race":
        problems.append("забег не переносится")
    run_types = {"easy", "long", "tempo", "intervals", "marathon_pace", "recovery"}
    others = [x for x in items if x.id != moving_id]
    if moving.type in run_types and any(x.date == new_date and x.type in run_types | {"race"} for x in others):
        problems.append("в этот день уже есть беговая тренировка")
    key = moving.hard or moving.type == "long"
    if key:
        for x in others:
            if (x.hard or x.type == "long") and abs((x.date - new_date).days) == 1:
                problems.append(f"рядом ({x.date.isoformat()}) уже интенсивная или длинная — нужен лёгкий день между ними")
                break
    if moving.hard:
        week_start = new_date - timedelta(days=new_date.weekday())
        hard_in_week = sum(1 for x in others if x.hard and week_start <= x.date < week_start + timedelta(days=7))
        if hard_in_week + 1 > g.MAX_HARD_PER_WEEK:
            problems.append(f"в этой неделе уже {hard_in_week} интенсивных (максимум {g.MAX_HARD_PER_WEEK})")
    return problems
