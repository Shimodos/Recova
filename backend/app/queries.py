"""Чтение данных в компактном виде для Claude (MCP) и будущих страниц.

Числа округлены, время — в минутах или «м:сс», чтобы ответ был коротким и понятным модели.
"""

import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session, col, func, select

from app.config import get_settings
from app.db import get_engine
from app.importers.export_parsers import RUN_SPORTS
from app.analytics import trends as T
from app.analytics.readiness import readiness as analytics_readiness
from app.analytics.readiness import readiness_series
from app.models import Activity, ActivityLap, AthleteSettings, DailyHealth, GarminReadiness, LoadDaily, Metrics, SyncRun

MAX_RANGE_DAYS = 400
SQL_MAX_ROWS = 500


class QueryError(ValueError):
    """Ошибка во входных данных запроса. Для модели в MCP её текст открывает обёртка app.mcp_server.tool
    (превращает в ToolError); сам класс от пакета mcp не зависит — API его не загружает (−26 МБ памяти)."""


# ---------------------------------------------------------------- помощники


def parse_date(value: str | None, default: date) -> date:
    if value is None or value == "":
        return default
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise QueryError(f"Дата должна быть в формате YYYY-MM-DD, получено {value!r}") from e


def date_range(start: str | None, end: str | None, default_days: int) -> tuple[date, date]:
    today = datetime.now(get_settings().tz).date()
    d_end = parse_date(end, today)
    d_start = parse_date(start, d_end - timedelta(days=default_days - 1))
    if d_start > d_end:
        raise QueryError("start позже end")
    if (d_end - d_start).days > MAX_RANGE_DAYS:
        raise QueryError(f"Слишком длинный период: максимум {MAX_RANGE_DAYS} дней за запрос")
    return d_start, d_end


def _r(v: float | None, digits: int = 1) -> float | None:
    return None if v is None else round(v, digits)


def pace_str(sec_per_km: float | None) -> str | None:
    if not sec_per_km:
        return None
    s = round(sec_per_km)
    return f"{s // 60}:{s % 60:02d}"


def activity_brief(a: Activity) -> dict[str, Any]:
    return {
        "id": a.id,
        "date": a.local_date.isoformat(),
        "start_local": a.start_time_local.strftime("%H:%M") if a.start_time_local else None,
        "sport": a.sport,
        "name": a.name,
        "km": _r((a.distance_m or 0) / 1000, 2) if a.distance_m else None,
        "duration_min": _r((a.duration_s or 0) / 60) if a.duration_s else None,
        "pace_per_km": pace_str(a.avg_pace_s_per_km),
        "avg_hr": _r(a.avg_hr, 0),
        "max_hr": _r(a.max_hr, 0),
        "training_load": _r(a.training_load, 0),
        "te_aerobic": _r(a.te_aerobic),
        "te_anaerobic": _r(a.te_anaerobic),
    }


# ---------------------------------------------------------------- обзор


def overview(session: Session) -> dict[str, Any]:
    first, last, n = session.exec(select(func.min(Activity.local_date), func.max(Activity.local_date), func.count())).one()
    by_sport = session.exec(select(Activity.sport, func.count()).group_by(Activity.sport).order_by(func.count().desc())).all()
    h_first, h_last = session.exec(select(func.min(DailyHealth.date), func.max(DailyHealth.date))).one()
    hrv_first = session.exec(select(func.min(DailyHealth.date)).where(col(DailyHealth.hrv_night_avg).is_not(None))).one()
    last_sync = session.exec(select(SyncRun).where(SyncRun.kind == "api").order_by(col(SyncRun.started_at).desc())).first()
    s = session.get(AthleteSettings, 1)
    return {
        "today": datetime.now(get_settings().tz).date().isoformat(),
        "timezone": get_settings().timezone,
        "activities": {"count": n, "first": str(first) if first else None, "last": str(last) if last else None, "by_sport": dict(by_sport)},
        "daily_health": {"first": str(h_first) if h_first else None, "last": str(h_last) if h_last else None, "hrv_from": str(hrv_first) if hrv_first else None},
        "athlete": {
            "max_hr": s.max_hr if s else None,
            "rest_hr": s.rest_hr if s else None,
            "lthr": s.lthr if s else None,
            "hr_zone_floors_running": ((s.hr_zones or {}).get("RUNNING") or {}).get("floors") if s else None,
        },
        "last_sync": {"at": str(last_sync.finished_at or last_sync.started_at), "status": last_sync.status} if last_sync else None,
        "notes": [
            "training_load — Garmin Training Load тренировки (EPOC); trimp — наш TRIMP Банистера (у тренировок без пульса оценён по длительности).",
            "ctl/atl/tsb/acwr — наши расчёты по TRIMP: CTL 42 дня, ATL 7 дней, TSB = вчерашние CTL − ATL, ACWR = 7 дней / (28 дней / 4).",
            "garmin_*: Training Readiness и ACWR, посчитанные самим Garmin, — для сравнения.",
            "Индекс готовности 0–100: HRV 25%, пульс покоя 20%, сон 25%, TSB 15%, ACWR 15%; методика — docs/04-analytics.md.",
            "План тренировок появится на этапе M4.",
        ],
    }


