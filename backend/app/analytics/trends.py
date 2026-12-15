"""Тренды: аэробная эффективность, дрейф пульса на длинных пробежках, VO2max и прогноз марафона,
и сверка собственных расчётов с тем, что посчитал Garmin."""

import statistics
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.analytics.readiness import Readiness, readiness_series
from app.models import Activity, ActivityLap, GarminReadiness, LoadDaily, Metrics

# Аэробная эффективность: круги дорожного бега с пульсом в этом коридоре
EF_HR_LOW, EF_HR_HIGH = 130, 140
EF_MIN_LAP_M = 800
EF_MIN_LAPS_PER_WEEK = 3

# Дрейф пульса: пробежки не короче часа, минимум 4 круга
DRIFT_MIN_S = 3600
DRIFT_MIN_LAPS = 4


def _week(d: date) -> date:
    return d - timedelta(days=d.weekday())


def aerobic_efficiency(session: Session, since: date) -> list[dict[str, Any]]:
    """Медианный темп кругов при пульсе 130–140 по неделям. Ниже темп при том же пульсе — выше аэробная форма."""
    rows = session.exec(
        select(Activity.local_date, ActivityLap.avg_speed_mps)
        .join(ActivityLap, col(ActivityLap.activity_id) == col(Activity.id))
        .where(
            Activity.sport == "running",
            Activity.local_date >= since,
            col(ActivityLap.avg_hr).between(EF_HR_LOW, EF_HR_HIGH),
            col(ActivityLap.distance_m) >= EF_MIN_LAP_M,
            col(ActivityLap.avg_speed_mps) > 1.5,  # отсекаем шаг и паузы
        )
    ).all()
    weeks: dict[date, list[float]] = defaultdict(list)
    for d, speed in rows:
        weeks[_week(d)].append(1000 / speed)
    return [
        {"week": w.isoformat(), "pace_s_per_km": round(statistics.median(v)), "laps": len(v)}
        for w, v in sorted(weeks.items())
        if len(v) >= EF_MIN_LAPS_PER_WEEK
    ]


def decoupling(session: Session, since: date) -> list[dict[str, Any]]:
    """Дрейф пульса (Pa:HR) на длинных пробежках: EF = скорость/пульс, первая половина времени против второй."""
    acts = session.exec(
        select(Activity).where(Activity.sport == "running", Activity.local_date >= since, col(Activity.duration_s) >= DRIFT_MIN_S)
    ).all()
    # круги всех пробежек одним запросом, а не запросом на пробежку (за 10 лет их больше сотни)
    laps_by: dict[int, list[ActivityLap]] = defaultdict(list)
    if acts:
        for lap in session.exec(
            select(ActivityLap).where(col(ActivityLap.activity_id).in_([a.id for a in acts])).order_by(ActivityLap.activity_id, ActivityLap.idx)
        ).all():
            laps_by[lap.activity_id].append(lap)
    out = []
    for a in acts:
        laps = [l for l in laps_by[a.id] if l.duration_s and l.avg_hr and l.avg_speed_mps]
        if len(laps) < DRIFT_MIN_LAPS:
            continue
        total = sum(l.duration_s for l in laps)
        halves: list[list[tuple[float, float, float]]] = [[], []]
        t = 0.0
        for l in laps:
            halves[0 if t + l.duration_s / 2 < total / 2 else 1].append((l.duration_s, l.avg_speed_mps, l.avg_hr))
            t += l.duration_s
        if not halves[0] or not halves[1]:
            continue

        def ef(part: list[tuple[float, float, float]]) -> float:
            dur = sum(p[0] for p in part)
            return (sum(p[0] * p[1] for p in part) / dur) / (sum(p[0] * p[2] for p in part) / dur)

        ef1, ef2 = ef(halves[0]), ef(halves[1])
        out.append(
            {
                "date": a.local_date.isoformat(),
                "activity_id": a.id,
                "km": round((a.distance_m or 0) / 1000, 1),
                "decoupling_pct": round((ef1 - ef2) / ef1 * 100, 1),
            }
        )
    return sorted(out, key=lambda r: r["date"])


