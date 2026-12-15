"""План в базе: настройки, сохранение, план/факт, перенос, флаг пропусков — через API."""

from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.models import Activity, AthleteSettings, PlannedWorkout


@pytest.fixture
def client(data_dir):
    from app.main import app

    app.state.enable_scheduler = False
    with TestClient(app) as c:
        yield c


def _today() -> date:
    return datetime.now(get_settings().tz).date()


def _race(weeks=20) -> date:
    return _today() + timedelta(weeks=weeks)


def _spec(weeks=20, **extra) -> dict:
    """Выбор в мастере: марафон «добежать» к дате через weeks недель."""
    return {"distance": "m", "race_date": _race(weeks).isoformat(), **extra}


def _setup(client, **extra):
    body = {"run_days": [1, 3, 5, 6], "long_run_day": 6, "strength_days": [0], **extra}
    r = client.put("/api/settings", json=body)
    assert r.status_code == 200, r.text


def test_settings_roundtrip_and_validation(client):
    _setup(client, long_run_max_share=0.4)
    s = client.get("/api/settings").json()
    assert s["settings"]["long_run_max_share"] == 0.4
    assert not {"race_date", "race_goal_time_s", "race_mode", "race_name"} & set(s["settings"])  # забег задаётся в мастере
    assert "weekly_km_4w" in s["form"]
    assert client.put("/api/settings", json={"run_days": [9]}).status_code == 400
    assert client.put("/api/settings", json={"long_run_max_share": 0.9}).status_code == 400


def test_plan_is_created_only_from_the_wizard(client):
    _setup(client)
    assert client.post("/api/plan/preview").status_code == 422  # без выбора в мастере плана нет
    assert client.post("/api/plan", content=b"").status_code == 422
    assert client.get("/api/plan").json()["plan"] is None


def test_preview_save_and_view(client):
    _setup(client)
    prev = client.post("/api/plan/preview", json=_spec()).json()
    assert prev["weeks"] and prev["race_date"] == _race().isoformat()
    plan = client.post("/api/plan", json=_spec()).json()
    assert plan["weeks"][-1]["workouts"][-1]["type"] in ("race", "easy") or any(w["type"] == "race" for w in plan["weeks"][-1]["workouts"])
    assert client.get("/api/plan").json()["plan"]["id"] == plan["id"]
    # новый план деактивирует старый
    plan2 = client.post("/api/plan", json=_spec()).json()
    assert plan2["id"] != plan["id"]


def test_match_done_changed_skipped(client):
    _setup(client)
    client.post("/api/plan", json=_spec())
    t = _today()
    with Session(get_engine()) as s:
        ws = s.exec(select(PlannedWorkout).where(PlannedWorkout.type.in_(["easy", "long"]))).all()  # type: ignore[attr-defined]
        # переносим три беговые тренировки в прошлое «руками», как будто план начался раньше
        w_done, w_changed, w_skip = ws[:3]
        for w, d in ((w_done, t - timedelta(days=3)), (w_changed, t - timedelta(days=2)), (w_skip, t - timedelta(days=1))):
            w.date = d
            s.add(w)
        s.add(Activity(id=1, sport="running", start_time_utc=datetime.now(timezone.utc), local_date=t - timedelta(days=3), distance_m=w_done.target_distance_m * 1.1, source="api"))
        s.add(Activity(id=2, sport="running", start_time_utc=datetime.now(timezone.utc), local_date=t - timedelta(days=2), distance_m=w_changed.target_distance_m * 2, source="api"))
        s.commit()
        ids = (w_done.id, w_changed.id, w_skip.id)
    client.get("/api/plan")
    with Session(get_engine()) as s:
        st = [s.get(PlannedWorkout, i).status for i in ids]
    assert st == ["done", "changed", "skipped"]


def test_move_validation(client):
    _setup(client)
    plan = client.post("/api/plan", json=_spec()).json()
    # неделя с интенсивной, длинной и лёгкой: двигаем интенсивную на день рядом с длинной, лёгкую — на свободный
    for wk in plan["weeks"]:
        hard = [w for w in wk["workouts"] if w["hard"] and w["type"] != "race"]
        long = [w for w in wk["workouts"] if w["type"] == "long"]
        if hard and long and any(w["type"] == "easy" for w in wk["workouts"]):
            break
    else:
        pytest.skip("в плане нет недели с интенсивной и длинной")
    long_day = date.fromisoformat(long[0]["date"])
    r = client.patch(f"/api/plan/workouts/{hard[0]['id']}", json={"date": (long_day - timedelta(days=1)).isoformat()})
    assert r.status_code == 409 and r.json()["detail"]["problems"]
    easy = next(w for w in wk["workouts"] if w["type"] == "easy")
    free = next(
        date.fromisoformat(wk["start"]) + timedelta(days=k)
        for k in range(7)
        if (date.fromisoformat(wk["start"]) + timedelta(days=k)).isoformat() not in {w["date"] for w in wk["workouts"] if w["type"] not in ("strength", "cross")}
    )
    r = client.patch(f"/api/plan/workouts/{easy['id']}", json={"date": free.isoformat()})
    assert r.status_code == 200 and r.json()["status"] == "modified"


def test_missed_workouts_flag(client):
    _setup(client)
    client.post("/api/plan", json=_spec())
    t = _today()
    with Session(get_engine()) as s:
        ws = s.exec(select(PlannedWorkout).where(PlannedWorkout.type == "easy")).all()
        for k, w in enumerate(ws[:2]):
            w.date = t - timedelta(days=2 - k)
            s.add(w)
        s.commit()
    client.get("/api/plan")  # сопоставление → skipped
    flags = {f["key"]: f["active"] for f in client.get("/api/today").json()["readiness"]["flags"]}
    assert flags["missed_workouts"] is True


