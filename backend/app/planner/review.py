"""Ежедневный разбор и корректировки по правилам (спека 9.2, этап M6). Без LLM: только детерминированные правила.

daily_review(session, day) — после утреннего синка и после утреннего опроса:
1. боль из опроса ≥ порога тренера → сегодняшний бег заменить велосипедом (боль ≥ 7 — отдыхом);
2. готовность ниже порога тренера или 2+ красных флага → сегодняшнюю интенсивную заменить лёгким бегом
   (готовность < 25 — отдыхом); тренеры «По темпу» и 80/20 сначала пробуют поменять её местами
   с лёгкой пробежкой позже на этой неделе;
3. ACWR > 1,5 → лёгкие и длинную ближайших 3 дней урезать на 25%;
4. пропущена длинная на этой неделе → перенести на день лёгкой пробежки до воскресенья, если рядом нет
   интенсивной; иначе пропустить, не догонять;
5. пропущено 2+ тренировки подряд → не наверстывать: следующая неделя — не больше фактического объёма
   последних 7 дней + 10%.

Каждое предложение — запись в adjustments (source="rule") с точными изменениями тренировок плана.
Режим «только предлагать» (по умолчанию) ждёт решения в интерфейсе, «автоматически» — применяет сразу.
Применённые тренировки получают новую версию: отправка на часы перезальёт их (app.watch.push).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.analytics.readiness import readiness
from app.importers.export_parsers import RUN_SPORTS
from app.models import Activity, Adjustment, LoadDaily, Plan, PlannedWorkout, Wellness, utcnow
from app.planner import generator as g
from app.planner.service import RUN_TYPES, active_plan, match_plan, settings_view

WORKOUT_RUNS = RUN_TYPES - {"race"}
OPEN = ("planned", "pushed", "modified")  # ещё не выполнена и не пропущена
PAIN_REST = 7  # боль от 7 — отдых, ниже — велосипед
READINESS_REST = 25  # готовность ниже — вместо интенсивной отдых
ACWR_LIMIT = 1.5
ACWR_CUT = 0.75
ACWR_DAYS = 3
MISSED_RESET = 2
NEXT_WEEK_GROWTH = 1.10
FIELDS = ("date", "type", "title", "description", "structure", "target_distance_m", "target_duration_s", "hard")


class ApplyError(ValueError):
    pass


# ---------------------------------------------------------------- вход генератора из сохранённого плана


def plan_inputs_for(plan: Plan) -> g.PlanInputs:
    """Вход генератора, с которым план строился (форма, зоны, тренер) — чтобы пересобрать отдельную тренировку."""
    inp = plan.inputs or {}
    f = inp.get("form") or {}
    st = inp.get("settings") or {}
    first = date.fromisoformat(plan.weeks[0]["start"]) if plan.weeks else plan.race_date
    return g.PlanInputs(
        start=first, race_date=plan.race_date, goal_time_s=plan.goal_time_s,
        weekly_km_now=f.get("weekly_km_4w") or 0, longest_run_km=f.get("longest_run_km_8w") or 0,
        run_days=inp.get("run_days") or st.get("run_days") or [1, 3, 5, 6],
        long_run_day=inp.get("long_run_day", st.get("long_run_day", 6)),
        easy_pace_s=f.get("easy_pace_s") or 420.0,
        easy_hr=tuple(f.get("easy_hr") or (134, 148)), threshold_hr=tuple(f.get("threshold_hr") or (149, 157)),
        interval_hr=tuple(f.get("interval_hr") or (158, 166)),
        pred_5k_s=f.get("pred_5k_s"), pred_10k_s=f.get("pred_10k_s"), pred_hm_s=f.get("pred_hm_s"), pred_m_s=f.get("pred_m_s"),
        distance=inp.get("distance", "m"), coach=inp.get("coach", "classic"),
    )


def _fields(x: g.Workout) -> dict[str, Any]:
    return {
        "type": x.type, "title": x.title, "description": x.description, "structure": x.structure,
        "target_distance_m": round(x.distance_km * 1000) if x.distance_km else None,
        "target_duration_s": round(x.total_min * 60) if x.total_min else None, "hard": x.hard,
    }


def _km(w: PlannedWorkout) -> float:
    return round((w.target_distance_m or 0) / 1000, 1)


def easy_fields(w: PlannedWorkout, i: g.PlanInputs, km: float, note: str = "") -> dict[str, Any]:
    km = max(g.MIN_RUN_KM, round(km * 2) / 2)
    return _fields(g._easy(w.date, km, i, note, w.phase))


def long_fields(w: PlannedWorkout, i: g.PlanInputs, km: float) -> dict[str, Any]:
    km = max(g.MIN_RUN_KM, round(km * 2) / 2)
    return _fields(g._long(w.date, km, i, phase=w.phase))


def bike_fields(note: str) -> dict[str, Any]:
    return {"type": "cross", "title": "Велосипед 40 мин", "description": f"Вместо бега: спокойно, разговорный темп. {note}".strip(),
            "structure": None, "target_distance_m": None, "target_duration_s": 2400, "hard": False}


def rest_fields(note: str) -> dict[str, Any]:
    return {"type": "rest", "title": "Отдых", "description": note, "structure": None, "target_distance_m": None,
            "target_duration_s": None, "hard": False}


def _change(rule: str, key: str, w: PlannedWorkout, action: str, new: dict[str, Any] | None = None, to_date: date | None = None) -> dict[str, Any]:
    """Одно изменение тренировки плана. version — защита: применяем, только если тренировка с тех пор не менялась.
    action: replace (new — поля новой тренировки) или move (to_date)."""
    ch: dict[str, Any] = {"rule": rule, "key": key, "action": action, "workout_id": w.id, "version": w.version, "date": w.date.isoformat(), "from": w.title}
    if new is not None:
        ch["new"], ch["to"] = new, new["title"]
    if to_date is not None:
        ch["to_date"], ch["to"] = to_date.isoformat(), f"{w.title} → {to_date:%d.%m}"
    return ch


# ---------------------------------------------------------------- правила


@dataclass
class Ctx:
    session: Session
    day: date
    plan: Plan
    i: g.PlanInputs
    workouts: list[PlannedWorkout]  # план от начала прошлой недели до конца следующей
    busy: set[int]  # тренировки, по которым уже есть нерешённое предложение или изменение в этом разборе

    def on(self, d: date) -> list[PlannedWorkout]:
        return [w for w in self.workouts if w.date == d]

    def runs_on(self, d: date) -> list[PlannedWorkout]:
        return [w for w in self.on(d) if w.type in WORKOUT_RUNS]

    @property
    def week_end(self) -> date:
        return self.day + timedelta(days=6 - self.day.weekday())

    def free(self, w: PlannedWorkout) -> bool:
        return w.id not in self.busy and w.status in OPEN

    def key(self, name: str) -> str:
        """Ключ правила для защиты от повторов: одно правило — одно предложение на план и день (неделю, тренировку)."""
        return f"{self.plan.id}:{name}"


def rule_pain(c: Ctx, well: Wellness | None) -> dict[str, Any] | None:
    coach = c.i.c
    if not well or well.pain < coach.pain_threshold:
        return None
    todays = [w for w in c.runs_on(c.day) if c.free(w)]
    if not todays:
        return None
    where = f" ({well.location})" if well.location else ""
    rest = well.pain >= PAIN_REST
    note = "Если боль не проходит 2–3 дня или усиливается — к врачу."
    changes = [_change("pain", c.key(f"pain:{c.day}"), w, "replace",new=rest_fields(note) if rest else bike_fields(note)) for w in todays]
    reason = (f"Боль {well.pain}/10{where}. Тренер «{coach.name}» при боли от {coach.pain_threshold} не ставит бег: "
              f"сегодня {'отдых' if rest else 'велосипед вместо бега'}. {note}")
    return {"reason": reason, "changes": changes}


def _hard_ok_on(c: Ctx, d: date, moving: PlannedWorkout, also_leaving: PlannedWorkout) -> bool:
    """Можно ли поставить интенсивную на день d: рядом нет другой интенсивной или длинной (кроме переносимых)."""
    for x in c.workouts:
        if x.id in (moving.id, also_leaving.id) or x.status not in OPEN + ("done", "changed"):
            continue
        if (x.hard or x.type == "long") and abs((x.date - d).days) <= 1:
            return False
    return True


def rule_readiness(c: Ctx, r: Any) -> dict[str, Any] | None:
    coach = c.i.c
    if r.index is None or not (r.index < coach.readiness_floor or r.red_flags >= 2):
        return None
    hard = [w for w in c.runs_on(c.day) if w.hard and c.free(w)]
    if not hard:
        return None
    w = hard[0]
    flags = [f.label for f in r.flags if f.active]
    why = f"Готовность {r.index}" + (f" (порог тренера «{coach.name}» — {coach.readiness_floor})" if r.index < coach.readiness_floor else "")
    if flags:
        why += f", красные флаги: {', '.join(flags).lower()}"
    key = c.key(f"readiness:{c.day}")
    if coach.low_readiness == "move" and r.index >= READINESS_REST:
        # поменять местами с лёгкой позже на этой неделе: интенсивная не теряется, сегодня — лёгкий день
        for d in sorted({x.date for x in c.workouts if c.day < x.date <= c.week_end}, reverse=True):
            easy = [x for x in c.runs_on(d) if x.type == "easy" and c.free(x)]
            if easy and _hard_ok_on(c, d, w, easy[0]):
                e = easy[0]
                return {
                    "reason": f"{why}. Тренер «{coach.name}» не отменяет ключевую тренировку, а переносит: «{w.title}» — на {d:%d.%m}, "
                              f"а лёгкая оттуда — на сегодня.",
                    "changes": [_change("readiness", key, w, "move", to_date=d), _change("readiness", key, e, "move", to_date=c.day)],
                }
    if r.index < READINESS_REST:
        new = rest_fields("Готовность очень низкая: отдых, сон, еда. Завтра — по самочувствию.")
        what = "отдых"
    else:
        new = easy_fields(w, c.i, _km(w) * 0.8, "Вместо интенсивной: готовность низкая.")
        what = new["title"].lower()
    return {"reason": f"{why}. Сегодня без интенсивности: вместо «{w.title}» — {what}.", "changes": [_change("readiness", key, w, "replace", new=new)]}


def rule_acwr(c: Ctx) -> dict[str, Any] | None:
    y = c.session.get(LoadDaily, c.day - timedelta(days=1))
    if not y or y.acwr is None or y.acwr <= ACWR_LIMIT:
        return None
    days = [c.day + timedelta(days=k) for k in range(ACWR_DAYS)]
    targets = [w for d in days for w in c.runs_on(d) if w.type in ("easy", "long") and c.free(w)]
    if not targets:
        return None
    key = c.key(f"acwr:{c.day}")
    changes = []
    for w in targets:
        km = _km(w) * ACWR_CUT
        new = long_fields(w, c.i, km) if w.type == "long" else easy_fields(w, c.i, km)
        changes.append(_change("acwr", key, w, "replace", new=new))
    return {
        "reason": f"ACWR {y.acwr:.2f} — выше {ACWR_LIMIT:g}: острая нагрузка резко выросла относительно привычной, риск перегрузки. "
                  f"Лёгкие и длинная ближайших {ACWR_DAYS} дней — на {round((1 - ACWR_CUT) * 100)}% короче, интенсивные по готовности.",
        "changes": changes,
    }


def rule_missed_long(c: Ctx) -> dict[str, Any] | None:
    week_start = c.day - timedelta(days=c.day.weekday())
    missed = [w for w in c.workouts if w.type == "long" and w.status == "skipped" and week_start <= w.date < c.day and w.id not in c.busy]
    if not missed:
        return None
    long = missed[0]
    key = c.key(f"missed_long:{long.id}")
    for d in sorted({x.date for x in c.workouts if c.day <= x.date <= c.week_end}, reverse=True):
        runs = c.runs_on(d)
        easy = [x for x in runs if x.type == "easy" and c.free(x)]
        if len(runs) != 1 or not easy:
            continue
        e = easy[0]
        if _hard_ok_on(c, d, long, e):
            return {
                "reason": f"Пропущена длинная «{long.title}» ({long.date:%d.%m}). На этой неделе есть день без интенсивности рядом — "
                          f"{d:%d.%m}: длинная переносится туда вместо лёгкой «{e.title}».",
                "changes": [_change("missed_long", key, long, "move", to_date=d),
                            _change("missed_long", key, e, "replace", new=rest_fields("Вместо лёгкой — перенесённая длинная в этот день."))],
            }
    return None  # места нет — пропустить, не догонять (спека 9.2)


def rule_missed_many(c: Ctx, r: Any) -> dict[str, Any] | None:
    flag = next((f for f in r.flags if f.key == "missed_workouts"), None)
    if not flag or not flag.active:
        return None
    next_monday = c.day + timedelta(days=7 - c.day.weekday())
    week = [w for w in c.workouts if next_monday <= w.date < next_monday + timedelta(days=7) and w.type in WORKOUT_RUNS]
    adjustable = [w for w in week if w.type in ("easy", "long") and c.free(w)]
    if not adjustable:
        return None
    acts = c.session.exec(
        select(Activity).where(col(Activity.sport).in_(RUN_SPORTS), Activity.local_date >= c.day - timedelta(days=7), Activity.local_date < c.day)
    ).all()
    actual = sum((a.distance_m or 0) for a in acts) / 1000
    planned = sum(_km(w) for w in week)
    target = max(actual * NEXT_WEEK_GROWTH, g.MIN_RUN_KM * 2)
    if planned <= target + 1:
        return None
    fixed = planned - sum(_km(w) for w in adjustable)
    factor = max(0.4, min(1.0, (target - fixed) / max(sum(_km(w) for w in adjustable), 0.1)))
    key = c.key(f"missed_many:{next_monday}")
    changes = []
    for w in adjustable:
        km = _km(w) * factor
        new = long_fields(w, c.i, km) if w.type == "long" else easy_fields(w, c.i, km)
        if new["target_distance_m"] != w.target_distance_m:
            changes.append(_change("missed_many", key, w, "replace", new=new))
    if not changes:
        return None
    return {
        "reason": f"{flag.label.capitalize()} ({flag.detail}). Не наверстываем: за последние 7 дней {actual:.1f} км, "
                  f"следующая неделя — около {target:.0f} км вместо {planned:.0f} (лёгкие и длинная короче).",
        "changes": changes,
    }


# ---------------------------------------------------------------- разбор


def _done_keys(session: Session, day: date) -> tuple[set[str], set[int]]:
    """Ключи правил, по которым уже было предложение (любой статус), и тренировки с нерешёнными предложениями."""
    keys: set[str] = set()
    busy: set[int] = set()
    for a in session.exec(select(Adjustment).where(Adjustment.created_at >= utcnow() - timedelta(days=21))).all():
        for ch in a.changes or []:
            if ch.get("key"):
                keys.add(ch["key"])
            if a.status == "proposed" and ch.get("workout_id"):
                busy.add(int(ch["workout_id"]))
    return keys, busy


def expire_old(session: Session, day: date) -> int:
    """Нерешённые предложения за прошлые дни больше не актуальны."""
    old = session.exec(select(Adjustment).where(Adjustment.status == "proposed", col(Adjustment.date) < day)).all()
    for a in old:
        a.status, a.decided_at = "expired", utcnow()
        session.add(a)
    session.commit()
    return len(old)


def daily_review(session: Session, day: date, llm: bool = True) -> dict[str, Any]:
    """Правила, затем (если llm и задан ключ Anthropic) — предложение модели поверх них (app.planner.llm)."""
    out: dict[str, Any] = {"proposed": 0, "applied": 0, "rules": [], "on_watch": False, "errors": []}
    plan = active_plan(session)
    if plan is None:
        return out
    expire_old(session, day)
    match_plan(session)
    week_start = day - timedelta(days=day.weekday())
    workouts = session.exec(
        select(PlannedWorkout).where(PlannedWorkout.plan_id == plan.id, PlannedWorkout.date >= week_start - timedelta(days=7),
                                     PlannedWorkout.date < week_start + timedelta(days=14)).order_by(PlannedWorkout.date)
    ).all()
    keys, busy = _done_keys(session, day)
    c = Ctx(session=session, day=day, plan=plan, i=plan_inputs_for(plan), workouts=list(workouts), busy=busy)
    r = readiness(session, day)
    well = session.get(Wellness, day)
    auto = settings_view(session)["adjust_mode"] == "auto"

    for rule in (lambda: rule_pain(c, well), lambda: rule_readiness(c, r), lambda: rule_acwr(c), lambda: rule_missed_long(c),
                 lambda: rule_missed_many(c, r)):
        p = rule()
        if not p or p["changes"][0]["key"] in keys:
            continue
        adj = Adjustment(date=day, reason=p["reason"], changes=p["changes"], readiness_snapshot=r.as_dict(), source="rule")
        session.add(adj)
        session.commit()
        session.refresh(adj)
        c.busy |= {ch["workout_id"] for ch in p["changes"]}
        out["rules"].append(p["changes"][0]["rule"])
        out["proposed"] += 1
        if auto:
            try:
                changed = apply_adjustment(session, adj)
                out["applied"] += 1
                out["on_watch"] |= any(w.garmin_workout_id for w in changed)
            except ApplyError as e:
                out["errors"].append(str(e))
    if llm:
        from app.planner.llm import review_llm

        res = review_llm(c, r, well, keys, auto)
        out["llm"] = res.get("llm")
        out["proposed"] += res.get("proposed", 0)
        out["applied"] += res.get("applied", 0)
        out["on_watch"] |= bool(res.get("on_watch"))
        out["errors"] += res.get("errors", [])
    if out["proposed"]:
        from app.notify import telegram

        telegram.nudge()  # новые предложения — бот отправит их при ближайшем опросе
    return out


def llm_review_in_background(day: date, on_done=None) -> bool:  # noqa: ANN001
    """Шаг LLM отдельно, в фоне (запрос к модели идёт до минуты): для опроса и кнопки «Проверить сейчас».
    False — LLM выключен или уже идёт."""
    import threading

    from app.db import get_engine
    from app.planner import llm

    if not llm.enabled() or llm_running():
        return False

    def job() -> None:
        try:
            with Session(get_engine()) as s:
                res = daily_review(s, day)  # правила уже отработали — их ключи не дадут повторов
            if on_done:
                on_done(res)
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).exception("LLM review failed")

    threading.Thread(target=job, name="llm-review", daemon=True).start()
    return True


def llm_running() -> bool:
    import threading

    return any(t.name == "llm-review" and t.is_alive() for t in threading.enumerate())


# ---------------------------------------------------------------- применение


def _snapshot(w: PlannedWorkout) -> dict[str, Any]:
    d = {k: getattr(w, k) for k in FIELDS}
    d["date"] = w.date.isoformat()
    return {"id": w.id, "version": w.version, **d}


def apply_adjustment(session: Session, adj: Adjustment) -> list[PlannedWorkout]:
    """Применить предложение к плану. Тренировка с тех пор менялась (version другая) — отказ, план не трогаем.
    Предложения без workout_id (свободный текст от Claude через MCP) применить нельзя — только принять к сведению."""
    changes = adj.changes or []
    if not changes or not all(ch.get("workout_id") for ch in changes):
        raise ApplyError("В предложении нет точных изменений тренировок — его можно только принять к сведению.")
    rows: list[tuple[dict[str, Any], PlannedWorkout]] = []
    for ch in changes:
        w = session.get(PlannedWorkout, int(ch["workout_id"]))
        if w is None or w.version != ch.get("version"):
            raise ApplyError(f"План уже изменился после предложения («{ch.get('from')}»). Отклоните его — разбор предложит заново.")
        if w.status not in OPEN and not (ch["action"] == "move" and w.status == "skipped"):
            raise ApplyError(f"«{w.title}» уже выполнена или пропущена — менять поздно.")
        rows.append((ch, w))
    plan = session.get(Plan, rows[0][1].plan_id)
    first_monday = date.fromisoformat(plan.weeks[0]["start"]) if plan and plan.weeks else None
    before, after = [], []
    for ch, w in rows:
        before.append(_snapshot(w))
        if ch["action"] == "move":
            w.date = date.fromisoformat(ch["to_date"])
            if first_monday:
                w.week = (w.date - first_monday).days // 7 + 1
            w.matched_activity_id = None
        else:
            for k, v in ch["new"].items():
                setattr(w, k, v)
        w.version += 1
        w.status = "modified"
        session.add(w)
    session.flush()
    for _, w in rows:
        after.append(_snapshot(w))
    adj.before, adj.after = {"workouts": before}, {"workouts": after}
    adj.status, adj.decided_at = "applied", utcnow()
    session.add(adj)
    session.commit()
    return [w for _, w in rows]


def undo_adjustment(session: Session, adj: Adjustment) -> list[PlannedWorkout]:
    """Откатить применённое предложение, если с тех пор тренировки не менялись."""
    if adj.status != "applied" or not adj.before or not adj.after:
        raise ApplyError("Откатить можно только применённое предложение.")
    pairs = []
    for b, a in zip(adj.before["workouts"], adj.after["workouts"]):
        w = session.get(PlannedWorkout, b["id"])
        if w is None or w.version != a["version"]:
            raise ApplyError("Тренировки уже изменились после применения — откат невозможен.")
        pairs.append((b, w))
    for b, w in pairs:
        for k in FIELDS:
            setattr(w, k, date.fromisoformat(b[k]) if k == "date" else b[k])
        w.version += 1
        w.status = "modified"
        session.add(w)
    adj.status, adj.decided_at = "undone", utcnow()
    session.add(adj)
    session.commit()
    return [w for _, w in pairs]


def save_wellness(session: Session, day: date, pain: int, location: str | None, note: str | None) -> Wellness:
    if not 0 <= pain <= 10:
        raise ValueError("Боль — от 0 до 10")
    row = session.get(Wellness, day) or Wellness(date=day, pain=pain)
    row.pain, row.location, row.note, row.updated_at = pain, (location or "").strip() or None, (note or "").strip() or None, utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row
