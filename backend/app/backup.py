"""Копии базы и FIT-файлов в папку GC_BACKUP_DIR (например, в Dropbox) и восстановление из них.

Копия — готовый файл SQLite со всеми данными: db/coach-ГГГГММДД-ЧЧММ.db. Снимается после синка, если
последней копии больше GC_BACKUP_EVERY_DAYS дней (по умолчанию 3: копия из Neon читает ~100 МБ, а в
бесплатном тарифе 5 ГБ трафика в месяц), хранится GC_BACKUP_KEEP последних. Копия собирается во временной
папке и переносится в Dropbox целиком: живую базу SQLite в синхронизируемой папке держать нельзя
(sqlite.org/wal.html — WAL не работает на сетевых ФС; howtocorrupt.html — копия посреди записи битая).
FIT-файлы докладываются в fit/ по одному (файл не меняется после записи). Токены Garmin не копируются:
после переустановки войти заново (`python -m app.garmin.login`).

    uv run python -m app.backup now               # снять копию сейчас
    uv run python -m app.backup restore <файл.db> [--replace]   # залить копию в рабочую базу (Neon) + FIT
"""

import argparse
import logging
import shutil
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.dbcopy import CopyError, copy_db, safe

log = logging.getLogger(__name__)

_lock = threading.Lock()
STATE: dict[str, Any] = {"running": False, "last": None, "message": None}


def _db_dir() -> Path | None:
    d = get_settings().backup_dir
    return d / "db" if d else None


def snapshots() -> list[Path]:
    d = _db_dir()
    return sorted(d.glob("coach-*.db")) if d and d.exists() else []


def last_snapshot_time() -> datetime | None:
    s = snapshots()
    if not s:
        return None
    return datetime.strptime(s[-1].stem.removeprefix("coach-"), "%Y%m%d-%H%M")


def due(now: datetime | None = None) -> bool:
    s = get_settings()
    if not s.backup_dir:
        return False
    last = last_snapshot_time()
    return last is None or (now or datetime.now()) - last >= timedelta(days=s.backup_every_days)


def mirror_fit() -> int:
    """Докопировать новые FIT-файлы в backup_dir/fit. Возвращает число скопированных."""
    s = get_settings()
    if not s.backup_dir or not s.fit_dir.exists():
        return 0
    target = s.backup_dir / "fit"
    target.mkdir(parents=True, exist_ok=True)
    n = 0
    for f in s.fit_dir.iterdir():
        t = target / f.name
        if f.is_file() and (not t.exists() or t.stat().st_size != f.stat().st_size):
            shutil.copy2(f, t)
            n += 1
    return n


def backup_now(force: bool = False) -> dict[str, Any]:
    """Снять копию, если пора (или force). Не бросает исключений — итог в STATE и в ответе."""
    s = get_settings()
    if not s.backup_dir:
        return {"skipped": "GC_BACKUP_DIR не задан"}
    if not force and not due():
        return {"skipped": f"последняя копия {last_snapshot_time():%d.%m %H:%M}, следующая через {s.backup_every_days} дн."}
    if not _lock.acquire(blocking=False):
        return {"skipped": "копия уже снимается"}
    STATE.update(running=True, message=None)
    try:
        db_dir = _db_dir()
        assert db_dir is not None
        db_dir.mkdir(parents=True, exist_ok=True)
        name = f"coach-{datetime.now():%Y%m%d-%H%M}.db"
        with tempfile.TemporaryDirectory(prefix="gc-backup-") as tmp:
            tmp_db = Path(tmp) / name
            counts = copy_db(s.db_url_direct, f"sqlite:///{tmp_db.as_posix()}")
            # копия — один файл без -wal: переключить журнал перед переносом
            import sqlite3

            con = sqlite3.connect(tmp_db)
            con.execute("PRAGMA journal_mode=DELETE")
            con.close()
            shutil.move(str(tmp_db), db_dir / name)
        for old in snapshots()[: -s.backup_keep]:
            old.unlink(missing_ok=True)
        fit = mirror_fit()
        res = {"file": str(db_dir / name), "rows": sum(counts.values()), "fit_copied": fit}
        STATE.update(last=datetime.now().isoformat(timespec="minutes"), message=f"копия {name}, строк {res['rows']}, FIT +{fit}")
        log.info("копия базы: %s", STATE["message"])
        return res
    except Exception as e:  # noqa: BLE001 — копия не должна ронять синк
        log.exception("копия базы не снялась")
        STATE["message"] = f"ошибка: {e}"[:300]
        return {"error": str(e)[:300]}
    finally:
        STATE["running"] = False
        _lock.release()


def status() -> dict[str, Any]:
    s = get_settings()
    last = last_snapshot_time()
    return {
        "enabled": bool(s.backup_dir),
        "dir": str(s.backup_dir) if s.backup_dir else None,
        "last": last.isoformat(timespec="minutes") if last else None,
        "count": len(snapshots()),
        "every_days": s.backup_every_days,
        "running": STATE["running"],
        "message": STATE["message"],
    }


def restore(snapshot: Path, replace: bool = False) -> dict[str, int]:
    """Залить копию в рабочую базу (GC_DATABASE_URL_DIRECT / GC_DATABASE_URL или локальный SQLite) и вернуть FIT."""
    from app.db import make_engine
    from app.migrate import upgrade_db

    s = get_settings()
    # копию не трогаем: читаем её дубликат во временной папке (SQLite при открытии включил бы WAL рядом
    # с файлом в Dropbox), старую копию доводим миграциями до текущей схемы
    with tempfile.TemporaryDirectory(prefix="gc-restore-") as tmp:
        work = Path(tmp) / "snapshot.db"
        shutil.copy2(snapshot, work)
        url = f"sqlite:///{work.as_posix()}"
        engine = make_engine(url, pooled=False)
        upgrade_db(engine)
        engine.dispose()
        counts = copy_db(url, s.db_url_direct, replace=replace, progress=print)
    fit_src = (s.backup_dir / "fit") if s.backup_dir else snapshot.parent.parent / "fit"
    n = 0
    if fit_src.exists():
        s.fit_dir.mkdir(parents=True, exist_ok=True)
        for f in fit_src.iterdir():
            t = s.fit_dir / f.name
            if f.is_file() and not t.exists():
                shutil.copy2(f, t)
                n += 1
    counts["fit_files_restored"] = n
    return counts


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Копии базы в GC_BACKUP_DIR и восстановление")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("now", help="снять копию сейчас")
    r = sub.add_parser("restore", help="залить копию в рабочую базу")
    r.add_argument("file", type=Path, nargs="?", help="файл копии; по умолчанию — последний в GC_BACKUP_DIR/db")
    r.add_argument("--replace", action="store_true", help="удалить данные рабочей базы перед заливкой")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    if a.cmd == "now":
        res = backup_now(force=True)
        print(res)
        return 0 if "file" in res else 1
    snap = a.file or (snapshots()[-1] if snapshots() else None)
    if snap is None:
        print("Копий нет: укажите файл")
        return 2
    print(f"{snap} → {safe(get_settings().db_url_direct)}")
    try:
        counts = restore(snap, replace=a.replace)
    except CopyError as e:
        print(f"Не восстановлено: {e}")
        return 1
    print(f"Готово: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