def test_today_shows_planned_workout(client):
    _setup(client)
    client.post("/api/plan", json=_spec())
    t = _today()
    with Session(get_engine()) as s:
        w = s.exec(select(PlannedWorkout).where(PlannedWorkout.type == "long")).first()
        w.date = t
        s.add(w)
        s.commit()
        s.get(AthleteSettings, 1)
    today = client.get("/api/today").json()
    assert any(x["type"] == "long" for x in today["planned_workouts"])


def _runs(weekdays_by_week: list[list[tuple[int, float]]]) -> None:
    """Пробежки за прошлые недели: [(день недели, км), ...] на неделю, от недавней к давней."""
    t = _today()
    monday = t - timedelta(days=t.weekday())
    n = 0
    with Session(get_engine()) as s:
        for k, week in enumerate(weekdays_by_week, start=1):
            for wd, km in week:
                day = monday - timedelta(weeks=k) + timedelta(days=wd)
                n += 1
                s.add(Activity(id=900000 + n, sport="running", local_date=day, start_time_utc=datetime(day.year, day.month, day.day, 8, tzinfo=timezone.utc),
                               start_time_local=datetime(day.year, day.month, day.day, 9), distance_m=km * 1000, duration_s=km * 400, avg_pace_s_per_km=400, avg_hr=140,
                               source="api"))
        s.commit()


def test_run_days_from_history(client):
    _runs([[(1, 6), (3, 6), (5, 10)]] * 8)  # вт, чт, сб — сб самая длинная
    st = client.get("/api/settings").json()["settings"]
    assert st["run_days_auto"] and st["run_days"] == [1, 3, 5] and st["long_run_day"] == 5
    m = client.get("/api/plan/options", params={"distance": "m"}).json()
    assert len(m["run_days"]) == 4 and {1, 3, 5} <= set(m["run_days"]) and m["long_run_day"] == 5  # марафону нужен 4-й день


def test_wizard_options_preview_and_save(client):
    _runs([[(1, 6), (3, 6), (6, 10)]] * 8)
    with Session(get_engine()) as s:
        from app.models import Metrics

        s.add(Metrics(date=_today() - timedelta(days=1), race_pred_5k_s=1572, race_pred_10k_s=3300, race_pred_hm_s=7604, race_pred_m_s=16914, vo2max_running=47.1))
        s.commit()
    o = client.get("/api/plan/options", params={"distance": "hm"}).json()
    assert o["prediction_s"] == 7604 and o["form"]["vo2max"] == 47.1
    keys = [x["key"] for x in o["options"]]
    assert keys == ["comfort", "forecast", "push", "finish"]
    by = {x["key"]: x for x in o["options"]}
    assert by["forecast"]["goal_time_s"] == 7620 and by["comfort"]["goal_time_s"] > 7620 > by["push"]["goal_time_s"]
    assert all(x["ok"] and date.fromisoformat(x["race_date"]).weekday() == 6 for x in o["options"])
    custom = client.get("/api/plan/options", params={"distance": "hm", "goal_time_s": 6900}).json()
    assert any(x["key"] == "custom" and x["goal_time_s"] == 6900 for x in custom["options"])

    spec = {"distance": "hm", "goal_time_s": 7620, "race_name": "Berlin"}
    prev = client.post("/api/plan/preview", json=spec).json()
    assert prev["distance"] == "hm" and prev["race_date"] == by["forecast"]["race_date"] and prev["auto_target"]
    plan = client.post("/api/plan", json=spec).json()
    assert plan["name"] == "Berlin" and plan["distance"] == "hm" and plan["goal_time_s"] == 7620
    race = [w for wk in plan["weeks"] for w in wk["workouts"] if w["type"] == "race"]
    assert race[0]["title"] == "Полумарафон" and race[0]["km"] == 21.1

    fixed = (_today() + timedelta(weeks=5)).isoformat()  # к дате: срок короткий — предупреждение, но план строится
    r = client.get("/api/plan/options", params={"distance": "hm", "race_date": fixed}).json()
    assert all(x["race_date"] == fixed for x in r["options"])
    assert client.post("/api/plan/preview", json={"distance": "trail"}).status_code == 400
    assert client.post("/api/plan/preview", json={"distance": "hm", "race_date": "2020-01-01"}).status_code == 400


def test_coach_picks_the_date_and_start_respects_the_setting(client):
    assert client.put("/api/settings", json={"plan_start": "28.12.2026"}).status_code == 400
    not_before = _today() + timedelta(days=17)
    r = client.put("/api/settings", json={"plan_start": not_before.isoformat(), "long_run_max_share": 0.5})
    assert r.status_code == 200, r.text
    spec = {"distance": "m"}  # дата забега не задана — её выбирает тренер
    prev = client.post("/api/plan/preview", json=spec).json()
    start = date.fromisoformat(prev["start"])
    assert start.weekday() == 0 and not_before <= start < not_before + timedelta(days=7)
    assert date.fromisoformat(prev["race_date"]).weekday() == 6 and "нед." in prev["auto_target"]
    plan = client.post("/api/plan", json=spec).json()
    assert plan["inputs"]["auto_target"] == prev["auto_target"] and plan["race_date"] == prev["race_date"]
