"""Перенос данных между базами, копии в GC_BACKUP_DIR и восстановление из них."""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from app import backup, db
from app.config import get_settings
from app.dbcopy import CopyError, copy_db
from app.models import Activity, ActivityLap, AlcoholLog, GarminCalendarItem, SyncRun

BIG_ID = 25_356_487_312  # activityId Garmin больше INTEGER Postgres


def _fill() -> None:
    with Session(db.get_engine()) as s:
        s.add(Activity(id=BIG_ID, sport="running", start_time_utc=datetime(2026, 12, 12, 8, tzinfo=timezone.utc), local_date=date(2026, 12, 12), source="api", device_id=3_400_000_000, hr_zones_s=[10.0, 20.0]))
        s.add(ActivityLap(activity_id=BIG_ID, idx=0, distance_m=1000))
        s.add(GarminCalendarItem(id=1_797_122_405_000, date=date(2026, 12, 19), item_type="event", title="Забег", details={"distance_km": 21.1}))
        s.add(AlcoholLog(date=date(2026, 12, 12), drinks=6, note="бутылка"))
        s.add(SyncRun(kind="api", status="ok"))
        s.commit()


def test_copy_roundtrip_keeps_values(data_dir):
    _fill()
    dst = f"sqlite:///{(data_dir / 'copy.db').as_posix()}"
    counts = copy_db(str(db.get_engine().url.render_as_string(hide_password=False)), dst)
    assert counts["activities"] == 1 and counts["activity_laps"] == 1 and counts["alcohol_log"] == 1
    e = db.make_engine(dst)
    with Session(e) as s:
        a = s.get(Activity, BIG_ID)
        assert a.device_id == 3_400_000_000 and a.hr_zones_s == [10.0, 20.0] and a.start_time_utc.tzinfo is not None
        assert s.get(GarminCalendarItem, 1_797_122_405_000).details == {"distance_km": 21.1}
        s.add(ActivityLap(activity_id=BIG_ID, idx=1))  # счётчики id после копирования работают
        s.commit()
    e.dispose()
    with pytest.raises(CopyError, match="уже есть данные"):
        copy_db(str(db.get_engine().url.render_as_string(hide_password=False)), dst)
    assert copy_db(str(db.get_engine().url.render_as_string(hide_password=False)), dst, replace=True)["activity_laps"] == 1


def test_copy_into_main_resets_sequences(data_dir):
    """Копия в рабочую базу (в тестах — SQLite или тестовый Postgres): новые строки с автоинкрементом вставляются."""
    src = f"sqlite:///{(data_dir / 'src.db').as_posix()}"
    main = db.get_engine().url.render_as_string(hide_password=False)
    _fill()
    copy_db(main, src)
    copy_db(src, main, replace=True)
    with Session(db.get_engine()) as s:
        s.add(SyncRun(kind="api"))
        s.add(ActivityLap(activity_id=BIG_ID, idx=5))
        s.commit()
        assert len(s.exec(select(SyncRun)).all()) == 2


def test_backup_snapshot_retention_and_restore(data_dir, monkeypatch):
    _fill()
    bdir = data_dir / "Dropbox" / "Recova"
    monkeypatch.setenv("GC_BACKUP_DIR", str(bdir))
    monkeypatch.setenv("GC_BACKUP_KEEP", "2")
    get_settings.cache_clear()
    fit = get_settings().fit_dir
    fit.mkdir(parents=True)
    (fit / "1.fit").write_bytes(b"fit")

    assert backup.due()
    res = backup.backup_now()
    assert res["rows"] >= 5 and res["fit_copied"] == 1
    snap = backup.snapshots()[-1]
    assert not list(snap.parent.glob("*-wal")) and (bdir / "fit" / "1.fit").exists()
    assert not backup.due() and "skipped" in backup.backup_now()  # следующая — через 3 дня

    # ещё две копии с более ранними именами: хранится только GC_BACKUP_KEEP=2 последних
    for d in (3, 2):
        (snap.parent / f"coach-{(datetime.now() - timedelta(days=d)):%Y%m%d-%H%M}.db").write_bytes(snap.read_bytes())
    backup.backup_now(force=True)
    assert len(backup.snapshots()) == 2

    # восстановление: рабочая база очищается и заливается из копии, FIT возвращаются
    (fit / "1.fit").unlink()
    counts = backup.restore(backup.snapshots()[-1], replace=True)
    assert counts["activities"] == 1 and counts["fit_files_restored"] == 1
    with Session(db.get_engine()) as s:
        assert s.get(AlcoholLog, date(2026, 12, 12)).drinks == 6
    assert snap.exists() and not list(snap.parent.glob("*-wal"))  # копия в «Dropbox» не тронута


def test_backup_disabled_without_dir(data_dir):
    assert backup.backup_now() == {"skipped": "GC_BACKUP_DIR не задан"} and not backup.due()
