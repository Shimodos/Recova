"""Генератор плана и правила безопасности."""

from datetime import date, timedelta

import pytest

from app.planner import generator as g
from app.planner.rules import DayItem, easy_share, validate_move, validate_plan

START = date(2026, 12, 14)  # понедельник


def inputs(**kw) -> g.PlanInputs:
    base = dict(
        start=START, race_date=date(2027, 4, 25), goal_time_s=None, weekly_km_now=17.5, longest_run_km=10.6,
        run_days=[1, 3, 5, 6], long_run_day=6, strength_days=[0, 3], cross_days=[2], easy_pace_s=410,
        pred_5k_s=1572, pred_hm_s=7604, pred_m_s=16914,
    )
    base.update(kw)
    return g.PlanInputs(**base)


def test_plan_shape_and_race_day():
    p = g.generate(inputs())
    assert len(p.weeks) == g.weeks_between(START, date(2027, 4, 25)) == 19
    assert [w.phase for w in p.weeks][-2:] == ["taper", "taper"]
    race = [x for w in p.weeks for x in w.workouts if x.type == "race"]
    assert len(race) == 1 and race[0].date == date(2027, 4, 25)
    assert all(w.start.weekday() == 0 for w in p.weeks)


@pytest.mark.parametrize("weeks_to_race", [8, 12, 19, 30, 51])
@pytest.mark.parametrize("share", [0.30, 0.45])
@pytest.mark.parametrize("days", [[1, 3, 6], [1, 3, 5, 6], [0, 1, 3, 4, 6]])
def test_generator_obeys_its_rules(weeks_to_race, share, days):
    race = START + timedelta(weeks=weeks_to_race - 1, days=6)
    p = g.generate(inputs(race_date=race, long_run_max_share=share, run_days=days))
    assert validate_plan(p, share) == []
    for w in p.weeks:  # фактический объём недели = плановый (иначе правила считаются от другого числа)
        if w.phase != "taper":
            assert abs(w.run_km - w.target_km) <= 0.6, (w.n, w.run_km, w.target_km)


def test_growth_deload_and_hard_limits():
    p = g.generate(inputs(goal_time_s=4 * 3600))
    build = [w for w in p.weeks if w.phase != "taper"]
    assert [w.deload for w in build][:8] == [False, False, False, True, False, False, False, True]
    for prev, cur in zip(build, build[1:]):
        if not cur.deload and not prev.deload:
            assert cur.run_km <= prev.run_km * 1.10 + 0.6
    assert all(sum(x.hard for x in w.workouts) <= 2 for w in p.weeks)
    assert easy_share(p.weeks) >= 0.75


def test_base_phase_has_no_intensity_and_hard_days_not_adjacent():
    p = g.generate(inputs())
    assert not any(x.hard for w in p.weeks if w.phase == "base" for x in w.workouts)
    for w in p.weeks:
        keys = sorted(x.date for x in w.workouts if x.hard or x.type == "long")
        assert all((b - a).days > 1 for a, b in zip(keys, keys[1:])), w.n


def test_easy_not_longer_than_long_when_share_allows():
    # при доле 30% (спека) лёгкая может быть длиннее длинной — это предупреждение, а не ошибка;
    # при 45% длинная — самая длинная пробежка недели
    p = g.generate(inputs(long_run_max_share=0.45))
    for w in p.weeks:
        longs = [x.distance_km for x in w.workouts if x.type == "long"]
        if longs:
            assert all(x.distance_km <= longs[0] for x in w.workouts if x.type == "easy"), w.n


def test_warnings():
    short = g.generate(inputs(goal_time_s=4 * 3600 + 15 * 60))
    assert any("Мало времени" in x for x in short.warnings)
    assert any("быстрее нынешнего прогноза" in x for x in short.warnings)
    assert any("длинная" in x.lower() for x in short.warnings)  # 30% не даёт марафонской длинной
    with pytest.raises(ValueError, match="слишком мало"):
        g.generate(inputs(race_date=START + timedelta(weeks=3)))


def test_paces_from_goal_and_predictions():
    p = g.paces(inputs(goal_time_s=4 * 3600))
    assert p["marathon"] == round(4 * 3600 / 42.195)  # 5:41/км
    assert p["threshold"] == round(7604 / 21.0975)
    assert p["interval"] == round(1572 / 5)
    assert g.paces(inputs())["marathon"] == round(16914 / 42.195)  # без цели — прогноз Garmin


def test_workout_structure_for_watch():
    p = g.generate(inputs(run_days=[1, 3, 5, 6]))
    intervals = next(x for w in p.weeks for x in w.workouts if x.type == "intervals")
    kinds = [s["kind"] for s in intervals.structure]
    assert kinds == ["warmup", "repeat", "cooldown"]
    rep = intervals.structure[1]
    assert rep["steps"][0]["target"]["type"] == "pace"
    assert rep["steps"][0]["target"]["from_s_per_km"] < rep["steps"][0]["target"]["to_s_per_km"]


@pytest.mark.parametrize("goal", [None, 4 * 3600])
def test_race_week_runs_are_short(goal):
    p = g.generate(inputs(goal_time_s=goal, weekly_km_now=40, long_run_max_share=0.5))
    race_week = p.weeks[-1]
    easy = [x for x in race_week.workouts if x.type == "easy"]
    assert easy and all(x.distance_km <= g.RACE_WEEK_EASY_KM for x in easy)
    assert not any(x.hard for x in race_week.workouts if x.type != "race")
    assert race_week.target_km == race_week.run_km


