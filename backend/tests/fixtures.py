"""Синтетический архив Garmin в той же структуре и тех же единицах, что и настоящий.

Правдоподобные значения пробежки 5,03 км за 35:07; id, логин и устройство — условные.
"""

import io
import json
import zipfile

LOGIN = "someone@example.com"

RUN = {
    "activityId": 24000000001,  # больше 2³¹, как настоящие id Garmin (проверка BIGINT)
    "name": "Morning Run",
    "activityType": "running",
    "sportType": "RUNNING",
    "beginTimestamp": 1796932218000,
    "startTimeGmt": 1796932218000.0,
    "startTimeLocal": 1796935818000.0,  # +1 ч, Europe/Madrid зимой
    "duration": 2107194.091796875,
    "movingDuration": 2038566.9860839844,
    "elapsedDuration": 2107194.091796875,
    "distance": 503010.009765625,
    "elevationGain": 575.0,
    "elevationLoss": 555.0,
    "avgSpeed": 0.238700008392334,
    "avgHr": 140.0,
    "maxHr": 157.0,
    "avgRunCadence": 73.0,
    "avgDoubleCadence": 147.234375,
    "aerobicTrainingEffect": 3.1,
    "anaerobicTrainingEffect": 2.1,
    "activityTrainingLoad": 111.8,
    "vO2MaxValue": 47.0,
    "hrTimeInZone_0": 29068,
    "hrTimeInZone_1": 559314,
    "hrTimeInZone_2": 992579,
    "hrTimeInZone_3": 514408,
    "lapCount": 26,
    "workoutId": 1700000001,
    "deviceId": 3400000001,
}

PULLUPS = {
    "activityId": 25300000001,
    "name": "Strength",
    "activityType": "strength_training",
    "sportType": "TRAINING",
    "beginTimestamp": 1796800000000,
    "startTimeLocal": 1796803600000.0,
    "duration": 900000.0,
    "avgHr": 110.0,
}

SLEEP = [
    {
        "calendarDate": "2026-12-11",
        "sleepStartTimestampGMT": "2026-12-10T22:33:51.0",
        "sleepEndTimestampGMT": "2026-12-11T06:46:51.0",
        "deepSleepSeconds": 3600,
        "lightSleepSeconds": 19620,
        "remSleepSeconds": 2280,
        "awakeSleepSeconds": 4080,
        "averageRespiration": 15.2,
        "sleepScores": {"overallScore": 64},
    },
    {"calendarDate": "2026-12-09", "retro": False},  # пустая ночь
]

UDS = [
    {
        "calendarDate": "2026-12-11",
        "restingHeartRate": 51,
        "totalSteps": 9861,
        "allDayStress": {"aggregatorList": [{"type": "AWAKE", "averageStressLevel": 40}, {"type": "TOTAL", "averageStressLevel": 32}]},
        "bodyBattery": {
            "bodyBatteryStatList": [
                {"bodyBatteryStatType": "HIGHEST", "statsValue": 90},
                {"bodyBatteryStatType": "LOWEST", "statsValue": 14},
            ]
        },
    }
]

HEALTH_STATUS = [
    {"calendarDate": "2026-12-11", "metrics": [{"type": "HRV", "value": 42.0, "status": "IN_RANGE"}, {"type": "HR", "value": 61.0, "status": "IN_RANGE"}]}
]

READINESS = [
    {"calendarDate": "2026-12-11", "timestamp": "2026-12-11T20:00:00.0", "inputContext": "AFTER_POST_EXERCISE_RESET", "score": 40, "hrvWeeklyAverage": 45},
    {"calendarDate": "2026-12-11", "timestamp": "2026-12-11T07:29:56.0", "inputContext": "AFTER_WAKEUP_RESET", "score": 56, "level": "MODERATE", "recoveryTime": 559, "hrvWeeklyAverage": 44},
]

ACUTE = [
    {"calendarDate": 1796947200000, "timestamp": 1796974196000, "dailyTrainingLoadAcute": 367, "dailyTrainingLoadChronic": 418, "dailyAcuteChronicWorkloadRatio": 0.8, "acwrStatus": "OPTIMAL"}
]

MAXMET = [{"calendarDate": "2026-12-10", "sport": "RUNNING", "vo2MaxValue": 47.0}]
PREDICTIONS = [
    {"calendarDate": "2026-12-11", "timestamp": "2026-12-10T23:04:56.0", "raceTime5K": 1572, "raceTime10K": 3339, "raceTimeHalf": 7604, "raceTimeMarathon": 16914}
]
STATUS = [{"calendarDate": "2026-12-11", "timestamp": "2026-12-11T07:29:56.0", "sport": "RUNNING", "trainingStatus": "PRODUCTIVE"}]
ZONES = [
    {"trainingMethod": "LACTATE_THRESHOLD", "restingHeartRateUsed": 51, "lactateThresholdHeartRateUsed": 163, "zone1Floor": 93, "zone2Floor": 100, "zone3Floor": 130, "zone4Floor": 149, "zone5Floor": 167, "maxHeartRateUsed": 186, "sport": "DEFAULT"},
    {"trainingMethod": "LACTATE_THRESHOLD", "restingHeartRateUsed": 51, "lactateThresholdHeartRateUsed": 167, "zone1Floor": 110, "zone2Floor": 134, "zone3Floor": 149, "zone4Floor": 158, "zone5Floor": 166, "maxHeartRateUsed": 186, "sport": "RUNNING"},
]


def build_export_zip(activities: list[dict] | None = None) -> bytes:
    acts = activities if activities is not None else [RUN, PULLUPS]
    files = {
        f"DI_CONNECT/DI-Connect-Fitness/{LOGIN}_1_summarizedActivities.json": [{"summarizedActivitiesExport": acts}],
        "DI_CONNECT/DI-Connect-Wellness/2026-12-01_2026-12-11_1_sleepData.json": SLEEP,
        "DI_CONNECT/DI-Connect-Aggregator/UDSFile_2026-12-01_2026-12-11.json": UDS,
        "DI_CONNECT/DI-Connect-Wellness/2026-12-01_2026-12-11_1_healthStatusData.json": HEALTH_STATUS,
        "DI_CONNECT/DI-Connect-Wellness/1_heartRateZones.json": ZONES,
        "DI_CONNECT/DI-Connect-Metrics/TrainingReadinessDTO_1_2_3.json": READINESS,
        "DI_CONNECT/DI-Connect-Metrics/MetricsAcuteTrainingLoad_1_2_3.json": ACUTE,
        "DI_CONNECT/DI-Connect-Metrics/MetricsMaxMetData_1_2_3.json": MAXMET,
        "DI_CONNECT/DI-Connect-Metrics/RunRacePredictions_1_2_3.json": PREDICTIONS,
        "DI_CONNECT/DI-Connect-Metrics/TrainingHistory_1_2_3.json": STATUS,
        "INREACH/something.json": {"ignored": True},
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, json.dumps(content))
    return buf.getvalue()
