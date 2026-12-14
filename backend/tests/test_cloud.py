"""Облако (M9): токен доступа, CORS для сайта на другом адресе, выключатель расписания и бота."""

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings

SITE = "https://example.github.io"


@pytest.fixture
def cloud(data_dir, monkeypatch):
    monkeypatch.setenv("GC_API_TOKEN", "s3cret")
    monkeypatch.setenv("GC_CORS_ORIGINS", f"{SITE}/, https://other.example")
    get_settings.cache_clear()
    import importlib

    import app.main as main

    main = importlib.reload(main)  # CORS читает настройки при создании приложения
    main.app.state.enable_scheduler = False
    with TestClient(main.app) as c:
        yield c
    get_settings.cache_clear()
    importlib.reload(main)


def test_token_required_and_cors_headers_on_401(cloud):
    r = cloud.get("/api/settings", headers={"Origin": SITE})
    assert r.status_code == 401 and r.headers["access-control-allow-origin"] == SITE
    ok = cloud.get("/api/settings", headers={"Origin": SITE, "Authorization": "Bearer s3cret"})
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == SITE
    assert cloud.get("/api/health").status_code == 200  # проверка Fly — без токена


def test_preflight_passes_without_token(cloud):
    r = cloud.options("/api/plan/coach", headers={"Origin": SITE, "Access-Control-Request-Method": "POST",
                                                  "Access-Control-Request-Headers": "authorization,content-type"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == SITE
    bad = cloud.options("/api/plan", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert bad.headers.get("access-control-allow-origin") is None


def test_scheduler_switch_off_keeps_bot_and_sync_quiet(data_dir, monkeypatch):
    monkeypatch.setenv("GC_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("GC_TELEGRAM_BOT_TOKEN", "123:x")
    get_settings.cache_clear()
    from app.main import app
    from app.notify import telegram

    started = []
    monkeypatch.setattr(telegram, "start", lambda: started.append(1))
    app.state.enable_scheduler = True
    with TestClient(app):
        pass
    app.state.enable_scheduler = False
    assert started == []