# ---------------------------------------------------------------- подбор даты и цели тренером


def _marathon_target(start: date, km: float, share: float, pred: int | None) -> g.Target:
    """Как в мастере для марафона без даты: цель — прогноз часов, округлённый вверх; дату выбирает тренер."""
    goal = g.round_goal(pred, g.DISTANCES["m"]) if pred else None
    return g.target_for(start, km, share, "m", goal)


def test_target_from_current_form():
    start = date(2026, 12, 28)
    t = _marathon_target(start, 21.7, 0.5, 16914)
    assert t.goal_time_s == 4 * 3600 + 45 * 60  # прогноз 4:41:54 вверх до 5 минут
    assert t.peak_km == 56  # длинная 28 км при доле 50%
    assert t.race_date.weekday() == 6 and t.weeks == g.weeks_between(start, t.race_date) == 18
    p = g.generate(inputs(start=start, race_date=t.race_date, goal_time_s=t.goal_time_s, weekly_km_now=21.7, long_run_max_share=0.5, peak_km=t.peak_km))
    assert p.warnings == [] and validate_plan(p, 0.5) == []
    assert sum(1 for w in p.weeks if w.long_km >= g.MARATHON_LONG_TARGET_KM) >= g.PEAK_WEEKS


@pytest.mark.parametrize("km,share,pred", [(10, 0.3, None), (21.7, 0.45, 16914), (45, 0.5, 13000), (70, 0.5, 11000)])
def test_suggested_plan_needs_no_extra_time(km, share, pred):
    start = date(2026, 12, 28)
    t = _marathon_target(start, km, share, pred)
    p = g.generate(inputs(start=start, race_date=t.race_date, goal_time_s=t.goal_time_s, weekly_km_now=km, long_run_max_share=share, peak_km=t.peak_km))
    assert not any("Мало времени" in x or "Самая длинная" in x for x in p.warnings), p.warnings
    assert validate_plan(p, share) == []


# ---------------------------------------------------------------- дистанции


@pytest.mark.parametrize("dist", ["hm", "10k", "5k"])
@pytest.mark.parametrize("km", [12, 21.7, 45])
def test_other_distances_obey_rules_and_reach_long_run(dist, km):
    d = g.DISTANCES[dist]
    t = g.target_for(START, km, 0.5, dist, None)
    p = g.generate(inputs(distance=dist, start=START, race_date=t.race_date, weekly_km_now=km, long_run_max_share=0.5, peak_km=t.peak_km, goal_time_s=None))
    assert validate_plan(p, 0.5) == []
    assert not any("Мало времени" in w or "Самая длинная" in w for w in p.warnings), p.warnings
    assert t.weeks >= d.typical_weeks and p.reached_km >= km - 0.6  # объём не урезаем
    race = [x for w in p.weeks for x in w.workouts if x.type == "race"]
    assert len(race) == 1 and race[0].title == d.name and race[0].distance_km == d.meters / 1000
    assert [w.phase for w in p.weeks].count("taper") == g.taper_weeks(d, t.weeks)


def test_half_marathon_paces_and_workouts():
    i = inputs(distance="hm", goal_time_s=2 * 3600, run_days=[1, 3, 5, 6])
    p = g.paces(i)
    assert p["race"] == round(7200 / 21.0975) and p["marathon"] is None
    plan = g.generate(i)
    rp = [x for w in plan.weeks for x in w.workouts if x.type == "marathon_pace"]
    assert rp and all(x.title.startswith("Темп полумарафона") for x in rp)
    assert not any("в темпе забега" in x.title for w in plan.weeks for x in w.workouts if x.type == "long")  # финиш длинной в темпе — только марафон


def test_speed_distances_use_intervals_not_race_pace():
    plan = g.generate(inputs(distance="10k", race_date=START + timedelta(weeks=9, days=6), weekly_km_now=25))
    types = {x.type for w in plan.weeks for x in w.workouts}
    assert "intervals" in types and "marathon_pace" not in types


def test_goal_rounding_and_peaks():
    m, hm = g.DISTANCES["m"], g.DISTANCES["hm"]
    assert g.round_goal(16914, m) == 17100 and g.round_goal(7604, hm) == 7620 and g.round_goal(7604 * 0.97, hm, up=False) == 7320
    assert g.peak_volume_for_goal(None, "hm") == 35 and g.peak_volume_for_goal(5400, "hm") == 60
    assert g.peak_volume_for_goal(None) == 50 and g.peak_volume_for_goal(4 * 3600) == 58


# ---------------------------------------------------------------- перенос


def _items():
    mon = date(2027, 1, 4)
    return [
        DayItem(1, mon + timedelta(days=1), "intervals", True),
        DayItem(2, mon + timedelta(days=3), "marathon_pace", True),
        DayItem(3, mon + timedelta(days=5), "easy", False),
        DayItem(4, mon + timedelta(days=6), "long", False),
    ], mon


def test_move_rules():
    items, mon = _items()
    today = mon
    assert validate_move(items, 3, mon + timedelta(days=2), today) == []  # лёгкую на среду — можно
    assert any("рядом" in x for x in validate_move(items, 1, mon + timedelta(days=2), today))  # интервалы к темпу
    assert any("уже есть беговая" in x for x in validate_move(items, 3, mon + timedelta(days=6), today))
    assert any("прошлое" in x for x in validate_move(items, 3, mon - timedelta(days=1), today))
