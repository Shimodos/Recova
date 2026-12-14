"""План в базе: настройки, текущая форма, генерация и сохранение, план/факт, перенос тренировок."""

import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.config import get_settings
from app.garmin.calendar import busy_until, foreign_items, item_view
from app.importers.export_parsers import RUN_SPORTS
from app.models import Activity, Adjustment, AthleteSettings, Metrics, Plan, PlannedWorkout, utcnow
from app.planner import coaches
from app.planner import generator as g
from app.planner.rules import DayItem, easy_share, validate_move

RUN_TYPES = {"easy", "long", "tempo", "intervals", "marathon_pace", "recovery", "race"}
MATCH_TOLERANCE = 0.20  # спека: дистанция ±20%

DEFAULT_PREFS: dict[str, Any] = {
    "race_name": "",
    "strength_days": [],
    "cross_days": [],
    "long_run_max_share": 0.50,  # как у Хигдона (Novice 1): в пиковую неделю длинная — половина объёма
    "adjust_mode": "suggest",  # suggest | auto (этап M6)
    "trimp_sex": "male",
    "watch_push": "manual",  # manual — по кнопке; auto — после каждого синка (этап M5)
    "race_mode": "manual",  # manual — дату и цель задаёт атлет; auto — подбирает тренер по форме
    "plan_start": "",  # ISO-дата: план не раньше (например, после текущего плана Garmin); "" — ближайший понедельник
    "coach": coaches.DEFAULT_COACH,  # тренер по умолчанию для мастера (этап M8)
}
DEFAULT_RUN_DAYS = [1, 3, 5, 6]
DEFAULT_LONG_DAY = 6


class PlanError(ValueError):
    pass


def today() -> date:
    return datetime.now(get_settings().tz).date()


# ---------------------------------------------------------------- настройки


def get_athlete(session: Session) -> AthleteSettings:
    s = session.get(AthleteSettings, 1)
    if s is None:
        s = AthleteSettings(id=1)
        session.add(s)
        session.commit()
        session.refresh(s)
    return s


def settings_view(session: Session) -> dict[str, Any]:
    s = get_athlete(session)
    prefs = {**DEFAULT_PREFS, **(s.preferences or {})}
    prefs.pop("telegram", None)  # служебное состояние бота (чат, код привязки) — не часть настроек
    hist_days, hist_long = history_run_days(session) if s.training_days is None or s.long_run_day is None else (None, None)
    return {
        "race_date": s.race_date.isoformat() if s.race_date else None,
        "race_goal_time_s": s.race_goal_time_s,
        "run_days": s.training_days if s.training_days is not None else hist_days,
        "long_run_day": s.long_run_day if s.long_run_day is not None else hist_long,
        "run_days_auto": s.training_days is None,  # не заданы — по истории тренировок
        "max_hr": s.max_hr,
        "rest_hr": s.rest_hr,
        "lthr": s.lthr,
        "hr_zones": s.hr_zones,
        **prefs,
    }


def update_settings(session: Session, data: dict[str, Any]) -> dict[str, Any]:
    s = get_athlete(session)
    if "race_date" in data:
        s.race_date = date.fromisoformat(data["race_date"]) if data["race_date"] else None
    if "race_goal_time_s" in data:
        s.race_goal_time_s = data["race_goal_time_s"] or None
    if "run_days" in data:
        days = sorted({int(d) for d in data["run_days"]})
        if not days or any(not 0 <= d <= 6 for d in days):
            raise PlanError("Дни бега — числа 0–6 (пн–вс), хотя бы один")
        s.training_days = days
    if "long_run_day" in data:
        if not 0 <= int(data["long_run_day"]) <= 6:
            raise PlanError("День длинной — 0–6")
        s.long_run_day = int(data["long_run_day"])
    for key in ("max_hr", "rest_hr", "lthr"):
        if key in data and data[key]:
            setattr(s, key, int(data[key]))
    prefs = {**DEFAULT_PREFS, **(s.preferences or {})}
    for key in DEFAULT_PREFS:
        if key in data:
            prefs[key] = data[key]
    share = float(prefs["long_run_max_share"])
    if not 0.2 <= share <= 0.6:
        raise PlanError("Доля длинной — от 0,20 до 0,60")
    if prefs["adjust_mode"] not in ("suggest", "auto"):
        raise PlanError("Режим корректировок: suggest или auto")
    if prefs["trimp_sex"] not in ("male", "female"):
        raise PlanError("Коэффициенты TRIMP: male или female")
    if prefs["watch_push"] not in ("manual", "auto"):
        raise PlanError("Отправка на часы: manual или auto")
    if prefs["race_mode"] not in ("manual", "auto"):
        raise PlanError("Дата и цель марафона: manual или auto")
    if prefs["coach"] not in coaches.COACHES:
        raise PlanError("Тренер: " + ", ".join(coaches.COACHES))
    if prefs["plan_start"]:
        try:
            date.fromisoformat(prefs["plan_start"])
        except (TypeError, ValueError) as e:
            raise PlanError("Начало плана — дата ГГГГ-ММ-ДД") from e
    s.preferences = prefs
    session.add(s)
    session.commit()
    return settings_view(session)


