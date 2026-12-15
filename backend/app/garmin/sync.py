"""Синхронизация с Garmin Connect: новые тренировки + здоровье и метрики за последние дни.

    uv run python -m app.garmin.sync [--days 7]
"""

import argparse
import io
import json
import logging
import sys
import threading
import zipfile
from datetime import date, datetime, timedelta
from typing import Any

from sqlmodel import Session, col, func, select

from app.analytics.load import recompute_all
from app.planner.service import match_plan, settings_view
from app.watch.push import push_upcoming, workout_fit
from app.config import get_settings
from app.db import get_engine
from app.fit import read_fit
from app.garmin import parsers as gp
from app.garmin.calendar import sync_calendar
from app.garmin.client import GarminAuthRequired, GarminClient, GarminError
from app.importers.export_parsers import pace_s_per_km
from app.models import Activity, ActivityLap, DailyHealth, FitFile, GarminReadiness, Metrics, RawPayload, SyncRun, utcnow
from app.repo import upsert

log = logging.getLogger(__name__)

# одновременно идёт только один обмен с Garmin (кнопка, расписание, отправка на часы)
_lock = threading.Lock()
_active: str | None = None  # какой синк сейчас держит замок: "api" | "watch" (для статуса, из любого потока)
_active_run: int | None = None  # его запись в sync_runs — единственная «идёт», которая жива
LOCK_WAIT_S = 180  # кнопка и расписание ждут, пока закончится другой обмен (отправка на часы, до минуты)


def active() -> str | None:
    return _active


def _acquire(kind: str, wait_s: float) -> bool:
    global _active
    ok = _lock.acquire(timeout=wait_s) if wait_s > 0 else _lock.acquire(blocking=False)
    if ok:
        _active = kind
    return ok


def _release() -> None:
    global _active, _active_run
    _active, _active_run = None, None
    _lock.release()


def _started(run_id: int | None) -> None:
    global _active_run
    _active_run = run_id


def _mark_failed(run_id: int | None, e: BaseException) -> None:
    """Синк упал, не записав итог: отметить запись отдельной сессией, чтобы она не висела «идёт»."""
    if run_id is None:
        return
    try:
        with Session(get_engine()) as s:
            run = s.get(SyncRun, run_id)
            if run is not None and run.status == "running":
                run.status, run.message, run.finished_at = "error", f"прервана: {e}"[:500], utcnow()
                s.add(run)
                s.commit()
    except Exception:  # noqa: BLE001 — не маскировать исходную ошибку
        log.exception("не удалось отметить прерванный синк %s", run_id)


def close_stale_runs(session: Session) -> int:
    """Записи «идёт», у которых нет живого синка, — «прервана». Так бывает, если API остановили посреди
    синка или второй запуск API упал на занятом порту, успев начать догоняющий синк."""
    n = 0
    # только синки под замком; импорт архива (kind="export") живёт своей жизнью
    for run in session.exec(select(SyncRun).where(SyncRun.status == "running", col(SyncRun.kind).in_(("api", "watch")))).all():
        if run.id == _active_run or (_active == run.kind and _active_run is None):
            continue  # идущий синк (или только что взявший замок и ещё не записавший свою строку)
        run.status, run.finished_at = "error", utcnow()
        run.message = run.message or "прервана: синк завершился, не записав итог (перезапуск API или ошибка — см. консоль API)"
        session.add(run)
        n += 1
    if n:
        session.commit()
    return n

OVERLAP_DAYS = 2  # перекрытие на случай поздней загрузки
FIRST_SYNC_DAYS = 30


def _client(session: Session) -> GarminClient:
    """Клиент Garmin; сырые ответы пишет в базу только при GC_STORE_RAW_PAYLOADS (отладка)."""
    if not get_settings().store_raw_payloads:
        return GarminClient()
    return GarminClient(sink=lambda e, k, p: _store_payload(session, e, k, p))


