"""Импорт архива Garmin «Export Your Data».

    uv run python -m app.importers.garmin_export path/to/export.zip [--no-fit]

Импорт идемпотентный: повторный запуск обновляет строки по activityId и по дате,
уже разобранные FIT пропускает. Незнакомые файлы архива пропускаются и попадают в отчёт.
"""

import argparse
import bisect
import fnmatch
import io
import json
import logging
import os
import sys
import zipfile
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlmodel import Session, delete, select

from app.analytics.load import recompute_all
from app.config import get_settings
from app.db import get_engine
from app.fit import FitInfo, read_fit
from app.importers import export_parsers as p
from app.models import Activity, ActivityLap, AthleteSettings, DailyHealth, FitFile, GarminReadiness, Metrics, SyncRun, utcnow
from app.repo import upsert

log = logging.getLogger(__name__)

# Насколько старт в FIT может отличаться от beginTimestamp сводки
FIT_MATCH_TOLERANCE_S = 120

# Шаблоны путей внутри архива (логин в именах файлов заменён на *)
PATTERNS: dict[str, str] = {
    "activities": "DI_CONNECT/DI-Connect-Fitness/*summarizedActivities.json",
    "sleep": "DI_CONNECT/DI-Connect-Wellness/*sleepData.json",
    "uds": "DI_CONNECT/DI-Connect-Aggregator/UDSFile_*.json",
    "health_status": "DI_CONNECT/DI-Connect-Wellness/*healthStatusData.json",
    "hr_zones": "DI_CONNECT/DI-Connect-Wellness/*heartRateZones.json",
    "readiness": "DI_CONNECT/DI-Connect-Metrics/TrainingReadinessDTO_*.json",
    "acute_load": "DI_CONNECT/DI-Connect-Metrics/MetricsAcuteTrainingLoad_*.json",
    "vo2max": "DI_CONNECT/DI-Connect-Metrics/MetricsMaxMetData_*.json",
    "race_predictions": "DI_CONNECT/DI-Connect-Metrics/RunRacePredictions_*.json",
    "training_status": "DI_CONNECT/DI-Connect-Metrics/TrainingHistory_*.json",
    "fit_zips": "DI_CONNECT/DI-Connect-Uploaded-Files/*.zip",
}


@dataclass
class ImportReport:
    activities_by_sport: Counter = field(default_factory=Counter)
    activity_range: tuple[date | None, date | None] = (None, None)
    days_health: int = 0
    days_metrics: int = 0
    days_readiness: int = 0
    fit_seen: int = 0
    fit_types: Counter = field(default_factory=Counter)
    fit_linked: int = 0
    fit_unlinked: int = 0
    laps: int = 0
    skipped_files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "activities": sum(self.activities_by_sport.values()),
            "activities_by_sport": dict(self.activities_by_sport.most_common()),
            "activity_range": [str(d) if d else None for d in self.activity_range],
            "days_health": self.days_health,
            "days_metrics": self.days_metrics,
            "days_readiness": self.days_readiness,
            "fit_seen": self.fit_seen,
            "fit_types": {str(k): v for k, v in self.fit_types.most_common()},
            "fit_linked": self.fit_linked,
            "fit_unlinked_activity_files": self.fit_unlinked,
            "laps": self.laps,
            "skipped_files": len(self.skipped_files),
            "errors": self.errors[:50],
        }

    def text(self) -> str:
        d = self.as_dict()
        lines = [
            f"Тренировок: {d['activities']} ({d['activity_range'][0]} → {d['activity_range'][1]})",
            "  " + ", ".join(f"{k} {v}" for k, v in d["activities_by_sport"].items()),
            f"Дней со здоровьем: {self.days_health}, с метриками: {self.days_metrics}, с готовностью Garmin: {self.days_readiness}",
            f"FIT: просмотрено {self.fit_seen}, привязано к тренировкам {self.fit_linked}, "
            f"тренировочных без пары {self.fit_unlinked}, кругов {self.laps}",
            f"Пропущено файлов архива: {len(self.skipped_files)}; ошибок: {len(self.errors)}",
        ]
        lines += [f"  ! {e}" for e in self.errors[:10]]
        return "\n".join(lines)


Progress = Callable[[str], None]


def _members(zf: zipfile.ZipFile, key: str) -> list[str]:
    return sorted(n for n in zf.namelist() if fnmatch.fnmatch(n, PATTERNS[key]))


def _load_json(zf: zipfile.ZipFile, name: str) -> Any:
    with zf.open(name) as f:
        return json.load(f)


