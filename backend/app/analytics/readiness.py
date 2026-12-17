"""Индекс готовности 0–100 и флаги. Каждый компонент возвращается с пояснением — без «чёрного ящика».

Шкалы компонентов описаны в docs/04-analytics.md. Если данных для компонента нет, он не участвует,
а веса остальных перенормируются.
"""

import statistics
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.models import DailyHealth, GarminReadiness, LoadDaily, Plan, PlannedWorkout

BASELINE_DAYS = 28
MIN_BASELINE_POINTS = 7

WEIGHTS = {"hrv": 0.25, "resting_hr": 0.20, "sleep": 0.25, "tsb": 0.15, "acwr": 0.15}

# Калибровка 2026-12-17: показатель на уровне личной нормы — 70, а не 100; 100 — заметно лучше нормы.
# Подобрано на 763 днях против Garmin Training Readiness (docs/04-analytics.md).
NORM_SCORE = 70
SLEEP_AVG_NIGHTS = 7  # долг сна — среднее за неделю, а не за 3 ночи
ACWR_SAFE_SCORE = 85  # безопасная зона нагрузки — ещё не «лучше нормы»

# Флаги
HRV_LOW_Z = -1.0  # «ниже нормы» = ниже среднего на 1 SD и больше
HRV_LOW_DAYS = 3
RHR_HIGH_DELTA = 5
SLEEP_SHORT_H = 6.0
SLEEP_SHORT_NIGHTS = 2
MISSED_IN_ROW = 2
PLAN_RUN_TYPES = ("easy", "long", "tempo", "intervals", "marathon_pace", "recovery")


def _lin(x: float, x0: float, y0: float, x1: float, y1: float) -> float:
    """Линейная интерполяция с ограничением по краям."""
    if x <= min(x0, x1):
        return y0 if x0 < x1 else y1
    if x >= max(x0, x1):
        return y1 if x0 < x1 else y0
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def _piece(x: float, pts: list[tuple[float, float]]) -> float:
    """Кусочно-линейная шкала по точкам (x по возрастанию), с ограничением по краям."""
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


@dataclass
class Baseline:
    mean: float
    sd: float
    n: int


def baseline(values: list[float]) -> Baseline | None:
    if len(values) < MIN_BASELINE_POINTS:
        return None
    return Baseline(round(statistics.fmean(values), 2), round(statistics.pstdev(values), 2), len(values))


@dataclass
class Component:
    key: str
    label: str
    score: float | None
    weight: float
    value: str
    explanation: str


@dataclass
class Flag:
    key: str
    label: str
    active: bool
    detail: str


@dataclass
class Readiness:
    date: str
    index: int | None
    level: str | None
    components: list[Component]
    flags: list[Flag]
    red_flags: int
    advice: str
    garmin: dict[str, Any] | None = None
    inputs: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class HealthWindow:
    """Дни здоровья и нагрузки, загруженные один раз — для одного дня или ряда дней."""

    def __init__(self, session: Session, start: date, end: date) -> None:
        lo = start - timedelta(days=BASELINE_DAYS + 3)
        self.health = {h.date: h for h in session.exec(select(DailyHealth).where(DailyHealth.date >= lo, DailyHealth.date <= end))}
        self.load = {r.date: r for r in session.exec(select(LoadDaily).where(LoadDaily.date >= lo, LoadDaily.date <= end))}
        self.garmin = {g.date: g for g in session.exec(select(GarminReadiness).where(GarminReadiness.date >= start, GarminReadiness.date <= end))}
        # беговые тренировки активного плана до `end` — для флага «пропущено 2+ подряд»
        plan_runs = session.exec(
            select(PlannedWorkout.date, PlannedWorkout.status)
            .join(Plan, col(Plan.id) == col(PlannedWorkout.plan_id))
            .where(Plan.active == True, col(PlannedWorkout.type).in_(PLAN_RUN_TYPES), PlannedWorkout.date <= end)  # noqa: E712
            .order_by(PlannedWorkout.date)
        ).all()
        self.plan_runs: list[tuple[date, str]] = list(plan_runs)

    def skipped_streak(self, day: date) -> int | None:
        """Сколько беговых тренировок плана подряд пропущено перед днём. None — плана нет."""
        before = [s for d, s in self.plan_runs if d < day]
        if not self.plan_runs:
            return None
        n = 0
        for s in reversed(before):
            if s != "skipped":
                break
            n += 1
        return n

    def series(self, attr: str, before: date, days: int) -> list[float]:
        out = []
        for i in range(1, days + 1):
            h = self.health.get(before - timedelta(days=i))
            v = getattr(h, attr) if h else None
            if v:
                out.append(float(v))
        return out


