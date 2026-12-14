"""LLM-предложение корректировки (спека 9.2 п. 4) — поверх правил app.planner.review.

Модель получает снимок дня (готовность, опрос, 14 дней сна и тренировок, план на 7 дней, тренера, правила
и уже сделанные правилами предложения) и отвечает строго по JSON-схеме. Модель может только облегчить
план: заменить тренировку лёгким бегом, более короткой, велосипедом или отдыхом, или перенести в пределах
недели. Ответ проверяется теми же правилами безопасности (rules.validate_move и ограничения ниже);
невалидный ответ отбрасывается — остаются предложения правил.

Чтобы не платить за одинаковые вопросы, модель спрашивается один раз на одинаковый набор входов
(день, боль, готовность, флаги, ACWR): ключ в журнале adjustments, в том числе для ответа «менять не нужно».
Ключ — GC_ANTHROPIC_API_KEY, модель — GC_LLM_MODEL (app.config).
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, ValidationError
from sqlmodel import Session, col, select

from app.config import get_settings
from app.importers.export_parsers import RUN_SPORTS
from app.models import Activity, Adjustment, DailyHealth, LoadDaily, Wellness
from app.planner.rules import DayItem, validate_move

if TYPE_CHECKING:
    from app.planner.review import Ctx

log = logging.getLogger(__name__)

MAX_CHANGES = 4
HISTORY_DAYS = 14
EFFORT = "medium"  # разбор короткий; у Opus 5.5 medium и так по умолчанию — задаём явно
MAX_TOKENS = 16000
NEW_TYPES = ("easy", "long", "cross", "rest")


class LLMChange(BaseModel):
    workout_id: int
    action: str = Field(pattern="^(replace|move)$")
    new_type: str | None = None  # для replace: easy | long | cross | rest
    new_km: float | None = None  # для easy/long
    to_date: str | None = None  # для move, ГГГГ-ММ-ДД


class LLMAnswer(BaseModel):
    needed: bool
    reason: str
    changes: list[LLMChange] = Field(default_factory=list)


SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "needed": {"type": "boolean", "description": "нужно ли что-то менять в плане сверх предложений правил"},
        "reason": {"type": "string", "description": "по-русски, 1–3 предложения, со ссылкой на данные"},
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "workout_id": {"type": "integer"},
                    "action": {"type": "string", "enum": ["replace", "move"]},
                    # API не принимает enum вместе с type ["string","null"] — nullable-перечисление через anyOf
                    "new_type": {"anyOf": [{"type": "string", "enum": list(NEW_TYPES)}, {"type": "null"}]},
                    "new_km": {"type": ["number", "null"]},
                    "to_date": {"type": ["string", "null"]},
                },
                "required": ["workout_id", "action", "new_type", "new_km", "to_date"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["needed", "reason", "changes"],
    "additionalProperties": False,
}

RULES_TEXT = """Правила безопасности (их проверяет программа; ответ с нарушением отбрасывается):
- можно только облегчать: заменить тренировку на easy (лёгкий бег), long (длинная, не длиннее исходной), cross (велосипед 40 мин) или rest (отдых); новая дистанция не больше исходной;
- интенсивную (hard=true) нельзя ставить рядом (±1 день) с другой интенсивной или длинной, в неделе не больше 2 интенсивных;
- перенос (move) — только на сегодня или позже, в пределах той же недели (до воскресенья), не в день, где уже есть беговая тренировка, и не забег;
- менять только тренировки со статусом planned/pushed/modified из списка plan_next_7_days и не те, что уже есть в rule_proposals_today;
- не больше 4 изменений; не догонять пропущенное; при боли и плохом восстановлении — легче, а не тяжелее.
Если правила уже всё решили или менять нечего — needed=false и пустой changes."""


def enabled() -> bool:
    return get_settings().llm_enabled


def _client():  # noqa: ANN202 — отдельно, чтобы тесты подменяли
    import anthropic

    s = get_settings()
    return anthropic.Anthropic(api_key=s.anthropic_api_key.get_secret_value(), timeout=180.0)


# ---------------------------------------------------------------- снимок дня


def snapshot(c: Ctx, r: Any, well: Wellness | None, rule_proposals: list[dict[str, Any]]) -> dict[str, Any]:
    s, day = c.session, c.day
    lo = day - timedelta(days=HISTORY_DAYS)
    health = {h.date: h for h in s.exec(select(DailyHealth).where(DailyHealth.date >= lo, DailyHealth.date <= day))}
    load = {x.date: x for x in s.exec(select(LoadDaily).where(LoadDaily.date >= lo, LoadDaily.date <= day))}
    acts = s.exec(select(Activity).where(Activity.local_date >= lo, Activity.local_date < day).order_by(col(Activity.start_time_utc))).all()
    days = []
    for k in range(HISTORY_DAYS, -1, -1):
        d = day - timedelta(days=k)
        h, ld = health.get(d), load.get(d)
        days.append({
            "date": d.isoformat(),
            "sleep_h": round(h.sleep_s / 3600, 1) if h and h.sleep_s else None,
            "hrv": h.hrv_night_avg if h else None,
            "resting_hr": h.resting_hr if h else None,
            "acwr": round(ld.acwr, 2) if ld and ld.acwr is not None else None,
            "workouts": [{"sport": a.sport, "km": round((a.distance_m or 0) / 1000, 1), "min": round((a.duration_s or 0) / 60),
                          "avg_hr": a.avg_hr, "run": a.sport in RUN_SPORTS} for a in acts if a.local_date == d],
        })
    coach = c.i.c
    plan = [
        {"workout_id": w.id, "date": w.date.isoformat(), "weekday": w.date.strftime("%a"), "type": w.type, "title": w.title,
         "km": round((w.target_distance_m or 0) / 1000, 1) or None, "hard": w.hard, "status": w.status}
        for w in c.workouts if day - timedelta(days=3) <= w.date <= day + timedelta(days=7)
    ]
    return {
        "today": day.isoformat(),
        "coach": {"name": coach.name, "method": coach.method, "adjust": coach.adjust,
                  "pain_threshold": coach.pain_threshold, "readiness_floor": coach.readiness_floor},
        "readiness": {"index": r.index, "red_flags": r.red_flags,
                      "flags": [f.label for f in r.flags if f.active],
                      "components": [{"name": c_.label, "score": c_.score, "value": c_.value} for c_ in getattr(r, "components", [])]},
        "wellness": {"pain": well.pain, "where": well.location} if well else None,
        "last_days": days,
        "plan_next_7_days": plan,
        "rule_proposals_today": rule_proposals,
    }


def input_key(c: Ctx, r: Any, well: Wellness | None) -> str:
    """Ключ набора входов: тот же день с тем же состоянием — модель не спрашиваем повторно."""
    y = c.session.get(LoadDaily, c.day - timedelta(days=1))
    acwr = round(y.acwr, 1) if y and y.acwr is not None else None
    return c.key(f"llm:{c.day}:p{well.pain if well else '-'}:r{r.index}:f{r.red_flags}:a{acwr}")


# ---------------------------------------------------------------- проверка ответа


class Rejected(ValueError):
    pass


def to_changes(c: Ctx, ans: LLMAnswer, key: str) -> list[dict[str, Any]]:
    """Ответ модели → точные изменения плана; нарушение правил — Rejected (ответ отбрасывается целиком).
    key — ключ набора входов (input_key): по нему разбор не спрашивает модель повторно."""
    from app.planner.review import OPEN, WORKOUT_RUNS, _change, _km, bike_fields, easy_fields, long_fields, rest_fields

    if len(ans.changes) > MAX_CHANGES:
        raise Rejected(f"изменений {len(ans.changes)} — больше {MAX_CHANGES}")
    by_id = {w.id: w for w in c.workouts}
    week_end = lambda d: d + timedelta(days=6 - d.weekday())  # noqa: E731
    seen: set[int] = set()
    out = []
    for ch in ans.changes:
        w = by_id.get(ch.workout_id)
        if w is None or not (c.day <= w.date <= c.day + timedelta(days=7)):
            raise Rejected(f"тренировка {ch.workout_id} не из плана на 7 дней")
        if w.status not in OPEN or w.id in c.busy or w.id in seen:
            raise Rejected(f"«{w.title}» менять нельзя: уже выполнена, пропущена или есть другое предложение")
        if w.type == "race":
            raise Rejected("забег не меняется")
        seen.add(w.id)
        if ch.action == "move":
            try:
                to = date.fromisoformat(ch.to_date or "")
            except ValueError as e:
                raise Rejected(f"перенос «{w.title}» без даты") from e
            if not (c.day <= to <= week_end(w.date)):
                raise Rejected(f"перенос «{w.title}» на {to} — вне текущей недели или в прошлое")
            items = [DayItem(x.id, x.date, x.type, x.hard) for x in c.workouts if x.status not in ("skipped",)]
            problems = validate_move(items, w.id, to, c.day)
            if problems:
                raise Rejected(f"перенос «{w.title}»: {'; '.join(problems)}")
            out.append(_change("llm", key, w, "move", to_date=to))
            continue
        t = ch.new_type
        if t not in NEW_TYPES:
            raise Rejected(f"неизвестный тип замены: {t}")
        orig = _km(w)
        if t in ("easy", "long"):
            km = ch.new_km or orig
            if w.type not in WORKOUT_RUNS or km > orig + 0.05:
                raise Rejected(f"«{w.title}»: новая дистанция {km} км больше исходной {orig} км")
            if t == "long" and w.type != "long":
                raise Rejected(f"«{w.title}» нельзя превратить в длинную")
            new = long_fields(w, c.i, km) if t == "long" else easy_fields(w, c.i, km, "Вместо исходной: так решил разбор дня.")
        else:
            new = bike_fields("Так решил разбор дня.") if t == "cross" else rest_fields("Отдых: так решил разбор дня.")
        if new["type"] == w.type and new.get("target_distance_m") == w.target_distance_m:
            continue  # без изменений
        out.append(_change("llm", key, w, "replace", new=new))
    return out


# ---------------------------------------------------------------- вызов


def ask(snap: dict[str, Any]) -> tuple[LLMAnswer, dict[str, Any]]:
    """Один запрос к модели. Ответ — JSON по схеме; второе — модель и токены для журнала."""
    s = get_settings()
    coach = snap["coach"]
    system = (
        f"Ты — тренер по бегу «{coach['name']}» в личном приложении атлета. Твой метод: {coach['method']} "
        f"Как ты корректируешь план: {coach['adjust']}\n\n"
        "Утром программа уже проверила день детерминированными правилами (их предложения — в rule_proposals_today, "
        "status: proposed — ждёт решения атлета, applied — применено, rejected/undone — атлет отказался или откатил). "
        "Твоя задача — посмотреть на картину шире (сон, HRV, пульс покоя и нагрузка за 14 дней, боль, план на неделю) и решить, "
        "нужно ли что-то ещё. Чаще всего ничего не нужно — тогда так и ответь. Отвечай по-русски. "
        "reason читает атлет: называй тренировки по дате и названию, без workout_id.\n\n" + RULES_TEXT
    )
    resp = _client().beta.messages.create(
        model=s.llm_model,
        max_tokens=MAX_TOKENS,
        system=system,
        messages=[{"role": "user", "content": "Данные дня (JSON):\n" + json.dumps(snap, ensure_ascii=False)}],
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # при отказе модели по безопасности — запрос повторяется на запасной модели
    )
    meta = {"model": resp.model, "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
            "request_id": getattr(resp, "_request_id", None)}
    if resp.stop_reason == "refusal":
        raise Rejected("модель отказалась отвечать")
    if resp.stop_reason == "max_tokens":
        raise Rejected("ответ обрезан по max_tokens")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return LLMAnswer.model_validate(json.loads(text)), meta
    except (json.JSONDecodeError, ValidationError) as e:
        raise Rejected(f"ответ не по схеме: {e}") from e


def review_llm(c: Ctx, r: Any, well: Wellness | None, keys: set[str], auto: bool) -> dict[str, Any]:
    """Шаг LLM в разборе дня. Ошибки API и отброшенные ответы не роняют разбор: остаются правила."""
    import anthropic

    from app.planner.review import ApplyError, apply_adjustment

    out: dict[str, Any] = {"llm": None}
    if not enabled():
        return out
    if not any(x.type != "race" and x.status in ("planned", "pushed", "modified") and c.day <= x.date <= c.day + timedelta(days=7) for x in c.workouts):
        return out
    k = input_key(c, r, well)
    if k in keys:
        out["llm"] = "уже разобрано"
        return out
    rule_props = [
        # status: proposed — ждёт решения атлета, applied — применено, rejected/undone — атлет отказался или откатил
        {"status": a.status, "reason": a.reason,
         "changes": [{"workout_id": ch.get("workout_id"), "from": ch.get("from"), "to": ch.get("to")} for ch in a.changes or []]}
        for a in c.session.exec(select(Adjustment).where(Adjustment.date == c.day, Adjustment.source == "rule")).all()
    ]
    snap = snapshot(c, r, well, rule_props)
    status, reason, changes, meta = "no_change", "", [], {}
    try:
        ans, meta = ask(snap)
        reason = ans.reason.strip()
        if ans.needed and ans.changes:
            changes = to_changes(c, ans, k)
            status = "proposed" if changes else "no_change"
    except Rejected as e:
        status, reason = "discarded", f"Ответ ИИ отброшен: {e}"
    except anthropic.APIError as e:
        log.warning("LLM: %s", e)
        out["llm"] = f"ошибка API: {type(e).__name__}"
        return out  # ключ не пишем — при следующем разборе спросим снова
    # журнал: и «менять не нужно», и отброшенный ответ — с ключом, чтобы не платить за тот же вопрос повторно
    adj = Adjustment(date=c.day, reason=reason or "ИИ: менять не нужно.", changes=changes or [{"rule": "llm", "key": k}],
                     readiness_snapshot={"index": r.index, "red_flags": r.red_flags, "llm": meta}, source="llm", status=status)
    c.session.add(adj)
    c.session.commit()
    c.session.refresh(adj)
    out["llm"] = status
    out["llm_meta"] = meta
    if changes:
        c.busy |= {ch["workout_id"] for ch in changes}
        out["proposed"] = 1
        if auto:
            try:
                changed = apply_adjustment(c.session, adj)
                out["applied"] = 1
                out["on_watch"] = any(w.garmin_workout_id for w in changed)
            except ApplyError as e:
                out["errors"] = [str(e)]
    return out