# ---------------------------------------------------------------- текущая форма


def _zone(floors: list[int] | None, lo_idx: int, default: tuple[int, int]) -> tuple[int, int]:
    if not floors or len(floors) < lo_idx + 2:
        return default
    return floors[lo_idx], floors[lo_idx + 1] - 1


def current_form(session: Session, on: date | None = None) -> dict[str, Any]:
    """Форма за последние 8 недель — вход генератора (спека 9.1)."""
    on = on or today()
    runs = session.exec(
        select(Activity).where(col(Activity.sport).in_(RUN_SPORTS), Activity.local_date < on, Activity.local_date >= on - timedelta(days=56))
    ).all()
    last4 = [a for a in runs if a.local_date >= on - timedelta(days=28)]
    weekly = sum((a.distance_m or 0) for a in last4) / 1000 / 4
    weekly8 = sum((a.distance_m or 0) for a in runs) / 1000 / 8
    longest = max(((a.distance_m or 0) / 1000 for a in runs), default=0.0)

    s = get_athlete(session)
    floors = ((s.hr_zones or {}).get("RUNNING") or {}).get("floors")
    easy_hr = _zone(floors, 1, (134, 148))
    easy_paces = [a.avg_pace_s_per_km for a in runs if a.avg_pace_s_per_km and a.avg_hr and a.avg_hr <= easy_hr[1] and a.sport == "running"]
    all_paces = [a.avg_pace_s_per_km for a in runs if a.avg_pace_s_per_km and a.sport == "running"]
    easy_pace = statistics.median(easy_paces) if easy_paces else statistics.median(all_paces) if all_paces else 420.0

    m = session.exec(select(Metrics).where(col(Metrics.race_pred_m_s).is_not(None)).order_by(col(Metrics.date).desc())).first()
    vo2 = session.exec(select(Metrics).where(col(Metrics.vo2max_running).is_not(None)).order_by(col(Metrics.date).desc())).first()
    return {
        "on": on.isoformat(),
        "weekly_km_4w": round(weekly, 1),
        "weekly_km_8w": round(weekly8, 1),
        "longest_run_km_8w": round(longest, 1),
        "runs_per_week_4w": round(len(last4) / 4, 1),
        "avg_pace_s": round(statistics.median(all_paces)) if all_paces else None,
        "vo2max": vo2.vo2max_running if vo2 else None,
        "pred_10k_s": m.race_pred_10k_s if m else None,
        "easy_pace_s": round(easy_pace),
        "easy_hr": list(easy_hr),
        "threshold_hr": list(_zone(floors, 2, (149, 157))),
        "interval_hr": list(_zone(floors, 3, (158, 166))),
        "pred_5k_s": m.race_pred_5k_s if m else None,
        "pred_hm_s": m.race_pred_hm_s if m else None,
        "pred_m_s": m.race_pred_m_s if m else None,
    }


MIN_RUN_DAYS = {"m": 4, "hm": 3, "10k": 3, "5k": 3}  # Хигдон: марафон Novice 1 — 4 дня, полумарафон и 10 км — 3–4


