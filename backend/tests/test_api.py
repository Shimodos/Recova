import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from tests import fixtures as fx


@pytest.fixture
def client(data_dir):
    from app.importers.garmin_export import import_export
    from app.main import app

    path = data_dir / "export.zip"
    path.write_bytes(fx.build_export_zip())
    import_export(path, with_fit=False, progress=lambda _m: None)
    app.state.enable_scheduler = False
    with TestClient(app) as c:
        yield c


def test_list_and_filter(client):
    r = client.get("/api/activities").json()
    assert r["total"] == 2
    assert r["items"][0]["id"] == 24000000001  # новые сверху
    assert "raw_json" not in r["items"][0]
    r = client.get("/api/activities", params={"sport": "strength_training"}).json()
    assert [i["sport"] for i in r["items"]] == ["strength_training"]


def test_detail_and_404(client):
    a = client.get("/api/activities/24000000001").json()
    assert a["laps"] == [] and a["has_fit"] is False
    assert client.get("/api/activities/1").status_code == 404


def test_status_without_login(client):
    s = client.get("/api/status").json()
    assert s["garmin_logged_in"] is False and s["activities"] == 2
    assert client.post("/api/sync").status_code == 409


def test_today_and_form(client):
    t = client.get("/api/today").json()
    assert {"readiness", "load", "activities_today", "proposals"} <= set(t)
    assert len(t["readiness"]["components"]) == 5
    week = t["readiness_week"]  # 7 дней, от старых к новым, последний — сегодня
    assert len(week) == 7 and week[-1]["date"] == t["date"] and week[0]["date"] < week[-1]["date"]
    assert week[-1]["components"] == t["readiness"]["components"]
    f = client.get("/api/form", params={"days": 30}).json()
    assert {"load", "health", "weekly_km", "garmin_check"} <= set(f)
    assert len(f["health"]) == 30
    assert client.get("/api/form", params={"days": 5}).status_code == 400


def test_adjustment_decision(client):
    from sqlmodel import Session

    from app.db import get_engine
    from app.models import Adjustment

    with Session(get_engine()) as s:
        s.add(Adjustment(reason="тест", changes=[{"action": "replace"}], source="mcp"))
        s.commit()
    adj_id = client.get("/api/today").json()["proposals"][0]["id"]
    r = client.post(f"/api/adjustments/{adj_id}/decision", json={"decision": "reject"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert client.post(f"/api/adjustments/{adj_id}/decision", json={"decision": "accept"}).status_code == 409
    assert client.get("/api/today").json()["proposals"] == []


def test_token_guard(client, monkeypatch):
    monkeypatch.setenv("GC_API_TOKEN", "secret")
    get_settings.cache_clear()
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/activities").status_code == 401
    assert client.get("/api/activities", headers={"Authorization": "Bearer secret"}).status_code == 200
