"""Аналитика на синтетических данных с ответами, посчитанными вручную."""

import math
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from app.analytics import load as L
from app.analytics import readiness as R
from app.analytics import trends as T
from app.db import get_engine
from app.models import Activity, ActivityLap, AthleteSettings, DailyHealth, LoadDaily

D0 = date(2026, 1, 1)


def _act(i: int, d: date, sport="running", minutes=60.0, hr: float | None = 150, km=10.0) -> Activity:
    return Activity(
        id=i, sport=sport, start_time_utc=datetime(d.year, d.month, d.day, 8, tzinfo=timezone.utc), local_date=d,
        duration_s=minutes * 60, avg_hr=hr, distance_m=km * 1000, source="export",
    )


@pytest.fixture
def s(data_dir):
    with Session(get_engine()) as session:
        session.add(AthleteSettings(id=1, max_hr=190, rest_hr=50))
        session.commit()
        yield session


# ---------------------------------------------------------------- TRIMP и PMC


def test_trimp_banister_by_hand():
    # 60 мин, пульс 150, покой 50, макс 190: HRr = 100/140
    hrr = 100 / 140
    expected = 60 * hrr * 0.64 * math.exp(1.92 * hrr)
    assert L.trimp_banister(3600, 150, 50, 190, 0.64, 1.92) == pytest.approx(expected)
    assert expected == pytest.approx(108.1, abs=0.1)
    # пульс ниже покоя — нагрузка 0, не отрицательная
    assert L.trimp_banister(3600, 40, 50, 190, 0.64, 1.92) == 0


def test_trimp_estimated_without_hr_from_own_median(s):
    for i in range(5):
        s.add(_act(i + 1, D0 + timedelta(days=i), sport="trail_running", minutes=60, hr=150))
    s.add(_act(99, D0 + timedelta(days=10), sport="trail_running", minutes=30, hr=None))
    s.commit()
    stats = L.compute_activity_trimp(s)
    assert stats["estimated"] == 1
    no_hr = s.get(Activity, 99)
    with_hr = s.get(Activity, 1)
    assert no_hr.trimp_estimated is True
    assert no_hr.trimp == pytest.approx(with_hr.trimp / 2)  # те же TRIMP/мин, вдвое короче


def test_ctl_atl_tsb_acwr(s):
    # одинаковая нагрузка каждый день 60 дней
    for i in range(60):
        s.add(_act(i + 1, D0 + timedelta(days=i)))
    s.commit()
    L.compute_activity_trimp(s)
    n = L.compute_load_daily(s, until=D0 + timedelta(days=59))
    assert n == 60
    rows = {r.date: r for r in s.exec(select(LoadDaily))}
    t = rows[D0].trimp
    first, second = rows[D0], rows[D0 + timedelta(days=1)]
    assert first.ctl == pytest.approx(t / 42, abs=0.01)
    assert first.atl == pytest.approx(t / 7, abs=0.01)
    assert first.tsb == 0  # форма на утро первого дня — до нагрузки
    assert second.tsb == pytest.approx(first.ctl - first.atl, abs=0.01)  # по вчерашним CTL/ATL
    last = rows[D0 + timedelta(days=59)]
    assert last.acwr == pytest.approx(1.0)  # ровная нагрузка: 7 дней / (28 дней / 4)
    assert rows[D0 + timedelta(days=26)].acwr is None  # меньше 28 дней истории
    assert last.run_km_7d == pytest.approx(70.0)
    assert last.atl > last.ctl  # ATL догоняет быстрее


# ---------------------------------------------------------------- готовность


def _health(s, day: date, hrv: float | None, rhr: int | None, sleep_h: float | None, score: int | None = None):
    s.merge(DailyHealth(date=day, hrv_night_avg=hrv, resting_hr=rhr, sleep_s=int(sleep_h * 3600) if sleep_h else None, sleep_score=score))


def test_readiness_good_day(s):
    day = D0 + timedelta(days=40)
    for i in range(1, 29):
        _health(s, day - timedelta(days=i), 50 + (i % 2) * 4 - 2, 50, 7.5, 80)  # HRV 48/52 → mean 50, sd 2
    _health(s, day, 52, 47, 8.0, 85)  # HRV на 1 SD выше нормы, пульс на 3 ниже — оба 100
    s.commit()
    r = R.readiness(s, day)
    comp = {c.key: c for c in r.components}
    assert comp["hrv"].score == 100 and comp["resting_hr"].score == 100
    assert comp["tsb"].score is None and comp["acwr"].score is None  # нагрузки нет — веса перенормированы
    assert r.index == round((100 * 0.25 + 100 * 0.20 + comp["sleep"].score * 0.25) / 0.70)
    assert r.red_flags == 0


