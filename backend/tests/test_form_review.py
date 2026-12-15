"""Разбор формы ИИ: сводку считает код, ответ модели проверяется по id фактов (фейковый клиент)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.analytics import form_digest, form_review
from app.db import get_engine
from app.models import Activity, DailyHealth, GarminCalendarItem, LoadDaily
from tests.test_llm import FakeClient, fake  # noqa: F401  (фикстура fake)

TODAY = date.today()  # сводка без даты считается на «сегодня» сервера — тест API сверяет с ней


@pytest.fixture
def seeded(data_dir):
    """100 дней: 6 км в день, длинная по воскресеньям; последняя длинная — скачок; HRV на неделе упал."""
    with Session(get_engine()) as s:
        for k in range(100):
            d = TODAY - timedelta(days=k)
            s.add(LoadDaily(date=d, trimp=50, ctl=40 + (100 - k) * 0.1, atl=45, tsb=-5, acwr=1.1, run_km=6.0))
            s.add(DailyHealth(date=d, hrv_night_avg=40 if k < 7 else 50 + k % 3, resting_hr=50, sleep_s=7 * 3600))
            long = d.weekday() == 6
            km = (24 if k < 7 else 16) if long else 6
            s.add(Activity(id=1000 + k, sport="running", start_time_utc=datetime(d.year, d.month, d.day, 6, tzinfo=UTC), local_date=d,
                           distance_m=km * 1000, duration_s=km * 360, source="api"))
        s.commit()
    return data_dir


def _facts(d):
    return {f["id"]: f for f in d["facts"]}


def test_digest_counts_volume_spike_and_hrv_shift(seeded):
    with Session(get_engine()) as s:
        d = form_digest.build(s, TODAY)
    f = _facts(d)
    assert f["km_week_4w"]["value"] == 42.0 and "42,0 км" in f["km_week_4w"]["text"]
    assert f["longest_4w"]["value"] == 24.0
    assert f["longest_year"]["value"] == 24.0 and f["longest_ever"]["value"] == 24.0
    assert f["long_run_spike"]["value"] == 50  # 24 км при максимуме 16 км за 30 дней до неё
    assert f["hrv_7d"]["value"] == 40.0 and f["hrv_vs_norm"]["value"] < -2
    assert f["ctl"]["value"] == pytest.approx(50.0) and f["ctl_28d_ago"]["value"] == pytest.approx(47.2)
    assert "km_week_year_ago" not in f  # года истории нет — факта нет, а не ноль
    assert any("дрейф" in m for m in d["missing"])


def test_digest_takes_race_and_coach_plan_from_garmin_calendar(seeded):
    """Своего плана нет — забег и идущий план Garmin Coach берутся из календаря Garmin."""
    with Session(get_engine()) as s:
        s.add(GarminCalendarItem(id=1, date=TODAY + timedelta(days=4), item_type="event", title="HM", is_race=True, details={"distance_km": 21.1}))
        s.add(GarminCalendarItem(id=2, date=TODAY - timedelta(days=30), item_type="event", title="old", is_race=True))  # прошедший — не в счёт
        for k, day in enumerate((1, 3)):
            s.add(GarminCalendarItem(id=10 + k, date=TODAY + timedelta(days=day), item_type="workout", title="run", plan_id=77))
        s.add(GarminCalendarItem(id=20, date=TODAY + timedelta(days=2), item_type="workout", title="ours", plan_id=77, ours=True))  # наша — не чужой план
        s.commit()
        d = form_digest.build(s, TODAY)
    f = _facts(d)
    assert d["race"]["source"] == "garmin" and d["race"]["days_left"] == 4 and d["race"]["distance_km"] == 21.1
    assert f["race"]["value"] == 4 and "21,1 км" in f["race"]["text"] and "осталось дней: 4" in f["race"]["text"]
    assert f["garmin_plan"]["value"] == 2


def test_digest_knows_the_longest_run_older_than_a_year(seeded):
    old = TODAY - timedelta(days=500)
    with Session(get_engine()) as s:
        s.add(Activity(id=5, sport="running", start_time_utc=datetime(old.year, old.month, old.day, 6, tzinfo=UTC), local_date=old,
                       distance_m=30000, duration_s=10800, source="export"))
        s.commit()
        f = _facts(form_digest.build(s, TODAY))
    assert f["longest_year"]["value"] == 24.0  # за год — прежняя
    assert f["longest_ever"]["value"] == 30.0 and old.strftime("%d.%m.%Y") in f["longest_ever"]["text"]


def test_digest_on_empty_base_has_no_facts(data_dir):
    with Session(get_engine()) as s:
        d = form_digest.build(s, TODAY)
    assert d["facts"] == [] and d["missing"]


ANSWER = {
    "summary": "Объём держится, но последняя неделя прошла на фоне сниженного восстановления.",
    "sections": [
        {"key": "load", "findings": [
            {"text": "Последняя длинная заметно длиннее привычных.", "facts": ["long_run_spike", "longest_4w"], "confidence": "medium"},
            {"text": "Вывод с выдуманным фактом.", "facts": ["made_up"], "confidence": "high"},
        ]},
        {"key": "recovery", "findings": [{"text": "HRV ниже нормы.", "facts": ["hrv_vs_norm", "made_up"], "confidence": "medium"}]},
        {"key": "base", "findings": [{"text": "Без опоры на факты.", "facts": [], "confidence": "low"}]},
    ],
    "watch": ["HRV на следующей неделе", "", "a", "b", "c"],
}


def test_refresh_keeps_only_findings_with_real_facts_and_caches(fake, seeded):  # noqa: F811
    fake.answers = [ANSWER]
    with Session(get_engine()) as s:
        saved = form_review.refresh(s, TODAY)
        again = form_review.refresh(s, TODAY)  # та же сводка — модель не спрашивается
    assert len(fake.calls) == 1 and again["key"] == saved["key"]
    r = saved["review"]
    assert [x["key"] for x in r["sections"]] == ["load", "recovery"]
    assert [x["text"] for x in r["sections"][0]["findings"]] == ["Последняя длинная заметно длиннее привычных."]
    assert r["sections"][1]["findings"][0]["facts"] == ["hrv_vs_norm"]
    assert r["watch"] == ["HRV на следующей неделе", "a", "b"]
    sent = fake.calls[0]["messages"][0]["content"]
    assert "long_run_spike" in sent and fake.calls[0]["system"] == form_review.SYSTEM


def test_asks_again_only_after_a_week_or_on_force(fake, seeded):  # noqa: F811
    fake.answers = [ANSWER, ANSWER, ANSWER]
    with Session(get_engine()) as s:
        form_review.refresh(s, TODAY)
        form_review.refresh(s, TODAY + timedelta(days=6))  # новые дни и данные — но недели ещё нет
        assert len(fake.calls) == 1
        form_review.refresh(s, TODAY + timedelta(days=7))
        assert len(fake.calls) == 2
        form_review.refresh(s, TODAY + timedelta(days=8), force=True)
    assert len(fake.calls) == 3


def test_answer_without_grounded_findings_is_rejected_and_not_saved(fake, seeded):  # noqa: F811
    fake.answers = [{"summary": "Всё хорошо.", "sections": [{"key": "base", "findings": [{"text": "x", "facts": ["nope"], "confidence": "high"}]}], "watch": []},
                    ("refusal",)]
    with Session(get_engine()) as s:
        with pytest.raises(form_review.Rejected):
            form_review.refresh(s, TODAY)
        with pytest.raises(form_review.Rejected):
            form_review.refresh(s, TODAY)
    assert form_review.load() is None


def test_api_shows_saved_review_and_staleness(fake, seeded):  # noqa: F811
    from app.main import app

    app.state.enable_scheduler = False
    with TestClient(app) as c:
        v = c.get("/api/form/review").json()
        assert v["enabled"] is True and v["review"] is None and v["stale"] is True
        fake.answers = [ANSWER]
        with Session(get_engine()) as s:
            form_review.refresh(s)  # на «сегодня» сервера — как сделал бы фоновый поток
        v = c.get("/api/form/review").json()
        assert v["stale"] is False and v["review"]["summary"].startswith("Объём")
        assert set(v["review"]["sections"][0]["findings"][0]["facts"]) <= set(v["facts"])


def test_api_refuses_without_key(seeded):
    from app.main import app

    app.state.enable_scheduler = False
    with TestClient(app) as c:
        assert c.get("/api/form/review").json()["enabled"] is False
        assert c.post("/api/form/review").status_code == 409