def history_run_days(session: Session, min_days: int = 3, on: date | None = None) -> tuple[list[int], int]:
    """Дни бега и день длинной по последним 8 неделям: самые частые дни недели (столько, сколько пробежек
    в неделю, но не меньше min_days и не больше 5); недостающие — подальше от выбранных. Длинная — в выходной,
    если он среди дней бега (больше времени), иначе там, где чаще всего была самая длинная пробежка недели."""
    on = on or today()
    runs = session.exec(
        select(Activity).where(col(Activity.sport).in_(RUN_SPORTS), Activity.local_date < on, Activity.local_date >= on - timedelta(days=56))
    ).all()
    if not runs:
        return DEFAULT_RUN_DAYS, DEFAULT_LONG_DAY
    freq = Counter(a.local_date.weekday() for a in runs)
    n = min(5, max(min_days, round(len(runs) / 8)))
    days = [d for d, _ in sorted(freq.items(), key=lambda x: (-x[1], x[0]))][:n]

    def gap(d: int) -> int:
        return min(min((d - t) % 7, (t - d) % 7) for t in days)

    while len(days) < n:
        days.append(max((d for d in range(7) if d not in days), key=lambda d: (gap(d), freq.get(d, 0), d)))
    days.sort()
    weekend = [d for d in days if d >= 5]
    if weekend:
        return days, max(weekend, key=lambda d: (freq.get(d, 0), d))
    longest_by_week: dict[date, Activity] = {}
    for a in runs:
        wk = a.local_date - timedelta(days=a.local_date.weekday())
        if wk not in longest_by_week or (a.distance_m or 0) > (longest_by_week[wk].distance_m or 0):
            longest_by_week[wk] = a
    long_freq = Counter(a.local_date.weekday() for a in longest_by_week.values() if a.local_date.weekday() in days)
    return days, long_freq.most_common(1)[0][0] if long_freq else days[-1]


def plan_start(session: Session, st: dict[str, Any], not_before: date | None = None) -> date:
    """Понедельник первой недели: ближайший (сегодня, если пн), не раньше выбранной даты (из мастера, иначе
    настройки plan_start) и всегда после чужого в календаре Garmin — последней тренировки плана Garmin Coach
    или забега плюс неделя восстановления (без наложений)."""
    t = today()
    start = _monday_on_or_after(t)
    wanted = not_before or (date.fromisoformat(st["plan_start"]) if st["plan_start"] else None)
    if wanted:
        start = max(start, _monday_on_or_after(wanted))
    busy, _ = busy_until(session, t)
    if busy:
        start = max(start, _monday_on_or_after(busy + timedelta(days=1)))
    return start


def start_note(session: Session) -> str | None:
    """Почему план начинается не раньше определённого дня: чужое в календаре Garmin."""
    busy, why = busy_until(session, today())
    return f"не раньше {_monday_on_or_after(busy + timedelta(days=1)):%d.%m} — {why}." if busy else None


def auto_target(session: Session) -> g.Target:
    st = settings_view(session)
    f = current_form(session)
    return g.suggest_target(plan_start(session, st), f["weekly_km_4w"], float(st["long_run_max_share"]), f["pred_m_s"], st["coach"])


def target_note(session: Session) -> str | None:
    """Почему тренер выбрал такие дату и цель (только в режиме auto)."""
    return auto_target(session).reason if settings_view(session)["race_mode"] == "auto" else None


@dataclass
class PlanSpec:
    """Выбор в мастере «Новый план»: дистанция, цель и (необязательно) дата забега."""

    distance: str = "m"
    goal_time_s: int | None = None  # None — «добежать»
    race_date: date | None = None  # None — самая ранняя безопасная дата
    start: date | None = None  # начать не раньше; None — из настройки plan_start
    race_name: str = ""
    coach: str | None = None  # None — тренер из настроек


def parse_spec(body: dict[str, Any]) -> PlanSpec:
    distance = body.get("distance") or "m"
    if distance not in g.DISTANCES:
        raise PlanError("Дистанция: 5k, 10k, hm или m")
    coach = body.get("coach") or None
    if coach is not None and coach not in coaches.COACHES:
        raise PlanError("Тренер: " + ", ".join(coaches.COACHES))
    goal = body.get("goal_time_s") or None
    if goal is not None and not 600 <= int(goal) <= 8 * 3600:
        raise PlanError("Целевое время — от 10 минут до 8 часов")
    try:
        race = date.fromisoformat(body["race_date"]) if body.get("race_date") else None
        start = date.fromisoformat(body["start"]) if body.get("start") else None
    except ValueError as e:
        raise PlanError("Даты — в формате ГГГГ-ММ-ДД") from e
    if race and race <= today():
        raise PlanError("Дата забега — в будущем")
    return PlanSpec(distance=distance, goal_time_s=int(goal) if goal else None, race_date=race, start=start,
                    race_name=str(body.get("race_name") or ""), coach=coach)


def _monday_on_or_after(d: date) -> date:
    return d + timedelta(days=(7 - d.weekday()) % 7)