# ---------------------------------------------------------------- тренировки


def recent_activities(session: Session, days: int, sport: str | None) -> list[dict[str, Any]]:
    if not 1 <= days <= MAX_RANGE_DAYS:
        raise QueryError(f"days от 1 до {MAX_RANGE_DAYS}")
    since = datetime.now(get_settings().tz).date() - timedelta(days=days - 1)
    q = select(Activity).where(Activity.local_date >= since)
    if sport == "running_all":
        q = q.where(col(Activity.sport).in_(RUN_SPORTS))
    elif sport:
        q = q.where(Activity.sport == sport)
    return [activity_brief(a) for a in session.exec(q.order_by(col(Activity.start_time_utc).desc())).all()]


def activity_detail(session: Session, activity_id: int) -> dict[str, Any]:
    a = session.get(Activity, activity_id)
    if a is None:
        raise QueryError(f"Тренировка {activity_id} не найдена")
    laps = session.exec(select(ActivityLap).where(ActivityLap.activity_id == activity_id).order_by(ActivityLap.idx)).all()
    zones = a.hr_zones_s or []
    total = sum(zones) or None
    out = activity_brief(a)
    out.update(
        {
            "moving_min": _r((a.moving_s or 0) / 60) if a.moving_s else None,
            "elevation_gain_m": _r(a.elevation_gain_m, 0),
            "cadence_spm": _r(a.avg_cadence_spm, 0),
            "avg_power_w": _r(a.avg_power_w, 0),
            "vo2max": a.vo2max,
            "hr_zones": (
                [{"zone": "below_z1" if i == 0 else f"z{i}", "min": _r(z / 60), "pct": round(100 * z / total)} for i, z in enumerate(zones[:6])]
                if total
                else None
            ),
            "laps": [
                {
                    "n": lap.idx + 1,
                    "km": _r((lap.distance_m or 0) / 1000, 2),
                    "time": pace_str(lap.duration_s) if lap.duration_s else None,
                    "pace_per_km": pace_str(lap.avg_pace_s_per_km),
                    "avg_hr": lap.avg_hr,
                    "max_hr": lap.max_hr,
                    "cadence": lap.avg_cadence_spm,
                    "trigger": lap.trigger,
                }
                for lap in laps
            ],
        }
    )
    return out


# ---------------------------------------------------------------- здоровье


def daily_health(session: Session, start: date, end: date) -> list[dict[str, Any]]:
    rows = session.exec(select(DailyHealth).where(DailyHealth.date >= start, DailyHealth.date <= end).order_by(DailyHealth.date)).all()
    return [
        {
            "date": h.date.isoformat(),
            "resting_hr": h.resting_hr,
            "hrv_night": h.hrv_night_avg,
            "hrv_week": h.hrv_weekly_avg,
            "hrv_status": h.hrv_status,
            "sleep_h": _r(h.sleep_s / 3600, 2) if h.sleep_s else None,
            "deep_h": _r(h.sleep_deep_s / 3600, 2) if h.sleep_deep_s else None,
            "rem_h": _r(h.sleep_rem_s / 3600, 2) if h.sleep_rem_s else None,
            "sleep_score": h.sleep_score,
            "body_battery_max": h.body_battery_max,
            "body_battery_min": h.body_battery_min,
            "stress_avg": h.stress_avg,
            "steps": h.steps,
        }
        for h in rows
    ]


def readiness(session: Session, day: date) -> dict[str, Any]:
    """Индекс готовности 0–100 с компонентами и флагами (app.analytics.readiness) плюс оценка Garmin."""
    r = analytics_readiness(session, day).as_dict()
    g = session.get(GarminReadiness, day)
    if g:
        r["garmin"] = {
            "score": g.score,
            "level": g.level,
            "feedback": g.feedback,
            "recovery_time_h": _r(g.recovery_time_min / 60) if g.recovery_time_min else None,
            "acwr": g.acwr,
            "acwr_status": g.acwr_status,
        }
    return r


