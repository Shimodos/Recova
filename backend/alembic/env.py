from alembic import context
from sqlmodel import SQLModel

import app.models  # noqa: F401  регистрирует таблицы в metadata
from app.db import get_engine

target_metadata = SQLModel.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=str(get_engine().url),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = context.config.attributes.get("connection")
    if connectable is None:
        # запуск из командной строки alembic: внешние ключи выключаем, иначе batch-пересоздание
        # таблицы каскадно удалит дочерние строки (см. app.migrate.foreign_keys)
        from app.migrate import foreign_keys, migration_engine

        with migration_engine().connect() as connection:
            foreign_keys(connection, False)
            try:
                _run(connection)
                connection.commit()
            finally:
                foreign_keys(connection, True)
    else:
        _run(connectable)


def _run(connection) -> None:  # noqa: ANN001
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,  # SQLite не умеет ALTER COLUMN
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
