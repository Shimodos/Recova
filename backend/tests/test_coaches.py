"""M8: тренеры — один генератор с разными параметрами, общие правила безопасности."""

from datetime import timedelta

import pytest

from app.planner import generator as g
from app.planner.coaches import COACHES
from app.planner.rules import easy_share, validate_plan
from app.watch.workout_json import build_workout
from tests.test_plan_service import _runs, client  # noqa: F401  (фикстура client)
from tests.test_planner import START, inputs


def _steps(w: g.Workout) -> list[dict]:
    out = []
    for s in w.structure or []:
        out += s["steps"] if s["kind"] == "repeat" else [s]
    return out


def test_classic_is_the_generator_as_before():
    """Классик — прежний генератор: тот же план, что без указания тренера."""
    assert g.generate(inputs()).as_dict() == g.generate(inputs(coach="classic")).as_dict()


@pytest.mark.parametrize("coach", list(COACHES))
@pytest.mark.parametrize("dist,weeks,km", [("m", 19, 17.5), ("m", 30, 35.0), ("hm", 12, 17.5), ("10k", 8, 10.0), ("5k", 8, 25.0)])
@pytest.mark.parametrize("days", [[1, 3, 6], [1, 3, 5, 6], [0, 1, 2, 3, 4, 5, 6]])
def test_every_coach_obeys_common_rules(coach, dist, weeks, km, days):
    race = START + timedelta(weeks=weeks - 1, days=6)
    p = g.generate(inputs(coach=coach, distance=dist, race_date=race, weekly_km_now=km, run_days=days, strength_days=[], cross_days=[]))
    assert validate_plan(p, 0.5) == []
    assert easy_share(p.weeks) >= COACHES[coach].min_easy_share
    races = [x for w in p.weeks for x in w.workouts if x.type == "race"]
    assert len(races) == 1 and races[0].date == race


def test_one_goal_five_different_plans():
    """Цель M8: для одной цели пять тренеров — пять разных планов."""
    shapes = {}
    for key in COACHES:
        p = g.generate(inputs(coach=key, weekly_km_now=25.0))
        shapes[key] = tuple((x.date, x.type, x.title, x.description) for w in p.weeks for x in w.workouts)
    assert len(set(shapes.values())) == len(COACHES)


def test_gentle_grows_slower_with_one_hard_strength_and_bike():
    p = g.generate(inputs(coach="gentle", strength_days=[], cross_days=[], goal_time_s=4 * 3600))
    build = [w for w in p.weeks if w.phase != "taper"]
    assert [w.deload for w in build][:6] == [False, False, True, False, False, True]
    for prev, cur in zip(build, build[1:]):
        if not cur.deload and not prev.deload:
            assert cur.run_km <= prev.run_km * 1.07 + 0.6
    assert all(sum(x.hard for x in w.workouts) <= 1 for w in p.weeks if w.phase != "taper" or not any(x.type == "race" for x in w.workouts))
    for w in p.weeks:
        days = {x.date.weekday(): x.type for x in w.workouts}
        assert sum(x.type == "strength" for x in w.workouts) == 2
        assert sum(x.type == "cross" for x in w.workouts) == 1
        assert days.get(5) != "strength"  # не накануне длинной (вс)
    classic = g.generate(inputs(strength_days=[], cross_days=[], goal_time_s=4 * 3600))
    assert p.reached_km <= classic.reached_km


def test_gentle_strength_on_easy_day_when_no_free_days():
    p = g.generate(inputs(coach="gentle", run_days=[0, 1, 2, 3, 4, 5, 6], strength_days=[], cross_days=[]))
    w = p.weeks[0]
    assert sum(x.type == "strength" for x in w.workouts) == 2 and not any(x.type == "cross" for x in w.workouts)


def test_runwalk_steps_by_time_and_walk_shrinks_to_peak():
    p = g.generate(inputs(coach="runwalk"))
    runs = {}
    for w in p.weeks:
        for x in w.workouts:
            if x.type in ("easy", "long"):
                rep = x.structure[0]
                assert rep["kind"] == "repeat" and [s["kind"] for s in rep["steps"]] == ["run", "walk"]
                assert all("duration_s" in s and "distance_m" not in s for s in rep["steps"])
                assert "target" not in rep["steps"][1]  # у ходьбы цели нет
                runs.setdefault(w.phase, set()).add(rep["steps"][0]["duration_s"])
    assert runs["base"] == {180} and runs["build"] == {300} and runs["specific"] == {480}
    assert all(sum(x.hard for x in w.workouts if x.type != "race") <= 1 for w in p.weeks)
    race = next(x for w in p.weeks for x in w.workouts if x.type == "race")
    assert "ходьба" in race.description


