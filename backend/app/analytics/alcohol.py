"""Ночи, похожие на алкоголь, и статистика по ним. Формула открыта — каждое число с пояснением.

Опора — Pietilä et al. 2018 (JMIR Mental Health, 4098 человек, сравнение каждого с самим собой):
в первые 3 ч сна после большой дозы (> 0,75 г/кг, в среднем ~7 порций по 12 г) пульс выше на 8,7 уд/мин,
RMSSD ниже на 12,9 мс; после средней (0,25–0,75 г/кг) — +4,0 уд/мин и −5,7 мс. Эффект есть и от малой дозы.

Балл ночи 0–100 — сумма отклонений от личной нормы (медиана «чистых» ночей за 28 дней):
  пульс первых 3 ч сна  — 40 баллов при +8 уд/мин и больше;
  HRV первых 3 ч сна    — 40 баллов при −13 мс и больше;
  заряд Body Battery    — 10 баллов при −40 и больше;
  стресс во сне         — 10 баллов при +15 и больше.
Нет HRV (до 2025 года) — веса остальных перенормируются. ≥ 60 — «похоже на алкоголь», 40–59 — «возможно».

Те же сдвиги дают болезнь, тяжёлая тренировка, поздний ужин, жара, перелёт. Поэтому:
  накануне тренировка с TRIMP > max(80, 2× среднего за 28 дней) — ночь «после нагрузки», не считается;
  3+ ночи подряд с баллом ≥ 40 — «держится: болезнь или стресс?», не считается.
Отметки атлета («пил: N порций») важнее формулы: по ним считается личная реакция и точность формулы.
"""

import statistics as st
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.models import Activity, AlcoholLog, DailyHealth, LoadDaily, SleepNight

BASE_DAYS = 28
MIN_BASE = 10
LIKELY, POSSIBLE = 60, 40
PERSIST_NIGHTS = 3
# (ключ, вес, полный балл при отклонении, знак: +1 — плохо, когда выше нормы)
PARTS = (("early_hr", 40, 8.0, +1), ("early_hrv", 40, 13.0, -1), ("bb_change", 10, 40.0, -1), ("sleep_stress", 10, 15.0, +1))
LABELS = {"early_hr": "пульс первых 3 ч", "early_hrv": "HRV первых 3 ч", "bb_change": "Body Battery", "sleep_stress": "стресс во сне"}
UNITS = {"early_hr": "уд/мин", "early_hrv": "мс", "bb_change": "", "sleep_stress": ""}
# Грубая оценка — для ночей без поминутных данных (Garmin отдаёт их только с 01.08.2026). Признаки и пороги
# подобраны на ночах авг–дек 2026, где есть и точный балл: средний сдвиг в ночи «похоже на алкоголь»
# (ночной HRV −16,8 мс, стресс во сне +17, пульс покоя +3,9, Body Battery −22) и связь с точным баллом
# (r = −0,82, +0,74, +0,76, −0,63). Нужен вес ≥ 50 и ночной HRV или пульс покоя.
COARSE = (("hrv_night", 35, 15.0, -1), ("resting_hr", 25, 4.0, +1), ("sleep_stress", 25, 15.0, +1), ("bb_change", 15, 25.0, -1))
COARSE_LABELS = {"hrv_night": "HRV за ночь", "resting_hr": "пульс покоя", "sleep_stress": "стресс во сне", "bb_change": "Body Battery"}
COARSE_UNITS = {"hrv_night": "мс", "resting_hr": "уд/мин", "sleep_stress": "", "bb_change": ""}
COARSE_MIN_WEIGHT = 50
# Проверка на 2022–2025 гг.: без поминутных данных вечерняя тренировка сдвигает итоги ночи так же, как алкоголь
# (грубые «похоже» давали пики по вечерам вт/ср — дням, когда у атлета больше всего вечерних тренировок,
# 168 и 170 из 957; тренировка накануне в 71% таких ночей против 46% обычных). Поэтому у грубой оценки:
#   тренировка накануне с началом от EVENING_HOUR — «после вечерней тренировки», не считается;
#   без ночного HRV (у часов он с 18.09.2025) — не выше «возможно»: пульс покоя, стресс и Body Battery
#   сами по себе алкоголь от нагрузки не отличают.
EVENING_HOUR = 15
DAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _heavy_eve(load: dict[date, float], d: date) -> bool:
    t = load.get(d - timedelta(days=1)) or 0.0
    avg = sum(load.get(d - timedelta(days=i)) or 0.0 for i in range(2, 30)) / 28
    return t > max(80.0, 2 * avg)


