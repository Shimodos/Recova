"""Отчёты тренера (M8 п. 4): за неделю и после тренировки — по шаблону тренера активного плана.

Общее для всех: план и факт по км, сколько выполнено/изменено/пропущено, длинная, готовность за неделю.
Сверху — то, что важно методу тренера:
- Классик — объём и длинная;
- По темпу — попала ли ключевая работа в коридор темпа, сдвиг прогноза Garmin на дистанцию плана;
- 80/20 — доля лёгкого и интенсивного по времени в пульсовых зонах, отклонение от 80/20;
- Бережный — боль из утреннего опроса, силовые и велосипед;
- Бег / ходьба — пульс на лёгких (растёт ли), выполнены ли бег/ходьба-тренировки.
Отчёт — данные плюс готовые строки текста (для страницы «Сегодня», Telegram и MCP).
"""

from __future__ import annotations

import statistics
from datetime import date, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.analytics.readiness import readiness_series
from app.importers.export_parsers import RUN_SPORTS
from app.models import Activity, Metrics, Plan, PlannedWorkout, Wellness
from app.planner import coaches
from app.planner.service import RUN_TYPES, active_plan

PRED_FIELD = {"m": "race_pred_m_s", "hm": "race_pred_hm_s", "10k": "race_pred_10k_s", "5k": "race_pred_5k_s"}
EASY_ZONES, HARD_ZONES = (0, 1, 2), (4, 5)  # hr_zones_s: [ниже Z1, Z1, Z2, Z3, Z4, Z5]
PACE_TOLERANCE_S = 10  # ключевая в коридоре, если средний темп не дальше 10 с/км от цели


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _fmt_pace(s: float | None) -> str:
    if not s:
        return "—"
    s = round(s)
    return f"{s // 60}:{s % 60:02d}/км"


def _hms(s: int | None) -> str:
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s else "—"


def _main_target(w: PlannedWorkout) -> dict[str, Any] | None:
    """Цель основной (самой длинной) рабочей части тренировки."""
    steps = []
    for s in w.structure or []:
        steps += s.get("steps", []) if s.get("kind") == "repeat" else [s]
    work = [s for s in steps if s.get("kind") in ("run", "interval") and s.get("target")]
    return max(work, key=lambda s: s.get("distance_m") or 0)["target"] if work else None


def workout_check(w: PlannedWorkout, a: Activity) -> dict[str, Any]:
    """Факт против цели одной тренировки: км, темп/пульс к цели."""
    out: dict[str, Any] = {
        "planned_km": round((w.target_distance_m or 0) / 1000, 1) or None,
        "actual_km": round((a.distance_m or 0) / 1000, 1),
        "pace_s": a.avg_pace_s_per_km, "avg_hr": a.avg_hr, "verdict": None,
    }
    t = _main_target(w)
    if t and t.get("type") == "pace" and a.avg_pace_s_per_km:
        lo, hi = t["from_s_per_km"] - PACE_TOLERANCE_S, t["to_s_per_km"] + PACE_TOLERANCE_S
        p = a.avg_pace_s_per_km
        out["target"] = f"{_fmt_pace(t['from_s_per_km'])}–{_fmt_pace(t['to_s_per_km'])}"
        out["verdict"] = "в коридоре" if lo <= p <= hi else "быстрее цели" if p < lo else "медленнее цели"
    elif t and t.get("type") == "hr" and a.avg_hr:
        out["target"] = f"пульс {t['low']}–{t['high']}"
        out["verdict"] = "в зоне" if t["low"] - 3 <= a.avg_hr <= t["high"] + 3 else "выше зоны" if a.avg_hr > t["high"] else "ниже зоны"
    return out


def _zone_shares(acts: list[Activity]) -> dict[str, float] | None:
    total = [0.0] * 6
    for a in acts:
        for i, s in enumerate((a.hr_zones_s or [])[:6]):
            total[i] += s or 0
    t = sum(total)
    if t < 600:  # меньше 10 минут с пульсом — делить нечего
        return None
    return {"easy": sum(total[i] for i in EASY_ZONES) / t, "middle": total[3] / t, "hard": sum(total[i] for i in HARD_ZONES) / t,
            "minutes": round(t / 60)}


def _prediction(session: Session, field: str, on: date) -> int | None:
    m = session.exec(select(Metrics).where(col(getattr(Metrics, field)).is_not(None), Metrics.date <= on).order_by(col(Metrics.date).desc())).first()
    return getattr(m, field) if m else None


