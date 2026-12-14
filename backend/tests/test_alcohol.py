"""Профиль ночи, формула «похоже на алкоголь», отметки, загрузка истории ночей."""

import threading
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.analytics.alcohol import analysis, score_nights
from app.db import get_engine
from app.garmin import nights
from app.garmin.parsers import parse_sleep_night
from app.models import Activity, AlcoholLog, DailyHealth, LoadDaily, SleepNight

TZ = ZoneInfo("Europe/Madrid")
START = date(2026, 9, 1)


def _payload(start: datetime, hr_early: float, hr_late: float, hrv_early: float, hrv_late: float, hours: float = 7.5) -> dict:
    s = int(start.timestamp() * 1000)
    hr = [{"value": hr_early if 30 <= m < 210 else hr_late, "startGMT": s + m * 60_000} for m in range(0, int(hours * 60), 2)]
    hv = [{"value": hrv_early if 30 <= m < 210 else hrv_late, "startGMT": s + m * 60_000} for m in range(0, int(hours * 60), 5)]
    return {
        "dailySleepDTO": {"sleepTimeSeconds": int(hours * 3600), "sleepStartTimestampGMT": s, "avgSleepStress": 15.0},
        "sleepHeartRate": hr,
        "hrvData": hv,
        "bodyBatteryChange": 60,
        "restingHeartRate": 51,
    }


def test_parse_sleep_night_windows():
    start = datetime(2026, 12, 11, 22, 30, tzinfo=timezone.utc)
    n = parse_sleep_night(_payload(start, 66, 58, 25, 40), TZ)
    assert n["early_hr"] == 66 and n["late_hr"] == 58 and n["early_hrv"] == 25 and n["late_hrv"] == 40
    assert n["sleep_start_local"] == datetime(2026, 12, 11, 23, 30)  # Мадрид зимой UTC+1
    assert n["bb_change"] == 60 and n["sleep_stress"] == 15.0 and n["resting_hr"] == 51
    assert parse_sleep_night({"dailySleepDTO": {}}, TZ) == {}


def _night(s: Session, d: date, hr: float = 58, hrv: float = 42, bb: int = 60, stress: float = 16) -> None:
    s.add(SleepNight(date=d, early_hr=hr, early_hrv=hrv, bb_change=bb, sleep_stress=stress, sleep_s=27000))


def _base(s: Session, days: int = 40) -> None:
    for i in range(days):
        d = START + timedelta(days=i)
        _night(s, d, hr=58 + (i % 3) - 1, hrv=42 + (i % 5) - 2)


def test_wine_night_scores_high_and_normal_low(data_dir):
    with Session(get_engine()) as s:
        _base(s)
        wine = START + timedelta(days=40)
        _night(s, wine, hr=66.9, hrv=26, bb=29, stress=34)  # как ночь на 12.12 у атлета
        _night(s, wine + timedelta(days=1), hr=58, hrv=43)
        s.commit()
        rows = {r["date"]: r for r in score_nights(s)}
    w = rows[wine.isoformat()]
    assert w["score"] >= 90 and w["cls"] == "похоже" and w["evening"] == DAY_BEFORE(wine)
    assert {p["key"] for p in w["parts"]} == {"early_hr", "early_hrv", "bb_change", "sleep_stress"}
    assert rows[(wine + timedelta(days=1)).isoformat()]["cls"] == "норма"
    assert rows[(START + timedelta(days=5)).isoformat()]["score"] is None  # меньше 10 ночей для нормы


def DAY_BEFORE(d: date) -> str:
    return ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"][(d - timedelta(days=1)).weekday()]


def test_exclusions_load_and_persistent(data_dir):
    with Session(get_engine()) as s:
        _base(s)
        hard = START + timedelta(days=40)
        _night(s, hard, hr=66, hrv=27)
        s.add(LoadDaily(date=hard - timedelta(days=1), trimp=250, ctl=40, atl=50, tsb=-10, run_km=30, run_km_7d=50))
        for k in range(3):  # три плохие ночи подряд — похоже на болезнь
            _night(s, hard + timedelta(days=3 + k), hr=65, hrv=28)
        s.commit()
        rows = {r["date"]: r for r in score_nights(s)}
    assert rows[hard.isoformat()]["cls"] == "после нагрузки"
    assert {rows[(hard + timedelta(days=3 + k)).isoformat()]["cls"] for k in range(3)} == {"держится"}


def test_labels_drive_stats_and_check(data_dir):
    with Session(get_engine()) as s:
        _base(s)
        a, b, c = (START + timedelta(days=40 + k) for k in (0, 7, 14))
        _night(s, a, hr=66, hrv=26)  # пил, формула видит
        _night(s, b, hr=59, hrv=41)  # пил, формула не видит
        _night(s, c, hr=58, hrv=42)  # не пил
        for d, drinks in ((a, 6), (b, 1), (c, 0)):
            s.add(AlcoholLog(date=d, drinks=drinks))
        s.commit()
        res = analysis(s)
    assert res["check"] == {"labeled_yes": 2, "labeled_no": 1, "caught": 50, "false_alarm": 0}
    assert [x["dose"] for x in res["by_dose"]] == ["0", "1–2", "6+"]
    assert res["totals"]["drank"] == 2 and res["totals"]["logged"] == 2
    six = next(x for x in res["by_dose"] if x["dose"] == "6+")
    assert six["early_hr_d"] > 6 and six["early_hrv_d"] < -10