def vo2_and_marathon(session: Session, since: date) -> list[dict[str, Any]]:
    """Последние за неделю значения VO2max и прогноза марафона."""
    rows = session.exec(select(Metrics).where(Metrics.date >= since).order_by(Metrics.date)).all()
    weeks: dict[date, dict[str, Any]] = {}
    for m in rows:
        w = weeks.setdefault(_week(m.date), {"week": _week(m.date).isoformat(), "vo2max": None, "marathon_s": None})
        if m.vo2max_running:
            w["vo2max"] = m.vo2max_running
        if m.race_pred_m_s:
            w["marathon_s"] = m.race_pred_m_s
    return list(weeks.values())


def weekly_km(session: Session, since: date) -> list[dict[str, Any]]:
    rows = session.exec(select(LoadDaily.date, LoadDaily.run_km).where(LoadDaily.date >= since)).all()
    weeks: dict[date, float] = defaultdict(float)
    for d, km in rows:
        weeks[_week(d)] += km
    return [{"week": w.isoformat(), "km": round(km, 1)} for w, km in sorted(weeks.items())]


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 10:
        return None
    try:
        return round(statistics.correlation(xs, ys), 2)
    except statistics.StatisticsError:
        return None


def garmin_check(session: Session, since: date, ready: list[Readiness] | None = None) -> dict[str, Any]:
    """Насколько наши ряды совпадают по форме с рядами Garmin (корреляция Пирсона).

    ready — уже посчитанный ряд готовности с `since` по сегодня (страница «Форма» считает его один раз
    на оба блока: это самая дорогая часть страницы)."""
    ours = {r.date: r for r in session.exec(select(LoadDaily).where(LoadDaily.date >= since))}
    garmin = {g.date: g for g in session.exec(select(GarminReadiness).where(GarminReadiness.date >= since))}
    acute_pairs = [(ours[d].atl, g.acute_load) for d, g in garmin.items() if d in ours and g.acute_load is not None]
    acwr_pairs = [(ours[d].acwr, g.acwr) for d, g in garmin.items() if d in ours and ours[d].acwr is not None and g.acwr is not None]
    days_with_score = sorted(d for d, g in garmin.items() if g.score is not None)
    ready_pairs: list[tuple[float, float]] = []
    if days_with_score:
        rows = ready if ready is not None else readiness_series(session, days_with_score[0], days_with_score[-1])
        series = {date.fromisoformat(r.date): r for r in rows}
        ready_pairs = [(series[d].index, garmin[d].score) for d in days_with_score if d in series and series[d].index is not None]

    def pack(pairs: list[tuple[float, float]], label: str) -> dict[str, Any]:
        return {"label": label, "r": _pearson([p[0] for p in pairs], [p[1] for p in pairs]), "days": len(pairs)}

    return {
        "since": since.isoformat(),
        "atl_vs_garmin_acute": pack(acute_pairs, "наш ATL ↔ острая нагрузка Garmin"),
        "acwr_vs_garmin": pack(acwr_pairs, "наш ACWR ↔ ACWR Garmin"),
        "readiness_vs_garmin": pack(ready_pairs, "наш индекс готовности ↔ Training Readiness"),
    }


def hrv_rhr_series(session: Session, start: date, end: date, ready: list[Readiness] | None = None) -> list[dict[str, Any]]:
    """HRV и пульс покоя по дням с базовой линией (среднее ± SD за 28 дней до дня)."""
    out = []
    for r in ready if ready is not None else readiness_series(session, start, end):
        hb, rb = r.inputs.get("hrv_baseline"), r.inputs.get("resting_hr_baseline")
        out.append(
            {
                "date": r.date,
                "index": r.index,
                "hrv": r.inputs.get("hrv"),
                "hrv_mean": hb["mean"] if hb else None,
                "hrv_lo": round(hb["mean"] - hb["sd"], 1) if hb else None,
                "hrv_hi": round(hb["mean"] + hb["sd"], 1) if hb else None,
                "rhr": r.inputs.get("resting_hr"),
                "rhr_mean": rb["mean"] if rb else None,
                "garmin_score": r.garmin["score"] if r.garmin else None,
            }
        )
    return out
