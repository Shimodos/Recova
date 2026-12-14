"""Генератор плана подготовки к марафону: каркас правилами, без LLM.

Чистые функции: на входе форма и настройки (PlanInputs), на выходе недели с тренировками (GeneratedPlan).
Правила безопасности — в app.planner.rules, генератор проверяет себя ими же. Методика — docs/05-plan.md.
"""

import math
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from app.planner.coaches import Coach
from app.planner.coaches import get as get_coach

MARATHON_M = 42195

# --- правила из спеки (раздел 9.1)
WEEKLY_GROWTH = 0.10  # рост недельного объёма не больше 10%
DELOAD_EVERY = 4  # каждая 4-я неделя разгрузочная
DELOAD_FACTOR = 0.75  # −25%
MAX_HARD_PER_WEEK = 2
LONG_CAP_KM = 32.0  # абсолютный потолок длинной (спека: 32–35)
MIN_RUN_KM = 4.0  # короче — не ставим пробежку, день отдыха
MIN_START_KM = 15.0
MARATHON_LONG_TARGET_KM = 28.0  # ниже — предупреждение: длинная не марафонская
RACE_WEEK_EASY_KM = 6.0  # лёгкая в неделе старта не длиннее (Хигдон Novice 1: 3–4 мили, 4,8–6,4 км)

TAPER_FACTORS = {3: [0.75, 0.6, 0.4], 2: [0.65, 0.4], 1: [0.4]}  # объём недель подводки от пика; последняя — неделя старта


@dataclass(frozen=True)
class Distance:
    """Профиль дистанции. Ориентиры — планы Хэла Хигдона (docs/05-plan.md), пиковые объёмы по цели — эвристика тренера."""

    key: str
    name: str  # «Марафон» — заголовок старта
    meters: float
    pace_title: str  # «Марафонский темп» — тренировка в темпе забега
    long_target_km: float  # длинная, которую нужно пробежать хотя бы дважды до подводки
    long_cap_km: float
    peaks: tuple[tuple[int, float], ...]  # (цель ≥ N секунд → пик км/нед), по убыванию N; без цели — первый
    typical_weeks: int  # меньше — фаз не хватает, даже если объём уже есть
    taper_weeks: int  # при плане от long_plan_weeks недель; короче — на неделю меньше (не меньше 1)
    long_plan_weeks: int
    race_pace_long_finish: bool  # финиш длинной в темпе забега (спецподготовка)
    speed: bool  # 5/10 км: в спецподготовке интервалы и темповый вместо работы в темпе забега
    goal_round_s: int


DISTANCES: dict[str, Distance] = {
    "m": Distance("m", "Марафон", 42195, "Марафонский темп", 28.0, 32.0,
                  ((int(4.5 * 3600), 50.0), (4 * 3600, 58.0), (int(3.5 * 3600), 68.0), (0, 78.0)), 16, 3, 16, True, False, 300),
    "hm": Distance("hm", "Полумарафон", 21097.5, "Темп полумарафона", 16.0, 22.0,
                   ((2 * 3600 + 15 * 60, 35.0), (2 * 3600, 40.0), (3600 + 45 * 60, 50.0), (0, 60.0)), 10, 2, 12, False, False, 60),
    "10k": Distance("10k", "Забег 10 км", 10000, "Темп 10 км", 12.0, 16.0,
                    ((3600, 25.0), (50 * 60, 32.0), (45 * 60, 40.0), (0, 48.0)), 8, 1, 8, False, True, 30),
    "5k": Distance("5k", "Забег 5 км", 5000, "Темп 5 км", 10.0, 14.0,
                   ((30 * 60, 20.0), (25 * 60, 28.0), (22 * 60, 35.0), (0, 42.0)), 6, 1, 6, False, True, 15),
}

PHASE_RU = {"base": "база", "build": "развитие", "specific": "спецподготовка", "taper": "подводка"}
DAY_RU = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