def _store_payload(session: Session, endpoint: str, key: str, payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, default=str)
    row = session.exec(select(RawPayload).where(RawPayload.endpoint == endpoint, RawPayload.key == key)).first()
    if row is None:
        session.add(RawPayload(endpoint=endpoint, key=key, payload=text))
    else:
        row.payload, row.fetched_at = text, utcnow()


def unit_check(existing: Activity, new: dict[str, Any]) -> str | None:
    """Тренировка уже есть из архива — сверяем дистанцию и длительность из API (контроль единиц)."""
    for field in ("distance_m", "duration_s"):
        a, b = getattr(existing, field), new.get(field)
        if a and b and abs(a - b) / a > 0.05:
            return f"{existing.id}: {field} архив={a:.1f} api={b:.1f}"
    return None


def _save_fit(session: Session, activity: Activity, zipped: bytes) -> int:
    """Достать FIT из zip-ответа, сохранить и записать круги. Возвращает число кругов."""
    settings = get_settings()
    with zipfile.ZipFile(io.BytesIO(zipped)) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith(".fit")]
        if not names:
            return 0
        data = zf.read(names[0])
    info = read_fit(data)
    rel = f"fit/{activity.id}.fit"
    target = settings.data_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    activity.fit_path = rel
    session.merge(FitFile(name=f"api_{activity.id}.fit", path=rel, file_type=str(info.file_type), start_time_utc=info.start_time_utc, activity_id=activity.id, laps_parsed=True))
    for old in session.exec(select(ActivityLap).where(ActivityLap.activity_id == activity.id)).all():
        session.delete(old)
    for lap in info.laps:
        session.add(
            ActivityLap(
                activity_id=activity.id,
                idx=lap.idx,
                start_time_utc=lap.start_time_utc,
                duration_s=lap.duration_s,
                distance_m=lap.distance_m,
                avg_hr=lap.avg_hr,
                max_hr=lap.max_hr,
                avg_speed_mps=lap.avg_speed_mps,
                avg_pace_s_per_km=pace_s_per_km(lap.avg_speed_mps),
                avg_cadence_spm=lap.avg_cadence_spm,
                trigger=lap.trigger,
            )
        )
    return len(info.laps)


def sync_activities(session: Session, client: GarminClient, today: date, stats: dict[str, Any]) -> None:
    tz = get_settings().tz
    last = session.exec(select(func.max(Activity.local_date))).one()
    start = (last - timedelta(days=OVERLAP_DAYS)) if last else today - timedelta(days=FIRST_SYNC_DAYS)
    items = client.activities_by_date(start.isoformat(), today.isoformat())
    stats["activities_seen"] = len(items)
    for raw in items:
        try:
            values = gp.parse_api_activity(raw, tz)
        except Exception as e:  # noqa: BLE001
            stats["errors"].append(f"activity {raw.get('activityId')}: {e}")
            continue
        existing = session.get(Activity, values["id"])
        if existing is None:
            stats["activities_new"] += 1
        elif existing.source == "export" and (warn := unit_check(existing, values)):
            stats["unit_warnings"].append(warn)
        # API не отдаёт hrTimeInZone_0 (время ниже Z1) — не затираем значение из архива нулём
        if existing is not None and existing.hr_zones_s and values["hr_zones_s"] and raw.get("hrTimeInZone_0") is None:
            values["hr_zones_s"][0] = existing.hr_zones_s[0]
        values["raw_json"] = json.dumps(raw, ensure_ascii=False)
        activity = upsert(session, Activity, values["id"], values)
        session.commit()
        if activity.fit_path is None:
            try:
                stats["laps"] += _save_fit(session, activity, client.activity_original(activity.id))
                stats["fit_downloaded"] += 1
            except (GarminError, zipfile.BadZipFile, ValueError) as e:
                stats["errors"].append(f"FIT {activity.id}: {e}")
            session.commit()


