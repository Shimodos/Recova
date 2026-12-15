"""MCP-сервер (stdio) для Claude Desktop и Claude Code: доступ к базе Recova.

Все инструменты только читают базу, кроме propose_adjustment: он лишь записывает
предложение со статусом «proposed», применяет его пользователь в интерфейсе.

Запуск (его делает клиент MCP): <backend>/.venv/Scripts/python.exe <backend>/mcp_stdio.py
"""

import functools
import logging
import sys
from datetime import datetime, timedelta
from typing import Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlmodel import Session

from app import queries as q
from app.config import get_settings
from app.db import get_engine
from app.models import Adjustment
from app.planner import service as planner

INSTRUCTIONS = """Данные одного спортсмена из Garmin: тренировки (из архива — за всю историю), сон, пульс покоя, HRV,
Training Readiness и нагрузка Garmin, VO2max и прогнозы забегов, план подготовки к забегу.
Начинай с get_overview: там диапазоны дат, пульсовые зоны и что уже посчитано.
Для нестандартных вопросов есть query_sql (только SELECT) и get_schema.
Изменения в план не вносишь сам: используй propose_adjustment, пользователь примет или отклонит его в интерфейсе.
Не давай медицинских диагнозов; при тревожных признаках советуй обратиться к врачу."""

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

mcp = MCPServer("recova", instructions=INSTRUCTIONS)


def tool(**kwargs: Any):  # noqa: ANN201
    """mcp.tool, который превращает QueryError в ToolError: его текст MCP SDK передаёт модели, а текст
    любых других исключений скрывает. Сам QueryError от пакета mcp не зависит, чтобы API его не грузил."""

    def deco(fn):  # noqa: ANN001, ANN202
        @functools.wraps(fn)
        def wrapper(*args: Any, **kw: Any) -> Any:
            try:
                return fn(*args, **kw)
            except q.QueryError as e:
                raise ToolError(str(e)) from e

        return mcp.tool(**kwargs)(wrapper)

    return deco


def _session() -> Session:
    return Session(get_engine())


@tool(annotations=READ_ONLY)
def get_overview() -> dict[str, Any]:
    """Что есть в базе: сегодняшняя дата, диапазоны данных, число тренировок по видам, пульсовые зоны и пороги, последний синк."""
    with _session() as s:
        return q.overview(s)


@tool(annotations=READ_ONLY)
def get_recent_activities(days: int = 14, sport: str | None = None) -> list[dict[str, Any]]:
    """Тренировки за последние `days` дней, новые сверху.

    sport: необязательный фильтр — ключ Garmin (running, trail_running, cycling, strength_training, indoor_cardio…)
    или "running_all" для всех видов бега.
    """
    with _session() as s:
        return q.recent_activities(s, days, sport)


@tool(annotations=READ_ONLY)
def get_activity(activity_id: int) -> dict[str, Any]:
    """Одна тренировка подробно: сводка, время в пульсовых зонах, круги (темп, пульс, каденс)."""
    with _session() as s:
        return q.activity_detail(s, activity_id)


@tool(annotations=READ_ONLY)
def get_daily_health(start: str | None = None, end: str | None = None) -> list[dict[str, Any]]:
    """Здоровье по дням: пульс покоя, HRV (ночь и неделя), сон и его фазы, оценка сна, Body Battery, стресс, шаги.

    Даты YYYY-MM-DD; по умолчанию последние 14 дней. Не больше 400 дней за запрос.
    """
    d1, d2 = q.date_range(start, end, 14)
    with _session() as s:
        return q.daily_health(s, d1, d2)


@tool(annotations=READ_ONLY)
def get_load(start: str | None = None, end: str | None = None) -> list[dict[str, Any]]:
    """Нагрузка по дням: TRIMP, CTL (42 дня), ATL (7 дней), TSB (форма на утро), ACWR, беговые км,
    Training Load Garmin, а также острая/хроническая нагрузка и ACWR от самого Garmin. По умолчанию 28 дней."""
    d1, d2 = q.date_range(start, end, 28)
    with _session() as s:
        return q.load(s, d1, d2)


@tool(annotations=READ_ONLY)
def get_weekly_summary(weeks: int = 12) -> list[dict[str, Any]]:
    """Итоги по неделям (с понедельника): беговые км, число пробежек, самая длинная, средний темп, нагрузка, другие виды."""
    with _session() as s:
        return q.weekly_summary(s, weeks)


@tool(annotations=READ_ONLY)
def get_readiness(date: str | None = None) -> dict[str, Any]:
    """Индекс готовности 0–100 на день (по умолчанию сегодня): компоненты HRV, пульс покоя, сон, TSB, ACWR —
    у каждого балл и объяснение; флаги (HRV ниже нормы 3 дня, пульс покоя +5, сон < 6 ч 2 ночи); совет;
    для сравнения — Training Readiness от Garmin."""
    d1, _ = q.date_range(date, date, 1)
    with _session() as s:
        return q.readiness(s, d1)