@dataclass
class PlanInputs:
    start: date  # понедельник первой недели
    race_date: date
    goal_time_s: int | None  # None — «добежать»
    weekly_km_now: float  # средний объём последних 4 недель
    longest_run_km: float  # самая длинная за 8 недель
    run_days: list[int]  # дни недели с бегом, 0 = пн
    long_run_day: int
    strength_days: list[int] = field(default_factory=list)
    cross_days: list[int] = field(default_factory=list)
    long_run_max_share: float = 0.50
    easy_pace_s: float = 420.0  # с/км лёгкого бега по данным
    easy_hr: tuple[int, int] = (134, 148)
    threshold_hr: tuple[int, int] = (149, 157)
    interval_hr: tuple[int, int] = (158, 166)
    pred_5k_s: int | None = None
    pred_hm_s: int | None = None
    pred_m_s: int | None = None
    peak_km: float | None = None  # задан подбором цели; None — по цели (peak_volume_for_goal)
    distance: str = "m"
    pred_10k_s: int | None = None
    coach: str = "classic"  # app.planner.coaches

    @property
    def dist(self) -> Distance:
        return DISTANCES[self.distance]

    @property
    def c(self) -> Coach:
        return get_coach(self.coach)

    @property
    def pred_s(self) -> int | None:
        """Прогноз Garmin на дистанцию плана."""
        return {"m": self.pred_m_s, "hm": self.pred_hm_s, "10k": self.pred_10k_s, "5k": self.pred_5k_s}[self.distance]


@dataclass
class Workout:
    date: date
    type: str
    title: str
    description: str
    distance_km: float | None = None
    hard: bool = False
    main_min: float = 0.0  # минут интенсивной части
    total_min: float = 0.0
    structure: list[dict[str, Any]] | None = None


@dataclass
class Week:
    n: int
    start: date
    phase: str
    deload: bool
    target_km: float
    long_km: float
    workouts: list[Workout]

    @property
    def run_km(self) -> float:
        return round(sum(w.distance_km or 0 for w in self.workouts if w.type not in ("race", "cross", "strength", "rest")), 1)


@dataclass
class GeneratedPlan:
    weeks: list[Week]
    warnings: list[str]
    paces: dict[str, Any]
    peak_km: float
    reached_km: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- темпы


def peak_volume_for_goal(goal_time_s: int | None, distance: str = "m") -> float:
    """Пиковый недельный объём по цели (ориентиры любительских планов для дистанции)."""
    peaks = DISTANCES[distance].peaks
    if goal_time_s is None:
        return peaks[0][1]
    return next(km for limit, km in peaks if goal_time_s >= limit)


def paces(i: PlanInputs) -> dict[str, Any]:
    """Целевые темпы (с/км). Темп забега — из цели, иначе из прогноза Garmin на дистанцию; порог — темп полумарафона;
    интервалы — темп 5 км (оба из прогнозов Garmin). Нет прогноза — цели по пульсу."""
    km = i.dist.meters / 1000
    rp = i.goal_time_s / km if i.goal_time_s else (i.pred_s / km if i.pred_s else None)
    return {
        "race": round(rp) if rp else None,
        "marathon": round(rp) if rp and i.distance == "m" else None,
        "threshold": round(i.pred_hm_s / 21.0975) if i.pred_hm_s else None,
        "interval": round(i.pred_5k_s / 5) if i.pred_5k_s else None,
        "easy_hr": list(i.easy_hr),
        "easy_pace_estimate": round(i.easy_pace_s),
    }


