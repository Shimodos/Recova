"""Календарь Garmin: шаги тренировок, занятость календаря, начало плана, наложения при отправке на часы, «Сегодня»."""

from datetime import date, datetime, timedelta, timezone

from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.garmin.calendar import busy_until, months, parse_steps
from app.models import Activity, GarminCalendarItem, PlannedWorkout
from app.watch.push import push_upcoming
from tests.test_watch import FakeGarmin, _make_plan, _window, api  # noqa: F401 — api — фикстура


def _today() -> date:
    return datetime.now(get_settings().tz).date()


def _item(id_: int, d: date, kind: str = "workout", title: str = "Лёгкая пробежка", **kw) -> GarminCalendarItem:
    return GarminCalendarItem(id=id_, date=d, item_type=kind, title=title, **kw)


def _add(*items: GarminCalendarItem) -> None:
    with Session(get_engine()) as s:
        for i in items:
            s.merge(i)
        s.commit()


def test_months_window_crosses_year():
    m = months(date(2026, 12, 12))
    assert m[0] == (2026, 11) and m[1] == (2026, 12) and m[2] == (2027, 1) and m[-1] == (2027, 12) and len(m) == 14


def test_parse_steps_targets_and_repeats():
    steps = parse_steps([
        {"type": "ExecutableStepDTO", "stepOrder": 1, "stepType": {"stepTypeKey": "warmup"}, "endCondition": {"conditionTypeKey": "lap.button"}},
        {"type": "RepeatGroupDTO", "stepOrder": 2, "stepType": {"stepTypeKey": "repeat"}, "numberOfIterations": 6, "workoutSteps": [
            {"type": "ExecutableStepDTO", "stepOrder": 3, "stepType": {"stepTypeKey": "interval"}, "endCondition": {"conditionTypeKey": "time"},
             "endConditionValue": 20.0, "targetType": {"workoutTargetTypeKey": "pace.zone"}, "targetValueOne": 3.0303, "targetValueTwo": 3.3333},
            {"type": "ExecutableStepDTO", "stepOrder": 4, "stepType": {"stepTypeKey": "recovery"}, "endCondition": {"conditionTypeKey": "distance"},
             "endConditionValue": 400.0, "targetType": {"workoutTargetTypeKey": "heart.rate.zone"}, "zoneNumber": 2},
        ]},
    ])
    assert steps[0] == {"kind": "warmup", "label": "Разминка", "end": "до нажатия кнопки"}
    assert steps[1]["label"] == "Повторить 6 раз"
    assert steps[1]["steps"][0] == {"kind": "interval", "label": "Бег", "end": "0:20", "target": "темп 5:00–5:30/км"}
    assert steps[1]["steps"][1] == {"kind": "recovery", "label": "Восстановление", "end": "0.4 км", "target": "пульс в зоне 2"}


def test_busy_until_race_plus_recovery_and_ignores_ours(data_dir):
    t = _today()
    with Session(get_engine()) as s:
        assert busy_until(s, t) == (None, None)
    _add(_item(1, t + timedelta(days=3)), _item(2, t + timedelta(days=7), "event", "План Полумарафон", is_race=True),
         _item(3, t + timedelta(days=30), ours=True))  # наша загрузка не занимает календарь
    with Session(get_engine()) as s:
        busy, why = busy_until(s, t)
    assert busy == t + timedelta(days=14) and "План Полумарафон" in why and "восстановления" in why


def test_plan_starts_after_garmin_plan(api):
    t = _today()
    race = t + timedelta(days=7)
    _add(_item(1, t), _item(2, race, "event", "План Полумарафон", is_race=True))
    free = race + timedelta(days=8)
    first_free_monday = free + timedelta(days=(7 - free.weekday()) % 7)
    o = api.get("/api/plan/options", params={"distance": "m"}).json()
    assert o["start"] == first_free_monday.isoformat() and "План Полумарафон" in o["start_note"]
    # своя дата «начать не раньше» раньше — всё равно после плана Garmin
    prev = api.post("/api/plan/preview", json={"distance": "m", "start": t.isoformat()}).json()
    assert prev["start"] == first_free_monday.isoformat() and prev["start_note"]


def test_push_skips_days_taken_by_garmin(api):
    ws = _make_plan(api)
    on = ws[0].date
    expect = _window(ws, on)
    g = FakeGarmin()
    with Session(get_engine()) as s:
        assert push_upcoming(s, g, on)["uploaded"] == len(expect)
    # потом в Garmin появилась чужая тренировка в день нашей: наша уходит с часов и больше не отправляется
    clash_day = expect[0].date
    _add(_item(10, clash_day, title="Повторы махового бега", plan_id=77))
    with Session(get_engine()) as s:
        st = push_upcoming(s, g, on)
        assert st["removed"] == 1 and st["conflicts"] == 1 and "Повторы махового бега" in st["errors"][0]
        w = s.get(PlannedWorkout, expect[0].id)
        assert w.garmin_workout_id is None and w.status == "planned"
        assert clash_day.isoformat() not in {d for _, d in g.calendar.values()}
        assert push_upcoming(s, g, on)["conflicts"] == 1  # и при следующей отправке тоже


def test_today_shows_garmin_workout_done_and_next_race(api):
    t = _today()
    _add(_item(1, t, title="Прогрессирующая пробежка", plan_id=77, workout_id=555, sport="running",
               details={"description": "Разминка, бег, заминка.", "steps": [{"kind": "warmup", "label": "Разминка", "end": "5:00"}]}),
         _item(2, t + timedelta(days=7), "event", "План Полумарафон", is_race=True, details={"distance_km": 21.1}))
    today = api.get("/api/today").json()
    assert [w["title"] for w in today["garmin_workouts"]] == ["Прогрессирующая пробежка"]
    assert today["garmin_workouts"][0]["from_plan"] and today["garmin_workouts"][0]["done"] is None
    assert today["next_race"]["title"] == "План Полумарафон" and today["next_race"]["days_left"] == 7
    with Session(get_engine()) as s:  # пробежали по этой тренировке — «выполнена»
        s.add(Activity(id=42, sport="running", source="api", local_date=t, start_time_utc=datetime(t.year, t.month, t.day, 8, tzinfo=timezone.utc),
                       start_time_local=datetime(t.year, t.month, t.day, 9), distance_m=8000, duration_s=3100, garmin_workout_id=555))
        s.commit()
    done = api.get("/api/today").json()["garmin_workouts"][0]["done"]
    assert done and done["id"] == 42


def test_calendar_rows_roundtrip(data_dir):
    _add(_item(5, _today(), details={"steps": []}))
    with Session(get_engine()) as s:
        assert [r.id for r in s.exec(select(GarminCalendarItem)).all()] == [5]