def inputs_from_spec(session: Session, spec: PlanSpec) -> tuple[g.PlanInputs, str | None]:
    """Вход генератора из выбора в мастере; второе — объяснение даты, если её выбрал тренер."""
    st = settings_view(session)
    f = current_form(session)
    d = g.DISTANCES[spec.distance]
    share = float(st["long_run_max_share"])
    start = plan_start(session, st, spec.start)
    coach = spec.coach or st["coach"]
    if spec.race_date:
        race, note = spec.race_date, None
        peak = g.target_peak(d, spec.goal_time_s, f["weekly_km_4w"], share)
    else:
        t = g.target_for(start, f["weekly_km_4w"], share, spec.distance, spec.goal_time_s, coach)
        race, note, peak = t.race_date, t.reason, t.peak_km
    s = get_athlete(session)
    if s.training_days is None:  # дни не заданы в настройках — по истории, но не меньше нужного для дистанции
        run_days, long_day = history_run_days(session, MIN_RUN_DAYS[spec.distance])
        long_day = s.long_run_day if s.long_run_day is not None else long_day
    else:
        run_days, long_day = st["run_days"], st["long_run_day"]
    return _inputs(st, f, start, race, spec.goal_time_s, peak, run_days, long_day, spec.distance, coach), note


def _inputs(st: dict[str, Any], f: dict[str, Any], start: date, race: date, goal: int | None, peak: float | None,
            run_days: list[int], long_day: int, distance: str, coach: str) -> g.PlanInputs:
    return g.PlanInputs(
        start=start,
        race_date=race,
        goal_time_s=goal,
        peak_km=peak,
        distance=distance,
        coach=coach,
        pred_10k_s=f["pred_10k_s"],
        weekly_km_now=f["weekly_km_4w"],
        longest_run_km=f["longest_run_km_8w"],
        run_days=run_days,
        long_run_day=long_day,
        strength_days=st["strength_days"],
        cross_days=st["cross_days"],
        long_run_max_share=float(st["long_run_max_share"]),
        easy_pace_s=f["easy_pace_s"],
        easy_hr=tuple(f["easy_hr"]),
        threshold_hr=tuple(f["threshold_hr"]),
        interval_hr=tuple(f["interval_hr"]),
        pred_5k_s=f["pred_5k_s"],
        pred_hm_s=f["pred_hm_s"],
        pred_m_s=f["pred_m_s"],
    )


GOAL_CHOICES = (  # (ключ, подпись, множитель к прогнозу, округление вверх)
    ("comfort", "Спокойно", 1.05, True),
    ("forecast", "По прогнозу часов", 1.0, True),
    ("push", "С запасом роста", 0.97, False),
)


def goal_options(session: Session, distance: str, race_date: date | None = None, start: date | None = None, custom_goal_s: int | None = None,
                 coach: str | None = None) -> dict[str, Any]:
    """Шаг 2 мастера: прогноз часов на дистанцию и варианты цели — для каждого дата, срок, пик объёма и предупреждения."""
    if distance not in g.DISTANCES:
        raise PlanError("Дистанция: 5k, 10k, hm или m")
    if coach is not None and coach not in coaches.COACHES:
        raise PlanError("Тренер: " + ", ".join(coaches.COACHES))
    d = g.DISTANCES[distance]
    f = current_form(session)
    pred = {"m": f["pred_m_s"], "hm": f["pred_hm_s"], "10k": f["pred_10k_s"], "5k": f["pred_5k_s"]}[distance]
    km = d.meters / 1000
    choices: list[tuple[str, str, int | None]] = []
    if pred:
        choices += [(key, label, g.round_goal(pred * k, d, up)) for key, label, k, up in GOAL_CHOICES]
    if custom_goal_s:
        choices.append(("custom", "Своё время", custom_goal_s))
    choices.append(("finish", "Просто добежать", None))
    options = []
    for key, label, goal in choices:
        spec = PlanSpec(distance=distance, goal_time_s=goal, race_date=race_date, start=start, coach=coach)
        i, note = inputs_from_spec(session, spec)
        try:
            gp = g.generate(i)
            warnings, peak, reached, ok = gp.warnings, gp.peak_km, gp.reached_km, True
        except ValueError as e:
            warnings, peak, reached, ok = [str(e)], i.peak_km, None, False
        options.append({
            "key": key, "label": label, "goal_time_s": goal, "pace_s_per_km": round(goal / km) if goal else None,
            "start": i.start.isoformat(), "race_date": i.race_date.isoformat(), "weeks": g.weeks_between(i.start, i.race_date),
            "peak_km": peak, "reached_km": reached, "warnings": warnings, "ok": ok, "note": note,
        })
    i, _ = inputs_from_spec(session, PlanSpec(distance=distance, race_date=race_date, start=start, coach=coach))
    return {
        "distance": distance,
        "distance_name": d.name,
        "distance_km": km,
        "prediction_s": pred,
        "prediction_pace_s_per_km": round(pred / km) if pred else None,
        "form": f,
        "run_days": i.run_days,
        "long_run_day": i.long_run_day,
        "start": i.start.isoformat(),
        "start_note": start_note(session),
        "options": options,
    }


