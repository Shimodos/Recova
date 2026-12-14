import os

import pytest
from sqlalchemy import text

from app import db
from app.config import get_settings

# Тесты идут на SQLite во временной папке. GC_TEST_DATABASE_URL=postgresql://… — на этом Postgres:
# перед каждым тестом схема public пересоздаётся, поэтому только отдельная тестовая база, не рабочая.
TEST_PG = os.environ.get("GC_TEST_DATABASE_URL")


@pytest.fixture(autouse=True)
def _no_real_llm(monkeypatch):
    """Ключ Anthropic из .env пользователя тестам не виден, а настоящий клиент заблокирован:
    ни один тест не тратит деньги. Тесты LLM подставляют фейковый клиент сами."""
    monkeypatch.setenv("GC_ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("GC_TELEGRAM_BOT_TOKEN", "")  # и токен бота: тесты не пишут в настоящий Telegram
    get_settings.cache_clear()
    from app.notify import telegram
    from app.planner import llm

    def _blocked():  # noqa: ANN202
        raise RuntimeError("тест пытался вызвать настоящий Anthropic API")

    def _blocked_tg(*a, **k):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("тест пытался вызвать настоящий Telegram")

    monkeypatch.setattr(llm, "_client", _blocked)
    monkeypatch.setattr(telegram, "call", _blocked_tg)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Чистая база для каждого теста. Адреса базы и копий из .env пользователя тестам не видны."""
    monkeypatch.setenv("GC_DATA_DIR", str(tmp_path))
    # и облачного API: тесты не ходят в настоящее облако (app.backup.pull_fit)
    for name in ("GC_DATABASE_URL", "GC_DATABASE_URL_DIRECT", "GC_BACKUP_DIR", "GC_CLOUD_API_URL", "GC_CLOUD_API_TOKEN"):
        monkeypatch.setenv(name, "")
    if TEST_PG:
        monkeypatch.setenv("GC_DATABASE_URL", TEST_PG)
    get_settings.cache_clear()
    if TEST_PG:
        engine = db.make_engine(TEST_PG)
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
    else:
        engine = db.make_engine(get_settings().db_path)
    db.set_engine(engine)
    from app.migrate import upgrade_db

    upgrade_db()
    yield tmp_path
    db.get_engine().dispose()
    db.set_engine(None)  # type: ignore[arg-type]
    get_settings.cache_clear()