def test_polarized_all_by_hr_and_work_from_base():
    p = g.generate(inputs(coach="polarized", weekly_km_now=25.0))
    targets = {s["target"]["type"] for w in p.weeks for x in w.workouts for s in _steps(x) if s.get("target")}
    assert targets == {"hr"}
    base = [w for w in p.weeks if w.phase == "base" and not w.deload]
    assert any(any(x.hard for x in w.workouts) for w in base)
    assert easy_share(p.weeks) >= 0.80


def test_pace_coach_easy_by_pace_and_long_finish_in_half():
    p = g.generate(inputs(coach="pace", easy_pace_s=410))
    easy = next(x for w in p.weeks for x in w.workouts if x.type == "easy")
    assert easy.structure[0]["target"] == {"type": "pace", "from_s_per_km": 395, "to_s_per_km": 430}
    hm = g.generate(inputs(coach="pace", distance="hm", race_date=START + timedelta(weeks=15, days=6), weekly_km_now=25.0))
    assert any("в темпе забега" in x.title for w in hm.weeks for x in w.workouts if x.type == "long")
    classic_hm = g.generate(inputs(distance="hm", race_date=START + timedelta(weeks=15, days=6), weekly_km_now=25.0))
    assert not any("в темпе забега" in x.title for w in classic_hm.weeks for x in w.workouts if x.type == "long")


def test_runwalk_workout_builds_for_watch():
    from app.models import PlannedWorkout

    p = g.generate(inputs(coach="runwalk"))
    x = next(x for w in p.weeks for x in w.workouts if x.type == "long")
    pw = PlannedWorkout(plan_id=1, date=x.date, week=1, phase="base", type="long", title=x.title, description=x.description,
                        structure=x.structure, target_duration_s=round(x.total_min * 60))
    rep = build_workout(pw)["workoutSegments"][0]["workoutSteps"][0]
    run, walk = rep["workoutSteps"]
    assert run["endCondition"]["conditionTypeKey"] == "time" and run["endConditionValue"] == 180
    assert run["targetType"]["workoutTargetTypeKey"] == "heart.rate.zone"
    assert walk["stepType"]["stepTypeKey"] == "recovery" and walk["targetType"]["workoutTargetTypeKey"] == "no.target"
    assert walk["endConditionValue"] == 60


def test_coach_cards_preview_and_saved_plan(client):  # noqa: F811
    _runs([[(1, 6), (3, 6), (6, 10)]] * 8)
    r = client.post("/api/plan/coaches", json={"distance": "hm", "goal_time_s": 7620})
    assert r.status_code == 200, r.text
    cards = r.json()["coaches"]
    assert [c["key"] for c in cards] == list(COACHES) and r.json()["current"] == "classic"
    for c in cards:
        assert c["ok"] and c["method"] and c["report"] and c["adjust"]
        assert c["sample_week"]["workouts"] and c["plan"]["weeks"] >= 10
    by = {c["key"]: c for c in cards}
    assert by["gentle"]["plan"]["strength_per_week"] == 2.0 and by["gentle"]["plan"]["weeks"] >= by["classic"]["plan"]["weeks"]

    spec = {"distance": "hm", "goal_time_s": 7620, "coach": "runwalk"}
    prev = client.post("/api/plan/preview", json=spec).json()
    assert prev["coach"]["key"] == "runwalk"
    plan = client.post("/api/plan", json=spec).json()
    assert plan["coach"]["name"] == "Бег / ходьба" and plan["inputs"]["coach"] == "runwalk"
    assert client.post("/api/plan/coaches", json={"distance": "hm", "coach": "nobody"}).status_code == 400
    assert client.put("/api/settings", json={"coach": "nobody"}).status_code == 400
    assert client.put("/api/settings", json={"coach": "polarized"}).json()["coach"] == "polarized"


def test_plan_without_coach_is_classic(client):  # noqa: F811
    _runs([[(1, 6), (3, 6), (6, 10)]] * 8)
    plan = client.post("/api/plan", json={"distance": "hm"}).json()
    assert plan["coach"]["key"] == "classic"


def test_old_plan_without_coach_in_inputs():
    from app.planner.service import _coach_brief

    assert _coach_brief(None)["key"] == "classic" and _coach_brief("gone")["key"] == "classic"
