"""Единственная точка доступа к Garmin Connect (неофициальная библиотека garminconnect).

Если Garmin опять поменяет вход или эндпоинты, чинить нужно только этот файл.
"""

import logging
import time
from collections.abc import Callable
from typing import Any

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

from app.config import get_settings

log = logging.getLogger(__name__)

PayloadSink = Callable[[str, str, Any], None]


class GarminAuthRequired(Exception):
    """Нет токенов или они отозваны: нужен `python -m app.garmin.login`."""


class GarminError(Exception):
    pass


def token_path() -> str:
    return str(get_settings().tokens_dir)


def has_tokens() -> bool:
    return (get_settings().tokens_dir / "garmin_tokens.json").exists()


class GarminClient:
    """Тонкая обёртка: пауза между запросами, повтор на 429, сохранение сырых ответов."""

    RETRY_WAITS_S = (30, 90, 240)

    def __init__(self, sink: PayloadSink | None = None) -> None:
        self._api: Garmin | None = None
        self._sink = sink
        self._last_call = 0.0
        self._interval = get_settings().garmin_request_interval

    def connect(self) -> None:
        if not has_tokens():
            raise GarminAuthRequired("Нет сохранённых токенов Garmin")
        api = Garmin()
        try:
            api.login(token_path())  # токены обновятся и сохранятся сами
        except GarminConnectAuthenticationError as e:
            raise GarminAuthRequired(str(e)) from e
        except GarminConnectConnectionError as e:
            raise GarminError(str(e)) from e
        self._api = api

    @property
    def api(self) -> Garmin:
        if self._api is None:
            self.connect()
        assert self._api is not None
        return self._api

    def _call(self, endpoint: str, key: str, fn: Callable[[], Any], *, store: bool = True) -> Any:
        for attempt in range(len(self.RETRY_WAITS_S) + 1):
            wait = self._interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                result = fn()
                break
            except GarminConnectTooManyRequestsError:
                if attempt == len(self.RETRY_WAITS_S):
                    raise GarminError(f"{endpoint}: Garmin отвечает 429 (слишком много запросов)") from None
                log.warning("429 на %s, жду %s с", endpoint, self.RETRY_WAITS_S[attempt])
                time.sleep(self.RETRY_WAITS_S[attempt])
            except GarminConnectAuthenticationError as e:
                raise GarminAuthRequired(str(e)) from e
            except GarminConnectConnectionError as e:
                raise GarminError(f"{endpoint}: {e}") from e
            finally:
                self._last_call = time.monotonic()
        if store and self._sink is not None:
            self._sink(endpoint, key, result)
        return result

    # ---- чтение

    def activities_by_date(self, start: str, end: str) -> list[dict[str, Any]]:
        return self._call("activities", f"{start}..{end}", lambda: self.api.get_activities_by_date(start, end, sortorder="asc")) or []

    def calendar_month(self, year: int, month: int) -> dict[str, Any]:
        """Календарь Garmin Connect за месяц (month — 1..12): тренировки, события, активности, сон днём."""
        return self._call("calendar", f"{year}-{month:02d}", lambda: self.api.get_scheduled_workouts(year, month)) or {}

    def workout(self, workout_id: int) -> dict[str, Any]:
        """Тренировка из библиотеки Garmin: описание и шаги."""
        return self._call("workout", str(workout_id), lambda: self.api.get_workout_by_id(workout_id)) or {}

    def activity_original(self, activity_id: int) -> bytes:
        """Оригинальный файл активности: zip с FIT внутри."""
        fmt = Garmin.ActivityDownloadFormat.ORIGINAL
        return self._call("activity_original", str(activity_id), lambda: self.api.download_activity(str(activity_id), dl_fmt=fmt), store=False)

    def sleep(self, cdate: str) -> dict[str, Any]:
        return self._call("sleep", cdate, lambda: self.api.get_sleep_data(cdate)) or {}

    def hrv(self, cdate: str) -> dict[str, Any] | None:
        return self._call("hrv", cdate, lambda: self.api.get_hrv_data(cdate))

    def daily_stats(self, cdate: str) -> dict[str, Any]:
        return self._call("stats", cdate, lambda: self.api.get_stats(cdate)) or {}

    def training_readiness(self, cdate: str) -> list[dict[str, Any]]:
        return self._call("training_readiness", cdate, lambda: self.api.get_training_readiness(cdate)) or []

    def race_predictions(self, start: str, end: str) -> Any:
        return self._call("race_predictions", f"{start}..{end}", lambda: self.api.get_race_predictions(start, end, "daily"))

    def max_metrics(self, cdate: str) -> Any:
        return self._call("max_metrics", cdate, lambda: self.api.get_max_metrics(cdate))

    def training_status(self, cdate: str) -> Any:
        return self._call("training_status", cdate, lambda: self.api.get_training_status(cdate))

    # ---- запись: тренировки на часы (этап M5)

    def upload_workout(self, workout: dict[str, Any]) -> dict[str, Any]:
        return self._call("workout_upload", workout.get("workoutName", ""), lambda: self.api.upload_workout(workout)) or {}

    def schedule_workout(self, workout_id: int, cdate: str) -> dict[str, Any]:
        return self._call("workout_schedule", f"{workout_id}@{cdate}", lambda: self.api.schedule_workout(workout_id, cdate)) or {}

    def unschedule_workout(self, schedule_id: int) -> Any:
        return self._call("workout_unschedule", str(schedule_id), lambda: self.api.unschedule_workout(schedule_id), store=False)

    def delete_workout(self, workout_id: int) -> Any:
        return self._call("workout_delete", str(workout_id), lambda: self.api.delete_workout(workout_id), store=False)

    def download_workout_fit(self, workout_id: int) -> bytes:
        return self._call("workout_fit", str(workout_id), lambda: self.api.download_workout(workout_id), store=False)
