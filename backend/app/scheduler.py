"""Расписание синка (по умолчанию 07:30 и 21:00 Europe/Madrid) и догоняющий синк при старте."""

import logging
import threading
from datetime import timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.garmin.client import has_tokens
from app.garmin.sync import LOCK_WAIT_S, sync_daily
from app.models import SyncRun, utcnow

log = logging.getLogger(__name__)

CATCH_UP_AFTER = timedelta(hours=12)


def run_sync_job() -> None:
    if not has_tokens():
        log.info("Синк пропущен: нет токенов Garmin")
        return
    try:
        run = sync_daily(wait_s=LOCK_WAIT_S)  # подождать другой обмен с Garmin, а не молча отказаться
        log.info("Синк: %s %s", run.status, run.message)
        from app.notify import telegram

        telegram.nudge()  # после синка есть что отправить: сводка, отчёт о тренировке, предложения
        if run.status in ("ok", "partial"):
            from app.backup import backup_now

            backup_now()  # копия в GC_BACKUP_DIR, если пора (раз в N дней); ошибки копии синк не роняют
    except RuntimeError as e:  # уже идёт
        log.info("%s", e)


def start_in_background() -> threading.Thread:
    t = threading.Thread(target=run_sync_job, name="garmin-sync", daemon=True)
    t.start()
    return t


def needs_catch_up() -> bool:
    with Session(get_engine()) as s:
        last_ok = s.exec(
            select(SyncRun).where(SyncRun.kind == "api", SyncRun.status.in_(["ok", "partial"])).order_by(SyncRun.started_at.desc())  # type: ignore[attr-defined]
        ).first()
    return last_ok is None or utcnow() - last_ok.started_at > CATCH_UP_AFTER


def create_scheduler() -> BackgroundScheduler:
    settings = get_settings()
    scheduler = BackgroundScheduler(timezone=settings.tz)
    for hh, mm in settings.sync_schedule():
        scheduler.add_job(run_sync_job, CronTrigger(hour=hh, minute=mm, timezone=settings.tz), id=f"sync_{hh:02d}{mm:02d}", coalesce=True, misfire_grace_time=3600)
    return scheduler