def test_readiness_bad_day_flags(s):
    day = D0 + timedelta(days=40)
    for i in range(1, 29):
        _health(s, day - timedelta(days=i), 50 + (i % 2) * 4 - 2, 50, 7.5)
    # три последних дня HRV 44 (z = −3), пульс +6, две короткие ночи
    for i in range(0, 3):
        _health(s, day - timedelta(days=i), 44, 56, 5.5)
    s.commit()
    r = R.readiness(s, day)
    comp = {c.key: c for c in r.components}
    assert comp["hrv"].score == 0
    flags = {f.key: f.active for f in r.flags}
    assert flags == {"hrv_low": True, "rhr_high": True, "sleep_short": True, "missed_workouts": False}
    assert r.red_flags == 3
    assert "без интенсивности" in r.advice


def test_acwr_component_zones():
    w = R.HealthWindow.__new__(R.HealthWindow)
    w.health, w.garmin = {}, {}
    day = D0
    for acwr, expected in ((1.0, 85), (1.4, 68), (1.5, 50), (2.0, 0), (0.5, 60)):
        w.load = {day - timedelta(days=1): LoadDaily(date=day, ctl=50, atl=50, tsb=0, acwr=acwr)}
        assert R._acwr_component(day, w).score == expected, acwr


def test_norm_scores_70_not_100(s):
    """Показатели ровно на уровне личной нормы дают 70: 100 — только заметно лучше нормы."""
    day = D0 + timedelta(days=40)
    for i in range(1, 29):
        _health(s, day - timedelta(days=i), 50 + (i % 2) * 4 - 2, 50, 7.5)
    _health(s, day, 50, 50, 8.0)
    s.commit()
    comp = {c.key: c for c in R.readiness(s, day).components}
    assert comp["hrv"].score == R.NORM_SCORE and comp["resting_hr"].score == R.NORM_SCORE


def test_sleep_average_covers_week(s):
    """Короткие ночи неделю назад снижают сон и сегодня (долг сна), не только последние 3 ночи."""
    day = D0 + timedelta(days=40)
    for i in range(1, 8):
        _health(s, day - timedelta(days=i), None, None, 8.0)
    _health(s, day, None, None, 8.0)
    s.commit()
    full = R.readiness(s, day).components[2].score
    for i in (5, 6):
        _health(s, day - timedelta(days=i), None, None, 4.0)
    s.commit()
    debt = R.readiness(s, day).components[2]
    assert full == 100 and debt.score < full and "среднее за 7 ноч." in debt.explanation


def test_no_data_gives_no_index(s):
    r = R.readiness(s, D0)
    assert r.index is None and "Недостаточно" in r.advice


# ---------------------------------------------------------------- тренды


def test_decoupling_by_hand(s):
    a = _act(1, D0, minutes=80, km=12)
    s.add(a)
    # первая половина: 2,8 м/с при 140; вторая: 2,8 м/с при 147 → EF падает на 4,76 %
    for i in range(4):
        s.add(ActivityLap(activity_id=1, idx=i, duration_s=1200, distance_m=3360, avg_hr=140 if i < 2 else 147, avg_speed_mps=2.8))
    s.commit()
    rows = T.decoupling(s, D0)
    assert rows[0]["decoupling_pct"] == pytest.approx((1 - 140 / 147) * 100, abs=0.1)


def test_aerobic_efficiency_weekly_median(s):
    s.add(_act(1, D0))
    for i, (hr, speed) in enumerate(((135, 2.5), (138, 2.6), (132, 2.4), (160, 3.5))):
        s.add(ActivityLap(activity_id=1, idx=i, duration_s=400, distance_m=1000, avg_hr=hr, avg_speed_mps=speed))
    s.commit()
    rows = T.aerobic_efficiency(s, D0 - timedelta(days=7))
    assert rows == [{"week": "2025-12-29", "pace_s_per_km": 400, "laps": 3}]  # круг с пульсом 160 не учитывается
