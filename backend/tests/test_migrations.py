"""Регрессия: миграции не должны терять дочерние строки.

2026-12-11 миграция 0003 (batch add_column на activities) при включённых внешних ключах
каскадно удалила все activity_laps реальной базы.
"""

from datetime import date, datetime, timezone

from alembic import command
from alembic.config import Config
from sqlmodel import Session, select

from app import db
from app.config import get_settings
from app.migrate import BACKEND_DIR, upgrade_db
from app.models import Activity, ActivityLap


def _cfg() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


def test_upgrade_keeps_laps(tmp_path, monkeypatch):
    """Каскад при пересоздании таблицы — особенность SQLite; проверяется всегда на SQLite."""
    monkeypatch.setenv("GC_DATA_DIR", str(tmp_path))
    for name in ("GC_DATABASE_URL", "GC_DATABASE_URL_DIRECT", "GC_BACKUP_DIR"):
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    db.set_engine(db.make_engine(get_settings().db_path))
    try:
        engine = db.get_engine()
        # база на ревизии 0002 с тренировкой и кругами
        with engine.connect() as conn:
            cfg = _cfg()
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0002")
            conn.commit()
            conn.exec_driver_sql(
                "insert into activities (id, sport, start_time_utc, local_date, source, updated_at) "
                "values (1, 'running', '2026-01-01 08:00:00', '2026-01-01', 'export', '2026-01-01 08:00:00')"
            )
            conn.exec_driver_sql("insert into activity_laps (activity_id, idx, distance_m) values (1, 0, 1000), (1, 1, 1000)")
            conn.commit()

        upgrade_db()  # 0002 → head: пересоздаёт activities в batch-режиме

        with Session(engine) as s:
            assert len(s.exec(select(ActivityLap)).all()) == 2
            assert s.get(Activity, 1).trimp_estimated is False
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1  # после миграций снова включены
    finally:
        db.get_engine().dispose()
        db.set_engine(None)  # type: ignore[arg-type]
        get_settings.cache_clear()


def test_cascade_still_works_after_migration(data_dir):
    with Session(db.get_engine()) as s:
        s.add(Activity(id=5, sport="running", start_time_utc=datetime(2026, 1, 1, tzinfo=timezone.utc), local_date=date(2026, 1, 1), source="api"))
        s.add(ActivityLap(activity_id=5, idx=0))
        s.commit()
        s.delete(s.get(Activity, 5))
        s.commit()
        assert s.exec(select(ActivityLap)).all() == []