def _hrv_component(day: date, w: HealthWindow) -> tuple[Component, Baseline | None, float | None]:
    h = w.health.get(day)
    base = baseline(w.series("hrv_night_avg", day, BASELINE_DAYS))
    v = h.hrv_night_avg if h else None
    if v is None or base is None or base.sd == 0:
        return Component("hrv", "HRV", None, WEIGHTS["hrv"], "нет данных", "Нет ночного HRV или базы за 28 дней."), base, None
    z = (v - base.mean) / base.sd
    score = _piece(z, [(-2.0, 0), (0.0, NORM_SCORE), (1.0, 100)])
    expl = f"HRV {v:.0f} мс при норме {base.mean:.0f} ± {base.sd:.0f} (z = {z:+.1f}). На 1 SD выше нормы — 100, норма — {NORM_SCORE}, на 2 SD ниже — 0."
    return Component("hrv", "HRV", round(score), WEIGHTS["hrv"], f"{v:.0f} мс", expl), base, z


def _rhr_component(day: date, w: HealthWindow) -> tuple[Component, Baseline | None, float | None]:
    h = w.health.get(day)
    base = baseline(w.series("resting_hr", day, BASELINE_DAYS))
    v = h.resting_hr if h else None
    if v is None or base is None:
        return Component("resting_hr", "Пульс покоя", None, WEIGHTS["resting_hr"], "нет данных", "Нет пульса покоя или базы за 28 дней."), base, None
    delta = v - base.mean
    score = _piece(delta, [(-3.0, 100), (0.0, NORM_SCORE), (8.0, 0)])
    expl = f"Пульс покоя {v} при норме {base.mean:.0f} ({delta:+.1f}). На 3 уд/мин ниже нормы — 100, норма — {NORM_SCORE}, на 8 уд/мин выше — 0."
    return Component("resting_hr", "Пульс покоя", round(score), WEIGHTS["resting_hr"], f"{v} уд/мин", expl), base, delta


def _sleep_component(day: date, w: HealthWindow) -> Component:
    h = w.health.get(day)
    last_h = h.sleep_s / 3600 if h and h.sleep_s else None
    nights = [last_h] if last_h else []
    nights += [x / 3600 for x in w.series("sleep_s", day, SLEEP_AVG_NIGHTS - 1)]
    if last_h is None:
        return Component("sleep", "Сон", None, WEIGHTS["sleep"], "нет данных", "Нет данных о прошлой ночи.")
    avg = statistics.fmean(nights)
    parts = [(0.4, _lin(last_h, 5.0, 0, 8.0, 100)), (0.3, _lin(avg, 5.0, 0, 8.0, 100))]
    if h and h.sleep_score:
        parts.append((0.3, float(h.sleep_score)))
    total_w = sum(p for p, _ in parts)
    score = sum(p * s for p, s in parts) / total_w
    score_txt = f", оценка {h.sleep_score}" if h and h.sleep_score else ""
    expl = f"Ночь {last_h:.1f} ч{score_txt}, среднее за {len(nights)} ноч. {avg:.1f} ч. 8 ч и больше — 100, 5 ч и меньше — 0."
    return Component("sleep", "Сон", round(score), WEIGHTS["sleep"], f"{last_h:.1f} ч", expl)


def _tsb_component(day: date, w: HealthWindow) -> Component:
    r = w.load.get(day)
    if r is None or r.ctl < 5:
        return Component("tsb", "Форма (TSB)", None, WEIGHTS["tsb"], "нет данных", "Мало истории нагрузки.")
    pct = r.tsb / r.ctl * 100
    score = _piece(pct, [(-50.0, 0), (0.0, NORM_SCORE), (15.0, 100)])
    expl = f"TSB {r.tsb:+.0f} при CTL {r.ctl:.0f} ({pct:+.0f}% от CTL). Свежесть +15% CTL — 100, TSB 0 — {NORM_SCORE}, усталость −50% CTL — 0."
    return Component("tsb", "Форма (TSB)", round(score), WEIGHTS["tsb"], f"{r.tsb:+.0f}", expl)


def _acwr_component(day: date, w: HealthWindow) -> Component:
    # нагрузка «на утро»: ACWR вчерашнего дня, сегодняшняя тренировка ещё впереди
    r = w.load.get(day - timedelta(days=1))
    if r is None or r.acwr is None:
        return Component("acwr", "ACWR", None, WEIGHTS["acwr"], "нет данных", "Меньше 28 дней истории нагрузки.")
    a = r.acwr
    if a <= 0.8:
        score = _lin(a, 0.5, 60, 0.8, ACWR_SAFE_SCORE)
        zone = "ниже 0,8 — нагрузка падает (не опасно, но форма теряется)"
    elif a <= 1.3:
        score, zone = float(ACWR_SAFE_SCORE), "0,8–1,3 — безопасная зона"
    elif a < 1.5:
        score, zone = _lin(a, 1.3, ACWR_SAFE_SCORE, 1.5, 50), "1,3–1,5 — повышенный риск"
    else:
        # Gabbett 2016: ≥1,5 — «опасная зона»
        score, zone = _lin(a, 1.5, 50, 2.0, 0), "1,5 и выше — высокий риск перегрузки"
    return Component("acwr", "ACWR", round(score), WEIGHTS["acwr"], f"{a:.2f}", f"ACWR {a:.2f}: {zone}.")