def _fmt_pace(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def _pace_target(pace_s: int | None, hr: tuple[int, int]) -> dict[str, Any]:
    if pace_s:
        return {"type": "pace", "from_s_per_km": pace_s - 5, "to_s_per_km": pace_s + 5}
    return {"type": "hr", "low": hr[0], "high": hr[1]}


def _target_text(t: dict[str, Any]) -> str:
    if t["type"] == "pace":
        return f"{_fmt_pace(t['from_s_per_km'])}–{_fmt_pace(t['to_s_per_km'])}/км"
    return f"пульс {t['low']}–{t['high']}"


EASY_PACE_FAST_S, EASY_PACE_SLOW_S = 15, 20  # коридор лёгкого темпа у тренера «По темпу» вокруг лёгкого темпа по данным


def _easy_target(i: PlanInputs) -> dict[str, Any]:
    """Цель лёгкого бега: пульс зоны 2, у тренера «По темпу» — коридор лёгкого темпа."""
    if i.c.targets == "pace":
        return {"type": "pace", "from_s_per_km": round(i.easy_pace_s) - EASY_PACE_FAST_S, "to_s_per_km": round(i.easy_pace_s) + EASY_PACE_SLOW_S}
    return {"type": "hr", "low": i.easy_hr[0], "high": i.easy_hr[1]}


def _work_target(i: PlanInputs, pace_s: int | None, hr: tuple[int, int]) -> dict[str, Any]:
    """Цель работы: темп, если он известен; у тренера 80/20 — всегда пульс."""
    return _pace_target(None if i.c.targets == "hr" else pace_s, hr)


def _run_walk(km: float, i: PlanInputs, phase: str, target: dict[str, Any]) -> tuple[list[dict[str, Any]], str, float]:
    """Лёгкий бег повторами «бег / ходьба» по времени: шаги, текст, минут всего."""
    rw = i.c.run_walk
    run, walk = rw.for_phase(phase), rw.walk_min
    reps = max(1, round(km * i.easy_pace_s / 60 / (run + walk)))
    steps = [{"kind": "repeat", "count": reps, "steps": [
        {"kind": "run", "duration_s": run * 60, "target": target},
        {"kind": "walk", "duration_s": walk * 60},
    ]}]
    text = f"{reps} × (бег {run:g} мин, {_target_text(target)} / ходьба {walk:g} мин)"
    return steps, text, reps * (run + walk)


# ---------------------------------------------------------------- объёмы по неделям


def weeks_between(start: date, race: date) -> int:
    race_monday = race - timedelta(days=race.weekday())
    return (race_monday - start).days // 7 + 1


def volume_schedule(start_km: float, build_weeks: int, peak: float, c: Coach | None = None) -> tuple[list[float], list[bool]]:
    """Объём недель набора: +10% в неделю, каждая 4-я — разгрузка −25%, потолок — peak (у тренера — свои рост и разгрузки)."""
    c = c or get_coach(None)
    vols, deloads = [], []
    level = start_km
    for i in range(build_weeks):
        deload = (i + 1) % c.deload_every == 0
        if deload:
            vols.append(round(level * c.deload_factor, 1))
        else:
            if i > 0:
                # рост от уровня последней обычной недели (разгрузка уровень не сбрасывает)
                level = min(level * (1 + c.growth), peak)
            vols.append(round(level, 1))
        deloads.append(deload)
    return vols, deloads


def weeks_needed(start_km: float, peak: float, c: Coach | None = None) -> int:
    """Сколько недель набора нужно, чтобы дойти до peak с разгрузками."""
    c = c or get_coach(None)
    level, n = start_km, 0
    while level < peak * 0.98 and n < 200:
        n += 1
        if n % c.deload_every != 0 and n > 1:
            level *= 1 + c.growth
    return n


def phases(build_weeks: int, split: tuple[float, float] = (0.4, 0.3)) -> list[str]:
    base = max(1, round(build_weeks * split[0]))
    build = max(1, round(build_weeks * split[1]))
    out = []
    for i in range(build_weeks):
        out.append("base" if i < base else "build" if i < base + build else "specific")
    return out


# ---------------------------------------------------------------- тренировки недели


def _pick_hard_days(run_days: list[int], long_day: int, n: int) -> list[int]:
    """Дни для интенсивных: не подряд с длинной и друг с другом, если возможно."""
    candidates = [d for d in run_days if d != long_day]

    def far(d: int, taken: list[int]) -> int:
        return min(min((d - t) % 7, (t - d) % 7) for t in taken)

    chosen: list[int] = []
    for _ in range(n):
        free = [d for d in candidates if d not in chosen]
        if not free:
            break
        best = max(free, key=lambda d: (far(d, [long_day, *chosen]), -d))
        chosen.append(best)
    return sorted(chosen)


def _easy(day: date, km: float, i: PlanInputs, note: str = "", phase: str = "base") -> Workout:
    t = _easy_target(i)
    if i.c.run_walk:
        steps, text, minutes = _run_walk(km, i, phase, t)
        return Workout(
            date=day, type="easy", title=f"Бег/ходьба {km:g} км", distance_km=km,
            description=f"{text}.{(' ' + note) if note else ''}", total_min=minutes, structure=steps,
        )
    return Workout(
        date=day, type="easy", title=f"Лёгкий бег {km:g} км", distance_km=km,
        description=f"Ровно, {_target_text(t)}.{(' ' + note) if note else ''}",
        total_min=km * i.easy_pace_s / 60,
        structure=[{"kind": "run", "distance_m": km * 1000, "target": t}],
    )


def _long(day: date, km: float, i: PlanInputs, mp_finish_km: float = 0, phase: str = "base") -> Workout:
    t = _easy_target(i)
    if i.c.run_walk:
        steps, text, minutes = _run_walk(km, i, phase, t)
        return Workout(
            date=day, type="long", title=f"Длинная {km:g} км, бег/ходьба", distance_km=km,
            description=f"{text}. Ходьба — с самого начала, а не когда устали. Пить и есть по ходу, если дольше 90 минут.",
            total_min=minutes, structure=steps,
        )
    if mp_finish_km and paces(i)["race"]:
        mp = _work_target(i, paces(i)["race"], i.threshold_hr)
        easy_km = km - mp_finish_km
        return Workout(
            date=day, type="long", title=f"Длинная {km:g} км, финиш {mp_finish_km:g} км в темпе забега", distance_km=km,
            description=f"{easy_km:g} км лёгко ({_target_text(t)}), последние {mp_finish_km:g} км — {_target_text(mp)}.",
            hard=False, total_min=km * i.easy_pace_s / 60,
            structure=[{"kind": "run", "distance_m": easy_km * 1000, "target": t}, {"kind": "run", "distance_m": mp_finish_km * 1000, "target": mp}],
        )
    return Workout(
        date=day, type="long", title=f"Длинная {km:g} км", distance_km=km,
        description=f"Спокойно, {_target_text(t)}. Пить и есть по ходу, если дольше 90 минут.",
        total_min=km * i.easy_pace_s / 60,
        structure=[{"kind": "run", "distance_m": km * 1000, "target": t}],
    )


def _warm(km: float, i: PlanInputs, kind: str) -> dict[str, Any]:
    return {"kind": kind, "distance_m": km * 1000, "target": _easy_target(i)}


def _tempo(day: date, km: float, i: PlanInputs, p: dict[str, Any]) -> Workout:
    main = max(2.0, round(km - 4, 1))
    t = _work_target(i, p["threshold"], i.threshold_hr)
    pace = p["threshold"] or i.easy_pace_s * 0.85
    return Workout(
        date=day, type="tempo", title=f"Темповый {km:g} км ({main:g} км в пороговом)", distance_km=km, hard=True,
        description=f"2 км разминка, {main:g} км {_target_text(t)}, 2 км заминка.",
        main_min=main * pace / 60, total_min=4 * i.easy_pace_s / 60 + main * pace / 60,
        structure=[_warm(2, i, "warmup"), {"kind": "run", "distance_m": main * 1000, "target": t}, _warm(2, i, "cooldown")],
    )


def _intervals(day: date, km: float, i: PlanInputs, p: dict[str, Any]) -> Workout:
    reps = int(min(8, max(4, round((km - 4) / 1.4))))
    t = _work_target(i, p["interval"], i.interval_hr)
    pace = p["interval"] or i.easy_pace_s * 0.78
    total = round(4 + reps * 1.4, 1)
    return Workout(
        date=day, type="intervals", title=f"Интервалы {reps}×1000 м", distance_km=total, hard=True,
        description=f"2 км разминка, {reps}×1000 м {_target_text(t)} через 400 м трусцой, 2 км заминка.",
        main_min=reps * pace / 60, total_min=(4 + reps * 0.4) * i.easy_pace_s / 60 + reps * pace / 60,
        structure=[
            _warm(2, i, "warmup"),
            {"kind": "repeat", "count": reps, "steps": [{"kind": "interval", "distance_m": 1000, "target": t}, _warm(0.4, i, "recovery")]},
            _warm(2, i, "cooldown"),
        ],
    )


def _marathon_pace(day: date, km: float, i: PlanInputs, p: dict[str, Any]) -> Workout:
    main = max(3.0, round(km - 3, 1))
    t = _work_target(i, p["race"], i.threshold_hr)
    pace = p["race"] or i.easy_pace_s * 0.92
    return Workout(
        date=day, type="marathon_pace", title=f"{i.dist.pace_title} {main:g} км", distance_km=km, hard=True,
        description=f"2 км разминка, {main:g} км {_target_text(t)}, 1 км заминка.",
        main_min=main * pace / 60, total_min=3 * i.easy_pace_s / 60 + main * pace / 60,
        structure=[_warm(2, i, "warmup"), {"kind": "run", "distance_m": main * 1000, "target": t}, _warm(1, i, "cooldown")],
    )


def _extend_cooldown(w: Workout, km: float, i: PlanInputs) -> None:
    w.distance_km = round((w.distance_km or 0) + km, 1)
    w.total_min += km * i.easy_pace_s / 60
    if w.structure and w.structure[-1]["kind"] == "cooldown":
        w.structure[-1]["distance_m"] += km * 1000
    w.description = f"{w.description} Заминка длиннее на {km:g} км (лёгко)."


def _hard_types(phase: str, deload: bool, n_days: int, speed: bool = False, base_hard: tuple[str, ...] = ()) -> list[str]:
    """speed — 5/10 км: работа в темпе забега близка к интервалам, вместо неё — интервалы и темповый.
    base_hard — интенсивные в базовой фазе (у тренера 80/20 — короткая работа с первых недель)."""
    if deload:
        return ["tempo"] if phase in ("build", "specific") else []
    if phase == "base":
        return list(base_hard)
    if phase == "build":
        return ["tempo"] if n_days < 4 else ["tempo", "intervals"][: 1 + (n_days >= 5)]
    if phase == "specific":
        if speed:
            return ["intervals"] if n_days < 4 else ["intervals", "tempo"]
        return ["marathon_pace"] if n_days < 4 else ["intervals", "marathon_pace"]
    if phase == "taper_hard":  # первые недели подводки: одна короткая работа в темпе забега
        return ["tempo"] if speed else ["marathon_pace"]
    return []


def build_week(n: int, start: date, phase: str, deload: bool, target_km: float, long_km: float, i: PlanInputs, p: dict[str, Any], race: date | None = None) -> Week:
    days = sorted(set(i.run_days) | {i.long_run_day})
    workouts: list[Workout] = []
    c = i.c
    hard_types = _hard_types("taper_hard" if phase == "taper" and race is None else phase, deload, len(days), i.dist.speed, c.base_hard)
    # при малом объёме недели интенсивных меньше: иначе они вместе с длинной не помещаются в объём
    hard_types = hard_types[: min(c.max_hard, 0 if target_km < 18 else 1 if target_km < 30 else 2)]
    hard_days = _pick_hard_days(days, i.long_run_day, len(hard_types))
    quality_km = round(max(6.0, target_km * 0.18), 1)

    planned: dict[int, Workout] = {}
    if race is None:
        long_finish = i.dist.race_pace_long_finish or (c.long_finish_all and not i.dist.speed)
        planned[i.long_run_day] = _long(
            start + timedelta(days=i.long_run_day), long_km, i,
            mp_finish_km=min(8.0, round(long_km * 0.3)) if long_finish and phase == "specific" and not deload and long_km >= 16 else 0,
            phase=phase,
        )
    for d, kind in zip(hard_days, hard_types):
        day = start + timedelta(days=d)
        planned[d] = {"tempo": _tempo, "intervals": _intervals, "marathon_pace": _marathon_pace}[kind](day, quality_km, i, p)

    used = sum(w.distance_km or 0 for w in planned.values())
    easy_days = [d for d in days if d not in planned]
    if race is not None:
        race_d = race.weekday()
        easy_days = [d for d in easy_days if d < race_d - 1]  # последние 2 дня перед стартом — отдых или 3 км
    remaining = max(0.0, target_km - used)
    if easy_days:
        per = round(remaining / len(easy_days), 1)
        if per < MIN_RUN_KM:
            keep = max(1, int(remaining // MIN_RUN_KM)) if remaining >= MIN_RUN_KM else 0
            easy_days = easy_days[:keep]
            per = round(remaining / keep, 1) if keep else 0
        if race is not None:
            per = min(per, RACE_WEEK_EASY_KM)  # перед стартом — свежесть важнее объёма
        # Лёгкая может оказаться длиннее «длинной», если доля длинной мала (30% по спеке) —
        # ограничивать нельзя: при 3 беговых днях объём недели тогда не набирается. См. docs/05-plan.md.
        for d in easy_days:
            note = "В конце 4–6 ускорений по 20 с." if phase == "base" and d == easy_days[-1] else ""
            planned[d] = _easy(start + timedelta(days=d), max(per, MIN_RUN_KM), i, note, phase)
    if not easy_days and remaining >= 0.5:
        # на отдельную пробежку остатка мало — удлиняем заминку интенсивной (интенсивная часть та же),
        # иначе фактический объём недели меньше планового и правила считаются от заниженного числа
        quality = [w for w in planned.values() if w.hard]
        if quality:
            _extend_cooldown(quality[0], round(remaining, 1), i)

    for d in i.strength_days:
        if d not in planned or not planned[d].hard:
            if c.strength_per_week:
                workouts.append(Workout(date=start + timedelta(days=d), type="strength", title="Силовая 30 мин",
                                        description="Стопа, ахилл, колени, корпус: подъёмы на носки, приседания, выпады, планка. Без отказа."))
            else:
                workouts.append(Workout(date=start + timedelta(days=d), type="strength", title="Турник / силовая", description="Как обычно, без отказа в день перед длинной."))
    for d in i.cross_days:
        if d not in planned:
            workouts.append(Workout(date=start + timedelta(days=d), type="cross", title="Велосипед", description="Спокойно, разговорный темп. Не заменяет бег."))
    if race is not None:
        mp = _work_target(i, p["race"], i.threshold_hr)
        rw = f" Бег {c.run_walk.for_phase('taper'):g} мин / ходьба {c.run_walk.walk_min:g} мин с первого километра." if c.run_walk else ""
        workouts.append(
            Workout(date=race, type="race", title=i.dist.name, distance_km=i.dist.meters / 1000, hard=True,
                    description=f"Старт. Первая половина — {_target_text(mp)}, не быстрее.{rw}",
                    structure=[{"kind": "run", "distance_m": i.dist.meters, "target": mp}])
        )
    workouts += planned.values()
    workouts.sort(key=lambda w: (w.date, w.type))
    return Week(n=n, start=start, phase=phase, deload=deload, target_km=target_km, long_km=long_km, workouts=workouts)


# ---------------------------------------------------------------- подбор даты и цели тренером

PEAK_WEEKS = 2  # обычных недель на пиковом объёме до подводки — длинные 28+ км хотя бы дважды
GOAL_ROUND_S = 5 * 60


@dataclass
class Target:
    race_date: date  # воскресенье
    goal_time_s: int | None
    peak_km: float
    weeks: int
    reason: str


def taper_weeks(d: Distance, total: int) -> int:
    return d.taper_weeks if total >= d.long_plan_weeks else max(1, d.taper_weeks - 1)


def min_weeks(d: Distance) -> int:
    return 4 if d.speed else 6


def target_peak(d: Distance, goal_time_s: int | None, weekly_km_now: float, long_share: float) -> float:
    """Пиковый объём: больше из ориентира для цели, объёма, при котором длинная по правилу доли
    дорастает до нужной для дистанции, и нынешнего объёма (его не снижаем)."""
    return float(max(peak_volume_for_goal(goal_time_s, d.key), math.ceil(d.long_target_km / long_share), max(weekly_km_now, MIN_START_KM)))


def target_for(start: date, weekly_km_now: float, long_share: float, distance: str, goal_time_s: int | None, coach: str = "classic") -> Target:
    """Самая ранняя безопасная дата забега для дистанции и цели.

    Набор — по тем же правилам, что и план (+10%, каждая 4-я — разгрузка; у тренера — свои), плюс PEAK_WEEKS обычных
    недель на пике, затем подводка; не короче обычного для дистанции срока. Старт — воскресенье последней недели."""
    d = DISTANCES[distance]
    c = get_coach(coach)
    peak = target_peak(d, goal_time_s, weekly_km_now, long_share)
    start_km = max(weekly_km_now, MIN_START_KM)
    build = max(1, weeks_needed(start_km, peak, c))
    while True:
        vols, deloads = volume_schedule(start_km, build, peak, c)
        if sum(1 for v, dl in zip(vols, deloads) if not dl and v >= peak * 0.98) >= PEAK_WEEKS:
            break
        build += 1
    taper = d.taper_weeks
    total = max(build + taper, d.typical_weeks)
    taper = taper_weeks(d, total)
    total = max(build + taper, d.typical_weeks)
    race = start + timedelta(weeks=total - 1, days=6)
    reason = (
        f"Сейчас {weekly_km_now:g} км/нед. До {peak:g} км/нед (длинная до {math.floor(min(peak * long_share, d.long_cap_km)):g} км — "
        f"не больше {long_share:.0%} объёма) при росте ≤{c.growth:.0%} и разгрузке каждую {c.deload_every}-ю неделю, {PEAK_WEEKS} нед. на пике "
        f"и {taper} нед. подводки: всего {total} нед."
    )
    return Target(race_date=race, goal_time_s=goal_time_s, peak_km=peak, weeks=total, reason=reason)


def round_goal(seconds: float, d: Distance, up: bool = True) -> int:
    step = d.goal_round_s
    return int((math.ceil if up else math.floor)(seconds / step) * step)


def suggest_target(start: date, weekly_km_now: float, long_share: float, pred_m_s: int | None, coach: str = "classic") -> Target:
    """Марафон: цель — прогноз Garmin, округлённый вверх до 5 минут (без прогноза — «добежать»), дата — самая ранняя безопасная."""
    d = DISTANCES["m"]
    goal = round_goal(pred_m_s, d) if pred_m_s else None
    t = target_for(start, weekly_km_now, long_share, "m", goal, coach)
    t.reason += f" Цель — прогноз Garmin {_fmt_hms(pred_m_s)}, округлённый до {_fmt_hms(goal)}." if goal and pred_m_s else " Прогноза Garmin нет — цель «добежать»."
    return t


# ---------------------------------------------------------------- план целиком


def _add_days(have: list[int], n: int, taken: set[int], avoid: set[int], fallback: set[int] = frozenset()) -> list[int]:
    """Дополнить дни (силовые, велосипед) до n: свободные от бега дни подальше от занятых;
    если свободных нет — из fallback (силовая в день лёгкого бега)."""
    days = sorted(set(have))
    while len(days) < n:
        free = [d for d in range(7) if d not in days and d not in taken and d not in avoid]
        if not free:
            free = [d for d in sorted(fallback) if d not in days and d not in avoid]
        if not free:
            break

        def gap(d: int) -> int:
            busy = [*taken, *days]
            return min(min((d - t) % 7, (t - d) % 7) for t in busy) if busy else 7

        days.append(max(free, key=lambda d: (gap(d), -d)))
        days.sort()
    return days


def with_coach_days(i: PlanInputs) -> PlanInputs:
    """Силовые и велосипед, которых требует тренер (Бережный — 2 и 1), сверх дней из настроек.
    Силовую — не накануне длинной; велосипед — в свободный от бега и силовой день."""
    c = i.c
    if not c.strength_per_week and not c.cross_per_week:
        return i
    run = set(i.run_days) | {i.long_run_day}
    strength = _add_days(i.strength_days, c.strength_per_week, run, {(i.long_run_day - 1) % 7}, run - {i.long_run_day})
    cross = _add_days(i.cross_days, c.cross_per_week, run | set(strength), set())
    return replace(i, strength_days=strength, cross_days=cross)


def generate(i: PlanInputs) -> GeneratedPlan:
    from app.planner.rules import easy_share, validate_plan

    i = with_coach_days(i)
    c = i.c
    d = i.dist
    warnings: list[str] = []
    total = weeks_between(i.start, i.race_date)
    if total < min_weeks(d):
        raise ValueError(f"До забега {total} нед. — слишком мало для плана подготовки (нужно хотя бы {min_weeks(d)}).")
    taper = taper_weeks(d, total)
    build_n = total - taper
    p = paces(i)
    start_km = max(i.weekly_km_now, MIN_START_KM)
    peak = max(i.peak_km or peak_volume_for_goal(i.goal_time_s, d.key), start_km)

    vols, deloads = volume_schedule(start_km, build_n, peak, c)
    reached = max(vols) if vols else start_km
    if reached < peak * 0.95:
        need = weeks_needed(start_km, peak, c) + taper
        warnings.append(
            f"Мало времени для безопасного выхода на объём: при росте ≤{c.growth:.0%} в неделю максимум {reached:.0f} км/нед вместо {peak:.0f}. "
            f"Нужно около {need} недель (до забега {total}). Варианты: цель «добежать», более поздняя дата или дистанция короче."
        )
    if i.goal_time_s and i.pred_s and i.goal_time_s < i.pred_s * 0.95:
        diff = (1 - i.goal_time_s / i.pred_s) * 100
        warnings.append(f"Цель на {diff:.0f}% быстрее нынешнего прогноза Garmin ({_fmt_hms(i.pred_s)}). Это амбициозно; темпы плана рассчитаны от цели.")
    if len(set(i.run_days) | {i.long_run_day}) < 3:
        warnings.append("Меньше 3 беговых дней в неделю — для подготовки мало; объём не будет набран.")

    ph = phases(build_n, c.phase_split)
    weeks: list[Week] = []
    for k in range(build_n):
        start = i.start + timedelta(weeks=k)
        vol = vols[k]
        # вниз до 0,5 км, чтобы округление не вывело длинную за долю от объёма
        long_km = math.floor(min(i.long_run_max_share * vol, d.long_cap_km) * 2) / 2
        weeks.append(build_week(k + 1, start, ph[k], deloads[k], vol, long_km, i, p))

    peak_long = max(w.long_km for w in weeks) if weeks else 0
    if peak_long < d.long_target_km:
        warnings.append(
            f"Самая длинная пробежка плана — {peak_long:g} км: правило «длинная ≤ {i.long_run_max_share:.0%} недельного объёма» "
            f"при пике {reached:.0f} км/нед не даёт дойти до нужных для дистанции {d.long_target_km:g} км. Нужно больше объёма или разрешить большую долю длинной (настройка)."
        )

    taper_factors = TAPER_FACTORS[taper]
    level = max(v for v, d in zip(vols, deloads) if not d) if vols else start_km
    for t, f in enumerate(taper_factors):
        k = build_n + t
        start = i.start + timedelta(weeks=k)
        is_race_week = t == len(taper_factors) - 1
        vol = round(level * f, 1)
        long_km = 0 if is_race_week else math.floor(min(peak_long * (0.75 if t == 0 else 0.55), i.long_run_max_share * vol, d.long_cap_km) * 2) / 2
        week = build_week(k + 1, start, "taper", False, vol, long_km, i, p, race=i.race_date if is_race_week else None)
        if is_race_week:
            week.target_km = week.run_km  # лёгкие ограничены RACE_WEEK_EASY_KM — объём недели меньше доли от пика
        weeks.append(week)

    result = GeneratedPlan(weeks=weeks, warnings=warnings, paces=p, peak_km=peak, reached_km=round(reached, 1))
    problems = validate_plan(result, i.long_run_max_share)
    share = easy_share(result.weeks)
    if share < c.min_easy_share:  # своё правило тренера строже общего (80/20 — не меньше 80% лёгкого)
        problems.append(f"лёгкого бега {share:.0%} времени — меньше {c.min_easy_share:.0%} (тренер {c.name})")
    if problems:  # генератор обязан соблюдать собственные правила — это ошибка, а не предупреждение
        raise AssertionError("План нарушает правила: " + "; ".join(problems))
    return result


def _fmt_hms(s: int) -> str:
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
