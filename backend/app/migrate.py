"""Применить миграции Alembic к текущей базе (вызывается при старте API, CLI и MCP-сервера)."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection, Engine

from app.config import get_settings
from app.db import get_engine, make_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]


def foreign_keys(connection: Connection, on: bool) -> None:
    """Включить/выключить проверку внешних ключей SQLite.

    Во время миграций она должна быть выключена: batch-режим Alembic пересоздаёт таблицу
    (копия → DROP старой → RENAME), и при включённых ключах DROP activities каскадом удалял
    все activity_laps (ON DELETE CASCADE). Внутри транзакции SQLite этот PRAGMA игнорирует,
    поэтому он выполняется отдельно и фиксируется до начала миграций.
    """
    if connection.dialect.name != "sqlite":
        return  # в Postgres batch-режим не пересоздаёт таблицы, а меняет их ALTER — каскада нет
    connection.exec_driver_sql(f"PRAGMA foreign_keys={'ON' if on else 'OFF'}")
    connection.commit()


def migration_engine() -> Engine:
    """Postgres за пулом PgBouncer (Neon -pooler): миграции — только через прямой адрес."""
    s = get_settings()
    if s.database_url_direct and get_engine().dialect.name != "sqlite":
        return make_engine(s.database_url_direct, pooled=False)
    return get_engine()


def upgrade_db(engine: Engine | None = None) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    with (engine or migration_engine()).connect() as connection:
        foreign_keys(connection, False)
        try:
            with connection.begin():
                cfg.attributes["connection"] = connection
                command.upgrade(cfg, "head")
        finally:
            foreign_keys(connection, True)
