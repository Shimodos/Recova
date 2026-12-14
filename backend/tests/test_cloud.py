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


def _activities_with_fit(ids_paths: dict[int, str]) -> None:
    from datetime import date, datetime, timezone

    from sqlmodel import Session

    from app import db
    from app.models import Activity

    with Session(db.get_engine()) as s:
        for i, rel in ids_paths.items():
            s.add(Activity(id=i, sport="running", start_time_utc=datetime(2026, 12, 1, 8, tzinfo=timezone.utc),
                           local_date=date(2026, 12, 1), source="api", fit_path=rel))
        s.commit()


def test_fit_endpoint_serves_file_with_token(cloud, data_dir):
    _activities_with_fit({7: "fit/7.fit", 8: "fit/8.fit"})
    (data_dir / "fit").mkdir()
    (data_dir / "fit" / "7.fit").write_bytes(b"FIT7")
    auth = {"Authorization": "Bearer s3cret"}
    assert cloud.get("/api/activities/7/fit").status_code == 401
    r = cloud.get("/api/activities/7/fit", headers=auth)
    assert r.status_code == 200 and r.content == b"FIT7" and "7.fit" in r.headers["content-disposition"]
    assert cloud.get("/api/activities/8/fit", headers=auth).status_code == 404  # в базе есть, файла нет
    assert cloud.get("/api/activities/9/fit", headers=auth).status_code == 404


def test_pull_fit_downloads_only_missing_and_stays_inside_data_dir(data_dir):
    from app import backup

    _activities_with_fit({1: "fit/1.fit", 2: "fit/2.fit", 3: "../escape.fit", 4: "fit/4.fit"})
    (data_dir / "fit").mkdir()
    (data_dir / "fit" / "1.fit").write_bytes(b"old")
    asked = []

    def fetch(i: int) -> bytes:
        asked.append(i)
        if i == 4:
            raise OSError("сеть")
        return f"FIT{i}".encode()

    assert backup.pull_fit(fetch) == {"downloaded": 1, "failed": 1}
    assert sorted(asked) == [2, 4]  # 1 уже есть, 3 — путь вне data_dir
    assert (data_dir / "fit" / "2.fit").read_bytes() == b"FIT2"
    assert (data_dir / "fit" / "1.fit").read_bytes() == b"old"
    assert not (data_dir.parent / "escape.fit").exists() and not list((data_dir / "fit").glob("*.part"))


def test_pull_fit_skipped_without_cloud_settings(data_dir):
    from app import backup

    assert backup.pull_fit() == {"skipped": 1}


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
