"""Разбор ответов Garmin Connect API.

Имена полей сверены с моделями garminconnect.typed (0.3.22). Единицы API (метры, секунды, м/с)
отличаются от архива; при синке перекрытие с архивом проверяется автоматически (см. sync.unit_check).
Ответы без типизированной модели (max_metrics, training_status, race_predictions) разбираются
терпимо: если структура не та — поле просто не заполняется. Чтобы посмотреть сырой ответ, включите
GC_STORE_RAW_PAYLOADS=true — он сохранится в raw_payloads (по умолчанию выключено).
"""

from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.importers.export_parsers import RUN_SPORTS, pace_s_per_km


def _gmt(value: str | None) -> datetime | None:
    # "2026-12-10 19:50:18"
    if not value:
        return None
    return datetime.fromisoformat(value.replace("T", " ")[:19]).replace(tzinfo=timezone.utc)


def _local(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("T", " ")[:19])


def parse_api_activity(a: dict[str, Any], tz: ZoneInfo) -> dict[str, Any]:
    start_utc = _gmt(a.get("startTimeGMT"))
    if start_utc is None:
        raise ValueError("нет startTimeGMT")
    start_local = _local(a.get("startTimeLocal"))
    sport = (a.get("activityType") or {}).get("typeKey") or "other"
    speed = a.get("averageSpeed")
    zones = [a.get(f"hrTimeInZone_{i}") for i in range(7)]
    return {
        "id": int(a["activityId"]),
        "name": a.get("activityName"),
        "sport": sport,
        "sport_type": None,
        "start_time_utc": start_utc,
        "start_time_local": start_local,
        "local_date": start_local.date() if start_local else start_utc.astimezone(tz).date(),
        "duration_s": a.get("duration"),
        "moving_s": a.get("movingDuration"),
        "elapsed_s": a.get("elapsedDuration"),
        "distance_m": a.get("distance"),
        "avg_hr": a.get("averageHR"),
        "max_hr": a.get("maxHR"),
        "avg_speed_mps": speed,
        "avg_pace_s_per_km": pace_s_per_km(speed) if sport in RUN_SPORTS or sport in ("walking", "hiking") else None,
        "elevation_gain_m": a.get("elevationGain"),
        "elevation_loss_m": a.get("elevationLoss"),
        "avg_cadence_spm": a.get("averageRunningCadenceInStepsPerMinute"),
        "avg_power_w": a.get("avgPower"),
        "te_aerobic": a.get("aerobicTrainingEffect"),
        "te_anaerobic": a.get("anaerobicTrainingEffect"),
        "training_load": a.get("activityTrainingLoad"),
        "vo2max": a.get("vO2MaxValue"),
        # в API время в зонах в секундах (сверено с архивом 2026-12-11); hrTimeInZone_0 API не отдаёт
        "hr_zones_s": [z or 0 for z in zones] if any(z is not None for z in zones) else None,
        "lap_count": a.get("lapCount"),
        "garmin_workout_id": a.get("workoutId"),
        "device_id": a.get("deviceId"),
        "source": "api",
    }


def parse_api_sleep(payload: dict[str, Any]) -> dict[str, Any]:
    dto = payload.get("dailySleepDTO") or {}
    deep, light, rem = dto.get("deepSleepSeconds"), dto.get("lightSleepSeconds"), dto.get("remSleepSeconds")
    if deep is None and light is None:
        return {}
    start, end = dto.get("sleepStartTimestampGMT"), dto.get("sleepEndTimestampGMT")
    overall = ((dto.get("sleepScores") or {}).get("overall") or {}).get("value")
    return {
        "sleep_s": dto.get("sleepTimeSeconds") or (deep or 0) + (light or 0) + (rem or 0),
        "sleep_deep_s": deep,
        "sleep_light_s": light,
        "sleep_rem_s": rem,
        "sleep_awake_s": dto.get("awakeSleepSeconds"),
        "sleep_score": overall,
        "sleep_start_utc": datetime.fromtimestamp(start / 1000, tz=timezone.utc) if start else None,
        "sleep_end_utc": datetime.fromtimestamp(end / 1000, tz=timezone.utc) if end else None,
        "respiration_avg": dto.get("averageRespirationValue"),
    }


EARLY_FROM_MIN, EARLY_TO_MIN = 30, 210  # первые 3 ч сна с 30-й минуты (Pietilä et al. 2018)


