"""Замок синка: ожидание порции загрузки ночей, статус «идёт» из любого потока, прерванные записи."""

import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.garmin import sync
from app.models import SyncRun
from tests.test_sync import FakeClient


def _today():
    return datetime.now(get_settings().tz).date()


def _hold_lock(seconds: float) -> threading.Thread:
    """Держать замок, как порция загрузки ночей (она берёт sync._lock напрямую)."""
    started = threading.Event()

    def run():
        with sync._lock:
            started.set()
            time.sleep(seconds)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    started.wait()
    return t


def test_sync_waits_for_lock_or_refuses(data_dir):
    t = _hold_lock(0.3)
    with pytest.raises(RuntimeError):
        sync.sync_daily(days=1, client=FakeClient(_today()))  # без ожидания — отказ, как раньше
    run = sync.sync_daily(days=1, client=FakeClient(_today()), wait_s=5)  # кнопка и расписание ждут
    t.join()
    assert run.status in ("ok", "partial") and sync.active() is None and not sync._lock.locked()


class Boom(BaseException):
    """Исключение, которое обходит обработку ошибок синка (как падение посреди записи итога)."""


class CrashingClient(FakeClient):
    def activities_by_date(self, start, end):
        raise Boom("упал посреди синка")


def test_crashed_sync_is_marked_not_left_running(data_dir):
    with pytest.raises(Boom):
        sync.sync_daily(days=1, client=CrashingClient(_today()))
    with Session(get_engine()) as s:
        run = s.exec(select(SyncRun)).one()
    assert run.status == "error" and run.message.startswith("прервана") and run.finished_at is not None
    assert sync.active() is None and not sync._lock.locked()


@pytest.fixture
def client(data_dir):
    from app.main import app

    app.state.enable_scheduler = False
    with TestClient(app) as c:
        yield c


def test_status_closes_stale_and_sees_scheduled_sync(client, monkeypatch):
    with Session(get_engine()) as s:
        s.add(SyncRun(kind="api"))  # «идёт», но синка нет: API перезапускали посреди синка
        s.add(SyncRun(kind="export"))  # импорт архива — не трогать
        s.commit()
    st = client.get("/api/status").json()
    assert st["sync_running"] is False and st["sync_waiting"] is False
    assert st["last_sync"]["status"] == "error" and st["last_sync"]["message"].startswith("прервана")
    with Session(get_engine()) as s:
        assert s.exec(select(SyncRun).where(SyncRun.kind == "export")).one().status == "running"

    with Session(get_engine()) as s:
        now = datetime.now(timezone.utc)
        orphan = SyncRun(kind="api", started_at=now - timedelta(minutes=1))  # второй запуск API упал на занятом порту, успев начать синк
        live = SyncRun(kind="api", started_at=now)
        s.add(orphan)
        s.add(live)
        s.commit()
        orphan_id, live_id = orphan.id, live.id
    monkeypatch.setattr(sync, "_active", "api")  # синк по расписанию: поток не «garmin-sync», но замок его
    monkeypatch.setattr(sync, "_active_run", live_id)
    st = client.get("/api/status").json()
    assert st["sync_running"] is True and st["last_sync"]["id"] == live_id and st["last_sync"]["status"] == "running"
    with Session(get_engine()) as s:
        assert s.get(SyncRun, orphan_id).status == "error"  # сирота закрыта и во время идущего синка
    monkeypatch.setattr("app.main.has_tokens", lambda: True)
    r = client.post("/api/sync")  # второй синк не запустить
    assert r.status_code == 409 and "уже идёт" in r.json()["detail"]
