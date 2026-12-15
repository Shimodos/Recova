"""Сводка формы для разбора ИИ (docs/13-form-analysis.md).

Все числа считает этот модуль; модель получает готовые факты и только толкует их. У каждого факта
есть id — модель ссылается на факты по id, а страница показывает под выводом текст факта отсюда,
поэтому выдуманное число в обосновании появиться не может.
"""

from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.analytics import trends as T
from app.config import get_settings
from app.importers.export_parsers import RUN_SPORTS
from app.models import Activity, DailyHealth, GarminCalendarItem, LoadDaily, Plan

HISTORY_DAYS = 430  # год + запас на окна сравнения
SPIKE_RATIO = 1.10  # пробежка длиннее максимума за 30 дней на 10%+ (Frandsen et al., BJSM 2025)
SPIKE_MIN_KM = 5.0


def _n(v: float, digits: int = 1) -> str:
    return f"{v:.{digits}f}".replace(".", ",")


def _signed(v: float, digits: int = 1) -> str:
    return f"{v:+.{digits}f}".replace(".", ",").replace("-", "−")


def _pace(s: float) -> str:
    s = round(s)
    return f"{s // 60}:{s % 60:02d}"


def _hms(s: float) -> str:
    s = round(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _day(d: date) -> str:
    return d.strftime("%d.%m.%Y")


class _Facts:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.missing: list[str] = []

    def add(self, fid: str, group: str, text: str, value: float | None = None) -> None:
        self.items.append({"id": fid, "group": group, "text": text, "value": value})

    def miss(self, what: str) -> None:
        self.missing.append(what)


def _window(values: dict[date, float], end: date, days: int) -> list[float]:
    """Значения за days дней, заканчивая end включительно."""
    return [values[d] for k in range(days) if (d := end - timedelta(days=k)) in values]


def _vs_baseline(f: _Facts, values: dict[date, float], today: date, key: str, name: str, unit: str, digits: int) -> None:
    """Среднее за 7 дней против личной нормы (28 дней до этого окна) и против прошлых периодов."""
    week = _window(values, today, 7)
    base = _window(values, today - timedelta(days=7), 28)
    if len(week) < 4 or len(base) < 14:
        f.miss(f"{name}: мало ночей с данными за последние 5 недель")
        return
    m7, bm, sd = statistics.fmean(week), statistics.fmean(base), statistics.pstdev(base)
    f.add(f"{key}_7d", "recovery", f"{name}, среднее за 7 дней: {_n(m7, digits)} {unit} (ночей с данными: {len(week)})", round(m7, 1))
    f.add(f"{key}_norm", "recovery", f"{name}, личная норма за 28 дней до этого: {_n(bm, digits)} ± {_n(sd, digits)} {unit}", round(bm, 1))
    if sd:
        z = (m7 - bm) / sd
        f.add(f"{key}_vs_norm", "recovery", f"{name}: среднее за 7 дней отличается от нормы на {_signed(m7 - bm, digits)} {unit} ({_signed(z)} SD)", round(z, 2))
    for days, label in ((84, "12 недель назад"), (365, "год назад")):
        past = _window(values, today - timedelta(days=days), 7)
        if len(past) >= 4:
            pm = statistics.fmean(past)
            f.add(f"{key}_7d_{days}d_ago", "recovery", f"{name}, среднее за 7 дней {label}: {_n(pm, digits)} {unit}", round(pm, 1))


def _latest(rows: list[dict[str, Any]], field: str, not_after: date) -> tuple[date, float] | None:
    for r in reversed(rows):
        if r.get(field) and date.fromisoformat(r["week"]) <= not_after:
            return date.fromisoformat(r["week"]), r[field]
    return None


def build(session: Session, today: date | None = None) -> dict[str, Any]:
    """Сводка на день today: {"today", "race", "facts": [{id, group, text, value}], "missing": [...]}."""
    today = today or datetime.now(get_settings().tz).date()
    since = today - timedelta(days=HISTORY_DAYS)
    f = _Facts()

    # ---- объём бега
    load = {r.date: r for r in session.exec(select(LoadDaily).where(LoadDaily.date >= since, LoadDaily.date <= today))}
    km = {d: r.run_km for d, r in load.items()}

    def week_avg(end: date, days: int) -> float:
        return sum(_window(km, end, days)) / (days / 7)

    if load:
        now4, prev4, now12 = week_avg(today, 28), week_avg(today - timedelta(days=28), 28), week_avg(today, 84)
        f.add("km_week_4w", "volume", f"Бег, в среднем за неделю за последние 4 недели: {_n(now4)} км", round(now4, 1))
        f.add("km_week_prev_4w", "volume", f"Бег, в среднем за неделю за 4 недели до этого: {_n(prev4)} км", round(prev4, 1))
        f.add("km_week_12w", "volume", f"Бег, в среднем за неделю за последние 12 недель: {_n(now12)} км", round(now12, 1))
        if min(load) <= today - timedelta(days=392):
            year = week_avg(today - timedelta(days=365), 28)
            f.add("km_week_year_ago", "volume", f"Бег, в среднем за неделю в те же 4 недели год назад: {_n(year)} км", round(year, 1))
    else:
        f.miss("нагрузка и километраж: нет данных")

    runs = session.exec(
        select(Activity.local_date, Activity.distance_m)
        .where(col(Activity.sport).in_(RUN_SPORTS), Activity.local_date >= today - timedelta(days=120), Activity.local_date <= today)
        .order_by(col(Activity.local_date))
    ).all()
    runs = [(d, (m or 0) / 1000) for d, m in runs if m]
    last28 = [(d, k) for d, k in runs if d > today - timedelta(days=28)]
    last84 = [(d, k) for d, k in runs if d > today - timedelta(days=84)]
    if last84:
        f.add("runs_per_week_4w", "volume", f"Пробежек в неделю за последние 4 недели: {_n(len(last28) / 4)}", round(len(last28) / 4, 1))
        d84, k84 = max(last84, key=lambda r: r[1])
        f.add("longest_12w", "volume", f"Самая длинная пробежка за 12 недель: {_n(k84)} км ({_day(d84)})", round(k84, 1))
        if last28:
            d28, k28 = max(last28, key=lambda r: r[1])
            f.add("longest_4w", "volume", f"Самая длинная пробежка за 4 недели: {_n(k28)} км ({_day(d28)})", round(k28, 1))
        spikes = []
        for d, k in last28:
            prev = [pk for pd, pk in runs if d - timedelta(days=30) <= pd < d]
            if k >= SPIKE_MIN_KM and prev and k > max(prev) * SPIKE_RATIO:
                spikes.append((d, k, max(prev)))
        if spikes:
            d, k, p = spikes[-1]
            f.add(
                "long_run_spike", "volume",
                f"Скачки длины пробежки за 4 недели: {len(spikes)}. Последний — {_day(d)}: {_n(k)} км при максимуме {_n(p)} км за 30 дней до неё (+{round((k / p - 1) * 100)}%)",
                round((k / p - 1) * 100),
            )
        else:
            f.add("long_run_spike", "volume", "Скачков длины пробежки (на 10%+ длиннее максимума за 30 дней до неё) за 4 недели не было", 0)
    else:
        f.miss("пробежки: за 12 недель нет ни одной")

    # самая длинная пробежка за год и за всю историю: без них модель не знает, бегал ли человек
    # дистанцию забега раньше, и додумывает («так далеко впервые»)
    def longest(since_day: date | None) -> tuple[date, float] | None:
        q = select(Activity.local_date, Activity.distance_m).where(
            col(Activity.sport).in_(RUN_SPORTS), col(Activity.distance_m).is_not(None), Activity.local_date <= today)
        if since_day:
            q = q.where(Activity.local_date > since_day)
        row = session.exec(q.order_by(col(Activity.distance_m).desc(), col(Activity.local_date).desc())).first()
        return (row[0], row[1] / 1000) if row and row[1] else None

    if (year := longest(today - timedelta(days=365))):
        f.add("longest_year", "volume", f"Самая длинная пробежка за год: {_n(year[1])} км ({_day(year[0])})", round(year[1], 1))
    if (ever := longest(None)):
        f.add("longest_ever", "volume", f"Самая длинная пробежка за всю историю: {_n(ever[1])} км ({_day(ever[0])})", round(ever[1], 1))

    # ---- нагрузка
    last_day = max(load) if load else None
    if last_day:
        r = load[last_day]
        f.add("ctl", "load", f"CTL (хроническая нагрузка, 42 дня): {_n(r.ctl, 0)}", round(r.ctl, 1))
        for days, label in ((28, "4 недели назад"), (84, "12 недель назад")):
            past = load.get(last_day - timedelta(days=days))
            if past:
                f.add(f"ctl_{days}d_ago", "load", f"CTL {label}: {_n(past.ctl, 0)}", round(past.ctl, 1))
        f.add("atl", "load", f"ATL (острая нагрузка, 7 дней): {_n(r.atl, 0)}", round(r.atl, 1))
        f.add("tsb", "load", f"TSB (CTL − ATL на утро): {_signed(r.tsb, 0)}", round(r.tsb, 1))
        if r.acwr is not None:
            f.add("acwr", "load", f"Нагрузка за 7 дней к средней недельной за 28 дней (ACWR): {_n(r.acwr, 2)}", round(r.acwr, 2))

    # ---- восстановление
    health = session.exec(select(DailyHealth).where(DailyHealth.date >= since, DailyHealth.date <= today)).all()
    hrv = {h.date: float(h.hrv_night_avg) for h in health if h.hrv_night_avg}
    rhr = {h.date: float(h.resting_hr) for h in health if h.resting_hr}
    sleep = {h.date: h.sleep_s / 3600 for h in health if h.sleep_s}
    _vs_baseline(f, hrv, today, "hrv", "Ночной HRV", "мс", 0)
    _vs_baseline(f, rhr, today, "rhr", "Пульс покоя", "уд/мин", 1)
    s7, s28 = _window(sleep, today, 7), _window(sleep, today, 28)
    if len(s7) >= 4:
        f.add("sleep_7d", "recovery", f"Сон, в среднем за 7 ночей: {_n(statistics.fmean(s7))} ч; ночей короче 6 ч: {sum(1 for x in s7 if x < 6)}", round(statistics.fmean(s7), 1))
    if len(s28) >= 14:
        f.add("sleep_28d", "recovery", f"Сон, в среднем за 28 ночей: {_n(statistics.fmean(s28))} ч", round(statistics.fmean(s28), 1))
    if len(s7) < 4:
        f.miss("сон: мало ночей с данными за неделю")

    # ---- аэробная база
    ef = T.aerobic_efficiency(session, since)

    def ef_mean(lo: date, hi: date) -> tuple[float, int] | None:
        rows = [r for r in ef if lo <= date.fromisoformat(r["week"]) <= hi]
        return (statistics.fmean(r["pace_s_per_km"] for r in rows), len(rows)) if rows else None

    ef_now = ef_mean(today - timedelta(days=42), today)
    if ef_now:
        f.add("ef_pace_6w", "aerobic", f"Темп при пульсе 130–140 за последние 6 недель: {_pace(ef_now[0])}/км (недель с данными: {ef_now[1]})", round(ef_now[0]))
        for lo, hi, key, label in ((126, 84, "ef_pace_12w_ago", "12–18 недель назад"), (386, 344, "ef_pace_year_ago", "в те же недели год назад")):
            past = ef_mean(today - timedelta(days=lo), today - timedelta(days=hi))
            if past:
                f.add(key, "aerobic", f"Темп при пульсе 130–140 {label}: {_pace(past[0])}/км (недель с данными: {past[1]})", round(past[0]))
    else:
        f.miss("темп при пульсе 130–140: за 6 недель нет подходящих кругов")

    drift = T.decoupling(session, since)
    recent = [r for r in drift if date.fromisoformat(r["date"]) > today - timedelta(days=56)]
    before = [r for r in drift if today - timedelta(days=112) < date.fromisoformat(r["date"]) <= today - timedelta(days=56)]
    if recent:
        med = statistics.median(r["decoupling_pct"] for r in recent)
        f.add("drift_8w", "aerobic", f"Дрейф пульса на пробежках от часа, медиана за 8 недель: {_n(med)}% (пробежек: {len(recent)})", round(med, 1))
        last = recent[-1]
        f.add("drift_last", "aerobic", f"Последняя пробежка от часа ({_day(date.fromisoformat(last['date']))}, {_n(last['km'])} км): дрейф {_n(last['decoupling_pct'])}%", last["decoupling_pct"])
    else:
        f.miss("дрейф пульса: за 8 недель нет пробежек от часа")
    if before:
        med = statistics.median(r["decoupling_pct"] for r in before)
        f.add("drift_prev_8w", "aerobic", f"Дрейф пульса, медиана за 8 недель до этого: {_n(med)}% (пробежек: {len(before)})", round(med, 1))

    # ---- оценки Garmin
    vm = T.vo2_and_marathon(session, since)
    for field, key, name, fmt in (("vo2max", "vo2max", "VO2max по Garmin", lambda v: _n(v, 0)), ("marathon_s", "marathon_pred", "Прогноз Garmin на марафон", _hms)):
        cur = _latest(vm, field, today)
        if not cur:
            f.miss(f"{name}: нет данных")
            continue
        f.add(key, "garmin", f"{name}: {fmt(cur[1])} (неделя с {_day(cur[0])})", cur[1])
        for days, label in ((84, "12 недель назад"), (365, "год назад")):
            past = _latest(vm, field, today - timedelta(days=days))
            if past and past[0] >= today - timedelta(days=days + 42):
                f.add(f"{key}_{days}d_ago", "garmin", f"{name} {label}: {fmt(past[1])}", past[1])

    # ---- забег
    plan = session.exec(select(Plan).where(col(Plan.active).is_(True))).first()
    race = None
    if plan and plan.race_date >= today:
        weeks = (plan.race_date - today).days / 7
        race = {"date": plan.race_date.isoformat(), "weeks_left": round(weeks, 1), "goal_time": _hms(plan.goal_time_s) if plan.goal_time_s else None}
        goal = f", цель {race['goal_time']}" if race["goal_time"] else ""
        f.add("race", "race", f"Забег по плану: {_day(plan.race_date)}, осталось недель: {_n(weeks)}{goal}", round(weeks, 1))
    else:
        # своего плана нет — ближайший забег из календаря Garmin (его ведёт, например, план Garmin Coach)
        ev = session.exec(
            select(GarminCalendarItem)
            .where(GarminCalendarItem.item_type == "event", col(GarminCalendarItem.is_race).is_(True), GarminCalendarItem.date >= today)
            .order_by(GarminCalendarItem.date)
        ).first()
        if ev:
            days = (ev.date - today).days
            km = (ev.details or {}).get("distance_km")
            race = {"date": ev.date.isoformat(), "weeks_left": round(days / 7, 1), "days_left": days, "goal_time": None,
                    "distance_km": km, "source": "garmin"}
            dist = f", дистанция {_n(km)} км" if km else ""
            f.add("race", "race", f"Ближайший забег из календаря Garmin: {_day(ev.date)}{dist}, осталось дней: {days}", days)

    # чужой план в календаре Garmin (Garmin Coach): нагрузку сейчас задаёт он, а не это приложение
    coach = session.exec(
        select(GarminCalendarItem.date)
        .where(GarminCalendarItem.item_type == "workout", col(GarminCalendarItem.plan_id).is_not(None),
               col(GarminCalendarItem.ours).is_(False), GarminCalendarItem.date >= today)
        .order_by(GarminCalendarItem.date)
    ).all()
    if coach:
        f.add("garmin_plan", "race", f"Идёт план Garmin Coach: осталось тренировок: {len(coach)}, последняя — {_day(coach[-1])}", len(coach))

    return {"today": today.isoformat(), "race": race, "facts": f.items, "missing": f.missing}