def _features(session: Session) -> dict[date, dict[str, float | None]]:
    """Признаки каждой ночи из двух источников: профиль сна (sleep_nights) и итоги дня (daily_health)."""
    feats: dict[date, dict[str, float | None]] = defaultdict(dict)
    for n in session.exec(select(SleepNight)).all():
        f = feats[n.date]
        f.update(early_hr=n.early_hr, early_hrv=n.early_hrv, bb_change=n.bb_change, sleep_stress=n.sleep_stress, resting_hr=n.resting_hr)
    for h in session.exec(select(DailyHealth).where(col(DailyHealth.resting_hr).is_not(None) | col(DailyHealth.hrv_night_avg).is_not(None))).all():
        f = feats[h.date]
        f["hrv_night"] = h.hrv_night_avg
        if f.get("resting_hr") is None:
            f["resting_hr"] = h.resting_hr
    return feats


def _score(f: dict[str, float | None], window: list[dict[str, float | None]], parts_def: tuple, labels: dict, units: dict) -> tuple[float, int, list[dict[str, Any]]]:
    """Сумма баллов частей против медианы окна чистых ночей: (баллы, доступный вес, части)."""
    pts, weight, parts = 0.0, 0, []
    for key, w, full, sign in parts_def:
        v = f.get(key)
        vals = [c[key] for c in window if c.get(key) is not None]
        if v is None or len(vals) < MIN_BASE:
            continue
        base = st.median(vals)
        delta = v - base
        p = _clamp(sign * delta / full)
        pts += w * p
        weight += w
        parts.append({"key": key, "label": labels[key], "value": v, "base": round(base, 1), "delta": round(delta, 1), "points": round(w * p, 1), "max": w, "unit": units[key]})
    return pts, weight, parts


def score_nights(session: Session) -> list[dict[str, Any]]:
    """Все ночи с данными, по возрастанию даты: отклонения, балл (точный или грубый), класс."""
    feats = _features(session)
    logs = {x.date: x for x in session.exec(select(AlcoholLog)).all()}
    evening_days = {
        a.local_date
        for a in session.exec(select(Activity).where(col(Activity.start_time_local).is_not(None))).all()
        if a.start_time_local.hour >= EVENING_HOUR
    }
    load = {r.date: r.trimp for r in session.exec(select(LoadDaily.date, LoadDaily.trimp)).all()} if feats else {}
    clean: list[tuple[date, dict[str, float | None]]] = []  # ночи для нормы: без отметки об алкоголе и без высокого балла
    out: list[dict[str, Any]] = []
    for d in sorted(feats):
        f = feats[d]
        window = [c for cd, c in clean if 0 < (d - cd).days <= BASE_DAYS]
        r: dict[str, Any] = {"date": d.isoformat(), "evening": DAYS[(d.weekday() - 1) % 7]}
        p_pts, p_w, p_parts = _score(f, window, PARTS, LABELS, UNITS)
        c_pts, c_w, c_parts = _score(f, window, COARSE, COARSE_LABELS, COARSE_UNITS)
        precise = round(p_pts / p_w * 100) if p_w >= 40 and any(p["key"] == "early_hr" for p in p_parts) else None
        coarse = round(c_pts / c_w * 100) if c_w >= COARSE_MIN_WEIGHT and any(p["key"] in ("hrv_night", "resting_hr") for p in c_parts) else None
        for p in p_parts + c_parts:
            r[f"{p['key']}_d"] = p["delta"]
        lg = logs.get(d)
        r["drinks"] = lg.drinks if lg else None
        r["note"] = lg.note if lg else None
        r["hrv_night"] = f.get("hrv_night")
        r["resting_hr"] = f.get("resting_hr")
        r["coarse_score"] = coarse  # и у ночей с точным баллом — для сверки грубой оценки с точной
        if precise is not None:
            r["score"], r["method"], r["parts"] = precise, "точно", p_parts
        elif coarse is not None:
            r["score"], r["method"], r["parts"] = coarse, "грубо", c_parts
        else:
            r["score"], r["method"], r["cls"] = None, None, "мало данных"
        if r["score"] is not None:
            r["heavy_eve"] = _heavy_eve(load, d)
            r["evening_workout"] = (d - timedelta(days=1)) in evening_days
            r["has_hrv"] = any(p["key"] in ("hrv_night", "early_hrv") for p in r["parts"])
        out.append(r)
        if (lg is None or lg.drinks == 0) and (r["score"] is None or r["score"] < POSSIBLE):
            clean.append((d, f))
    _classify(out)
    return out


