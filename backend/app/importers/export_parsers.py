"""Разбор JSON из архива Garmin «Export Your Data» в строки наших таблиц.

Единицы в архиве (проверено на реальных данных, см. docs/01-data-archive.md):
- distance, elevationGain/Loss — сантиметры;
- duration, movingDuration, elapsedDuration, hrTimeInZone_N — миллисекунды;
- avgSpeed — м/с ÷ 10;
- beginTimestamp — epoch мс UTC; startTimeLocal — epoch мс «локального времени как будто UTC».
"""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

RUN_SPORTS = {"running", "trail_running", "treadmill_running", "track_running", "indoor_running"}


def _ms_to_utc(ms: float | None) -> datetime | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def _ms_to_naive(ms: float | None) -> datetime | None:
    dt = _ms_to_utc(ms)
    return dt.replace(tzinfo=None) if dt else None


def _div(value: float | None, by: float) -> float | None:
    return None if value is None else value / by


def _iso_utc(value: str | None) -> datetime | None:
    # "2026-12-10T22:33:51.0" (GMT)
    if not value:
        return None
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def _cal_date(value: Any) -> date | None:
    """calendarDate бывает строкой 'YYYY-MM-DD' или epoch в мс (MetricsAcuteTrainingLoad)."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date()
    return date.fromisoformat(str(value)[:10])


def pace_s_per_km(speed_mps: float | None) -> float | None:
    if not speed_mps or speed_mps <= 0:
        return None
    return 1000.0 / speed_mps


# ---------------------------------------------------------------- тренировки


def iter_export_activities(doc: Any) -> Iterable[dict[str, Any]]:
    for block in doc if isinstance(doc, list) else [doc]:
        yield from block.get("summarizedActivitiesExport", [])


def parse_export_activity(a: dict[str, Any], tz: ZoneInfo) -> dict[str, Any]:
    start_utc = _ms_to_utc(a.get("beginTimestamp") or a.get("startTimeGmt"))
    if start_utc is None:
        raise ValueError("нет beginTimestamp")
    start_local = _ms_to_naive(a.get("startTimeLocal"))
    local_date = start_local.date() if start_local else start_utc.astimezone(tz).date()

    speed = _div(a.get("avgSpeed"), 0.1)  # м/с÷10 → м/с
    sport = a.get("activityType") or "other"

    cadence = a.get("avgDoubleCadence")
    if cadence is None and a.get("avgRunCadence") is not None:
        cadence = a["avgRunCadence"] * 2

    zones = [a.get(f"hrTimeInZone_{i}") for i in range(7)]
    hr_zones_s = [round((z or 0) / 1000, 1) for z in zones] if any(z is not None for z in zones) else None

    return {
        "id": int(a["activityId"]),
        "name": a.get("name"),
        "sport": sport,
        "sport_type": a.get("sportType"),
        "start_time_utc": start_utc,
        "start_time_local": start_local,
        "local_date": local_date,
        "duration_s": _div(a.get("duration"), 1000),
        "moving_s": _div(a.get("movingDuration"), 1000),
        "elapsed_s": _div(a.get("elapsedDuration"), 1000),
        "distance_m": _div(a.get("distance"), 100),
        "avg_hr": a.get("avgHr"),
        "max_hr": a.get("maxHr"),
        "avg_speed_mps": speed,
        "avg_pace_s_per_km": pace_s_per_km(speed) if sport in RUN_SPORTS or sport == "walking" or sport == "hiking" else None,
        "elevation_gain_m": _div(a.get("elevationGain"), 100),
        "elevation_loss_m": _div(a.get("elevationLoss"), 100),
        "avg_cadence_spm": cadence,
        "avg_power_w": a.get("avgPower"),
        "te_aerobic": a.get("aerobicTrainingEffect"),
        "te_anaerobic": a.get("anaerobicTrainingEffect"),
        "training_load": a.get("activityTrainingLoad"),
        "vo2max": a.get("vO2MaxValue"),
        "hr_zones_s": hr_zones_s,
        "lap_count": a.get("lapCount"),
        "garmin_workout_id": a.get("workoutId"),
        "device_id": a.get("deviceId"),
        "source": "export",
    }


# ---------------------------------------------------------------- здоровье по дням


def parse_sleep(s: dict[str, Any]) -> tuple[date, dict[str, Any]] | None:
    d = _cal_date(s.get("calendarDate"))
    deep, light, rem = s.get("deepSleepSeconds"), s.get("lightSleepSeconds"), s.get("remSleepSeconds")
    if d is None or (deep is None and light is None):
        return None  # пустые записи (часы не носили)
    return d, {
        "sleep_s": (deep or 0) + (light or 0) + (rem or 0),
        "sleep_deep_s": deep,
        "sleep_light_s": light,
        "sleep_rem_s": rem,
        "sleep_awake_s": s.get("awakeSleepSeconds"),
        "sleep_score": (s.get("sleepScores") or {}).get("overallScore"),
        "sleep_start_utc": _iso_utc(s.get("sleepStartTimestampGMT")),
        "sleep_end_utc": _iso_utc(s.get("sleepEndTimestampGMT")),
        "respiration_avg": s.get("averageRespiration"),
    }


def parse_uds(u: dict[str, Any]) -> tuple[date, dict[str, Any]] | None:
    d = _cal_date(u.get("calendarDate"))
    if d is None:
        return None
    stress = None
    for agg in (u.get("allDayStress") or {}).get("aggregatorList", []):
        if agg.get("type") == "TOTAL":
            stress = agg.get("averageStressLevel")
    bb_max = bb_min = None
    for st in (u.get("bodyBattery") or {}).get("bodyBatteryStatList", []):
        if st.get("bodyBatteryStatType") == "HIGHEST":
            bb_max = st.get("statsValue")
        elif st.get("bodyBatteryStatType") == "LOWEST":
            bb_min = st.get("statsValue")
    if stress is not None and stress < 0:
        stress = None  # -1/-2: недостаточно данных
    return d, {
        "resting_hr": u.get("restingHeartRate"),
        "steps": u.get("totalSteps"),
        "stress_avg": stress,
        "body_battery_max": bb_max,
        "body_battery_min": bb_min,
    }


def parse_health_status(h: dict[str, Any]) -> tuple[date, dict[str, Any]] | None:
    d = _cal_date(h.get("calendarDate"))
    if d is None:
        return None
    for m in h.get("metrics", []):
        if m.get("type") == "HRV" and m.get("value"):
            return d, {"hrv_night_avg": m["value"], "hrv_status": m.get("status")}
    return None


# ---------------------------------------------------------------- метрики (несколько записей в день → берём нужную)


def _latest_per_day(rows: Iterable[dict[str, Any]], ts_key: str = "timestamp") -> dict[date, dict[str, Any]]:
    out: dict[date, dict[str, Any]] = {}
    for r in rows:
        d = _cal_date(r.get("calendarDate"))
        if d is None:
            continue
        if d not in out or str(r.get(ts_key) or "") >= str(out[d].get(ts_key) or ""):
            out[d] = r
    return out


def parse_readiness(rows: Iterable[dict[str, Any]]) -> dict[date, dict[str, Any]]:
    """Утренняя готовность: запись AFTER_WAKEUP_RESET, иначе самая ранняя за день."""
    by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        d = _cal_date(r.get("calendarDate"))
        if d:
            by_day[d].append(r)
    out = {}
    for d, items in by_day.items():
        items.sort(key=lambda r: str(r.get("timestamp") or ""))
        morning = next((r for r in items if r.get("inputContext") == "AFTER_WAKEUP_RESET"), items[0])
        out[d] = {
            "score": morning.get("score"),
            "level": morning.get("level"),
            "feedback": morning.get("feedbackShort"),
            "recovery_time_min": morning.get("recoveryTime"),
            "_hrv_weekly_avg": morning.get("hrvWeeklyAverage"),
        }
    return out


def parse_acute_load(rows: Iterable[dict[str, Any]]) -> dict[date, dict[str, Any]]:
    return {
        d: {
            "acute_load": r.get("dailyTrainingLoadAcute"),
            "chronic_load": r.get("dailyTrainingLoadChronic"),
            "acwr": r.get("dailyAcuteChronicWorkloadRatio"),
            "acwr_status": r.get("acwrStatus"),
        }
        for d, r in _latest_per_day(rows).items()
    }


def parse_vo2max(rows: Iterable[dict[str, Any]]) -> dict[date, dict[str, Any]]:
    out: dict[date, dict[str, Any]] = defaultdict(dict)
    for r in rows:
        d = _cal_date(r.get("calendarDate"))
        if d is None or r.get("vo2MaxValue") is None:
            continue
        key = "vo2max_cycling" if r.get("sport") == "CYCLING" else "vo2max_running"
        out[d][key] = r["vo2MaxValue"]
    return dict(out)


def parse_race_predictions(rows: Iterable[dict[str, Any]]) -> dict[date, dict[str, Any]]:
    return {
        d: {
            "race_pred_5k_s": r.get("raceTime5K"),
            "race_pred_10k_s": r.get("raceTime10K"),
            "race_pred_hm_s": r.get("raceTimeHalf"),
            "race_pred_m_s": r.get("raceTimeMarathon"),
        }
        for d, r in _latest_per_day(rows).items()
    }


def parse_training_status(rows: Iterable[dict[str, Any]]) -> dict[date, dict[str, Any]]:
    return {d: {"training_status": r.get("trainingStatus")} for d, r in _latest_per_day(rows).items()}


def parse_hr_zones(zones: list[dict[str, Any]]) -> dict[str, Any]:
    """Пульсовые зоны по видам спорта → поля athlete_settings."""
    by_sport = {z.get("sport", "DEFAULT"): z for z in zones}
    main = by_sport.get("RUNNING") or by_sport.get("DEFAULT") or {}
    return {
        "max_hr": main.get("maxHeartRateUsed"),
        "rest_hr": main.get("restingHeartRateUsed"),
        "lthr": main.get("lactateThresholdHeartRateUsed"),
        "hr_zones": {
            sport: {
                "method": z.get("trainingMethod"),
                "floors": [z.get(f"zone{i}Floor") for i in range(1, 6)],
                "max_hr": z.get("maxHeartRateUsed"),
            }
            for sport, z in by_sport.items()
        },
    }
