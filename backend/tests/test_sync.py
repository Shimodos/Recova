"""Синк с подставным клиентом: структура ответов как в garminconnect.typed."""

from datetime import date, datetime, timedelta

from sqlmodel import Session, select

from app.config import get_settings
from app.db import get_engine
from app.garmin.client import GarminAuthRequired, GarminError
from app.garmin.sync import sync_daily
from app.models import Activity, DailyHealth, GarminCalendarItem, GarminReadiness, Metrics, SyncRun


class FakeClient:
    def __init__(self, today: date) -> None:
        self.today = today
        self.requested_start: str | None = None

    def activities_by_date(self, start, end):
        self.requested_start = start
        return [
            {
                "activityId": 999,
                "activityName": "Morning Run",
                "startTimeGMT": f"{self.today} 06:00:00",
                "startTimeLocal": f"{self.today} 07:00:00",
                "activityType": {"typeKey": "running"},
                "duration": 3000.0,
                "distance": 10000.0,
                "averageSpeed": 3.333,
                "averageHR": 145.0,
                "averageRunningCadenceInStepsPerMinute": 170.0,
            }
        ]

    def activity_original(self, activity_id):
        raise GarminError("нет FIT в тесте")

    def sleep(self, c):
        return {"dailySleepDTO": {"deepSleepSeconds": 3600, "lightSleepSeconds": 14400, "remSleepSeconds": 5400, "sleepTimeSeconds": 23400, "sleepScores": {"overall": {"value": 80}}}}

    def hrv(self, c):
        return {"hrvSummary": {"lastNightAvg": 48, "weeklyAvg": 46, "status": "BALANCED"}}

    def daily_stats(self, c):
        return {"restingHeartRate": 50, "totalSteps": 12000, "averageStressLevel": -1, "bodyBatteryHighestValue": 95, "bodyBatteryLowestValue": 20}

    def training_readiness(self, c):
        return [{"timestamp": f"{c}T07:00:00", "inputContext": "AFTER_WAKEUP_RESET", "score": 77, "level": "HIGH"}]

    def max_metrics(self, c):
        return [{"generic": {"calendarDate": c, "vo2MaxPreciseValue": 47.4}}]

    def training_status(self, c):
        return {"mostRecentTrainingStatus": {"latestTrainingStatusData": {"123": {"trainingStatus": "PRODUCTIVE"}}}}

    def race_predictions(self, start, end):
        return [{"calendarDate": end, "raceTime5K": 1500, "raceTime10K": 3200, "raceTimeHalf": 7300, "raceTimeMarathon": 16000}]

    calendar_calls = 0
    workout_calls = 0

    def calendar_month(self, year, month):
        """Как ответ /calendar-service/year/{y}/month/{m-1}: тренировка плана Garmin Coach сегодня, забег через 7 дней,
        плюс активность и дневной сон — их календарь не хранит."""
        self.calendar_calls += 1
        race = self.today + timedelta(days=7)
        items = [
            {"id": 1, "itemType": "workout", "title": "Прогрессирующая пробежка", "date": str(self.today), "sportTypeKey": "running", "atpPlanId": 77, "workoutId": 555},
            {"id": 2, "itemType": "event", "title": "План Полумарафон", "date": str(race), "isRace": True,
             "completionTarget": {"value": 21.1, "unit": "kilometer", "unitType": "distance"}, "eventTimeLocal": {"startTimeHhMm": "08:00"}},
            {"id": 3, "itemType": "activity", "title": "Morning Run", "date": str(self.today)},
            {"id": 4, "itemType": "nap", "date": str(self.today)},
        ]
        return {"calendarItems": [i for i in items if date.fromisoformat(i["date"]).year == year and date.fromisoformat(i["date"]).month == month]}

    def workout(self, workout_id):
        self.workout_calls += 1
        return {
            "workoutId": workout_id, "description": "Разминка, лёгкий бег, быстрый финиш, заминка.", "estimatedDurationInSecs": 3600,
            "workoutSegments": [{"workoutSteps": [
                {"type": "ExecutableStepDTO", "stepOrder": 1, "stepType": {"stepTypeKey": "warmup"}, "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 300.0, "targetType": {"workoutTargetTypeKey": "no.target"}},
                {"type": "ExecutableStepDTO", "stepOrder": 2, "stepType": {"stepTypeKey": "interval"}, "endCondition": {"conditionTypeKey": "time"}, "endConditionValue": 2400.0, "targetType": {"workoutTargetTypeKey": "no.target"}, "description": "Бегите на удобной скорости."},
            ]}],
        }


def _today() -> date:
    return datetime.now(get_settings().tz).date()


def test_sync_writes_everything(data_dir):
    today = _today()
    client = FakeClient(today)
    run = sync_daily(days=2, client=client)
    assert run.status == "partial"  # FIT не скачался — это ошибка, но не падение
    assert run.stats["activities_new"] == 1
    assert client.requested_start == str(today - timedelta(days=30))  # первый синк: 30 дней
    with Session(get_engine()) as s:
        a = s.get(Activity, 999)
        assert a.source == "api" and round(a.avg_pace_s_per_km) == 300
        h = s.get(DailyHealth, today)
        assert (h.resting_hr, h.hrv_night_avg, h.sleep_score, h.stress_avg) == (50, 48, 80, None)
        assert s.get(GarminReadiness, today).score == 77
        m = s.get(Metrics, today)
        assert (m.vo2max_running, m.training_status, m.race_pred_m_s) == (47.4, "PRODUCTIVE", 16000)
        # календарь Garmin — в каждом синке: тренировка плана и забег, без активностей и сна
        cal = {c.id: c for c in s.exec(select(GarminCalendarItem)).all()}
        assert set(cal) == {1, 2}
        assert cal[1].plan_id == 77 and cal[1].details["steps"][0] == {"kind": "warmup", "label": "Разминка", "end": "5:00"}
        assert cal[2].is_race and cal[2].details == {"distance_km": 21.1, "start_time": "08:00"}
    assert client.calendar_calls == 14 and client.workout_calls == 1
    assert run.stats["calendar"] == {"workouts": 1, "events": 1, "details": 1}


def test_calendar_is_replaced_and_details_cached(data_dir):
    today = _today()
    sync_daily(days=1, client=FakeClient(today))
    again = FakeClient(today)
    sync_daily(days=1, client=again)
    assert again.workout_calls == 0  # шаги той же тренировки уже есть — не перечитываем

    class Gone(FakeClient):  # в Garmin тренировку удалили — у нас она тоже исчезает; шаги не перечитываются
        def calendar_month(self, year, month):
            data = super().calendar_month(year, month)
            data["calendarItems"] = [i for i in data["calendarItems"] if i["id"] != 1]
            return data

    client = Gone(today)
    sync_daily(days=1, client=client)
    with Session(get_engine()) as s:
        assert {c.id for c in s.exec(select(GarminCalendarItem)).all()} == {2}


def test_first_sync_of_the_day_is_full_and_the_next_ones_are_short(data_dir):
    class Counting(FakeClient):
        sleep_calls = 0

        def sleep(self, c):
            self.sleep_calls += 1
            return super().sleep(c)

    today = _today()
    first = Counting(today)
    run = sync_daily(client=first)  # глубину выбирает синк: сегодня полного ещё не было
    assert run.stats["full"] is True and first.sleep_calls == 7 and first.calendar_calls == 14
    second = Counting(today)
    run = sync_daily(client=second)
    assert run.stats["full"] is False and second.sleep_calls == 3
    assert second.calendar_calls == 4  # прошлый месяц, текущий и два вперёд
    with Session(get_engine()) as s:  # короткий синк не трогает месяцы вне своего окна
        assert {c.id for c in s.exec(select(GarminCalendarItem)).all()} == {1, 2}


def test_next_sync_starts_from_last_activity_minus_overlap(data_dir):
    today = _today()
    sync_daily(days=1, client=FakeClient(today))
    client = FakeClient(today)
    sync_daily(days=1, client=client)
    assert client.requested_start == str(today - timedelta(days=2))


def test_auth_required_is_reported(data_dir):
    class NoAuth(FakeClient):
        def activities_by_date(self, start, end):
            raise GarminAuthRequired("token expired")

    run = sync_daily(days=1, client=NoAuth(_today()))
    assert run.status == "auth_required"
    assert "app.garmin.login" in run.message
    with Session(get_engine()) as s:
        assert s.exec(select(SyncRun)).one().status == "auth_required"