def week_report(session: Session, start: date | None = None, today: date | None = None) -> dict[str, Any] | None:
    """Отчёт за неделю (понедельник start, по умолчанию — текущая) по шаблону тренера активного плана."""
    from app.planner.service import today as _today

    plan = active_plan(session)
    if plan is None:
        return None
    t = today or _today()
    start = monday(start or t)
    end = start + timedelta(days=6)
    upto = min(end, t)  # текущая неделя — по сегодняшний день
    c = coaches.get((plan.inputs or {}).get("coach"))
    ws = session.exec(select(PlannedWorkout).where(PlannedWorkout.plan_id == plan.id, PlannedWorkout.date >= start, PlannedWorkout.date <= end)
                      .order_by(PlannedWorkout.date)).all()
    acts = session.exec(select(Activity).where(Activity.local_date >= start, Activity.local_date <= end)).all()
    runs = [a for a in acts if a.sport in RUN_SPORTS]
    by_id = {a.id: a for a in acts}
    plan_runs = [w for w in ws if w.type in RUN_TYPES - {"race"}]
    planned_km = round(sum((w.target_distance_m or 0) for w in plan_runs) / 1000, 1)
    planned_to_date = round(sum((w.target_distance_m or 0) for w in plan_runs if w.date <= upto) / 1000, 1)
    actual_km = round(sum((a.distance_m or 0) for a in runs) / 1000, 1)
    status = {k: sum(1 for w in ws if w.status == k and w.type != "rest") for k in ("done", "changed", "skipped")}
    long = next((w for w in ws if w.type == "long"), None)
    long_line = None
    if long:
        a = by_id.get(long.matched_activity_id) if long.matched_activity_id else None
        if a:
            long_line = f"Длинная: {round((a.distance_m or 0) / 1000, 1)} из {round((long.target_distance_m or 0) / 1000, 1)} км."
        elif long.status == "skipped":
            long_line = "Длинная пропущена."
        elif long.date > t:
            long_line = f"Длинная впереди: {long.date:%d.%m}, {round((long.target_distance_m or 0) / 1000, 1)} км."

    rs = [r.index for r in readiness_series(session, start, upto) if r.index is not None] if upto >= start else []
    pains = session.exec(select(Wellness).where(Wellness.date >= start, Wellness.date <= end)).all()
    zones = _zone_shares(runs)
    finished = t > end

    ratio = actual_km / planned_to_date if planned_to_date else None
    if ratio is None:
        headline = "Беговых тренировок по плану не было." if finished else "Неделя только началась."
    elif ratio >= 0.9:
        headline = f"Неделя {'выполнена' if finished else 'идёт по плану'}: {actual_km} из {planned_km if finished else planned_to_date} км."
    elif ratio >= 0.7:
        headline = f"Почти по плану: {actual_km} из {planned_to_date} км."
    else:
        headline = f"Недобор: {actual_km} из {planned_to_date} км. Не наверстываем — следующая неделя считается от факта."

    lines = [headline]
    if long_line:
        lines.append(long_line)
    if any(status.values()):
        lines.append(f"Тренировок: выполнено {status['done']}, изменено {status['changed']}, пропущено {status['skipped']}.")
    if rs:
        lines.append(f"Готовность в среднем {round(statistics.fmean(rs))} (от {min(rs)} до {max(rs)}).")

    coach_lines: list[str] = []
    if c.key == "polarized" and zones:
        dev = round((zones["easy"] - 0.8) * 100)
        coach_lines.append(f"По зонам: легко {zones['easy']:.0%}, середина {zones['middle']:.0%}, интенсивно {zones['hard']:.0%} "
                           f"({zones['minutes']} мин с пульсом). " + ("Баланс 80/20 соблюдён." if dev >= -3 else
                                                                      f"Лёгкого на {-dev} п. п. меньше 80% — следующую неделю держите лёгкие строже в Z2."))
    if c.key == "pace":
        key = [w for w in ws if w.hard and w.matched_activity_id in by_id]
        for w in key:
            chk = workout_check(w, by_id[w.matched_activity_id])
            if chk["verdict"]:
                coach_lines.append(f"{w.title}: {_fmt_pace(chk['pace_s'])} при цели {chk['target']} — {chk['verdict']}.")
        field = PRED_FIELD.get((plan.inputs or {}).get("distance", "m"))
        a_, b_ = _prediction(session, field, start - timedelta(days=1)), _prediction(session, field, upto)
        if a_ and b_ and a_ != b_:
            diff = b_ - a_
            coach_lines.append(f"Прогноз Garmin: {_hms(b_)} ({'+' if diff > 0 else '−'}{abs(diff) // 60}:{abs(diff) % 60:02d} за неделю)"
                               + (" — форма растёт, зоны темпа можно пересчитать." if diff < 0 else "."))
    if c.key == "gentle":
        if pains:
            worst = max(pains, key=lambda p: p.pain)
            coach_lines.append(f"Опрос: ответов {len(pains)}, боль до {worst.pain}/10" + (f" ({worst.location})" if worst.location and worst.pain else "")
                               + (". Если боль повторяется в одном месте — к врачу или физиотерапевту." if worst.pain >= c.pain_threshold else "."))
        else:
            coach_lines.append("Опрос о боли на этой неделе не заполнялся — отвечайте утром, это главный сигнал для меня.")
        st = [w for w in ws if w.type in ("strength", "cross")]
        if st:
            done_st = sum(1 for w in st if w.status == "done")
            coach_lines.append(f"Силовые и велосипед: {done_st} из {len(st)}.")
    if c.key == "runwalk":
        easy_hr = [a.avg_hr for w in ws if w.type in ("easy", "long") and (a := by_id.get(w.matched_activity_id or -1)) and a.avg_hr]
        if easy_hr:
            coach_lines.append(f"Пульс на бег/ходьбе в среднем {round(statistics.fmean(easy_hr))}. Если растёт от недели к неделе при том же темпе — больше ходьбы.")
    if c.key == "classic" and zones:
        coach_lines.append(f"Лёгкого по пульсу — {zones['easy']:.0%} времени.")

    nxt = start + timedelta(days=7)
    next_ws = session.exec(select(PlannedWorkout).where(PlannedWorkout.plan_id == plan.id, PlannedWorkout.date >= nxt,
                                                        PlannedWorkout.date < nxt + timedelta(days=7))).all()
    next_km = round(sum((w.target_distance_m or 0) for w in next_ws if w.type in RUN_TYPES - {"race"}) / 1000, 1)
    key_next = [w.title for w in next_ws if w.hard or w.type == "long"]
    next_line = (f"Следующая неделя: {next_km} км" + (f", ключевые — {'; '.join(key_next)}" if key_next else "") + ".") if next_ws else None

    return {
        "start": start.isoformat(), "end": end.isoformat(), "finished": finished,
        "coach": {"key": c.key, "name": c.name},
        "planned_km": planned_km, "planned_km_to_date": planned_to_date, "actual_km": actual_km,
        "status": status, "readiness_avg": round(statistics.fmean(rs)) if rs else None,
        "zones": {k: round(v, 3) if isinstance(v, float) else v for k, v in zones.items()} if zones else None,
        "pain_max": max((p.pain for p in pains), default=None),
        "lines": lines, "coach_lines": coach_lines, "next": next_line,
    }


