from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.importers import export_parsers as p
from tests import fixtures as fx

TZ = ZoneInfo("Europe/Madrid")


def test_activity_units():
    a = p.parse_export_activity(fx.RUN, TZ)
    assert a["id"] == 24000000001
    assert a["distance_m"] == pytest.approx(5030.1, abs=0.1)
    assert a["duration_s"] == pytest.approx(2107.2, abs=0.1)
    assert a["avg_speed_mps"] == pytest.approx(2.387, abs=0.001)
    # 5,03 км за 35:07 → 6:59/км
    assert a["avg_pace_s_per_km"] == pytest.approx(419, abs=1)
    assert a["elevation_gain_m"] == pytest.approx(5.75)
    assert a["avg_cadence_spm"] == pytest.approx(147.2, abs=0.1)
    assert a["hr_zones_s"][2] == pytest.approx(992.6, abs=0.1)
    assert sum(a["hr_zones_s"]) == pytest.approx(2095.4, abs=0.5)


def test_activity_times():
    a = p.parse_export_activity(fx.RUN, TZ)
    assert a["start_time_utc"] == datetime(2026, 12, 10, 19, 50, 18, tzinfo=timezone.utc)
    assert a["start_time_local"] == datetime(2026, 12, 10, 20, 50, 18)
    assert a["local_date"] == date(2026, 12, 10)


def test_strength_has_no_pace():
    a = p.parse_export_activity(fx.PULLUPS, TZ)
    assert a["sport"] == "strength_training"
    assert a["avg_pace_s_per_km"] is None
    assert a["distance_m"] is None


def test_sleep_and_empty_night():
    d, v = p.parse_sleep(fx.SLEEP[0])
    assert d == date(2026, 12, 11)
    assert v["sleep_s"] == 3600 + 19620 + 2280  # без бодрствования
    assert v["sleep_score"] == 64
    assert p.parse_sleep(fx.SLEEP[1]) is None


def test_uds():
    d, v = p.parse_uds(fx.UDS[0])
    assert v == {"resting_hr": 51, "steps": 9861, "stress_avg": 32, "body_battery_max": 90, "body_battery_min": 14}


def test_hrv():
    d, v = p.parse_health_status(fx.HEALTH_STATUS[0])
    assert v == {"hrv_night_avg": 42.0, "hrv_status": "IN_RANGE"}


def test_readiness_takes_morning_record():
    r = p.parse_readiness(fx.READINESS)[date(2026, 12, 11)]
    assert r["score"] == 56
    assert r["_hrv_weekly_avg"] == 44


def test_acute_load_epoch_date():
    assert list(p.parse_acute_load(fx.ACUTE)) == [date(2026, 12, 11)]


def test_hr_zones_prefer_running():
    z = p.parse_hr_zones(fx.ZONES)
    assert z["lthr"] == 167
    assert z["hr_zones"]["RUNNING"]["floors"] == [110, 134, 149, 158, 166]
