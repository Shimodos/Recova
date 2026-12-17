"""M6: разбор дня по правилам (спека 9.2) с порогами тренера, применение, откат, утренний опрос."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from app.db import get_engine
from app.models import Activity, Adjustment, LoadDaily, Plan, PlannedWorkout, Wellness
from app.planner import review
from tests.test_plan_service import _today, client  # noqa: F401  (фикстура client)

MON = date(2027, 1, 4)  # понедельник; разбор — в среду
WED = MON + timedelta(days=2)
FORM = {"easy_pace_s": 400, "easy_hr": [134, 148], "threshold_hr": [149, 157], "interval_hr": [158, 166], "weekly_km_4w": 30}


@dataclass
class FakeFlag:
    key: str
    label: str
    active: bool
    detail: str = ""


@dataclass
class FakeReadiness:
    index: int | None = 80
    red_flags: int = 0
    flags: list[FakeFlag] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"index": self.index, "red_flags": self.red_flags}


@pytest.fixture
def ready(monkeypatch):
    """Подменить готовность: тесты правил не зависят от формул индекса."""
    state = {"r": FakeReadiness()}
    monkeypatch.setattr(review, "readiness", lambda s, d: state["r"])
    return state


def make_plan(s: Session, monday: date, week: list[tuple[int, str, float, str]], coach: str = "classic") -> dict[int, PlannedWorkout]:
    """week: (день от понедельника, тип, км, статус). Возвращает тренировки по дню."""
    for p in s.exec(select(Plan)).all():
        p.active = False
        s.add(p)
    plan = Plan(name="t", race_date=monday + timedelta(weeks=12), inputs={"form": FORM, "coach": coach, "run_days": [1, 2, 3, 4, 5, 6], "long_run_day": 6, "distance": "m"},
                weeks=[{"n": 1, "start": monday.isoformat()}])
    s.add(plan)
    s.flush()
    out = {}
    for off, typ, km, status in week:
        w = PlannedWorkout(plan_id=plan.id, date=monday + timedelta(days=off), week=1 + off // 7, phase="build", type=typ, title=f"{typ} {km:g}",
                           target_distance_m=km * 1000 if km else None, hard=typ in ("tempo", "intervals", "marathon_pace"), status=status,
                           structure=[{"kind": "run", "distance_m": km * 1000}] if km else None)
        s.add(w)
        out[off] = w
    s.commit()
    for w in out.values():
        s.refresh(w)
    return out


WEEK = [(1, "easy", 6, "done"), (2, "tempo", 8, "planned"), (3, "easy", 6, "planned"), (4, "easy", 6, "planned"), (5, "easy", 5, "planned"), (6, "long", 14, "planned")]


def _props(s: Session) -> list[Adjustment]:
    return s.exec(select(Adjustment).order_by(Adjustment.id)).all()


def test_pain_threshold_depends_on_coach(data_dir, ready):
    with Session(get_engine()) as s:
        make_plan(s, MON, WEEK, coach="classic")
        s.add(Wellness(date=WED, pain=3, location="ахилл"))
        s.commit()
        assert review.daily_review(s, WED)["proposed"] == 0  # у Классика порог 5
        make_plan(s, MON, WEEK, coach="gentle")
        out = review.daily_review(s, WED)
        assert out["rules"] == ["pain"]
        ch = _props(s)[-1].changes[0]
        assert ch["new"]["type"] == "cross" and "ахилл" in _props(s)[-1].reason and "Бережный" in _props(s)[-1].reason


def test_strong_pain_means_rest(data_dir, ready):
    with Session(get_engine()) as s:
        make_plan(s, MON, WEEK)
        s.add(Wellness(date=WED, pain=8))
        s.commit()
        review.daily_review(s, WED)
        assert _props(s)[0].changes[0]["new"]["type"] == "rest"


def test_low_readiness_replaces_hard_with_easy_or_rest(data_dir, ready):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK)
        ready["r"] = FakeReadiness(index=25)
        review.daily_review(s, WED)
        ch = _props(s)[0].changes[0]
        assert ch["workout_id"] == ws[2].id and ch["action"] == "replace"
        assert ch["new"]["type"] == "easy" and not ch["new"]["hard"] and ch["new"]["target_distance_m"] == 6500  # 8 км × 0,8 → 6,5
        ws = make_plan(s, MON, WEEK)
        ready["r"] = FakeReadiness(index=15)
        review.daily_review(s, WED)
        assert _props(s)[-1].changes[0]["new"]["type"] == "rest"


def test_floor_depends_on_coach(data_dir, ready):
    """Готовность 35 на шкале с нормой 70: Классик (порог 30) не трогает план, Бережный (порог 40) — меняет."""
    with Session(get_engine()) as s:
        ready["r"] = FakeReadiness(index=35)
        make_plan(s, MON, WEEK)
        assert review.daily_review(s, WED)["proposed"] == 0
        make_plan(s, MON, WEEK, coach="gentle")
        assert review.daily_review(s, WED)["proposed"] == 1


def test_two_red_flags_trigger_even_with_good_index(data_dir, ready):
    with Session(get_engine()) as s:
        make_plan(s, MON, WEEK)
        ready["r"] = FakeReadiness(index=70, red_flags=2, flags=[FakeFlag("hrv_low", "HRV ниже нормы", True), FakeFlag("sleep_short", "Сон меньше 6 ч", True)])
        review.daily_review(s, WED)
        assert "красные флаги" in _props(s)[0].reason


def test_polarized_moves_hard_instead_of_replacing(data_dir, ready):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK, coach="polarized")
        ready["r"] = FakeReadiness(index=25)
        review.daily_review(s, WED)
        adj = _props(s)[0]
        moves = {ch["workout_id"]: ch["to_date"] for ch in adj.changes}
        # суббота рядом с длинной — нельзя; пятница — можно: темповый туда, лёгкая с пятницы — на сегодня
        assert moves == {ws[2].id: (MON + timedelta(days=4)).isoformat(), ws[4].id: WED.isoformat()}


def test_acwr_cuts_next_three_days(data_dir, ready):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK)
        s.add(LoadDaily(date=WED - timedelta(days=1), trimp=0, ctl=40, atl=70, tsb=-30, acwr=1.62, run_km_7d=40))
        s.commit()
        review.daily_review(s, WED)
        adj = _props(s)[0]
        cut = {ch["workout_id"]: ch["new"]["target_distance_m"] for ch in adj.changes}
        assert cut == {ws[3].id: 4500, ws[4].id: 4500}  # чт и пт; темповый (ср) не трогаем, длинная (вс) — за 3 днями
        assert "1.62" in adj.reason


def test_missed_long_moves_within_week_or_is_dropped(data_dir, ready):
    with Session(get_engine()) as s:
        week = [(0, "long", 14, "skipped"), (1, "easy", 6, "done"), (2, "easy", 6, "planned"), (3, "tempo", 8, "planned"), (5, "easy", 6, "planned"), (6, "easy", 6, "planned")]
        ws = make_plan(s, MON, week)
        review.daily_review(s, WED)
        adj = _props(s)[0]
        assert {ch["workout_id"]: ch.get("to_date") or ch["new"]["type"] for ch in adj.changes} == {
            ws[0].id: (MON + timedelta(days=6)).isoformat(), ws[6].id: "rest"}
        s.delete(adj)
        s.commit()
        # места нет: интенсивные рядом с каждым лёгким днём — пропустить, не догонять
        week = [(0, "long", 14, "skipped"), (2, "easy", 6, "planned"), (3, "tempo", 8, "planned"), (5, "intervals", 8, "planned"), (6, "easy", 6, "planned")]
        make_plan(s, MON, week)
        assert review.daily_review(s, WED)["proposed"] == 0


def test_missed_many_shrinks_next_week(data_dir, ready):
    with Session(get_engine()) as s:
        nxt = MON + timedelta(days=7)
        week = [*WEEK, (8, "easy", 8, "planned"), (9, "tempo", 8, "planned"), (11, "easy", 8, "planned"), (13, "long", 16, "planned")]
        ws = make_plan(s, MON, week)
        s.add(Activity(id=1, sport="running", local_date=WED - timedelta(days=3), start_time_utc=datetime(2027, 1, 3, 8, tzinfo=timezone.utc), distance_m=10000, source="api"))
        s.commit()
        ready["r"] = FakeReadiness(flags=[FakeFlag("missed_workouts", "пропущено 2+ тренировки подряд", True, "подряд: 2")])
        review.daily_review(s, WED)
        adj = _props(s)[0]
        new = {ch["workout_id"]: ch["new"]["target_distance_m"] for ch in adj.changes}
        assert set(new) == {ws[8].id, ws[11].id, ws[13].id}  # темповый не трогаем
        assert new[ws[13].id] <= 8000 and all(v >= 4000 for v in new.values())
        assert nxt.isoformat() in adj.changes[0]["key"]


def test_no_duplicates_and_old_proposals_expire(data_dir, ready):
    with Session(get_engine()) as s:
        make_plan(s, MON, WEEK)
        ready["r"] = FakeReadiness(index=25)
        assert review.daily_review(s, WED)["proposed"] == 1
        assert review.daily_review(s, WED)["proposed"] == 0
        review.daily_review(s, WED + timedelta(days=1))
        assert _props(s)[0].status == "expired"


def test_apply_conflict_and_undo(data_dir, ready):
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK)
        ready["r"] = FakeReadiness(index=25)
        review.daily_review(s, WED)
        adj = _props(s)[0]
        w = ws[2]
        w.version += 1  # тренировку перенесли руками после предложения
        s.add(w)
        s.commit()
        with pytest.raises(review.ApplyError, match="изменился"):
            review.apply_adjustment(s, adj)
        w.version -= 1
        s.add(w)
        s.commit()
        changed = review.apply_adjustment(s, adj)
        s.refresh(w)
        assert changed == [w] and w.type == "easy" and w.version == 2 and w.status == "modified" and adj.status == "applied"
        assert adj.before["workouts"][0]["type"] == "tempo"
        review.undo_adjustment(s, adj)
        s.refresh(w)
        assert w.type == "tempo" and w.hard and w.version == 3 and adj.status == "undone"


def test_auto_mode_applies_at_once(data_dir, ready, client):  # noqa: F811
    assert client.put("/api/settings", json={"adjust_mode": "auto"}).status_code == 200
    with Session(get_engine()) as s:
        ws = make_plan(s, MON, WEEK)
        ready["r"] = FakeReadiness(index=25)
        out = review.daily_review(s, WED)
        s.refresh(ws[2])
        assert out["applied"] == 1 and ws[2].type == "easy" and _props(s)[0].status == "applied"


def test_api_wellness_today_proposal_accept_and_undo(ready, client):  # noqa: F811
    t = _today()
    monday = t - timedelta(days=t.weekday())
    with Session(get_engine()) as s:
        ws = make_plan(s, monday, [(t.weekday(), "tempo", 8, "planned")])
        wid = ws[t.weekday()].id
    assert client.put("/api/wellness", json={"pain": 11}).status_code == 400
    r = client.put("/api/wellness", json={"pain": 6, "location": "колено"}).json()
    assert r["wellness"]["pain"] == 6 and r["review"]["rules"] == ["pain"]
    today = client.get("/api/today").json()
    assert today["wellness"]["location"] == "колено" and today["coach"]["pain_threshold"] == 5
    p = today["proposals"][0]
    assert p["changes"][0]["to"] == "Велосипед 40 мин"
    d = client.post(f"/api/adjustments/{p['id']}/decision", json={"decision": "accept"}).json()
    assert d["status"] == "applied"
    plan = client.get("/api/plan").json()["plan"]
    w = next(x for wk in plan["weeks"] for x in wk["workouts"] if x["id"] == wid)
    assert w["type"] == "cross" and w["status"] == "modified"
    assert client.post(f"/api/adjustments/{p['id']}/decision", json={"decision": "accept"}).status_code == 409
    assert client.get("/api/today").json()["recent_adjustments"][0]["id"] == p["id"]
    assert client.post(f"/api/adjustments/{p['id']}/undo").json()["status"] == "undone"
    assert client.get("/api/adjustments").json()[0]["status"] == "undone"


def test_mcp_free_text_proposal_is_only_acknowledged(client):  # noqa: F811
    with Session(get_engine()) as s:
        a = Adjustment(date=_today(), reason="устал", changes=[{"date": "x", "action": "replace", "from": "интервалы", "to": "лёгкий"}], source="mcp")
        s.add(a)
        s.commit()
        s.refresh(a)
    assert client.post(f"/api/adjustments/{a.id}/decision", json={"decision": "accept"}).json()["status"] == "accepted"
