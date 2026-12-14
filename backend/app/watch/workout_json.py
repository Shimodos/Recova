"""Шаги тренировки плана → Garmin Connect workout JSON.

Формат шагов плана (planner/generator.py):
    {"kind": "warmup" | "run" | "interval" | "recovery" | "cooldown" | "walk", "distance_m": float, "target": {...}}
    вместо distance_m — "duration_s": float (шаг по времени; бег/ходьба у тренера «Бег / ходьба»)
    {"kind": "repeat", "count": int, "steps": [...]}
Ходьба — шаг восстановления без цели: отдельного типа «ходьба» в списке типов шагов Garmin нет.
Цель: {"type": "hr", "low": bpm, "high": bpm} или {"type": "pace", "from_s_per_km": s, "to_s_per_km": s}.

Идентификаторы типов шагов, условий окончания и целей берём из garminconnect.workout
(они взяты библиотекой из /workout-service/workout/types). Сборку проверяет pydantic-модель
RunningWorkout той же библиотеки.
"""

from __future__ import annotations

from typing import Any

from garminconnect.workout import (
    ConditionType,
    CustomHeartRateTarget,
    ExecutableStep,
    PaceTarget,
    RepeatGroup,
    RunningWorkout,
    StepType,
    TargetType,
    WorkoutSegment,
    create_repeat_group,
)

from ..models import PlannedWorkout

# Какие типы тренировок плана отправляются на часы (силовая, велосипед и отдых — нет)
PUSH_TYPES = {"easy", "long", "tempo", "intervals", "marathon_pace", "recovery", "race"}

_STEP_TYPES: dict[str, tuple[int, str, int]] = {
    "warmup": (StepType.WARMUP, "warmup", 1),
    "cooldown": (StepType.COOLDOWN, "cooldown", 2),
    "run": (StepType.INTERVAL, "interval", 3),  # в Garmin Connect для бега этот шаг называется «Бег»
    "interval": (StepType.INTERVAL, "interval", 3),
    "recovery": (StepType.RECOVERY, "recovery", 4),
    "walk": (StepType.RECOVERY, "recovery", 4),
}

_DISTANCE = {
    "conditionTypeId": ConditionType.DISTANCE,
    "conditionTypeKey": "distance",
    "displayOrder": 3,
    "displayable": True,
}
_TIME = {  # как в create_interval_step библиотеки garminconnect
    "conditionTypeId": ConditionType.TIME,
    "conditionTypeKey": "time",
    "displayOrder": 2,
    "displayable": True,
}
_NO_TARGET = {"workoutTargetTypeId": TargetType.NO_TARGET, "workoutTargetTypeKey": "no.target", "displayOrder": 1}


class WorkoutBuildError(ValueError):
    pass


def _target(t: dict[str, Any] | None) -> dict[str, Any]:
    """Цель шага → поля ExecutableStep (targetType, targetValueOne/Two, zoneNumber)."""
    if not t:
        return {"targetType": _NO_TARGET}
    if t["type"] == "hr":
        tgt: CustomHeartRateTarget | PaceTarget = CustomHeartRateTarget(lower_limit=t["low"], upper_limit=t["high"])
    elif t["type"] == "pace":
        # темп хранится как скорость в м/с, поэтому нижняя граница — более медленный темп
        tgt = PaceTarget(lower_limit=1000 / t["to_s_per_km"], upper_limit=1000 / t["from_s_per_km"])
    else:
        raise WorkoutBuildError(f"неизвестный тип цели: {t['type']}")
    return {
        "targetType": {"workoutTargetTypeId": tgt.target_type, "workoutTargetTypeKey": tgt.target_type_key, "displayOrder": 1},
        "targetValueOne": round(tgt.lower_limit, 4),
        "targetValueTwo": round(tgt.upper_limit, 4),
        "zoneNumber": None,
    }


def _steps(items: list[dict[str, Any]], counter: list[int]) -> list[ExecutableStep | RepeatGroup]:
    out: list[ExecutableStep | RepeatGroup] = []
    for s in items:
        counter[0] += 1
        order = counter[0]
        if s["kind"] == "repeat":
            if int(s["count"]) < 1 or not s.get("steps"):
                raise WorkoutBuildError("повтор без шагов или с числом повторов < 1")
            out.append(create_repeat_group(int(s["count"]), _steps(s["steps"], counter), order))
            continue
        if s["kind"] not in _STEP_TYPES:
            raise WorkoutBuildError(f"неизвестный шаг: {s['kind']}")
        if s.get("duration_s"):
            if s["duration_s"] <= 0:
                raise WorkoutBuildError(f"шаг {s['kind']} без длительности")
            end, value = _TIME, round(float(s["duration_s"]))
        elif s.get("distance_m") and s["distance_m"] > 0:
            end, value = _DISTANCE, round(float(s["distance_m"]), 1)
        else:
            raise WorkoutBuildError(f"шаг {s['kind']} без дистанции")
        type_id, type_key, display = _STEP_TYPES[s["kind"]]
        out.append(
            ExecutableStep(
                stepOrder=order,
                stepType={"stepTypeId": type_id, "stepTypeKey": type_key, "displayOrder": display},
                endCondition=end,
                endConditionValue=value,
                **_target(s.get("target")),
            )
        )
    return out


def workout_name(w: PlannedWorkout) -> str:
    return f"{w.date.strftime('%d.%m')} {w.title}"


def build_workout(w: PlannedWorkout) -> dict[str, Any]:
    """Тренировка плана → словарь для api.upload_workout (тот же, что даёт RunningWorkout.to_dict())."""
    if w.type not in PUSH_TYPES:
        raise WorkoutBuildError(f"тип «{w.type}» на часы не отправляется")
    if not w.structure:
        raise WorkoutBuildError("у тренировки нет шагов")
    workout = RunningWorkout(
        workoutName=workout_name(w),
        description=(w.description or "")[:500] or None,
        estimatedDurationInSecs=int(w.target_duration_s or 0),
        workoutSegments=[
            WorkoutSegment(
                segmentOrder=1,
                sportType={"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
                workoutSteps=_steps(w.structure, [0]),
            )
        ],
    )
    return workout.to_dict()