def _flags(day: date, w: HealthWindow, rhr_delta: float | None) -> list[Flag]:
    flags = []
    # HRV ниже нормы N дней подряд (каждый день — относительно своей 28-дневной базы)
    low_days = 0
    for i in range(HRV_LOW_DAYS):
        d = day - timedelta(days=i)
        h = w.health.get(d)
        base = baseline(w.series("hrv_night_avg", d, BASELINE_DAYS))
        if h and h.hrv_night_avg and base and base.sd and (h.hrv_night_avg - base.mean) / base.sd <= HRV_LOW_Z:
            low_days += 1
        else:
            break
    flags.append(Flag("hrv_low", f"HRV ниже нормы {HRV_LOW_DAYS} дня подряд", low_days >= HRV_LOW_DAYS, f"дней подряд: {low_days}"))
    flags.append(
        Flag("rhr_high", f"Пульс покоя выше нормы на {RHR_HIGH_DELTA}+", rhr_delta is not None and rhr_delta >= RHR_HIGH_DELTA, f"{rhr_delta:+.1f} уд/мин" if rhr_delta is not None else "нет данных")
    )
    short = 0
    for i in range(SLEEP_SHORT_NIGHTS):
        h = w.health.get(day - timedelta(days=i))
        if h and h.sleep_s and h.sleep_s / 3600 < SLEEP_SHORT_H:
            short += 1
        else:
            break
    flags.append(Flag("sleep_short", f"Сон меньше {SLEEP_SHORT_H:.0f} ч {SLEEP_SHORT_NIGHTS} ночи подряд", short >= SLEEP_SHORT_NIGHTS, f"ночей подряд: {short}"))
    streak = w.skipped_streak(day)
    flags.append(
        Flag("missed_workouts", f"Пропущено {MISSED_IN_ROW}+ тренировки подряд", streak is not None and streak >= MISSED_IN_ROW, "плана нет" if streak is None else f"подряд: {streak}")
    )
    return flags


def _level(index: int) -> str:
    return "высокая" if index >= 75 else "средняя" if index >= 55 else "сниженная" if index >= 40 else "низкая"


def _advice(index: int | None, red: int) -> str:
    if index is None:
        return "Недостаточно данных для оценки."
    # пороги пересчитаны под шкалу с нормой 70: срабатывают в те же дни, что 40 и 55 на старой
    if index < 30 or red >= 2:
        return "Сегодня без интенсивности: лёгкий бег в Z1–Z2 или отдых."
    if index < 45 or red == 1:
        return "Можно тренироваться, но интенсивную работу лучше сократить или перенести."
    return "Готовность нормальная: можно выполнять тренировку по плану."


def readiness_for(day: date, w: HealthWindow) -> Readiness:
    hrv, hrv_base, hrv_z = _hrv_component(day, w)
    rhr, rhr_base, rhr_delta = _rhr_component(day, w)
    comps = [hrv, rhr, _sleep_component(day, w), _tsb_component(day, w), _acwr_component(day, w)]
    have = [c for c in comps if c.score is not None]
    index = None
    if sum(c.weight for c in have) >= 0.5:  # хотя бы половина веса — иначе индекс ненадёжен
        index = round(sum(c.score * c.weight for c in have) / sum(c.weight for c in have))
    flags = _flags(day, w, rhr_delta)
    red = sum(f.active for f in flags)
    g = w.garmin.get(day)
    return Readiness(
        date=day.isoformat(),
        index=index,
        level=_level(index) if index is not None else None,
        components=comps,
        flags=flags,
        red_flags=red,
        advice=_advice(index, red),
        garmin={"score": g.score, "level": g.level, "acwr": g.acwr} if g else None,
        inputs={
            "hrv": w.health[day].hrv_night_avg if day in w.health else None,
            "resting_hr": w.health[day].resting_hr if day in w.health else None,
            "hrv_baseline": asdict(hrv_base) if hrv_base else None,
            "hrv_z": round(hrv_z, 2) if hrv_z is not None else None,
            "resting_hr_baseline": asdict(rhr_base) if rhr_base else None,
            "resting_hr_delta": round(rhr_delta, 1) if rhr_delta is not None else None,
        },
    )


def readiness(session: Session, day: date) -> Readiness:
    return readiness_for(day, HealthWindow(session, day, day))


def readiness_series(session: Session, start: date, end: date) -> list[Readiness]:
    w = HealthWindow(session, start, end)
    out = []
    d = start
    while d <= end:
        out.append(readiness_for(d, w))
        d += timedelta(days=1)
    return out