def workout_report(session: Session, w: PlannedWorkout) -> str | None:
    """Короткий отчёт после тренировки плана, если она сопоставлена с фактом."""
    if not w.matched_activity_id:
        return None
    a = session.get(Activity, w.matched_activity_id)
    if a is None:
        return None
    plan = session.get(Plan, w.plan_id)
    c = coaches.get(((plan.inputs or {}) if plan else {}).get("coach"))
    chk = workout_check(w, a)
    parts = [f"{w.title}: {chk['actual_km']} км"]
    if chk["planned_km"] and abs(chk["actual_km"] - chk["planned_km"]) > 0.2 * chk["planned_km"]:
        parts.append(f"(план {chk['planned_km']} км)")
    if chk["pace_s"]:
        parts.append(f"· {_fmt_pace(chk['pace_s'])}")
    if chk["avg_hr"]:
        parts.append(f"· пульс {round(chk['avg_hr'])}")
    text = " ".join(parts)
    if chk.get("verdict"):
        text += f". Цель {chk['target']} — {chk['verdict']}."
    if c.key == "polarized" and w.type in ("easy", "long"):
        z = _zone_shares([a])
        if z and z["easy"] < 0.8:
            text += f" Лёгкая, но в зонах Z1–Z2 только {z['easy']:.0%} времени — в следующий раз спокойнее."
    if c.key == "runwalk" and w.type in ("easy", "long"):
        text += " Держались ли интервалов бег/ходьба? Если тяжело к концу — ходьбы больше."
    if c.key == "gentle":
        text += " Завтра утром — опрос о боли."
    return text