def readiness_days(session: Session, end: date, days: int = 7) -> list[dict[str, Any]]:
    """Готовность за `days` дней по `end` включительно, от старых к новым. Нужна, когда за сегодня
    данных ещё нет: ночь Garmin отдаёт только после пробуждения."""
    return [readiness(session, end - timedelta(days=i)) for i in range(days - 1, -1, -1)]


# ---------------------------------------------------------------- нагрузка и недели


def load(session: Session, start: date, end: date) -> list[dict[str, Any]]:
    acts = session.exec(select(Activity).where(Activity.local_date >= start, Activity.local_date <= end)).all()
    by_day: dict[date, dict[str, float]] = defaultdict(lambda: {"run_km": 0.0, "load": 0.0, "minutes": 0.0})
    for a in acts:
        d = by_day[a.local_date]
        if a.sport in RUN_SPORTS and a.distance_m:
            d["run_km"] += a.distance_m / 1000
        d["load"] += a.training_load or 0
        d["minutes"] += (a.duration_s or 0) / 60
    garmin = {g.date: g for g in session.exec(select(GarminReadiness).where(GarminReadiness.date >= start, GarminReadiness.date <= end)).all()}
    ours = {r.date: r for r in session.exec(select(LoadDaily).where(LoadDaily.date >= start, LoadDaily.date <= end)).all()}
    out = []
    d = start
    while d <= end:
        day = by_day.get(d, {"run_km": 0.0, "load": 0.0, "minutes": 0.0})
        g = garmin.get(d)
        o = ours.get(d)
        out.append(
            {
                "date": d.isoformat(),
                "run_km": _r(day["run_km"], 2),
                "trimp": o.trimp if o else None,
                "ctl": _r(o.ctl) if o else None,
                "atl": _r(o.atl) if o else None,
                "tsb": _r(o.tsb) if o else None,
                "acwr": o.acwr if o else None,
                "activity_load": _r(day["load"], 0),
                "active_min": _r(day["minutes"], 0),
                "garmin_acute": g.acute_load if g else None,
                "garmin_chronic": g.chronic_load if g else None,
                "garmin_acwr": g.acwr if g else None,
            }
        )
        d += timedelta(days=1)
    return out


def weekly_summary(session: Session, weeks: int) -> list[dict[str, Any]]:
    if not 1 <= weeks <= 260:
        raise QueryError("weeks от 1 до 260")
    today = datetime.now(get_settings().tz).date()
    monday = today - timedelta(days=today.weekday())
    start = monday - timedelta(weeks=weeks - 1)
    acts = session.exec(select(Activity).where(Activity.local_date >= start)).all()
    weeks_data: dict[date, dict[str, Any]] = {}
    for i in range(weeks):
        wk = start + timedelta(weeks=i)
        weeks_data[wk] = {"week_start": wk.isoformat(), "run_km": 0.0, "runs": 0, "longest_run_km": 0.0, "run_min": 0.0, "load": 0.0, "other": defaultdict(int)}
    for a in acts:
        wk = a.local_date - timedelta(days=a.local_date.weekday())
        w = weeks_data.get(wk)
        if w is None:
            continue
        w["load"] += a.training_load or 0
        if a.sport in RUN_SPORTS:
            km = (a.distance_m or 0) / 1000
            w["run_km"] += km
            w["runs"] += 1
            w["longest_run_km"] = max(w["longest_run_km"], km)
            w["run_min"] += (a.duration_s or 0) / 60
        else:
            w["other"][a.sport] += 1
    out = []
    for w in weeks_data.values():
        w["avg_pace_per_km"] = pace_str(w["run_min"] * 60 / w["run_km"]) if w["run_km"] else None
        for k in ("run_km", "longest_run_km", "run_min", "load"):
            w[k] = _r(w[k], 1)
        w["other"] = dict(w["other"])
        out.append(w)
    return out


def metrics(session: Session, start: date, end: date) -> list[dict[str, Any]]:
    rows = session.exec(select(Metrics).where(Metrics.date >= start, Metrics.date <= end).order_by(Metrics.date)).all()
    fmt = lambda s: f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s else None  # noqa: E731
    return [
        {
            "date": m.date.isoformat(),
            "vo2max_running": m.vo2max_running,
            "pred_5k": fmt(m.race_pred_5k_s),
            "pred_10k": fmt(m.race_pred_10k_s),
            "pred_half": fmt(m.race_pred_hm_s),
            "pred_marathon": fmt(m.race_pred_m_s),
            "training_status": m.training_status,
        }
        for m in rows
    ]


