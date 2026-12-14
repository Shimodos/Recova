"""Маршрут для карты из FIT: перевод координат, прореживание, концы кругов, тренировки без GPS."""

from datetime import date, datetime, timezone

from fastapi.testclient import TestClient
from sqlmodel import Session

from app import fit
from app.db import get_engine
from app.models import Activity


class Msg:
    def __init__(self, name: str, **values: object) -> None:
        self.name, self._v = name, values

    def get_value(self, key: str) -> object:
        return self._v.get(key)


def _semi(deg: float) -> int:
    return round(deg / fit.SEMICIRCLE)


def _fake_fit(monkeypatch, msgs: list[Msg]) -> None:
    class Fake:
        def __init__(self, *a, **k) -> None:  # noqa: ANN002, ANN003
            pass

        def get_messages(self, names=None):  # noqa: ANN001, ANN201
            return [m for m in msgs if names is None or m.name in names]

    monkeypatch.setattr(fit, "FitFile", Fake)


def test_track_degrees_thinning_and_laps(monkeypatch):
    recs = [Msg("record", position_lat=_semi(39.47 + i * 1e-5), position_long=_semi(-0.37), distance=i * 3.0, enhanced_speed=3.0, heart_rate=140)
            for i in range(2000)]
    recs.insert(5, Msg("record", distance=15.0, heart_rate=139))  # без координат (потеря GPS) — пропускается
    recs.append(Msg("lap", end_position_lat=_semi(39.48), end_position_long=_semi(-0.37)))
    _fake_fit(monkeypatch, recs)
    t = fit.read_track(b"x", max_points=500)
    p = t["points"]
    assert t["total_points"] == 2000 and len(p) <= 501
    assert abs(p[0][0] - 39.47) < 1e-5 and abs(p[0][1] + 0.37) < 1e-5
    assert p[-1][2] == round(1999 * 3 / 1000, 3)  # финиш всегда в треке
    assert p[0][3] == 333 and p[0][4] == 140  # 3 м/с → 5:33/км
    assert t["laps"] == [[39.48, -0.37]]


def test_standing_still_has_no_pace(monkeypatch):
    _fake_fit(monkeypatch, [Msg("record", position_lat=_semi(39.47), position_long=_semi(-0.37), distance=0.0, speed=0.2, heart_rate=90)] * 2)
    assert fit.read_track(b"x")["points"][0][3] is None


def test_no_gps_or_no_fit(monkeypatch, data_dir):
    from app.main import app

    app.state.enable_scheduler = False
    with Session(get_engine()) as s:
        s.add(Activity(id=1, sport="treadmill_running", local_date=date(2026, 12, 1), start_time_utc=datetime(2026, 12, 1, 8, tzinfo=timezone.utc), source="api"))
        s.add(Activity(id=2, sport="running", local_date=date(2026, 12, 2), start_time_utc=datetime(2026, 12, 2, 8, tzinfo=timezone.utc), source="api", fit_path="fit/2.fit"))
        s.commit()
    (data_dir / "fit").mkdir()
    (data_dir / "fit" / "2.fit").write_bytes(b"x")
    _fake_fit(monkeypatch, [Msg("record", distance=10.0, heart_rate=120)])
    with TestClient(app) as c:
        assert c.get("/api/activities/1/track").json()["reason"] == "нет FIT-файла"
        r = c.get("/api/activities/2/track").json()
        assert r["points"] == [] and "нет координат" in r["reason"]
        assert c.get("/api/activities/999/track").status_code == 404