def _coach_brief(key: str | None) -> dict[str, str]:
    c = coaches.get(key)
    return {"key": c.key, "name": c.name, "tagline": c.tagline}


def _sample_week(gp: g.GeneratedPlan) -> g.Week | None:
    """Пример недели для карточки тренера: обычная неделя развития (там видна работа), иначе спецподготовки или базы."""
    for phase in ("build", "specific", "base"):
        w = next((w for w in gp.weeks if w.phase == phase and not w.deload), None)
        if w:
            return w
    return gp.weeks[0] if gp.weeks else None


def coach_options(session: Session, spec: PlanSpec) -> dict[str, Any]:
    """Шаг мастера «Тренер»: для выбранной цели каждый тренер строит план на данных атлета —
    в карточке метод, как идут тренировки, отчёт, корректировки, итог плана и пример недели."""
    cards = []
    for key, c in coaches.COACHES.items():
        i, note = inputs_from_spec(session, PlanSpec(**{**spec.__dict__, "coach": key}))
        card: dict[str, Any] = c.card()
        try:
            gp = g.generate(i)
        except ValueError as e:
            cards.append({**card, "ok": False, "warnings": [str(e)], "plan": None, "sample_week": None})
            continue
        n = len(gp.weeks)
        count = Counter(x.type for w in gp.weeks for x in w.workouts)
        week = _sample_week(gp)
        cards.append({
            **card,
            "ok": True,
            "warnings": gp.warnings,
            "plan": {
                "start": i.start.isoformat(), "race_date": i.race_date.isoformat(), "weeks": n, "note": note,
                "peak_km": gp.peak_km, "reached_km": gp.reached_km,
                "long_max_km": max((w.long_km for w in gp.weeks), default=0),
                "hard_total": sum(1 for w in gp.weeks for x in w.workouts if x.hard and x.type != "race"),
                "strength_per_week": round(count["strength"] / n, 1), "cross_per_week": round(count["cross"] / n, 1),
                "easy_share": round(easy_share(gp.weeks), 2),
            },
            "sample_week": {
                "n": week.n, "phase": week.phase, "km": week.run_km,
                "workouts": [{"weekday": x.date.weekday(), "type": x.type, "title": x.title, "km": x.distance_km, "hard": x.hard,
                              "description": x.description} for x in week.workouts],
            } if week else None,
        })
    return {"distance": spec.distance, "goal_time_s": spec.goal_time_s, "current": settings_view(session)["coach"], "coaches": cards}


def plan_inputs(session: Session, start: date | None = None) -> g.PlanInputs:
    st = settings_view(session)
    target = auto_target(session) if st["race_mode"] == "auto" else None
    if target is None and not st["race_date"]:
        raise PlanError("Задайте дату забега в настройках или поручите выбор тренеру")
    f = current_form(session)
    start = start or plan_start(session, st)
    return g.PlanInputs(
        start=start,
        race_date=target.race_date if target else date.fromisoformat(st["race_date"]),
        goal_time_s=target.goal_time_s if target else st["race_goal_time_s"],
        peak_km=target.peak_km if target else None,
        coach=st["coach"],
        pred_10k_s=f["pred_10k_s"],
        weekly_km_now=f["weekly_km_4w"],
        longest_run_km=f["longest_run_km_8w"],
        run_days=st["run_days"],
        long_run_day=st["long_run_day"],
        strength_days=st["strength_days"],
        cross_days=st["cross_days"],
        long_run_max_share=float(st["long_run_max_share"]),
        easy_pace_s=f["easy_pace_s"],
        easy_hr=tuple(f["easy_hr"]),
        threshold_hr=tuple(f["threshold_hr"]),
        interval_hr=tuple(f["interval_hr"]),
        pred_5k_s=f["pred_5k_s"],
        pred_hm_s=f["pred_hm_s"],
        pred_m_s=f["pred_m_s"],
    )


# ---------------------------------------------------------------- генерация и сохранение