# ---------------------------------------------------------------- тренды и страница «Форма»


def _fmt_hms(s: int | None) -> str | None:
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s else None


def trends(session: Session, weeks: int) -> dict[str, Any]:
    today = datetime.now(get_settings().tz).date()
    since = today - timedelta(weeks=weeks)
    eff = T.aerobic_efficiency(session, since)
    return {
        "since": since.isoformat(),
        "aerobic_efficiency": [{**r, "pace_per_km": pace_str(r.pop("pace_s_per_km"))} for r in eff],
        "decoupling_long_runs": T.decoupling(session, since),
        "vo2max_marathon": [{"week": r["week"], "vo2max": r["vo2max"], "marathon": _fmt_hms(r["marathon_s"])} for r in T.vo2_and_marathon(session, since)],
        "weekly_run_km": T.weekly_km(session, since),
        "garmin_check": T.garmin_check(session, since),
    }


def form_page(session: Session, days: int) -> dict[str, Any]:
    """Данные страницы «Форма»: ряды по дням и неделям для графиков."""
    if not 14 <= days <= 3650:
        raise QueryError("days от 14 до 3650")
    today = datetime.now(get_settings().tz).date()
    since = today - timedelta(days=days - 1)
    load_rows = session.exec(select(LoadDaily).where(LoadDaily.date >= since).order_by(LoadDaily.date)).all()
    ready = readiness_series(session, since, today)  # один раз на два блока: это самая дорогая часть страницы
    return {
        "since": since.isoformat(),
        "load": [{"date": r.date.isoformat(), "trimp": r.trimp, "ctl": _r(r.ctl), "atl": _r(r.atl), "tsb": _r(r.tsb), "acwr": r.acwr} for r in load_rows],
        "health": T.hrv_rhr_series(session, since, today, ready),
        "weekly_km": T.weekly_km(session, since),
        "vo2max_marathon": T.vo2_and_marathon(session, since),
        "aerobic_efficiency": T.aerobic_efficiency(session, since),
        "decoupling": T.decoupling(session, since),
        "garmin_check": T.garmin_check(session, since, ready),
    }


# ---------------------------------------------------------------- SQL только на чтение

_ALLOWED_SQL = re.compile(r"^\s*(with|select)\b", re.IGNORECASE)


def run_sql(sql: str) -> dict[str, Any]:
    """Выполнить один SELECT только на чтение.

    SQLite — отдельное соединение mode=ro + query_only. Postgres — транзакция READ ONLY с лимитом
    времени, всё через SET … внутри транзакции (SET TRANSACTION / SET LOCAL): сессионный SET через
    пул PgBouncer у Neon «утекает» к другим клиентам (neon.com/docs/connect/connection-pooling)."""
    if not _ALLOWED_SQL.match(sql) or ";" in sql.strip().rstrip(";"):
        raise QueryError("Разрешён только один запрос SELECT (или WITH … SELECT)")
    engine = get_engine()
    if engine.dialect.name == "sqlite":
        uri = f"file:{engine.url.database}?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        try:
            con.execute("PRAGMA query_only = ON")
            cur = con.execute(sql)
            cols = [c[0] for c in cur.description or []]
            rows = cur.fetchmany(SQL_MAX_ROWS + 1)
        except sqlite3.Error as e:
            raise QueryError(f"SQLite: {e}") from e
        finally:
            con.close()
    else:
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")  # первая команда автоматически начатой транзакции
                conn.exec_driver_sql("SET LOCAL statement_timeout = '15s'")
                res = conn.exec_driver_sql(sql)
                cols = list(res.keys())
                rows = res.fetchmany(SQL_MAX_ROWS + 1)
                conn.rollback()
        except DBAPIError as e:
            raise QueryError(f"Postgres: {e.orig}") from e
    return {"columns": cols, "rows": [list(r) for r in rows[:SQL_MAX_ROWS]], "truncated": len(rows) > SQL_MAX_ROWS}


def schema_text() -> str:
    """Таблицы и колонки базы (любой: SQLite или Postgres) — для инструмента query_sql."""
    engine = get_engine()
    insp = inspect(engine)
    lines = [f"База: {'PostgreSQL' if engine.dialect.name == 'postgresql' else 'SQLite'} (диалект SQL для query_sql)"]
    for t in sorted(n for n in insp.get_table_names() if not n.startswith(("alembic", "sqlite"))):
        cols = ", ".join(f"{c['name']} {c['type']}" for c in insp.get_columns(t))
        lines.append(f"{t}({cols})")
    return "\n".join(lines)