def _classify(rows: list[dict[str, Any]]) -> None:
    by = {r["date"]: r for r in rows}

    def high(d: date) -> bool:
        r = by.get(d.isoformat())
        return bool(r and r["score"] is not None and r["score"] >= POSSIBLE)

    for r in rows:
        if r["score"] is None:
            continue
        d = date.fromisoformat(r["date"])
        run = 1  # длина серии высоких ночей, в которую входит эта
        k = 1
        while high(d - timedelta(days=k)):
            run, k = run + 1, k + 1
        k = 1
        while high(d + timedelta(days=k)):
            run, k = run + 1, k + 1
        if r["score"] < POSSIBLE:
            r["cls"] = "норма"
        elif r.get("heavy_eve"):
            r["cls"] = "после нагрузки"
        elif r["method"] == "грубо" and r.get("evening_workout") and not r["drinks"]:
            r["cls"] = "после вечерней тренировки"
        elif run >= PERSIST_NIGHTS and not r["drinks"]:
            r["cls"] = "держится"
        elif r["method"] == "грубо" and not r.get("has_hrv"):
            r["cls"] = "возможно"  # без HRV алкоголь от нагрузки не отличить — не выше «возможно»
        else:
            r["cls"] = "похоже" if r["score"] >= LIKELY else "возможно"


def _drank(r: dict[str, Any]) -> bool:
    """Ночь после алкоголя: по отметке, а без отметки — по формуле (только «похоже»)."""
    return r["drinks"] > 0 if r["drinks"] is not None else r.get("cls") == "похоже"


def _mean(xs: list[float]) -> float | None:
    return round(st.fmean(xs), 1) if xs else None


def _effect(rows: list[dict[str, Any]]) -> dict[str, Any]:
    keys = ("early_hr_d", "early_hrv_d", "bb_change_d", "sleep_stress_d", "hrv_night_d", "resting_hr_d")
    return {k: _mean([r[k] for r in rows if r.get(k) is not None]) for k in keys} | {"n": len(rows)}