def _window_avgs(points: list[dict[str, Any]] | None, start_ms: int) -> tuple[float | None, float | None]:
    """Средние значения ряда (пульс каждые 2 мин, HRV каждые 5 мин) за первые 3 ч сна и за остаток ночи."""
    a, b = start_ms + EARLY_FROM_MIN * 60_000, start_ms + EARLY_TO_MIN * 60_000
    early, late = [], []
    for p in points or []:
        v, t = p.get("value"), p.get("startGMT")
        if not v or t is None or t < start_ms:
            continue
        (early if a <= t < b else late if t >= b else []).append(float(v))
    return (round(sum(early) / len(early), 1) if early else None, round(sum(late) / len(late), 1) if late else None)


def parse_sleep_night(payload: dict[str, Any], tz: ZoneInfo) -> dict[str, Any]:
    """Профиль ночи из get_sleep_data: пульс и HRV первых 3 ч сна и остатка ночи, Body Battery, стресс.

    Массивы sleepHeartRate и hrvData библиотека не типизирует; поля `value` и `startGMT` (мс)
    сверены с настоящими ответами. Местное время засыпания считается из GMT: библиотека
    предупреждает, что sleepStartTimestampLocal бывает сдвинут дважды. {} — ночи нет."""
    dto = payload.get("dailySleepDTO") or {}
    start = dto.get("sleepStartTimestampGMT")
    if not start or not dto.get("sleepTimeSeconds"):
        return {}
    start_utc = datetime.fromtimestamp(start / 1000, tz=timezone.utc)
    early_hr, late_hr = _window_avgs(payload.get("sleepHeartRate"), start)
    early_hrv, late_hrv = _window_avgs(payload.get("hrvData"), start)
    return {
        "sleep_start_utc": start_utc,
        "sleep_start_local": start_utc.astimezone(tz).replace(tzinfo=None),
        "sleep_s": dto.get("sleepTimeSeconds"),
        "early_hr": early_hr,
        "late_hr": late_hr,
        "early_hrv": early_hrv,
        "late_hrv": late_hrv,
        "bb_change": payload.get("bodyBatteryChange"),
        "sleep_stress": dto.get("avgSleepStress"),
        "resting_hr": payload.get("restingHeartRate"),
    }


def parse_api_hrv(payload: dict[str, Any] | None) -> dict[str, Any]:
    summary = (payload or {}).get("hrvSummary") or {}
    return {
        "hrv_night_avg": summary.get("lastNightAvg"),
        "hrv_weekly_avg": summary.get("weeklyAvg"),
        "hrv_status": summary.get("status"),
    }


def parse_api_stats(payload: dict[str, Any]) -> dict[str, Any]:
    stress = payload.get("averageStressLevel")
    return {
        "resting_hr": payload.get("restingHeartRate"),
        "steps": payload.get("totalSteps"),
        "stress_avg": stress if stress is not None and stress >= 0 else None,
        "body_battery_max": payload.get("bodyBatteryHighestValue"),
        "body_battery_min": payload.get("bodyBatteryLowestValue"),
    }


def parse_api_readiness(items: list[dict[str, Any]]) -> dict[str, Any]:
    if not items:
        return {}
    items = sorted(items, key=lambda r: str(r.get("timestamp") or ""))
    morning = next((r for r in items if r.get("inputContext") == "AFTER_WAKEUP_RESET"), items[0])
    return {
        "score": morning.get("score"),
        "level": morning.get("level"),
        "feedback": morning.get("feedbackShort"),
        "recovery_time_min": morning.get("recoveryTime"),
    }


def _walk(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def parse_api_vo2max(payload: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for d in _walk(payload):
        value = d.get("vo2MaxPreciseValue") or d.get("vo2MaxValue")
        if value:
            # структура ответа не типизирована: велосипед узнаём по полю sport, иначе считаем бегом
            key ="vo2max_cycling" if "cycling" in str(d.get("sport", "")).lower() else "vo2max_running"
            out.setdefault(key, round(float(value), 1))
    return out


def parse_api_training_status(payload: Any) -> dict[str, Any]:
    for d in _walk(payload):
        status = d.get("trainingStatus")
        if isinstance(status, str):
            return {"training_status": status}
    return {}


def parse_api_race_predictions(payload: Any) -> dict[date, dict[str, Any]]:
    out: dict[date, dict[str, Any]] = {}
    for d in _walk(payload):
        if "raceTimeMarathon" in d and d.get("calendarDate"):
            out[date.fromisoformat(str(d["calendarDate"])[:10])] = {
                "race_pred_5k_s": d.get("raceTime5K"),
                "race_pred_10k_s": d.get("raceTime10K"),
                "race_pred_hm_s": d.get("raceTimeHalf"),
                "race_pred_m_s": d.get("raceTimeMarathon"),
            }
    return out