def _rows(zf: zipfile.ZipFile, key: str, report: ImportReport) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in _members(zf, key):
        try:
            doc = _load_json(zf, name)
            out += doc if isinstance(doc, list) else [doc]
        except Exception as e:  # noqa: BLE001 — парсер терпимый
            report.errors.append(f"{name}: {e}")
    return out


def import_json_part(zf: zipfile.ZipFile, session: Session, report: ImportReport, progress: Progress) -> None:
    tz = get_settings().tz

    # --- тренировки
    progress("Тренировки…")
    dates: list[date] = []
    for name in _members(zf, "activities"):
        try:
            doc = _load_json(zf, name)
        except Exception as e:  # noqa: BLE001
            report.errors.append(f"{name}: {e}")
            continue
        for raw in p.iter_export_activities(doc):
            try:
                values = p.parse_export_activity(raw, tz)
            except Exception as e:  # noqa: BLE001
                report.errors.append(f"activity {raw.get('activityId')}: {e}")
                continue
            existing = session.get(Activity, values["id"])
            if existing is not None and existing.source == "api":
                # из API данные свежее; архив только дополняет пустые поля
                upsert(session, Activity, values["id"], {k: v for k, v in values.items() if k != "source" and getattr(existing, k) is None})
            else:
                values["raw_json"] = json.dumps(raw, ensure_ascii=False)
                upsert(session, Activity, values["id"], values, keep_existing=False)
            report.activities_by_sport[values["sport"]] += 1
            dates.append(values["local_date"])
    if dates:
        report.activity_range = (min(dates), max(dates))
    session.commit()

    # --- здоровье по дням
    progress("Сон, пульс покоя, HRV…")
    health_days: set[date] = set()
    for key, parser in (("sleep", p.parse_sleep), ("uds", p.parse_uds), ("health_status", p.parse_health_status)):
        for row in _rows(zf, key, report):
            parsed = parser(row)
            if parsed:
                d, values = parsed
                upsert(session, DailyHealth, d, values)
                health_days.add(d)
    session.commit()

    # --- готовность и нагрузка от Garmin
    progress("Готовность и нагрузка Garmin…")
    readiness = p.parse_readiness(_rows(zf, "readiness", report))
    acute = p.parse_acute_load(_rows(zf, "acute_load", report))
    for d in set(readiness) | set(acute):
        values = {**acute.get(d, {}), **readiness.get(d, {})}
        hrv_week = values.pop("_hrv_weekly_avg", None)
        upsert(session, GarminReadiness, d, values)
        if hrv_week:
            upsert(session, DailyHealth, d, {"hrv_weekly_avg": hrv_week})
            health_days.add(d)
    report.days_readiness = len(set(readiness) | set(acute))
    report.days_health = len(health_days)

    # --- метрики
    progress("VO2max, прогнозы, статус…")
    metric_days: set[date] = set()
    for key, parser in (("vo2max", p.parse_vo2max), ("race_predictions", p.parse_race_predictions), ("training_status", p.parse_training_status)):
        for d, values in parser(_rows(zf, key, report)).items():
            upsert(session, Metrics, d, values)
            metric_days.add(d)
    report.days_metrics = len(metric_days)

    # --- пульсовые зоны → настройки
    for name in _members(zf, "hr_zones"):
        try:
            upsert(session, AthleteSettings, 1, p.parse_hr_zones(_load_json(zf, name)))
        except Exception as e:  # noqa: BLE001
            report.errors.append(f"{name}: {e}")
    session.commit()

    known = {n for key in PATTERNS for n in _members(zf, key)}
    report.skipped_files = [n for n in zf.namelist() if not n.endswith("/") and n not in known]


# ---------------------------------------------------------------- FIT


def _parse_fit_job(job: tuple[str, bytes]) -> tuple[str, FitInfo | None, str | None]:
    name, data = job
    try:
        return name, read_fit(data), None
    except Exception as e:  # noqa: BLE001
        return name, None, str(e)


class ActivityIndex:
    """Поиск тренировки по времени старта (± FIT_MATCH_TOLERANCE_S)."""

    def __init__(self, session: Session) -> None:
        rows = session.exec(select(Activity.start_time_utc, Activity.id)).all()
        pairs = sorted((ts.timestamp(), aid) for ts, aid in rows)
        self.times = [t for t, _ in pairs]
        self.ids = [a for _, a in pairs]

    def find(self, start: datetime | None) -> int | None:
        if start is None or not self.times:
            return None
        t = start.timestamp()
        i = bisect.bisect_left(self.times, t)
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(self.times):
                diff = abs(self.times[j] - t)
                if diff <= FIT_MATCH_TOLERANCE_S and (best is None or diff < best[0]):
                    best = (diff, self.ids[j])
        return best[1] if best else None


