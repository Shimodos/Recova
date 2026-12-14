"""Профили ночей (первые 3 ч сна) для статистики по алкоголю: каждый синк и загрузка истории.

Синк сохраняет ночи за последние дни сам. Историю (с 2017 года, ~3000 ночей, по запросу в секунду —
около часа) загружает фоновая задача: порциями по CHUNK ночей под тем же замком, что и синк,
так что расписание и кнопка «Синхронизировать» между порциями продолжают работать. Только чтение
из Garmin. Сырые ответы не сохраняются — они большие, а нужное уже в sleep_nights.

    uv run python -m app.garmin.nights [--since 2017-12-01]
"""

import argparse
import logging
import sys
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any

from sqlmodel import Session, col, func, select

from app.config import get_settings
from app.db import get_engine
from app.garmin import parsers as gp
from app.garmin.client import GarminAuthRequired, GarminClient, GarminError
from app.models import DailyHealth, SleepNight, utcnow
from app.repo import upsert

log = logging.getLogger(__name__)

CHUNK = 30  # ночей за одно взятие замка синка (~30 с)
LOCK_WAIT_S = 900
YIELD_S = 1.0

_state_lock = threading.Lock()
STATE: dict[str, Any] = {"running": False, "done": 0, "total": 0, "errors": [], "started_at": None, "finished_at": None, "message": None}


def store_night(session: Session, d: date, payload: dict[str, Any]) -> SleepNight:
    """Записать ночь; если Garmin ночь не отдал — пустая строка, чтобы не запрашивать её снова."""
    values = gp.parse_sleep_night(payload or {}, get_settings().tz)
    values["fetched_at"] = utcnow()
    return upsert(session, SleepNight, d, values)


def history_start(session: Session) -> date | None:
    """С какой даты есть сон: раньше часы ночей не записывали."""
    return session.exec(select(func.min(DailyHealth.date)).where(col(DailyHealth.sleep_s).is_not(None))).one()


def missing_nights(session: Session, start: date, end: date) -> list[date]:
    """Ночи без профиля, от новых к старым: сначала период с HRV, он важнее."""
    have = set(session.exec(select(SleepNight.date).where(SleepNight.date >= start, SleepNight.date <= end)).all())
    days = (end - start).days + 1
    return [d for d in (end - timedelta(days=i) for i in range(days)) if d not in have]


def coverage(session: Session) -> dict[str, Any]:
    q = select(func.min(SleepNight.date), func.max(SleepNight.date), func.count()).where(col(SleepNight.early_hr).is_not(None))
    lo, hi, n = session.exec(q).one()
    start = history_start(session)
    today = datetime.now(get_settings().tz).date()
    missing = len(missing_nights(session, start, today)) if start else 0
    return {"from": lo.isoformat() if lo else None, "to": hi.isoformat() if hi else None, "nights": n, "history_start": start.isoformat() if start else None, "missing": missing}


def _set(**kw: Any) -> None:
    with _state_lock:
        STATE.update(kw)


def state() -> dict[str, Any]:
    with _state_lock:
        return {**STATE, "errors": STATE["errors"][-5:]}


def backfill(since: date | None = None, client: GarminClient | None = None, lock: Any = None) -> dict[str, Any]:
    """Загрузить недостающие ночи с `since` (по умолчанию — с первой ночи в базе) по сегодня."""
    from app.garmin import sync  # замок синка; импорт здесь, чтобы не было цикла sync ↔ nights

    lock = lock or sync._lock
    today = datetime.now(get_settings().tz).date()
    with Session(get_engine()) as session:
        start = since or history_start(session) or today
        todo = missing_nights(session, start, today)
    _set(running=True, done=0, total=len(todo), errors=[], started_at=utcnow().isoformat(), finished_at=None, message=None)
    client = client or GarminClient()
    try:
        for i in range(0, len(todo), CHUNK):
            if not lock.acquire(timeout=LOCK_WAIT_S):
                raise RuntimeError("Синхронизация с Garmin слишком долго занята")
            try:
                with Session(get_engine()) as session:
                    for d in todo[i : i + CHUNK]:
                        try:
                            store_night(session, d, client.sleep(d.isoformat()))
                        except GarminError as e:
                            with _state_lock:
                                STATE["errors"].append(f"{d}: {e}")
                        session.commit()
                        with _state_lock:
                            STATE["done"] += 1
            finally:
                lock.release()
            time.sleep(YIELD_S)  # окно для синка, который ждёт замок: иначе следующая порция перехватит его сразу
        _set(message=f"загружено ночей: {STATE['done']}")
    except GarminAuthRequired as e:
        _set(message=f"Нужно заново войти в Garmin: uv run python -m app.garmin.login ({e})")
    except Exception as e:  # noqa: BLE001 — итог виден на странице
        log.exception("загрузка ночей упала")
        _set(message=str(e)[:300])
    finally:
        _set(running=False, finished_at=utcnow().isoformat())
    return state()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Загрузить профили ночей из Garmin (для статистики по алкоголю)")
    parser.add_argument("--since", type=date.fromisoformat, default=None)
    args = parser.parse_args(argv)
    from app.migrate import upgrade_db

    upgrade_db()
    st = backfill(args.since)
    print(st["message"], f"ошибок: {len(st['errors'])}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(main())