def _coarse_check(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Сверка грубой оценки с точной на ночах, где есть обе (с 01.08.2026)."""
    both = [r for r in rows if r.get("method") == "точно" and r.get("coarse_score") is not None]
    if len(both) < 10:
        return {"n": len(both)}
    xs, ys = [float(r["coarse_score"]) for r in both], [float(r["score"]) for r in both]
    mx, my = st.fmean(xs), st.fmean(ys)
    den = (sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys)) ** 0.5
    likely = [r for r in both if r["score"] >= LIKELY]
    calm = [r for r in both if r["score"] < POSSIBLE]
    return {
        "n": len(both),
        "r": round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den, 2) if den else None,
        # из ночей «похоже» по точному баллу — сколько грубая оценка тоже ставит ≥ 60 и хотя бы ≥ 40
        "likely": len(likely),
        "likely_caught": round(sum(r["coarse_score"] >= LIKELY for r in likely) / len(likely) * 100) if likely else None,
        "likely_caught_40": round(sum(r["coarse_score"] >= POSSIBLE for r in likely) / len(likely) * 100) if likely else None,
        # из спокойных ночей (точный < 40) — сколько грубая ошибочно ставит ≥ 60
        "calm": len(calm),
        "false_alarm": round(sum(r["coarse_score"] >= LIKELY for r in calm) / len(calm) * 100) if calm else None,
    }


def _recovery(rows: list[dict[str, Any]], by: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Через сколько ночей балл возвращается ниже 40."""
    days = []
    for r in rows:
        d = date.fromisoformat(r["date"])
        for k in range(1, 6):
            nxt = by.get((d + timedelta(days=k)).isoformat())
            if nxt is None or nxt["score"] is None:
                break
            if nxt["score"] < POSSIBLE:
                days.append(k)
                break
    c = Counter(days)
    return {"avg_nights": _mean([float(x) for x in days]), "next_night_ok": round(c[1] / len(days) * 100) if days else None, "n": len(days)}


def bucket(drinks: float) -> str:
    return "0" if drinks <= 0 else "1–2" if drinks <= 2 else "3–5" if drinks <= 5 else "6+"


def analysis(session: Session) -> dict[str, Any]:
    rows = score_nights(session)
    scored = [r for r in rows if r["score"] is not None]
    by = {r["date"]: r for r in rows}
    drank = [r for r in scored if _drank(r)]
    normal = [r for r in scored if r["cls"] == "норма" and not r["drinks"]]

    per_year: dict[str, Counter] = defaultdict(Counter)
    per_month: dict[str, int] = defaultdict(int)
    nights_month: dict[str, int] = defaultdict(int)
    for r in scored:
        y, m = r["date"][:4], r["date"][:7]
        nights_month[m] += 1
        per_year[y]["nights"] += 1
        per_year[y]["precise" if r["method"] == "точно" else "coarse"] += 1
        if _drank(r):
            per_month[m] += 1
            per_year[y]["drank"] += 1
        if r["cls"] == "возможно":
            per_year[y]["possible"] += 1
        if r["drinks"] is not None and r["drinks"] > 0:
            per_year[y]["logged"] += 1
    weekday = Counter(r["evening"] for r in drank)
    weekday_nights = Counter(r["evening"] for r in scored)

    labeled = [r for r in scored if r["drinks"] is not None]
    by_dose = []
    for b in ("0", "1–2", "3–5", "6+"):
        grp = [r for r in labeled if bucket(r["drinks"]) == b]
        if grp:
            by_dose.append({"dose": b, **_effect(grp), "avg_score": _mean([float(r["score"]) for r in grp])})
    yes = [r for r in labeled if r["drinks"] > 0]
    no = [r for r in labeled if r["drinks"] == 0]
    check = {
        "labeled_yes": len(yes),
        "labeled_no": len(no),
        "caught": round(sum(r["score"] >= POSSIBLE for r in yes) / len(yes) * 100) if yes else None,
        "false_alarm": round(sum(r["score"] >= POSSIBLE for r in no) / len(no) * 100) if no else None,
    }

    months = sorted(nights_month)
    return {
        "nights": [
            {
                k: r.get(k)
                for k in ("date", "evening", "score", "method", "coarse_score", "cls", "drinks", "note", "early_hr_d", "early_hrv_d", "bb_change_d", "sleep_stress_d", "hrv_night_d", "resting_hr_d", "hrv_night", "resting_hr", "parts")
            }
            for r in rows
            if r["score"] is not None and (r["cls"] != "норма" or r["drinks"] is not None)
        ][::-1],
        "recent": [{"date": r["date"], "score": r["score"], "cls": r.get("cls"), "drinks": r["drinks"]} for r in rows[-60:]],
        "monthly": [{"month": m, "count": per_month.get(m, 0), "nights": nights_month[m]} for m in months],
        "yearly": [{"year": y, **per_year[y]} for y in sorted(per_year)],
        "weekday": [{"evening": d, "count": weekday.get(d, 0), "nights": weekday_nights.get(d, 0)} for d in DAYS],
        "effect": {"drank": _effect(drank), "normal": _effect(normal)},
        "recovery": _recovery(drank, by),
        "by_dose": by_dose,
        "check": check,
        "coarse_check": _coarse_check(rows),
        "totals": {
            "precise": sum(r["method"] == "точно" for r in scored),
            "coarse": sum(r["method"] == "грубо" for r in scored),
            "scored": len(scored),
            "drank": len(drank),
            "possible": sum(r["cls"] == "возможно" for r in scored),
            "persistent": sum(r["cls"] == "держится" for r in scored),
            "after_load": sum(r["cls"] == "после нагрузки" for r in scored),
            "after_evening": sum(r["cls"] == "после вечерней тренировки" for r in scored),
            "logged": len(yes),
            "last_90": sum(_drank(r) for r in scored if date.fromisoformat(r["date"]) > date.fromisoformat(scored[-1]["date"]) - timedelta(days=90)) if scored else 0,
        },
        "thresholds": {"likely": LIKELY, "possible": POSSIBLE},
    }