def resolve(session: Session, spec: PlanSpec | None) -> tuple[g.PlanInputs, str | None]:
    """Вход генератора: из мастера (spec) или, без него, из настроек забега."""
    return inputs_from_spec(session, spec) if spec else (plan_inputs(session), target_note(session))


def generate_plan(session: Session, spec: PlanSpec | None = None) -> tuple[g.PlanInputs, g.GeneratedPlan]:
    i, _ = resolve(session, spec)
    try:
        return i, g.generate(i)
    except ValueError as e:
        raise PlanError(str(e)) from e


def save_plan(session: Session, spec: PlanSpec | None = None) -> Plan:
    i, gp = generate_plan(session, spec)
    _, note = resolve(session, spec)
    st = settings_view(session)
    for old in session.exec(select(Plan).where(Plan.active == True)).all():  # noqa: E712
        old.active = False
        session.add(old)
    name = (spec.race_name if spec else st["race_name"]) or f"{i.dist.name} {i.race_date.isoformat()}"
    plan = Plan(
        name=name,
        race_date=i.race_date,
        goal_time_s=i.goal_time_s,
        inputs={
            "form": current_form(session), "settings": st, "paces": gp.paces, "peak_km": gp.peak_km, "reached_km": gp.reached_km,
            "auto_target": note, "distance": i.distance, "coach": i.coach,
            "run_days": i.run_days, "long_run_day": i.long_run_day,
        },
        weeks=[{"n": w.n, "start": w.start.isoformat(), "phase": w.phase, "deload": w.deload, "target_km": w.target_km, "long_km": w.long_km} for w in gp.weeks],
        warnings=gp.warnings,
    )
    session.add(plan)
    session.flush()
    for w in gp.weeks:
        for x in w.workouts:
            session.add(
                PlannedWorkout(
                    plan_id=plan.id, date=x.date, week=w.n, phase=w.phase, type=x.type, title=x.title, description=x.description,
                    structure=x.structure, target_distance_m=round(x.distance_km * 1000) if x.distance_km else None,
                    target_duration_s=round(x.total_min * 60) if x.total_min else None, hard=x.hard,
                )
            )
    session.commit()
    session.refresh(plan)
    match_plan(session)
    return plan


FINAL_STATUSES = ("done", "changed", "skipped")