def _coarse_base(s: Session, days: int = 40, with_hrv: bool = True) -> None:
    """Ночи без поминутных данных (как до 01.08.2026): только итоги ночи."""
    for i in range(days):
        d = START + timedelta(days=i)
        s.add(SleepNight(date=d, bb_change=60 + (i % 5), sleep_stress=16 + (i % 3), resting_hr=50, sleep_s=27000))
        s.add(DailyHealth(date=d, hrv_night_avg=(45 + (i % 5) - 2) if with_hrv else None, resting_hr=50 + (i % 3) - 1))


def _coarse_night(s: Session, d: date, with_hrv: bool = True) -> None:
    s.add(SleepNight(date=d, bb_change=35, sleep_stress=33, resting_hr=55, sleep_s=27000))
    s.add(DailyHealth(date=d, hrv_night_avg=29 if with_hrv else None, resting_hr=55))


def test_coarse_score_for_nights_without_profile(data_dir):
    with Session(get_engine()) as s:
        _coarse_base(s)
        wine = START + timedelta(days=40)
        _coarse_night(s, wine)
        s.commit()
        rows = {r["date"]: r for r in score_nights(s)}
    w = rows[wine.isoformat()]
    assert w["method"] == "грубо" and w["score"] >= 90 and w["cls"] == "похоже"
    assert {p["key"] for p in w["parts"]} == {"hrv_night", "resting_hr", "sleep_stress", "bb_change"}
    assert rows[(START + timedelta(days=30)).isoformat()]["cls"] == "норма"


def test_coarse_excludes_evening_workout_and_caps_without_hrv(data_dir):
    with Session(get_engine()) as s:
        _coarse_base(s, with_hrv=False)
        a, b = START + timedelta(days=40), START + timedelta(days=47)
        _coarse_night(s, a, with_hrv=False)  # без HRV — не выше «возможно»
        _coarse_night(s, b, with_hrv=False)  # и вечерняя тренировка накануне
        s.add(Activity(id=1, sport="running", start_time_utc=datetime(2026, 1, 1, tzinfo=timezone.utc), start_time_local=datetime.combine(b - timedelta(days=1), datetime.min.time()).replace(hour=19), local_date=b - timedelta(days=1), source="api"))
        s.commit()
        rows = {r["date"]: r for r in score_nights(s)}
        res = analysis(s)
    assert rows[a.isoformat()]["score"] >= 60 and rows[a.isoformat()]["cls"] == "возможно"
    assert rows[b.isoformat()]["cls"] == "после вечерней тренировки"
    assert res["totals"]["drank"] == 0 and res["totals"]["after_evening"] == 1


def test_coarse_check_compares_with_precise(data_dir):
    with Session(get_engine()) as s:
        for i in range(60):
            d = START + timedelta(days=i)
            bad = i >= 40 and i % 7 == 0  # пятничные ночи с алкоголем: сдвиг и в профиле, и в итогах
            s.add(SleepNight(date=d, early_hr=66 if bad else 58 + (i % 3) - 1, early_hrv=26 if bad else 42 + (i % 5) - 2, bb_change=30 if bad else 60, sleep_stress=33 if bad else 16, resting_hr=55 if bad else 50))
            s.add(DailyHealth(date=d, hrv_night_avg=30 if bad else 45 + (i % 5) - 2, resting_hr=55 if bad else 50))
        s.commit()
        chk = analysis(s)["coarse_check"]
    assert chk["n"] >= 10 and chk["likely"] >= 2 and chk["likely_caught"] == 100 and chk["false_alarm"] == 0 and chk["r"] > 0.9


class FakeSleep:
    def __init__(self):
        self.calls = []

    def sleep(self, cdate):
        self.calls.append(cdate)
        d = date.fromisoformat(cdate)
        if d.day == 1:
            return {}  # ночь без данных
        return _payload(datetime(d.year, d.month, d.day, 0, 0, tzinfo=timezone.utc) - timedelta(hours=1), 58, 55, 42, 48)


def test_backfill_fills_missing_once(data_dir, monkeypatch):
    today = datetime.now(TZ).date()
    since = today - timedelta(days=9)
    fake = FakeSleep()
    lock = threading.Lock()
    monkeypatch.setattr(nights, "CHUNK", 4)
    st = nights.backfill(since, client=fake, lock=lock)
    assert st["done"] == 10 and not st["running"] and len(fake.calls) == 10
    assert fake.calls[0] == today.isoformat()  # от новых к старым
    with Session(get_engine()) as s:
        assert s.get(SleepNight, since).early_hr == 58
    again = FakeSleep()
    nights.backfill(since, client=again, lock=lock)
    assert again.calls == []  # всё загружено, включая пустые ночи
    assert not lock.locked()


@pytest.fixture
def client(data_dir):
    from app.main import app

    app.state.enable_scheduler = False
    with TestClient(app) as c:
        yield c


def test_api_mark_and_page(client):
    with Session(get_engine()) as s:
        _base(s)
        s.commit()
    d = (START + timedelta(days=39)).isoformat()
    assert client.put(f"/api/alcohol/log/{d}", json={"drinks": 6, "note": "бутылка красного"}).json()["drinks"] == 6
    page = client.get("/api/alcohol").json()
    night = next(n for n in page["nights"] if n["date"] == d)
    assert night["drinks"] == 6 and night["note"] == "бутылка красного"
    assert {"coverage", "backfill", "monthly", "weekday", "effect", "check"} <= set(page)
    assert page["coverage"]["nights"] == 40
    assert client.put(f"/api/alcohol/log/{d}", json={"drinks": 99}).status_code == 400
    client.put(f"/api/alcohol/log/{d}", json={"drinks": None})
    assert all(n["date"] != d for n in client.get("/api/alcohol").json()["nights"])