def sync_days(session: Session, client: GarminClient, days: list[date], stats: dict[str, Any]) -> None:
    for d in days:
        c = d.isoformat()
        health: dict[str, Any] = {}
        try:
            health.update({k: v for k, v in gp.parse_api_sleep(client.sleep(c)).items() if v is not None})
        except GarminError as e:
            stats["errors"].append(f"{c}: {e}")
        for fetch, parse in (
            (client.hrv, gp.parse_api_hrv),
            (client.daily_stats, gp.parse_api_stats),
        ):
            try:
                health.update({k: v for k, v in parse(fetch(c)).items() if v is not None})
            except GarminError as e:
                stats["errors"].append(f"{c}: {e}")
        if health:
            upsert(session, DailyHealth, d, health)
            stats["health_days"] += 1

        try:
            readiness = gp.parse_api_readiness(client.training_readiness(c))
            if readiness:
                upsert(session, GarminReadiness, d, readiness)
        except GarminError as e:
            stats["errors"].append(f"{c} readiness: {e}")

        metrics: dict[str, Any] = {}
        for fetch, parse in ((client.max_metrics, gp.parse_api_vo2max), (client.training_status, gp.parse_api_training_status)):
            try:
                metrics.update(parse(fetch(c)))
            except GarminError as e:
                stats["errors"].append(f"{c}: {e}")
        if metrics:
            upsert(session, Metrics, d, metrics)
        session.commit()

    try:
        preds = gp.parse_api_race_predictions(client.race_predictions(days[0].isoformat(), days[-1].isoformat()))
        for d, values in preds.items():
            upsert(session, Metrics, d, values)
        session.commit()
    except GarminError as e:
        stats["errors"].append(f"race_predictions: {e}")


def _full_done_today(session: Session, today: date) -> bool:
    """Был ли сегодня (по местному времени) удачный полный синк."""
    tz = get_settings().tz
    midnight = datetime(today.year, today.month, today.day, tzinfo=tz)
    runs = session.exec(
        select(SyncRun).where(SyncRun.kind == "api", col(SyncRun.status).in_(("ok", "partial")), col(SyncRun.started_at) >= midnight)
    ).all()
    return any((r.stats or {}).get("full") for r in runs)


def sync_daily(days: int | None = None, client: GarminClient | None = None, wait_s: float = 0) -> SyncRun:
    """wait_s > 0 — подождать замок (кнопка и расписание ждут конца отправки на часы), 0 — сразу отказ.

    days не задан — глубину выбирает синк: первый удачный за сутки — полный (sync_full_days дней здоровья,
    календарь на год), остальные — короткие (sync_days дней, календарь на sync_calendar_months_ahead
    месяцев). Дни старше пары суток почти не меняются, а каждый день — это 6 запросов к Garmin с паузой
    в секунду. days задан явно (CLI, тесты) — ровно столько дней и полный календарь."""
    if not _acquire("api", wait_s):
        raise RuntimeError("Синхронизация уже идёт")
    run_id: int | None = None
    try:
        with Session(get_engine()) as session:
            run = SyncRun(kind="api")
            session.add(run)
            session.commit()
            run_id = run.id
            _started(run_id)
            stats: dict[str, Any] = {"activities_seen": 0, "activities_new": 0, "fit_downloaded": 0, "laps": 0, "health_days": 0, "errors": [], "unit_warnings": []}
            client = client or _client(session)
            settings = get_settings()
            today = datetime.now(settings.tz).date()
            full = days is not None or not _full_done_today(session, today)
            if days is None:
                days = settings.sync_full_days if full else settings.sync_days
            stats["full"] = full
            try:
                sync_activities(session, client, today, stats)
                sync_days(session, client, [today - timedelta(days=i) for i in range(days - 1, -1, -1)], stats)
                # всегда: план и часы сверяются с календарём (наложения); дальние месяцы — только в полном синке
                sync_calendar(session, client, today, stats, **({} if full else {"ahead": settings.sync_calendar_months_ahead}))
                recompute_all(session)
                stats["plan_match"] = match_plan(session)
                try:  # разбор дня по правилам (M6): ошибка разбора не роняет синк
                    from app.planner.review import daily_review

                    stats["review"] = daily_review(session, today)
                except Exception as e:  # noqa: BLE001
                    session.rollback()
                    log.exception("daily review failed")
                    stats["errors"].append(f"разбор дня: {e}")
                # применённая автоматически корректировка тренировки, уже стоящей на часах, — перезалить и при ручной отправке
                if settings_view(session)["watch_push"] == "auto" or (stats.get("review") or {}).get("on_watch"):
                    stats["watch"] = push_upcoming(session, client, today)
                    stats["errors"].extend(f"часы: {e}" for e in stats["watch"]["errors"])
                run.status = "ok" if not stats["errors"] else "partial"
                run.message = f"новых тренировок: {stats['activities_new']}"
            except GarminAuthRequired as e:
                session.rollback()
                run.status = "auth_required"
                run.message = f"Нужно заново войти в Garmin: uv run python -m app.garmin.login ({e})"
            except Exception as e:  # noqa: BLE001 — ошибка уходит в журнал и UI
                session.rollback()
                log.exception("sync failed")
                run.status = "error"
                run.message = str(e)[:500]
            run.finished_at = utcnow()
            run.stats = stats
            session.add(run)
            session.commit()
            session.refresh(run)
            return run
    except BaseException as e:
        _mark_failed(run_id, e)
        raise
    finally:
        _release()