def change_coach(session: Session, coach_key: str) -> tuple[Plan, list[int]]:
    """Сменить тренера активного плана в любой момент (решение M8): прошлое и выполненное не трогаем,
    будущее — с сегодняшней невыполненной тренировки — пересобираем новым тренером от текущей формы.

    Делается новым планом (старый — неактивный): отправка на часы сама снимает с часов тренировки
    неактивного плана и заливает новые. Возвращает план и id старых тренировок, которые стояли на часах."""
    from dataclasses import replace

    if coach_key not in coaches.COACHES:
        raise PlanError("Тренер: " + ", ".join(coaches.COACHES))
    old = active_plan(session)
    if old is None:
        raise PlanError("Активного плана нет — выберите тренера в мастере нового плана")
    inp = dict(old.inputs or {})
    inp.pop("auto_target", None)  # объяснение даты от прежнего тренера (его рост и разгрузки) к новому не относится
    was = coaches.get(inp.get("coach"))
    if was.key == coach_key:
        raise PlanError(f"План и так ведёт тренер «{was.name}»")
    t = today()
    first_monday = date.fromisoformat(old.weeks[0]["start"]) if old.weeks else _monday_on_or_after(t)
    this_monday = t - timedelta(days=t.weekday())
    start = max(first_monday, this_monday)  # план ещё не начался — пересобираем его целиком
    spec = PlanSpec(distance=inp.get("distance", "m"), goal_time_s=old.goal_time_s, race_date=old.race_date, coach=coach_key)
    i, _ = inputs_from_spec(session, spec)
    i = replace(i, start=start, run_days=inp.get("run_days") or i.run_days, long_run_day=inp.get("long_run_day", i.long_run_day))
    try:
        gp = g.generate(i)
    except ValueError as e:
        raise PlanError(f"Новый тренер не может собрать план до забега: {e}") from e

    olds = session.exec(select(PlannedWorkout).where(PlannedWorkout.plan_id == old.id)).all()
    keep = [w for w in olds if w.date < t or (w.date == t and w.status in FINAL_STATUSES)]
    kept_days = {w.date for w in keep if w.date == t}  # сегодня уже выполнено — новое на сегодня не ставим
    on_watch = [w.id for w in olds if w.garmin_workout_id and w not in keep]
    offset = (start - first_monday).days // 7  # номер недели нового плана = номер в старом
    old_weeks = [m for m in (old.weeks or []) if date.fromisoformat(m["start"]) < start]

    old.active = False
    session.add(old)
    c = coaches.get(coach_key)
    plan = Plan(
        name=old.name, race_date=old.race_date, goal_time_s=old.goal_time_s,
        inputs={**inp, "coach": coach_key, "form": current_form(session), "paces": gp.paces, "peak_km": gp.peak_km, "reached_km": gp.reached_km,
                "coach_changed": {"from": was.key, "to": coach_key, "on": t.isoformat(), "previous_plan_id": old.id}},
        weeks=old_weeks + [{"n": w.n + offset, "start": w.start.isoformat(), "phase": w.phase, "deload": w.deload, "target_km": w.target_km,
                            "long_km": w.long_km} for w in gp.weeks],
        warnings=gp.warnings,
    )
    session.add(plan)
    session.flush()
    for w in keep:  # история: та же тренировка и факт, но без связки с часами (её снимет отправка у старого плана)
        session.add(PlannedWorkout(
            plan_id=plan.id, date=w.date, week=w.week, phase=w.phase, type=w.type, title=w.title, description=w.description,
            structure=w.structure, target_distance_m=w.target_distance_m, target_duration_s=w.target_duration_s, hard=w.hard,
            status=w.status if w.status in FINAL_STATUSES else "planned", matched_activity_id=w.matched_activity_id,
        ))
    for wk in gp.weeks:
        for x in wk.workouts:
            if x.date < t or x.date in kept_days:
                continue
            session.add(PlannedWorkout(
                plan_id=plan.id, date=x.date, week=wk.n + offset, phase=wk.phase, type=x.type, title=x.title, description=x.description,
                structure=x.structure, target_distance_m=round(x.distance_km * 1000) if x.distance_km else None,
                target_duration_s=round(x.total_min * 60) if x.total_min else None, hard=x.hard,
            ))
    session.add(Adjustment(date=t, reason=f"Смена тренера: «{was.name}» → «{c.name}». Прошлое без изменений, будущие тренировки пересобраны от текущей формы.",
                           changes=[{"rule": "coach_change", "from": was.name, "to": c.name, "date": t.isoformat()}],
                           source="manual", status="applied", decided_at=utcnow()))
    session.commit()
    session.refresh(plan)
    match_plan(session)
    return plan, on_watch


def active_plan(session: Session) -> Plan | None:
    return session.exec(select(Plan).where(Plan.active == True).order_by(col(Plan.created_at).desc())).first()  # noqa: E712


# ---------------------------------------------------------------- план / факт


def _kind(sport: str) -> str:
    if sport in RUN_SPORTS:
        return "run"
    if sport in ("cycling", "indoor_cycling", "virtual_ride"):
        return "cross"
    if sport in ("strength_training", "indoor_cardio"):
        return "strength"
    return "other"


def match_plan(session: Session) -> dict[str, int]:
    """Сопоставить прошедшие тренировки плана с фактом: done / changed / skipped (спека 9.2, п.1)."""
    plan = active_plan(session)
    if plan is None:
        return {}
    t = today()
    workouts = session.exec(select(PlannedWorkout).where(PlannedWorkout.plan_id == plan.id, PlannedWorkout.date <= t)).all()
    if not workouts:
        return {}
    acts = session.exec(select(Activity).where(Activity.local_date >= min(w.date for w in workouts), Activity.local_date <= t)).all()
    by_day: dict[date, list[Activity]] = defaultdict(list)
    for a in acts:
        by_day[a.local_date].append(a)
    counts: dict[str, int] = defaultdict(int)
    for w in workouts:
        if w.type == "rest":
            continue
        want = "run" if w.type in RUN_TYPES else w.type
        same = [a for a in by_day.get(w.date, []) if _kind(a.sport) == want]
        status, matched = w.status, None
        if same:
            if want == "run" and w.target_distance_m:
                best = min(same, key=lambda a: abs((a.distance_m or 0) - w.target_distance_m))
                ok = abs((best.distance_m or 0) - w.target_distance_m) <= MATCH_TOLERANCE * w.target_distance_m
                status, matched = ("done" if ok else "changed"), best.id
            else:
                status, matched = "done", same[0].id
        elif w.date < t:
            status = "skipped"
        w.status, w.matched_activity_id = status, matched
        session.add(w)
        counts[status] += 1
    session.commit()
    return dict(counts)


