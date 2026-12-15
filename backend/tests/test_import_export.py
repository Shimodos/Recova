from datetime import date, datetime, timedelta, timezone

from sqlmodel import Session, select

from app.db import get_engine
from app.importers.garmin_export import ActivityIndex, import_export
from app.models import Activity, AthleteSettings, DailyHealth, GarminReadiness, Metrics, SyncRun
from tests import fixtures as fx


def _run_import(data_dir, content: bytes):
    path = data_dir / "export.zip"
    path.write_bytes(content)
    return import_export(path, with_fit=False, progress=lambda _m: None)


def test_import_fills_tables(data_dir):
    report = _run_import(data_dir, fx.build_export_zip())
    assert report.activities_by_sport == {"running": 1, "strength_training": 1}
    assert "INREACH/something.json" in report.skipped_files
    assert report.errors == []

    with Session(get_engine()) as s:
        run = s.get(Activity, 24000000001)
        assert run.source == "export" and run.raw_json
        h = s.get(DailyHealth, date(2026, 12, 11))
        assert (h.resting_hr, h.hrv_night_avg, h.hrv_weekly_avg, h.sleep_score) == (51, 42.0, 44, 64)
        r = s.get(GarminReadiness, date(2026, 12, 11))
        assert (r.score, r.acwr) == (56, 0.8)
        m = s.get(Metrics, date(2026, 12, 11))
        assert m.race_pred_m_s == 16914 and m.training_status == "PRODUCTIVE"
        assert s.get(Metrics, date(2026, 12, 10)).vo2max_running == 47.0
        assert s.get(AthleteSettings, 1).lthr == 167
        assert s.exec(select(SyncRun)).one().status == "ok"


def test_raw_json_is_not_loaded_by_default():
    """Сырой JSON тренировки — отложенная колонка: вся история с ним занимала ~165 МБ и вешала сервер."""
    from sqlmodel import select

    sql = str(select(Activity))
    assert "activities.id" in sql and "raw_json" not in sql


def test_import_is_idempotent(data_dir):
    _run_import(data_dir, fx.build_export_zip())
    _run_import(data_dir, fx.build_export_zip())
    with Session(get_engine()) as s:
        assert len(s.exec(select(Activity)).all()) == 2
        assert len(s.exec(select(DailyHealth)).all()) == 1


def test_export_does_not_overwrite_api_rows(data_dir):
    with Session(get_engine()) as s:
        s.add(Activity(id=24000000001, sport="running", name="from api", start_time_utc=datetime(2026, 12, 10, 19, 50, 18, tzinfo=timezone.utc), local_date=date(2026, 12, 10), source="api", distance_m=5031.0))
        s.commit()
    _run_import(data_dir, fx.build_export_zip())
    with Session(get_engine()) as s:
        a = s.get(Activity, 24000000001)
        assert a.source == "api" and a.name == "from api" and a.distance_m == 5031.0
        assert a.avg_cadence_spm is not None  # пустые поля дополнены из архива


def test_fit_matching_by_start_time(data_dir):
    _run_import(data_dir, fx.build_export_zip())
    start = datetime(2026, 12, 10, 19, 50, 18, tzinfo=timezone.utc)
    with Session(get_engine()) as s:
        idx = ActivityIndex(s)
    assert idx.find(start + timedelta(seconds=3)) == 24000000001
    assert idx.find(start - timedelta(seconds=90)) == 24000000001
    assert idx.find(start + timedelta(minutes=10)) is None
    assert idx.find(None) is None