def store_activity_fit(session: Session, name: str, data: bytes, info: FitInfo, index: ActivityIndex, report: ImportReport) -> None:
    settings = get_settings()
    activity_id = index.find(info.start_time_utc)
    if activity_id is None:
        rel = Path("fit") / "unlinked" / name
        report.fit_unlinked += 1
    else:
        rel = Path("fit") / f"{activity_id}.fit"
        report.fit_linked += 1
    target = settings.data_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)

    session.merge(FitFile(name=name, path=rel.as_posix(), file_type="activity", start_time_utc=info.start_time_utc, activity_id=activity_id, laps_parsed=activity_id is not None))
    if activity_id is not None:
        act = session.get(Activity, activity_id)
        if act is not None:
            act.fit_path = rel.as_posix()
        session.exec(delete(ActivityLap).where(ActivityLap.activity_id == activity_id))
        for lap in info.laps:
            session.add(
                ActivityLap(
                    activity_id=activity_id,
                    idx=lap.idx,
                    start_time_utc=lap.start_time_utc,
                    duration_s=lap.duration_s,
                    distance_m=lap.distance_m,
                    avg_hr=lap.avg_hr,
                    max_hr=lap.max_hr,
                    avg_speed_mps=lap.avg_speed_mps,
                    avg_pace_s_per_km=p.pace_s_per_km(lap.avg_speed_mps),
                    avg_cadence_spm=lap.avg_cadence_spm,
                    trigger=lap.trigger,
                )
            )
        report.laps += len(info.laps)


def import_fit_part(zf: zipfile.ZipFile, session: Session, report: ImportReport, progress: Progress, workers: int | None = None) -> None:
    index = ActivityIndex(session)
    done = set(session.exec(select(FitFile.name)).all())
    workers = workers or max(1, (os.cpu_count() or 2) - 1)

    with ProcessPoolExecutor(max_workers=workers) as pool:
        for outer_name in _members(zf, "fit_zips"):
            progress(f"FIT из {outer_name.rsplit('/', 1)[-1]}…")
            # вложенный zip читаем в память целиком (до ~60 МБ): seek по сжатому потоку очень медленный
            with zipfile.ZipFile(io.BytesIO(zf.read(outer_name))) as inner:
                jobs = []
                for info in inner.infolist():
                    if not info.filename.lower().endswith(".fit"):
                        continue
                    name = info.filename.rsplit("/", 1)[-1].rsplit("_", 1)[-1]  # убрать логин из имени
                    report.fit_seen += 1
                    if name in done:
                        continue
                    jobs.append((name, inner.read(info)))
            data_by_name = dict(jobs)
            for i, (name, info, err) in enumerate(pool.map(_parse_fit_job, jobs, chunksize=8)):
                if err or info is None:
                    report.errors.append(f"FIT {name}: {err}")
                    continue
                report.fit_types[info.file_type] += 1
                if info.file_type == "activity":
                    store_activity_fit(session, name, data_by_name[name], info, index, report)
                else:
                    # мониторинг, сон и т.п.: запоминаем, что видели, файл не храним
                    session.merge(FitFile(name=name, path="", file_type=str(info.file_type), start_time_utc=info.start_time_utc))
                if i % 200 == 199:
                    session.commit()
            session.commit()


def import_export(zip_path: Path, *, with_fit: bool = True, progress: Progress = print, workers: int | None = None) -> ImportReport:
    report = ImportReport()
    with Session(get_engine()) as session:
        run = SyncRun(kind="export", message=str(zip_path.name))
        session.add(run)
        session.commit()
        try:
            with zipfile.ZipFile(zip_path) as zf:
                import_json_part(zf, session, report, progress)
                if with_fit:
                    import_fit_part(zf, session, report, progress, workers)
            progress("Нагрузка: TRIMP, CTL/ATL/TSB…")
            recompute_all(session)
            run.status = "ok"
        except Exception as e:
            session.rollback()
            run.status = "error"
            report.errors.append(f"импорт прерван: {e}")
            raise
        finally:
            run.finished_at = utcnow()
            run.stats = report.as_dict()
            session.add(run)
            session.commit()
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Импорт архива Garmin Export Your Data")
    parser.add_argument("zip", type=Path)
    parser.add_argument("--no-fit", action="store_true", help="не разбирать FIT (быстро, без кругов)")
    parser.add_argument("--workers", type=int, default=None)
    args = parser.parse_args(argv)
    if not args.zip.exists():
        print(f"Нет файла: {args.zip}", file=sys.stderr)
        return 2
    from app.migrate import upgrade_db

    upgrade_db()
    report = import_export(args.zip, with_fit=not args.no_fit, workers=args.workers)
    print(report.text())
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(main())
