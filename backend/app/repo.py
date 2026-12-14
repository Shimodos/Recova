"""Общие операции записи в БД."""

from typing import Any, TypeVar

from sqlmodel import Session, SQLModel

from app.models import utcnow

M = TypeVar("M", bound=SQLModel)


def upsert(session: Session, model: type[M], pk: Any, values: dict[str, Any], *, keep_existing: bool = True) -> M:
    """Создать или обновить строку по первичному ключу.

    keep_existing=True: значения None не затирают уже записанные (данные о дне приходят из разных файлов).
    """
    row = session.get(model, pk)
    if row is None:
        pk_name = model.__table__.primary_key.columns.keys()[0]  # type: ignore[attr-defined]
        row = model(**{pk_name: pk, **{k: v for k, v in values.items() if v is not None}})
        session.add(row)
        return row
    for key, value in values.items():
        if value is None and keep_existing:
            continue
        setattr(row, key, value)
    if hasattr(row, "updated_at"):
        row.updated_at = utcnow()  # type: ignore[attr-defined]
    return row