def _workout_view(w: PlannedWorkout, acts: dict[int, Activity]) -> dict[str, Any]:
    a = acts.get(w.matched_activity_id) if w.matched_activity_id else None
    return {
        "id": w.id,
        "date": w.date.isoformat(),
        "type": w.type,
        "title": w.title,
        "description": w.description,
        "km": round(w.target_distance_m / 1000, 1) if w.target_distance_m else None,
        "hard": w.hard,
        "status": w.status,
        "on_watch": w.garmin_workout_id is not None and w.garmin_pushed_version == w.version,
        "structure": w.structure,
        "actual": {"id": a.id, "km": round((a.distance_m or 0) / 1000, 1), "pace_s_per_km": a.avg_pace_s_per_km, "avg_hr": a.avg_hr} if a else None,
    }


def plan_view(session: Session) -> dict[str, Any] | None:
    plan = active_plan(session)
    if plan is None:
        return None
    workouts = session.exec(select(PlannedWorkout).where(PlannedWorkout.plan_id == plan.id).order_by(PlannedWorkout.date)).all()
    first = min((w.date for w in workouts), default=plan.race_date)
    acts = session.exec(select(Activity).where(Activity.local_date >= first, Activity.local_date <= plan.race_date)).all()
    act_by_id = {a.id: a for a in acts}
    run_km_by_week: dict[date, float] = defaultdict(float)
    for a in acts:
        if a.sport in RUN_SPORTS:
            run_km_by_week[a.local_date - timedelta(days=a.local_date.weekday())] += (a.distance_m or 0) / 1000
    by_week: dict[int, list[PlannedWorkout]] = defaultdict(list)
    for w in workouts:
        by_week[w.week].append(w)
    t = today()
    garmin_by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for i in foreign_items(session, first, plan.race_date):
        garmin_by_day[i.date].append(item_view(i))
    weeks = []
    for meta in plan.weeks or []:
        start = date.fromisoformat(meta["start"])
        ws = by_week.get(meta["n"], [])
        planned_km = sum((w.target_distance_m or 0) for w in ws if w.type in RUN_TYPES - {"race"}) / 1000
        weeks.append(
            {
                **meta,
                "planned_km": round(planned_km, 1),
                "actual_km": round(run_km_by_week.get(start, 0.0), 1) if start <= t else None,
                "current": start <= t < start + timedelta(days=7),
                "workouts": [_workout_view(w, act_by_id) for w in ws],
                # чужое в календаре Garmin в эти дни (наложение с планом Garmin Coach или забегом)
                "garmin": [x for k in range(7) for x in garmin_by_day.get(start + timedelta(days=k), [])],
            }
        )
    return {
        "id": plan.id,
        "name": plan.name,
        "race_date": plan.race_date.isoformat(),
        "goal_time_s": plan.goal_time_s,
        "distance": (plan.inputs or {}).get("distance", "m"),
        "coach": _coach_brief((plan.inputs or {}).get("coach")),
        "created_at": plan.created_at.isoformat(),
        "weeks_to_race": max(0, (plan.race_date - t).days // 7),
        "warnings": plan.warnings or [],
        "garmin_note": start_note(session),
        "inputs": plan.inputs,
        "weeks": weeks,
    }


# ---------------------------------------------------------------- перенос


def move_workout(session: Session, workout_id: int, new_date: date) -> tuple[PlannedWorkout | None, list[str]]:
    w = session.get(PlannedWorkout, workout_id)
    if w is None:
        raise PlanError("Тренировка не найдена")
    near = session.exec(
        select(PlannedWorkout).where(
            PlannedWorkout.plan_id == w.plan_id,
            PlannedWorkout.date >= min(w.date, new_date) - timedelta(days=7),
            PlannedWorkout.date <= max(w.date, new_date) + timedelta(days=7),
        )
    ).all()
    items = [DayItem(x.id, x.date, x.type, x.hard) for x in near]
    problems = validate_move(items, w.id, new_date, today())
    if w.status in ("done", "changed", "skipped"):
        problems.append("тренировка уже в прошлом")
    if problems:
        return None, problems
    plan = session.get(Plan, w.plan_id)
    first_monday = date.fromisoformat(plan.weeks[0]["start"]) if plan and plan.weeks else new_date
    w.date = new_date
    w.week = (new_date - first_monday).days // 7 + 1
    # planned и pushed → modified: на этапе M5 изменённые тренировки перезаливаются на часы
    w.status = "modified" if w.status in ("planned", "pushed") else w.status
    w.version += 1
    session.add(w)
    session.commit()
    session.refresh(w)
    return w, []
