"""MCP-инструменты через настоящий клиент SDK, подключённый к серверу в процессе."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from mcp import Client
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.importers.garmin_export import import_export
from app.mcp_server import mcp
from app.models import Activity, Adjustment, DailyHealth
from tests import fixtures as fx

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def db(data_dir):
    path = data_dir / "export.zip"
    path.write_bytes(fx.build_export_zip())
    import_export(path, with_fit=False, progress=lambda _m: None)
    # свежая пробежка и 10 дней здоровья, чтобы «последние N дней» что-то находили
    today = datetime.now(get_settings().tz).date()
    with Session(get_engine()) as s:
        s.add(Activity(id=1, sport="running", name="Today", start_time_utc=datetime.now(timezone.utc), local_date=today, distance_m=10000, duration_s=3000, avg_pace_s_per_km=300, training_load=90, source="api"))
        for i in range(1, 11):
            s.merge(DailyHealth(date=today - timedelta(days=i), hrv_night_avg=50 + (i % 3), resting_hr=50 + (i % 2), sleep_s=7 * 3600))
        s.merge(DailyHealth(date=today, hrv_night_avg=40, resting_hr=56, sleep_s=5 * 3600))
        s.commit()
    return today


async def call(name: str, args: dict | None = None):
    async with Client(mcp) as client:
        return await client.call_tool(name, args or {})


def payload(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


async def test_tools_listed_with_read_only_hints():
    async with Client(mcp) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert {"get_overview", "get_recent_activities", "get_activity", "get_daily_health", "get_load", "get_readiness", "get_plan", "query_sql", "propose_adjustment"} <= set(tools)
    assert tools["get_overview"].annotations.read_only_hint is True
    assert tools["propose_adjustment"].annotations.read_only_hint is False


async def test_overview(db):
    o = payload(await call("get_overview"))
    assert o["activities"]["count"] == 3
    assert o["athlete"]["lthr"] == 167


async def test_recent_and_detail(db):
    recent = payload(await call("get_recent_activities", {"days": 1, "sport": "running_all"}))
    assert [a["id"] for a in recent] == [1]
    assert recent[0]["pace_per_km"] == "5:00" and recent[0]["km"] == 10.0
    detail = payload(await call("get_activity", {"activity_id": 24000000001}))
    assert detail["pace_per_km"] == "6:59"
    assert [z["zone"] for z in detail["hr_zones"]][:3] == ["below_z1", "z1", "z2"]


async def test_readiness_baseline(db):
    r = payload(await call("get_readiness", {"date": db.isoformat()}))
    assert r["inputs"]["hrv_baseline"]["n"] == 10
    assert r["inputs"]["hrv_z"] < -2  # 40 против базы ~51
    assert r["inputs"]["resting_hr_delta"] > 5
    comps = {c["key"]: c for c in r["components"]}
    assert comps["hrv"]["score"] == 0 and comps["sleep"]["value"] == "5.0 ч"
    assert {f["key"] for f in r["flags"] if f["active"]} == {"rhr_high"}
    assert r["index"] is not None and r["advice"]


async def test_trends_tool(db):
    t = payload(await call("get_trends", {"weeks": 4}))
    assert {"aerobic_efficiency", "decoupling_long_runs", "vo2max_marathon", "weekly_run_km", "garmin_check"} <= set(t)


async def test_load_and_weeks(db):
    days = payload(await call("get_load", {"start": db.isoformat(), "end": db.isoformat()}))
    assert len(days) == 1
    assert {k: days[0][k] for k in ("date", "run_km", "activity_load", "active_min")} == {"date": db.isoformat(), "run_km": 10.0, "activity_load": 90.0, "active_min": 50.0}
    weeks = payload(await call("get_weekly_summary", {"weeks": 1}))
    # в текущую неделю может попасть и пробежка из фикстуры архива — проверяем, что сегодняшняя учтена
    assert weeks[0]["run_km"] >= 10.0 and weeks[0]["runs"] >= 1


async def test_bad_date_message_reaches_model(db):
    res = await call("get_daily_health", {"start": "11.12.2026"})
    assert res.is_error
    assert "YYYY-MM-DD" in res.content[0].text


async def test_sql_is_read_only(db):
    ok = payload(await call("query_sql", {"sql": "select count(*) n from activities"}))
    assert ok["rows"] == [[3]]
    for bad in ("delete from activities", "select 1; delete from activities", "with x as (select 1) delete from activities"):
        res = await call("query_sql", {"sql": bad})
        assert res.is_error, bad
    with Session(get_engine()) as s:
        assert len(s.exec(select(Activity)).all()) == 3


async def test_propose_adjustment_only_records(db):
    res = payload(await call("propose_adjustment", {"reason": "HRV ниже базы", "changes": [{"date": db.isoformat(), "action": "replace", "to": "лёгкий бег"}], "date": db.isoformat()}))
    assert res["status"] == "proposed"
    with Session(get_engine()) as s:
        adj = s.exec(select(Adjustment)).one()
        assert adj.source == "mcp" and adj.readiness_snapshot["inputs"]["hrv"] == 40
        assert adj.date == date.fromisoformat(db.isoformat())
