"""Чтение FIT: тип файла, время старта и круги (laps)."""

import io
from dataclasses import dataclass, field
from datetime import datetime, timezone

from fitparse import FitFile


@dataclass
class FitLap:
    idx: int
    start_time_utc: datetime | None
    duration_s: float | None
    distance_m: float | None
    avg_hr: float | None
    max_hr: float | None
    avg_speed_mps: float | None
    avg_cadence_spm: float | None
    trigger: str | None


@dataclass
class FitInfo:
    file_type: str | None
    start_time_utc: datetime | None
    laps: list[FitLap] = field(default_factory=list)


def _utc(value: object) -> datetime | None:
    # fitparse отдаёт naive datetime в UTC
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    return None


def _cadence_spm(msg) -> float | None:  # noqa: ANN001
    # В FIT каденс бега — шаги одной ноги в минуту (+ дробная часть); шагов в минуту вдвое больше.
    cad = msg.get_value("avg_running_cadence")
    if cad is None:
        cad = msg.get_value("avg_cadence")
    if cad is None:
        return None
    frac = msg.get_value("avg_fractional_cadence") or 0
    return round((cad + frac) * 2, 1)


def read_fit(data: bytes, with_laps: bool = True) -> FitInfo:
    """Разобрать FIT. Для не-activity файлов останавливаемся после file_id."""
    fit = FitFile(io.BytesIO(data), check_crc=False)
    file_type: str | None = None
    time_created: datetime | None = None
    session_start: datetime | None = None
    first_record: datetime | None = None
    laps: list[FitLap] = []

    for msg in fit.get_messages():
        name = msg.name
        if name == "file_id":
            file_type = msg.get_value("type")
            time_created = _utc(msg.get_value("time_created"))
            if file_type != "activity":
                break
        elif name == "record" and first_record is None:
            first_record = _utc(msg.get_value("timestamp"))
        elif name == "session" and session_start is None:
            session_start = _utc(msg.get_value("start_time"))
        elif name == "lap" and with_laps:
            speed = msg.get_value("enhanced_avg_speed")
            if speed is None:
                speed = msg.get_value("avg_speed")
            laps.append(
                FitLap(
                    idx=len(laps),
                    start_time_utc=_utc(msg.get_value("start_time")),
                    duration_s=msg.get_value("total_timer_time"),
                    distance_m=msg.get_value("total_distance"),
                    avg_hr=msg.get_value("avg_heart_rate"),
                    max_hr=msg.get_value("max_heart_rate"),
                    avg_speed_mps=speed,
                    avg_cadence_spm=_cadence_spm(msg),
                    trigger=msg.get_value("lap_trigger"),
                )
            )

    start = session_start or first_record or time_created
    return FitInfo(file_type=file_type, start_time_utc=start, laps=laps)


# ---------------------------------------------------------------- трек для карты

SEMICIRCLE = 180 / 2**31  # координаты в FIT — «полукружия» (sint32): градусы = значение · 180 / 2³¹
TRACK_POINTS = 600  # столько точек хватает для линии на карте; 1 точка/с дала бы 3000+


def _deg(v: object) -> float | None:
    return round(v * SEMICIRCLE, 6) if isinstance(v, (int, float)) else None


def read_track(data: bytes, max_points: int = TRACK_POINTS) -> dict:
    """Маршрут из FIT: прореженные точки [широта, долгота, км от старта, темп с/км, пульс] и концы кругов.
    Без GPS (дорожка, зал) — пустой список точек."""
    fit = FitFile(io.BytesIO(data), check_crc=False)
    pts: list[list] = []
    laps: list[list[float]] = []
    for msg in fit.get_messages(["record", "lap"]):
        if msg.name == "lap":
            lat, lon = _deg(msg.get_value("end_position_lat")), _deg(msg.get_value("end_position_long"))
            if lat is not None and lon is not None:
                laps.append([lat, lon])
            continue
        lat, lon = _deg(msg.get_value("position_lat")), _deg(msg.get_value("position_long"))
        if lat is None or lon is None:
            continue
        speed = msg.get_value("enhanced_speed")
        if speed is None:
            speed = msg.get_value("speed")
        dist = msg.get_value("distance")
        pace = round(1000 / speed) if speed and speed > 0.5 else None  # медленнее ~33 мин/км — стоял, темп не показываем
        pts.append([lat, lon, round(dist / 1000, 3) if dist is not None else None, pace, msg.get_value("heart_rate")])
    step = max(1, -(-len(pts) // max_points))  # потолок деления
    thin = pts[::step]
    if pts and thin[-1] is not pts[-1]:
        thin.append(pts[-1])  # финиш — всегда
    return {"points": thin, "laps": laps, "total_points": len(pts)}
