"""M5: сборка Garmin workout JSON и отправка тренировок плана в календарь Garmin (на фейковом клиенте)."""

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.garmin.client import GarminError
from app.models import PlannedWorkout
from app.watch.push import CLEANUP_AFTER_DAYS, push_upcoming, workout_fit
from app.watch.workout_json import PUSH_TYPES, WorkoutBuildError, build_workout

HR = {"type": "hr", "low": 134, "high": 148}
PACE = {"type": "pace", "from_s_per_km": 300, "to_s_per_km": 310}


def _pw(**kw) -> PlannedWorkout:
    base = dict(plan_id=1, date=date(2026, 12, 16), week=1, phase="build", type="intervals", title="Интервалы 5×1000 м",
                description="разминка, 5×1000, заминка", target_duration_s=3000)
    return PlannedWorkout(**{**base, **kw})


def _dist(v: float) -> dict:
    return {"endCondition": {"conditionTypeId": 3, "conditionTypeKey": "distance", "displayOrder": 3, "displayable": True},
            "endConditionValue": v}


def test_build_intervals_matches_reference():
    w = _pw(structure=[
        {"kind": "warmup", "distance_m": 2000, "target": HR},
        {"kind": "repeat", "count": 5, "steps": [{"kind": "interval", "distance_m": 1000, "target": PACE},
                                                  {"kind": "recovery", "distance_m": 400, "target": HR}]},
        {"kind": "cooldown", "distance_m": 2000, "target": HR},
    ])
    hr_t = {"targetType": {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 1},
            "targetValueOne": 134.0, "targetValueTwo": 148.0}
    pace_t = {"targetType": {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone", "displayOrder": 1},
              "targetValueOne": round(1000 / 310, 4), "targetValueTwo": round(1000 / 300, 4)}
    step = lambda order, tid, key, disp, dist, tgt: {  # noqa: E731
        "type": "ExecutableStepDTO", "stepOrder": order,
        "stepType": {"stepTypeId": tid, "stepTypeKey": key, "displayOrder": disp}, **_dist(dist), **tgt}
    expected = {
        "workoutName": "16.12 Интервалы 5×1000 м",
        "description": "разминка, 5×1000, заминка",
        "sportType": {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
        "estimatedDurationInSecs": 3000,
        "author": {},
        "workoutSegments": [{
            "segmentOrder": 1,
            "sportType": {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
            "workoutSteps": [
                step(1, 1, "warmup", 1, 2000.0, hr_t),
                {"type": "RepeatGroupDTO", "stepOrder": 2,
                 "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6},
                 "numberOfIterations": 5,
                 "workoutSteps": [step(3, 3, "interval", 3, 1000.0, pace_t), step(4, 4, "recovery", 4, 400.0, hr_t)],
                 "endCondition": {"conditionTypeId": 7, "conditionTypeKey": "iterations", "displayOrder": 7, "displayable": False},
                 "endConditionValue": 5.0, "smartRepeat": False},
                step(5, 2, "cooldown", 2, 2000.0, hr_t),
            ],
        }],
    }
    assert build_workout(w) == expected


def test_pace_target_slow_is_lower_bound():
    body = build_workout(_pw(type="tempo", structure=[{"kind": "run", "distance_m": 6000, "target": PACE}]))
    s = body["workoutSegments"][0]["workoutSteps"][0]
    assert s["stepType"]["stepTypeKey"] == "interval"
    assert s["targetValueOne"] < s["targetValueTwo"]  # м/с: 3,23 (6:10/км) < 3,33 (5:00/км)
    assert abs(1000 / s["targetValueOne"] - 310) < 0.1


@pytest.mark.parametrize("bad, msg", [
    (dict(type="strength"), "не отправляется"),
    (dict(structure=None), "нет шагов"),
    (dict(structure=[{"kind": "swim", "distance_m": 100}]), "неизвестный шаг"),
    (dict(structure=[{"kind": "run", "distance_m": 0}]), "без дистанции"),
    (dict(structure=[{"kind": "repeat", "count": 0, "steps": []}]), "повтор"),
])
def test_build_rejects_bad_input(bad, msg):
    kw = {"structure": [{"kind": "run", "distance_m": 1000, "target": HR}], **bad}
    with pytest.raises(WorkoutBuildError, match=msg):
        build_workout(_pw(**kw))


# ---------------------------------------------------------------- отправка


class FakeGarmin:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.library: dict[int, dict] = {}
        self.calendar: dict[int, tuple[int, str]] = {}
        self._next = 1000
        self.fail_upload_names: set[str] = set()
        self.missing: set[int] = set()

    def upload_workout(self, body):
        self.calls.append(("upload", body["workoutName"]))
        if any(n in body["workoutName"] for n in self.fail_upload_names):
            raise GarminError("workout_upload: 400 Bad Request")
        self._next += 1
        self.library[self._next] = body
        return {"workoutId": self._next, "workoutName": body["workoutName"]}

    def schedule_workout(self, workout_id, cdate):
        self.calls.append(("schedule", workout_id, cdate))
        self._next += 1
        self.calendar[self._next] = (workout_id, cdate)
        return {"workoutScheduleId": self._next, "calendarDate": cdate}

    def unschedule_workout(self, schedule_id):
        self.calls.append(("unschedule", schedule_id))
        if schedule_id in self.missing:
            raise GarminError("workout_unschedule: 404 Not Found")
        self.calendar.pop(schedule_id)

    def delete_workout(self, workout_id):
        self.calls.append(("delete", workout_id))
        if workout_id in self.missing:
            raise GarminError("workout_delete: 404 Not Found")
        self.library.pop(workout_id)

    def download_workout_fit(self, workout_id):
        self.calls.append(("fit", workout_id))
        return b".FIT" + str(workout_id).encode()


@pytest.fixture
def api(data_dir):
    from app.main import app

    app.state.enable_scheduler = False
    with TestClient(app) as c:
        yield c


def _make_plan(api) -> list[PlannedWorkout]:
    race = datetime.now(get_settings().tz).date() + timedelta(weeks=20)
    assert api.put("/api/settings", json={"race_date": race.isoformat(), "run_days": [1, 3, 5, 6], "long_run_day": 6,
                                          "strength_days": [0]}).status_code == 200
    assert api.post("/api/plan").status_code == 200
    with Session(get_engine()) as s:
        plan_id = api.get("/api/plan").json()["plan"]["id"]
        return list(s.exec(select(PlannedWorkout).where(PlannedWorkout.plan_id == plan_id).order_by(PlannedWorkout.date)).all())


def _window(ws: list[PlannedWorkout], on: date, days: int = 7) -> list[PlannedWorkout]:
    return [w for w in ws if on <= w.date < on + timedelta(days=days) and w.type in PUSH_TYPES]


def test_push_window_then_idempotent(api):
    ws = _make_plan(api)
    on = ws[0].date
    expect = _window(ws, on)
    assert expect, "в первой неделе плана должны быть беговые"
    g = FakeGarmin()
    with Session(get_engine()) as s:
        st = push_upcoming(s, g, on)
        assert st["uploaded"] == len(expect) and not st["errors"]
        assert sorted(d for _, d in g.calendar.values()) == sorted(w.date.isoformat() for w in expect)
        rows = s.exec(select(PlannedWorkout).where(PlannedWorkout.garmin_workout_id.is_not(None))).all()  # type: ignore[union-attr]
        assert {r.id for r in rows} == {w.id for w in expect}
        assert all(r.status == "pushed" and r.garmin_schedule_id and r.garmin_pushed_version == r.version for r in rows)
        # силовая и отдых на часы не уходят
        assert not any(w.type in ("strength", "rest", "cross") for w in rows)

        calls = len(g.calls)
        st2 = push_upcoming(s, g, on)
        assert st2["unchanged"] == len(expect) and st2["uploaded"] == 0 and len(g.calls) == calls

    plan = api.get("/api/plan").json()["plan"]
    on_watch = [w for wk in plan["weeks"] for w in wk["workouts"] if w["on_watch"]]
    assert len(on_watch) == len(expect)


def test_changed_workout_is_replaced(api):
    ws = _make_plan(api)
    on = ws[0].date
    g = FakeGarmin()
    with Session(get_engine()) as s:
        push_upcoming(s, g, on)
        w = s.exec(select(PlannedWorkout).where(PlannedWorkout.garmin_workout_id.is_not(None))).first()  # type: ignore[union-attr]
        old_wid, old_sid = w.garmin_workout_id, w.garmin_schedule_id
        w.version += 1
        w.status = "modified"
        s.add(w)
        s.commit()
        st = push_upcoming(s, g, on)
        assert st["replaced"] == 1 and not st["errors"]
        assert ("unschedule", old_sid) in g.calls and ("delete", old_wid) in g.calls
        s.refresh(w)
        assert w.garmin_workout_id != old_wid and w.status == "pushed" and w.garmin_pushed_version == w.version
        assert old_wid not in g.library and len(g.library) == len(g.calendar)


def test_past_cleanup_and_window_shift(api):
    ws = _make_plan(api)
    on = ws[0].date
    g = FakeGarmin()
    with Session(get_engine()) as s:
        push_upcoming(s, g, on)
        later = on + timedelta(days=7 + CLEANUP_AFTER_DAYS)
        st = push_upcoming(s, g, later)
        gone = [w for w in _window(ws, on) if w.date <= later - timedelta(days=CLEANUP_AFTER_DAYS)]
        assert st["removed"] == len(gone)
        live = s.exec(select(PlannedWorkout).where(PlannedWorkout.garmin_workout_id.is_not(None))).all()  # type: ignore[union-attr]
        assert {w.id for w in live} == {w.id for w in _window(ws, later)} | {
            w.id for w in _window(ws, on) if w.date > later - timedelta(days=CLEANUP_AFTER_DAYS)}
        # в Garmin осталось ровно то, что числится у нас
        assert set(g.library) == {w.garmin_workout_id for w in live}


def test_new_plan_removes_old_plan_workouts(api):
    ws = _make_plan(api)
    on = ws[0].date
    g = FakeGarmin()
    with Session(get_engine()) as s:
        push_upcoming(s, g, on)
        first = set(g.library)
    ws2 = _make_plan(api)
    with Session(get_engine()) as s:
        st = push_upcoming(s, g, on)
        assert st["removed"] == len(first)
        assert not first & set(g.library)
        assert st["uploaded"] == len(_window(ws2, on))


def test_errors_do_not_stop_other_workouts_and_404_means_gone(api):
    ws = _make_plan(api)
    on = ws[0].date
    expect = _window(ws, on)
    g = FakeGarmin()
    g.fail_upload_names = {expect[0].title}
    with Session(get_engine()) as s:
        st = push_upcoming(s, g, on)
        assert len(st["errors"]) == sum(1 for w in expect if w.title == expect[0].title)
        assert st["uploaded"] == len(expect) - len(st["errors"])
        # пользователь удалил тренировку в Garmin Connect руками → 404 при уборке не ошибка
        w = s.exec(select(PlannedWorkout).where(PlannedWorkout.garmin_workout_id.is_not(None))).first()  # type: ignore[union-attr]
        g.missing = {w.garmin_workout_id, w.garmin_schedule_id}
        g.fail_upload_names = set()
        st2 = push_upcoming(s, g, on + timedelta(days=30))
        assert not st2["errors"]
        s.refresh(w)
        assert w.garmin_workout_id is None and w.status == "planned"


def test_fit_fallback_uses_temporary_copy(api):
    ws = _make_plan(api)
    w = _window(ws, ws[0].date)[0]
    g = FakeGarmin()
    with Session(get_engine()) as s:
        data, name = workout_fit(s, g, w.id)
        assert data.startswith(b".FIT") and name.endswith(".fit")
        assert [c[0] for c in g.calls] == ["upload", "fit", "delete"] and not g.library
        push_upcoming(s, g, w.date)
        g.calls.clear()
        workout_fit(s, g, w.id)
        assert [c[0] for c in g.calls] == ["fit"]  # уже на часах — качаем её


def test_settings_watch_push_and_endpoints(api):
    assert api.put("/api/settings", json={"watch_push": "sometimes"}).status_code == 400
    assert api.put("/api/settings", json={"watch_push": "auto"}).status_code == 200
    assert api.get("/api/settings").json()["settings"]["watch_push"] == "auto"
    # без входа в Garmin кнопка честно отказывает
    r = api.post("/api/plan/push")
    assert r.status_code == 409 and "login" in r.json()["detail"]
    assert api.get("/api/sync/runs?kind=watch").json() == []
