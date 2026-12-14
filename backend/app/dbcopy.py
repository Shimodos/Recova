"""Перенос всех данных между базами: SQLite ↔ Postgres (Neon).

    uv run python -m app.dbcopy <откуда> <куда> [--replace]

Адреса — как в .env: sqlite:///C:/путь/coach.db или postgresql://…. Слова `local` и `main` — локальный
SQLite (data/coach.db) и база из GC_DATABASE_URL_DIRECT / GC_DATABASE_URL. Схема в базе назначения
создаётся миграциями; база-источник должна быть на последней миграции. Без --replace база назначения
должна быть пустой, с --replace её данные удаляются перед копированием. Пароли из адресов не печатаются.
"""

import argparse
import sys
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, insert, select, text
from sqlalchemy.engine import Engine, make_url
from sqlmodel import SQLModel

import app.models  # noqa: F401  регистрирует таблицы в metadata
from app.config import get_settings
from app.db import make_engine

CHUNK = 500  # строк за раз: activities.raw_json — до ~80 МБ на всю таблицу


class CopyError(RuntimeError):
    pass


def safe(url: str) -> str:
    """Адрес без пароля — для сообщений."""
    return make_url(url).render_as_string(hide_password=True)


def resolve(name: str) -> str:
    s = get_settings()
    if name == "local":
        return f"sqlite:///{s.db_path.as_posix()}"
    if name == "main":
        return s.db_url_direct
    return name


def _revision(engine: Engine) -> str | None:
    with engine.connect() as c:
        try:
            return c.execute(text("select version_num from alembic_version")).scalar()
        except Exception:  # noqa: BLE001 — таблицы нет: база пустая
            return None


def _head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from app.migrate import BACKEND_DIR

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return ScriptDirectory.from_config(cfg).get_current_head()


def _reset_sequences(engine: Engine) -> None:
    """Postgres: после вставки с явными id счётчики автоинкремента — на максимум, иначе следующая вставка упадёт."""
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as c:
        for t in SQLModel.metadata.sorted_tables:
            for col in t.primary_key.columns:
                seq = c.execute(text("select pg_get_serial_sequence(:t, :c)"), {"t": t.name, "c": col.name}).scalar()
                if seq:
                    c.execute(text(f"select setval('{seq}', coalesce((select max({col.name}) from {t.name}), 1), (select count(*) from {t.name}) > 0)"))


def copy_db(src_url: str, dst_url: str, *, replace: bool = False, progress: Callable[[str], None] | None = None) -> dict[str, int]:
    """Скопировать все таблицы приложения. Возвращает число строк по таблицам."""
    from app.migrate import upgrade_db

    say = progress or (lambda _m: None)
    src, dst = make_engine(src_url, pooled=False), make_engine(dst_url, pooled=False)
    try:
        head, rev = _head(), _revision(src)
        if rev != head:
            raise CopyError(f"база-источник на миграции {rev}, а нужна {head}: сначала запустите программу на ней (миграции применятся сами)")
        upgrade_db(dst)
        tables = SQLModel.metadata.sorted_tables  # родители раньше детей (внешние ключи)
        with dst.begin() as c:
            busy = [t.name for t in tables if c.execute(select(func.count()).select_from(t)).scalar()]
            if busy and not replace:
                raise CopyError(f"в базе назначения уже есть данные ({', '.join(busy)}); чтобы заменить их, добавьте --replace")
            for t in reversed(tables):
                c.execute(t.delete())
        counts: dict[str, int] = {}
        with src.connect() as rc, dst.begin() as wc:
            for t in tables:
                n = 0
                result = rc.execution_options(stream_results=True).execute(select(t))
                for part in result.mappings().partitions(CHUNK):
                    rows: list[dict[str, Any]] = [dict(r) for r in part]
                    wc.execute(insert(t), rows)
                    n += len(rows)
                counts[t.name] = n
                say(f"{t.name}: {n}")
        _reset_sequences(dst)
        return counts
    finally:
        src.dispose()
        dst.dispose()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Перенос данных между базами (SQLite ↔ Postgres)")
    p.add_argument("src", help="откуда: local | main | sqlite:///… | postgresql://…")
    p.add_argument("dst", help="куда: local | main | sqlite:///… | postgresql://…")
    p.add_argument("--replace", action="store_true", help="удалить данные в базе назначения перед копированием")
    a = p.parse_args(argv)
    src, dst = resolve(a.src), resolve(a.dst)
    if src == dst:
        print("Источник и назначение совпадают")
        return 2
    print(f"{safe(src)} → {safe(dst)}")
    try:
        counts = copy_db(src, dst, replace=a.replace, progress=print)
    except CopyError as e:
        print(f"Не скопировано: {e}")
        return 1
    print(f"Готово: {sum(counts.values())} строк в {len(counts)} таблицах")
    return 0


if __name__ == "__main__":
    sys.exit(main())
