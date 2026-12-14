"""M8: отчёты тренера (неделя и после тренировки) и смена тренера посреди плана."""

from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.models import Activity, Adjustment, Plan, PlannedWorkout, Wellness
from app.notify import telegram
from app.planner import report
from app.planner import service as planner
from tests.test_plan_service import _today, client  # noqa: F401  (фикстура client)
from tests.test_review import MON, make_plan, ready  # noqa: F401  (фикстура ready)
from tests.test_telegram import ME, _link, msg, tg  # noqa: F401  (фикстура tg)


def _act(s: Session, aid: int, day, km: float, pace: float = 400, hr: float = 140, zones=None) -> Activity:
    a = Activity(id=aid, sport="running", local_date=day, start_time_utc=datetime(day.year, day.month, day.day, 7, tzinfo=timezone.utc),
                 distance_m=km * 1000, duration_s=km * pace, avg_pace_s_per_km=pace, avg_hr=hr, hr_zones_s=zones, source="api")
    s.add(a)
    return a


def _match(s: Session, w: PlannedWorkout, a: Activity, status: str = "done") -> None:
    w.status, w.matched_activity_id = status, a.id
    s.add(w)


WEEK = [(1, "easy", 6, "planned"), (3, "tempo", 8, "planned"), (5, "easy", 6, "planned"), (6, "long", 14, "planned")]


def test_week_report_classic_finished_week(data_dir):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK + [(8, "easy", 7, "planned"), (13, "long", 16, "planned")])
        _match(s, ws[1], _act(s, 1, MON + timedelta(days=1), 6.1, zones=[0, 600, 1800, 200, 0, 0]))
        _match(s, ws[3], _act(s, 2, MON + timedelta(days=3), 8.0, zones=[0, 300, 900, 900, 300, 0]))
        _match(s, ws[6], _act(s, 3, MON + timedelta(days=6), 14.2, zones=[0, 1200, 3600, 300, 0, 0]))
        ws[5].status = "skipped"
        s.add(ws[5])
        s.commit()
        r = report.week_report(s, MON, today=MON + timedelta(days=8))
    assert r["finished"] and r["planned_km"] == 34 and r["actual_km"] == 28.3
    assert r["status"] == {"done": 3, "changed": 0, "skipped": 1}
    assert r["lines"][0].startswith("Почти по плану") and "Длинная: 14.2 из 14.0 км." in r["lines"]
    assert any("Лёгкого по пульсу" in x for x in r["coach_lines"])
    assert r["next"].startswith("Следующая неделя: 23.0 км") and "long 16" in r["next"]


def test_week_report_polarized_and_gentle_lines(data_dir):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK, coach="polarized")
        _match(s, ws[1], _act(s, 1, MON + timedelta(days=1), 6, zones=[0, 0, 1200, 1800, 0, 0]))  # «середина» — мимо 80/20
        s.commit()
        r = report.week_report(s, MON, today=MON + timedelta(days=2))
        assert not r["finished"] and any("меньше 80%" in x for x in r["coach_lines"])
        make_plan(s, MON, WEEK, coach="gentle")
        s.add(Wellness(date=MON + timedelta(days=1), pain=6, location="ахилл"))
        s.commit()
        r = report.week_report(s, MON, today=MON + timedelta(days=2))
        assert any("боль до 6/10 (ахилл)" in x and "врачу" in x for x in r["coach_lines"])


def test_pace_coach_checks_key_workout_corridor(data_dir):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK, coach="pace")
        ws[3].structure = [{"kind": "run", "distance_m": 4000, "target": {"type": "pace", "from_s_per_km": 310, "to_s_per_km": 320}}]
        _match(s, ws[3], _act(s, 1, MON + timedelta(days=3), 8, pace=290))
        s.commit()
        r = report.week_report(s, MON, today=MON + timedelta(days=4))
    assert any("быстрее цели" in x for x in r["coach_lines"])