def push_watch(client: GarminClient | None = None) -> SyncRun:
    """Кнопка «Отправить на часы»: под тем же замком, что и синк, чтобы не обновлять токены дважды.

    Результат пишется в sync_runs с kind="watch": отправка идёт в фоне и может занять до минуты.
    """
    if not _acquire("watch", LOCK_WAIT_S):
        raise RuntimeError("Идёт синхронизация с Garmin, повторите через минуту")
    run_id: int | None = None
    try:
        with Session(get_engine()) as session:
            run = SyncRun(kind="watch")
            session.add(run)
            session.commit()
            run_id = run.id
            _started(run_id)
            try:
                client = client or _client(session)
                cal: dict[str, Any] = {"errors": []}
                # наложения — по свежему календарю; отправка идёт на 7 дней вперёд, год вперёд тут не нужен
                sync_calendar(session, client, datetime.now(get_settings().tz).date(), cal, ahead=get_settings().sync_calendar_months_ahead)
                stats = push_upcoming(session, client)
                stats["errors"] = cal["errors"] + stats["errors"]
                stats["calendar"] = cal.get("calendar")
                run.stats = stats
                run.status = "ok" if not stats["errors"] else "partial"
                run.message = (
                    f"на часы: новых {stats['uploaded']}, обновлено {stats['replaced']}, "
                    f"без изменений {stats['unchanged']}, удалено {stats['removed']}"
                    + (f", не отправлено из-за тренировок Garmin в те же дни: {stats['conflicts']}" if stats.get("conflicts") else "")
                )
            except GarminAuthRequired as e:
                session.rollback()
                run.status = "auth_required"
                run.message = f"Нужно заново войти в Garmin: uv run python -m app.garmin.login ({e})"
            except Exception as e:  # noqa: BLE001 — ошибка уходит в журнал и UI
                session.rollback()
                log.exception("watch push failed")
                run.status = "error"
                run.message = str(e)[:500]
            run.finished_at = utcnow()
            session.add(run)
            session.commit()
            session.refresh(run)
            return run
    except BaseException as e:
        _mark_failed(run_id, e)
        raise
    finally:
        _release()


def export_workout_fit(workout_id: int, client: GarminClient | None = None) -> tuple[bytes, str]:
    if not _acquire("fit", 90):
        raise RuntimeError("Идёт синхронизация с Garmin, повторите через минуту")
    try:
        with Session(get_engine()) as session:
            return workout_fit(session, client or GarminClient(), workout_id)
    finally:
        _release()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Синхронизация с Garmin Connect")
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args(argv)
    from app.migrate import upgrade_db

    upgrade_db()
    run = sync_daily(args.days)
    print(f"{run.status}: {run.message}")
    print(json.dumps(run.stats, ensure_ascii=False, indent=2))
    return 0 if run.status in ("ok", "partial") else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(main())
