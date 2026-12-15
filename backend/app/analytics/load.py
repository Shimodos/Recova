"""Нагрузка: TRIMP тренировок, CTL/ATL/TSB, ACWR, беговой километраж.

Источники формул — docs/04-analytics.md. Всё пересчитывается целиком (≈10 лет за секунду):
так нет рассинхрона, когда синк дополняет старые дни. В базу при этом пишутся только отличия.
"""

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy.orm import defer
from sqlmodel import Session, select

from app.importers.export_parsers import RUN_SPORTS
from app.models import Activity, AthleteSettings, DailyHealth, LoadDaily

# TRIMP Банистера (экспоненциальный): duration_min × HRr × A × e^(B × HRr)
TRIMP_COEF = {"male": (0.64, 1.92), "female": (0.86, 1.67)}
DEFAULT_SEX = "male"  # меняется в athlete_settings.preferences["trimp_sex"]

CTL_DAYS = 42
ATL_DAYS = 7
LOAD_FIELDS = ("trimp", "ctl", "atl", "tsb", "acwr", "run_km", "run_km_7d")  # всё, кроме ключа-даты

# Если своих тренировок с пульсом для вида спорта нет — TRIMP в минуту по умолчанию
FALLBACK_TRIMP_PER_MIN = 1.0


@dataclass
class HrParams:
    max_hr: int
    rest_hr: int
    a: float
    b: float


def hr_params(session: Session) -> HrParams:
    s = session.get(AthleteSettings, 1)
    sex = ((s.preferences or {}).get("trimp_sex") if s else None) or DEFAULT_SEX
    a, b = TRIMP_COEF.get(sex, TRIMP_COEF[DEFAULT_SEX])
    return HrParams(max_hr=(s.max_hr if s and s.max_hr else 186), rest_hr=(s.rest_hr if s and s.rest_hr else 60), a=a, b=b)


def trimp_banister(duration_s: float, avg_hr: float, rest_hr: float, max_hr: float, a: float, b: float) -> float | None:
    if duration_s <= 0 or max_hr <= rest_hr:
        return None
    hrr = (avg_hr - rest_hr) / (max_hr - rest_hr)
    hrr = min(max(hrr, 0.0), 1.0)
    return duration_s / 60 * hrr * a * math.exp(b * hrr)


def compute_activity_trimp(session: Session) -> dict[str, int]:
    """TRIMP для каждой тренировки. Пульс покоя — того же дня, иначе из настроек."""
    p = hr_params(session)
    rest_by_day = {d: r for d, r in session.exec(select(DailyHealth.date, DailyHealth.resting_hr)) if r}
    # raw_json не нужен и весит больше всего остального: без defer пересчёт держал в памяти ~165 МБ
    # и на облачной машине (512 МБ) вешал всю VM в конце синка (2026-12-15)
    acts = session.exec(select(Activity).options(defer(Activity.raw_json))).all()

    per_min: dict[str, list[float]] = defaultdict(list)
    for a in acts:
        a.trimp, a.trimp_estimated = None, False
        if a.avg_hr and a.duration_s:
            rest = rest_by_day.get(a.local_date, p.rest_hr)
            a.trimp = trimp_banister(a.duration_s, a.avg_hr, rest, p.max_hr, p.a, p.b)
            if a.trimp is not None:
                per_min[a.sport].append(a.trimp / (a.duration_s / 60))

    # Без пульса: медиана TRIMP в минуту по своим же тренировкам этого вида (бег — по всему бегу)
    medians = {sport: statistics.median(v) for sport, v in per_min.items() if len(v) >= 5}
    run_vals = [x for s in RUN_SPORTS for x in per_min.get(s, [])]
    run_median = statistics.median(run_vals) if run_vals else None
    estimated = 0
    for a in acts:
        if a.trimp is None and a.duration_s:
            rate = medians.get(a.sport) or (run_median if a.sport in RUN_SPORTS else None) or FALLBACK_TRIMP_PER_MIN
            a.trimp = a.duration_s / 60 * rate
            a.trimp_estimated = True
            estimated += 1
        session.add(a)
    session.commit()
    return {"activities": len(acts), "estimated": estimated}


def compute_load_daily(session: Session, until: date | None = None) -> int:
    """CTL/ATL/TSB/ACWR по дням от первой тренировки до `until` (по умолчанию — последний день с данными)."""
    rows = session.exec(select(Activity.local_date, Activity.trimp, Activity.sport, Activity.distance_m)).all()
    if not rows:
        return 0
    trimp_day: dict[date, float] = defaultdict(float)
    km_day: dict[date, float] = defaultdict(float)
    for d, t, sport, dist in rows:
        trimp_day[d] += t or 0
        if sport in RUN_SPORTS and dist:
            km_day[d] += dist / 1000

    start = min(trimp_day)
    end = until or max(max(trimp_day), date.today())

    ctl = atl = 0.0
    window: list[float] = []  # TRIMP за последние 28 дней
    km_window: list[float] = []
    out: list[LoadDaily] = []
    d = start
    while d <= end:
        load = trimp_day.get(d, 0.0)
        # форма на утро дня d — по состоянию на конец вчерашнего дня
        tsb = ctl - atl
        ctl += (load - ctl) / CTL_DAYS
        atl += (load - atl) / ATL_DAYS
        window = (window + [load])[-28:]
        km_window = (km_window + [km_day.get(d, 0.0)])[-7:]
        acute = sum(window[-7:])
        chronic_weekly = sum(window) / 4
        acwr = acute / chronic_weekly if len(window) == 28 and chronic_weekly > 0 else None
        out.append(
            LoadDaily(
                date=d,
                trimp=round(load, 1),
                ctl=round(ctl, 2),
                atl=round(atl, 2),
                tsb=round(tsb, 2),
                acwr=round(acwr, 3) if acwr is not None else None,
                run_km=round(km_day.get(d, 0.0), 2),
                run_km_7d=round(sum(km_window), 2),
            )
        )
        d += timedelta(days=1)

    # Считаем всё, а пишем только отличия: обычно это 0–2 строки (сегодня и день новой тренировки).
    # Раньше таблица стиралась и записывалась целиком — ~3600 удалений и вставок на каждый синк.
    existing = {r.date: r for r in session.exec(select(LoadDaily)).all()}
    for new in out:
        old = existing.pop(new.date, None)
        if old is None:
            session.add(new)
            continue
        for f in LOAD_FIELDS:
            if getattr(old, f) != getattr(new, f):
                setattr(old, f, getattr(new, f))
    for stale in existing.values():  # дни вне нового диапазона (например, удалили самую раннюю тренировку)
        session.delete(stale)
    session.commit()
    return len(out)


def recompute_all(session: Session) -> dict[str, int]:
    stats = compute_activity_trimp(session)
    stats["days"] = compute_load_daily(session)
    return stats


if __name__ == "__main__":
    # uv run python -m app.analytics.load — пересчитать нагрузку вручную (например, после смены пульса покоя/макс.)
    from app.db import get_engine
    from app.migrate import upgrade_db

    upgrade_db()
    with Session(get_engine()) as s:
        print(recompute_all(s))