@tool(annotations=READ_ONLY)
def get_trends(weeks: int = 26) -> dict[str, Any]:
    """Тренды за `weeks` недель: аэробная эффективность (темп кругов при пульсе 130–140 по неделям),
    дрейф пульса на пробежках от часа (Pa:HR, < 5% — хорошая выносливость), VO2max и прогноз марафона,
    недельный километраж, а также насколько наши расчёты совпадают с Garmin (корреляции)."""
    if not 1 <= weeks <= 520:
        raise q.QueryError("weeks от 1 до 520")
    with _session() as s:
        return q.trends(s, weeks)


@tool(annotations=READ_ONLY)
def get_metrics(start: str | None = None, end: str | None = None) -> list[dict[str, Any]]:
    """VO2max, прогнозы на 5 км / 10 км / полумарафон / марафон и статус тренировки по дням. По умолчанию 90 дней."""
    d1, d2 = q.date_range(start, end, 90)
    with _session() as s:
        return q.metrics(s, d1, d2)


@tool(annotations=READ_ONLY)
def get_plan(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    """Активный план подготовки на период (по умолчанию 14 дней от сегодня): забег, цель, предупреждения
    генератора, недели (фаза, разгрузка, план и факт км) и тренировки со статусом
    planned / modified / done / changed (сделано иначе) / skipped и фактической пробежкой."""
    today = datetime.now(get_settings().tz).date()
    d1 = q.parse_date(start, today)
    d2 = q.parse_date(end, d1 + timedelta(days=13))
    with _session() as s:
        planner.match_plan(s)
        view = planner.plan_view(s)
    if view is None:
        return {"plan": None, "note": "Плана нет: его создают на странице «План» после настройки забега."}
    weeks = []
    for w in view["weeks"]:
        ws = [x for x in w["workouts"] if d1.isoformat() <= x["date"] <= d2.isoformat()]
        if ws:
            weeks.append({k: w[k] for k in ("n", "phase", "deload", "planned_km", "actual_km")} | {"workouts": [{k: v for k, v in x.items() if k != "structure"} for x in ws]})
    return {k: view[k] for k in ("name", "race_date", "goal_time_s", "weeks_to_race", "warnings")} | {"start": d1.isoformat(), "end": d2.isoformat(), "weeks": weeks}


@tool(annotations=READ_ONLY)
def get_week_report(week_start: str | None = None) -> dict[str, Any]:
    """Отчёт тренера за неделю (понедельник week_start, YYYY-MM-DD; по умолчанию текущая неделя на сегодня):
    план и факт км, выполнено/изменено/пропущено, длинная, средняя готовность и строки по методу тренера
    активного плана (80/20 — доля времени в зонах; По темпу — ключевые в коридоре и сдвиг прогноза Garmin;
    Бережный — боль из опроса, силовые; Бег/ходьба — пульс), плюс следующая неделя."""
    from app.planner.report import week_report

    today = datetime.now(get_settings().tz).date()
    with _session() as s:
        planner.match_plan(s)
        r = week_report(s, q.parse_date(week_start, today))
    return r or {"report": None, "note": "Плана нет: отчёт строится по активному плану."}


@tool(annotations=READ_ONLY)
def get_schema() -> str:
    """Схема базы (SQLite или PostgreSQL — указано в первой строке) для query_sql.
    Единицы: метры, секунды, м/с; даты — local date."""
    return q.schema_text()


@tool(annotations=READ_ONLY)
def query_sql(sql: str) -> dict[str, Any]:
    """Произвольный SELECT к базе (только чтение, не больше 500 строк). Сначала посмотри get_schema:
    в её первой строке диалект SQL.

    Пример (PostgreSQL): SELECT extract(year from local_date) y, round(sum(distance_m)/1000) km FROM activities
    WHERE sport IN ('running','trail_running') GROUP BY y
    То же в SQLite: strftime('%Y', local_date) вместо extract(year from local_date).
    """
    return q.run_sql(sql)


@tool(
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
)
def propose_adjustment(reason: str, changes: list[dict[str, Any]], date: str | None = None) -> dict[str, Any]:
    """Предложить изменение тренировок. Ничего не применяет: создаёт запись со статусом «proposed»,
    пользователь примет или отклонит её в интерфейсе.

    reason: почему (по-русски, 1–3 предложения, со ссылкой на данные).
    changes: список изменений, например
      [{"date": "2026-12-14", "action": "replace", "from": "интервалы 6×800", "to": "лёгкий бег 40 мин Z2"}].
    date: первый день, которого касается предложение (YYYY-MM-DD).
    """
    if not reason.strip():
        raise q.QueryError("Нужна причина (reason)")
    if not changes:
        raise q.QueryError("Список changes пуст")
    day = q.parse_date(date, datetime.now(get_settings().tz).date())
    with _session() as s:
        snapshot = q.readiness(s, day)
        adj = Adjustment(date=day, reason=reason.strip(), changes=changes, readiness_snapshot=snapshot, source="mcp")
        s.add(adj)
        s.commit()
        s.refresh(adj)
        return {"id": adj.id, "status": adj.status, "date": day.isoformat(), "message": "Предложение записано, пользователь решит в интерфейсе."}


def main() -> None:
    # stdout занят протоколом MCP — логи только в stderr
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    from app.migrate import upgrade_db

    upgrade_db()
    mcp.run("stdio")


if __name__ == "__main__":
    main()