def test_workout_report_text(data_dir):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK, coach="runwalk")
        w = ws[1]
        w.structure = [{"kind": "run", "distance_m": 6000, "target": {"type": "hr", "low": 134, "high": 148}}]
        _match(s, w, _act(s, 1, MON + timedelta(days=1), 4.5, hr=150))
        s.commit()
        text = report.workout_report(s, w)
    assert "4.5 км (план 6.0 км)" in text and "пульс 150" in text and "в зоне" in text and "бег/ходьба" in text


def test_change_coach_keeps_past_and_rebuilds_future(ready, client):  # noqa: F811
    t = _today()
    monday = t - timedelta(days=t.weekday())
    with Session(get_engine()) as s:
        past = monday - timedelta(days=7)
        ws = make_plan(s, past, [(1, "easy", 6, "planned"), (7 + t.weekday(), "tempo", 8, "planned")])
        old_id = ws[1].plan_id
        _match(s, ws[1], _act(s, 1, past + timedelta(days=1), 6.2))
        ws[7 + t.weekday()].garmin_workout_id = 555  # сегодняшняя стояла на часах
        s.commit()
    r = client.post("/api/plan/coach", json={"coach": "gentle"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["plan"]["coach"]["key"] == "gentle" and body["was_on_watch"] == 1
    with Session(get_engine()) as s:
        old = s.get(Plan, old_id)
        new = planner.active_plan(s)
        assert not old.active and new.id != old_id and new.inputs["coach_changed"]["from"] == "classic"
        rows = s.exec(select(PlannedWorkout).where(PlannedWorkout.plan_id == new.id)).all()
        kept = [w for w in rows if w.date < t]
        assert len(kept) == 1 and kept[0].status == "done" and kept[0].matched_activity_id == 1 and kept[0].garmin_workout_id is None
        future = [w for w in rows if w.date >= t]
        assert future and all(w.status == "planned" for w in future)
        assert sum(w.type == "strength" for w in future if w.date < monday + timedelta(days=14)) >= 2  # Бережный ставит силовые
        assert min(w.week for w in future) >= 2  # нумерация недель продолжается
        assert s.exec(select(Adjustment).where(Adjustment.source == "manual")).first().status == "applied"
    assert client.post("/api/plan/coach", json={"coach": "gentle"}).status_code == 400  # уже этот тренер
    assert client.post("/api/plan/coach", json={"coach": "nobody"}).status_code == 400


def test_change_coach_before_plan_start_rebuilds_everything(ready, client):  # noqa: F811
    t = _today()
    start = t - timedelta(days=t.weekday()) + timedelta(days=14)
    with Session(get_engine()) as s:
        make_plan(s, start, [(1, "easy", 6, "planned")])
    assert client.post("/api/plan/coach", json={"coach": "polarized"}).status_code == 200
    with Session(get_engine()) as s:
        rows = s.exec(select(PlannedWorkout).where(PlannedWorkout.plan_id == planner.active_plan(s).id)).all()
        assert min(w.date for w in rows) >= start and min(w.week for w in rows) == 1


def test_telegram_sends_workout_report_once_and_week_command(tg, ready, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GC_TELEGRAM_SUMMARY_AFTER_HOUR", "23")  # сводку в этом тесте не шлём
    get_settings.cache_clear()
    t = _today()
    monday = t - timedelta(days=t.weekday())
    with Session(get_engine()) as s:
        _link(s)
        ws = make_plan(s, monday, [(t.weekday(), "easy", 6, "planned")])
        _match(s, ws[t.weekday()], _act(s, 1, t, 6.0))
        s.commit()
        out = telegram.push_pending(s, t)
        assert out["workouts"] == 1 and telegram.push_pending(s, t)["workouts"] == 0
        assert "Тренировка засчитана" in tg.sent(ME)[-1 if not out["week"] else -2]["text"]
        telegram.handle_update(s, msg(ME, "/week"))
    assert "Неделя на сегодня" in tg.sent(ME)[-1]["text"] or "Итоги недели" in tg.sent(ME)[-1]["text"]
