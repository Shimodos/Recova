from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.pool import NullPool
from sqlalchemy.engine import Engine, make_url
from sqlmodel import Session, create_engine

from app.config import get_settings

_engine: Engine | None = None


def is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def make_engine(target: Path | str, *, pooled: bool = True) -> Engine:
    """Движок по пути к файлу SQLite или по адресу базы (sqlite:///… или postgresql://…).

    Postgres (Neon): pool_pre_ping — база засыпает после 5 мин простоя и закрывает соединения пула,
    проверка перед выдачей соединения избавляет от «SSL connection has been closed unexpectedly»
    (docs: neon.com/docs/guides/sqlalchemy). pooled=False — без пула SQLAlchemy (миграции, перенос)."""
    url = f"sqlite:///{target.as_posix()}" if isinstance(target, Path) else target
    if not is_sqlite(url):
        if pooled:
            return create_engine(url, pool_pre_ping=True)
        return create_engine(url, poolclass=NullPool)
    # путь — из разобранного адреса: в отрендеренном SQLAlchemy адресе «C:» записан как «C%3A»,
    # и простое отрезание префикса создавало папку «C%3A» в текущей директории
    path = Path(make_url(url).database)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.close()

    return engine


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = make_engine(get_settings().db_url)
    return _engine


def set_engine(engine: Engine) -> None:
    """Для тестов: подменить движок."""
    global _engine
    _engine = engine


def get_session() -> Iterator[Session]:
    with Session(get_engine()) as session:
        yield session
