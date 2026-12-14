"""HTTP API для веб-интерфейса.

    uv run uvicorn app.main:app --port 8000
"""

import logging
import secrets
import shutil
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel
from sqlmodel import Session, col, func, select

from app.config import get_settings
from app.db import get_session
from app.garmin import calendar
from app.garmin.client import has_tokens
from app.migrate import upgrade_db
from app import queries
from app.planner import service as planner
from app.models import Activity, ActivityLap, Adjustment, LoadDaily, Plan, PlannedWorkout, SyncRun, Wellness, utcnow
from app.scheduler import create_scheduler, needs_catch_up, run_sync_job, start_in_background

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    upgrade_db()
    scheduler = None
    # расписание и бот — только там, где GC_SCHEDULER_ENABLED (облако), иначе два бота делят сообщения
    if app.state.enable_scheduler and get_settings().scheduler_enabled:
        scheduler = create_scheduler()
        scheduler.start()
        if has_tokens() and needs_catch_up():
            start_in_background()
        from app.notify import telegram

        telegram.start()  # тренер в Telegram — если задан GC_TELEGRAM_BOT_TOKEN
    yield
    if scheduler:
        scheduler.shutdown(wait=False)
        from app.notify import telegram

        telegram.stop()


app = FastAPI(title="Recova", lifespan=lifespan)
app.state.enable_scheduler = True

@app.middleware("http")
async def token_guard(request: Request, call_next):
    """Если задан GC_API_TOKEN (сеть или облако) — требуем его во всех /api, кроме /api/health.
    Предварительные запросы браузера (OPTIONS) без токена — их обрабатывает CORS снаружи."""
    token = get_settings().api_token
    if token and request.method != "OPTIONS" and request.url.path.startswith("/api") and request.url.path != "/api/health":
        sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not secrets.compare_digest(sent, token):
            return JSONResponse({"detail": "Нужен токен доступа"}, status_code=401)
    return await call_next(request)


# CORS добавлен после token_guard, поэтому он снаружи (Starlette: add_middleware вставляет в начало стека):
# отвечает на предварительные запросы и добавляет заголовки и к ответу 401.
# Локально — интерфейс на :3000 (архив грузится в API напрямую, мимо прокси Next.js с лимитом 10 МБ);
# в облаке — адреса из GC_CORS_ORIGINS (сайт на GitHub Pages).
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://[^/]+:3000",
    allow_origins=get_settings().cors_origin_list,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["Content-Disposition"],  # имя .fit-файла для сайта на другом домене
)


# ---------------------------------------------------------------- схемы ответов


class ActivityOut(BaseModel):
    id: int
    name: str | None
    sport: str
    start_time_local: datetime | None
    local_date: date
    duration_s: float | None
    distance_m: float | None
    avg_hr: float | None
    max_hr: float | None
    avg_pace_s_per_km: float | None
    avg_speed_mps: float | None
    elevation_gain_m: float | None
    avg_cadence_spm: float | None
    te_aerobic: float | None
    te_anaerobic: float | None
    training_load: float | None
    hr_zones_s: list[float] | None
    has_fit: bool
    source: str


class LapOut(BaseModel):
    idx: int
    duration_s: float | None
    distance_m: float | None
    avg_hr: float | None
    max_hr: float | None
    avg_pace_s_per_km: float | None
    avg_cadence_spm: float | None
    trigger: str | None


class ActivityDetail(ActivityOut):
    laps: list[LapOut]


def _activity_out(a: Activity) -> dict[str, Any]:
    data = a.model_dump(exclude={"raw_json"})
    data["has_fit"] = a.fit_path is not None
    return data


# ---------------------------------------------------------------- эндпоинты


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/status")
def status(session: Session = Depends(get_session)) -> dict[str, Any]:
    from app import backup
    from app.db import get_engine as db_engine
    from app.garmin import nights, sync

    button_thread = any(t.name == "garmin-sync" and t.is_alive() for t in threading.enumerate())
    working = sync.active() == "api"  # синк держит замок — и от кнопки, и по расписанию
    sync.close_stale_runs(session)  # «идёт» без живого синка — прерванная запись (идущий синк не трогается)
    last = session.exec(select(SyncRun).where(SyncRun.kind == "api").order_by(col(SyncRun.started_at).desc())).first()
    return {
        "garmin_logged_in": has_tokens(),
        "activities": session.exec(select(func.count()).select_from(Activity)).one(),
        "last_activity_date": session.exec(select(func.max(Activity.local_date))).one(),
        "last_sync": last.model_dump() if last else None,
        "sync_running": working or button_thread,
        # кнопку нажали, но замок держит загрузка истории ночей — синк ждёт конца её порции
        "sync_waiting": button_thread and not working,
        "nights_loading": nights.state()["running"],
        "sync_times": get_settings().sync_times,
        "database": "postgresql" if db_engine().dialect.name == "postgresql" else "sqlite",
        "backup": backup.status(),
    }


@app.get("/api/activities")
def list_activities(
    sport: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    q = select(Activity)
    count_q = select(func.count()).select_from(Activity)
    if sport:
        sports = sport.split(",")
        q = q.where(col(Activity.sport).in_(sports))
        count_q = count_q.where(col(Activity.sport).in_(sports))
    rows = session.exec(q.order_by(col(Activity.start_time_utc).desc()).offset(offset).limit(limit)).all()
    return {"total": session.exec(count_q).one(), "items": [ActivityOut(**_activity_out(a)) for a in rows]}


@app.get("/api/activities/sports")
def activity_sports(session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    rows = session.exec(select(Activity.sport, func.count()).group_by(Activity.sport).order_by(func.count().desc())).all()
    return [{"sport": s, "count": n} for s, n in rows]


@app.get("/api/activities/{activity_id}", response_model=ActivityDetail)
def get_activity(activity_id: int, session: Session = Depends(get_session)) -> dict[str, Any]:
    a = session.get(Activity, activity_id)
    if a is None:
        raise HTTPException(404, "Тренировка не найдена")
    laps = session.exec(select(ActivityLap).where(ActivityLap.activity_id == activity_id).order_by(ActivityLap.idx)).all()
    return {**_activity_out(a), "laps": [lap.model_dump() for lap in laps]}


@app.get("/api/activities/{activity_id}/track")
def activity_track(activity_id: int, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Маршрут тренировки для карты — из FIT на диске (data/fit). Нет FIT или GPS — points пустой."""
    from app.fit import read_track

    a = session.get(Activity, activity_id)
    if a is None:
        raise HTTPException(404, "Тренировка не найдена")
    path = get_settings().data_dir / a.fit_path if a.fit_path else None
    if path is None or not path.exists():
        return {"points": [], "laps": [], "total_points": 0, "reason": "нет FIT-файла"}
    track = read_track(path.read_bytes())
    return {**track, "reason": None if track["points"] else "в FIT нет координат (дорожка или зал)"}


@app.get("/api/activities/{activity_id}/fit")
def activity_fit(activity_id: int, session: Session = Depends(get_session)) -> FileResponse:
    """FIT тренировки файлом — для копии на ПК: новые FIT появляются на томе облака (app.backup pull)."""
    a = session.get(Activity, activity_id)
    path = get_settings().data_dir / a.fit_path if a and a.fit_path else None
    if path is None or not path.is_file():
        raise HTTPException(404, "FIT-файла нет")
    return FileResponse(path, media_type="application/vnd.ant.fit", filename=path.name)


@app.post("/api/sync", status_code=202)
def trigger_sync() -> dict[str, str]:
    if not has_tokens():
        raise HTTPException(409, "Нет входа в Garmin: выполните `uv run python -m app.garmin.login`")
    from app.garmin import sync

    if sync.active() == "api" or any(t.name == "garmin-sync" and t.is_alive() for t in threading.enumerate()):
        raise HTTPException(409, "Синхронизация уже идёт")
    threading.Thread(target=run_sync_job, name="garmin-sync", daemon=True).start()
    return {"status": "started"}


@app.get("/api/sync/runs")
def sync_runs(
    limit: int = Query(10, ge=1, le=100),
    kind: Literal["api", "export", "watch"] | None = None,
    session: Session = Depends(get_session),
) -> list[dict[str, Any]]:
    q = select(SyncRun)
    if kind:
        q = q.where(SyncRun.kind == kind)
    rows = session.exec(q.order_by(col(SyncRun.started_at).desc()).limit(limit)).all()
    return [r.model_dump() for r in rows]


def _query_errors(fn):  # noqa: ANN001, ANN202
    try:
        return fn()
    except queries.QueryError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/today")
def today_page(session: Session = Depends(get_session)) -> dict[str, Any]:
    today = datetime.now(get_settings().tz).date()
    acts = session.exec(select(Activity).where(Activity.local_date == today).order_by(col(Activity.start_time_utc))).all()
    proposals = session.exec(select(Adjustment).where(Adjustment.status == "proposed").order_by(col(Adjustment.created_at).desc())).all()
    # «на утро» = состояние на конец вчерашнего дня; сегодняшние тренировки ещё не учтены
    y = session.get(LoadDaily, today - timedelta(days=1))
    morning = {"ctl": y.ctl, "atl": y.atl, "tsb": round(y.ctl - y.atl, 2), "acwr": y.acwr, "run_km_7d": y.run_km_7d} if y else None
    return {
        "date": today.isoformat(),
        "readiness": queries.readiness(session, today),
        "readiness_week": queries.readiness_days(session, today, 7),
        "load": morning,
        "activities_today": [queries.activity_brief(a) for a in acts],
        "planned_workouts": [
            {"id": w.id, "type": w.type, "title": w.title, "description": w.description, "km": round(w.target_distance_m / 1000, 1) if w.target_distance_m else None, "hard": w.hard, "status": w.status}
            for w in session.exec(
                select(PlannedWorkout).join(Plan, col(Plan.id) == col(PlannedWorkout.plan_id)).where(Plan.active == True, PlannedWorkout.date == today)  # noqa: E712
            ).all()
        ],
        "proposals": [p.model_dump(mode="json") for p in proposals],
        # последние решённые корректировки (за 3 дня): видно, что применено, и можно откатить
        "recent_adjustments": [
            a.model_dump(mode="json", exclude={"readiness_snapshot"})
            for a in session.exec(
                select(Adjustment).where(col(Adjustment.status).in_(["applied", "undone"]), col(Adjustment.date) >= today - timedelta(days=2))
                .order_by(col(Adjustment.decided_at).desc())
            ).all()
        ],
        "wellness": (w.model_dump(mode="json") if (w := session.get(Wellness, today)) else None),
        "coach": _today_coach(session),
        "week": _week_report(session),
        "adjust_mode": planner.settings_view(session)["adjust_mode"],
        **_llm_today(session, today),
        **garmin_today(session, today, acts),
    }


def _llm_today(session: Session, today: date) -> dict[str, Any]:
    """ИИ-разбор: включён ли (есть ключ), идёт ли сейчас и последний вывод без предложения («менять не нужно» / отброшен)."""
    from app.planner.review import llm_running

    note = session.exec(
        select(Adjustment).where(Adjustment.source == "llm", Adjustment.date == today, col(Adjustment.status).in_(["no_change", "discarded"]))
        .order_by(col(Adjustment.created_at).desc())
    ).first()
    return {
        "llm": {
            "enabled": get_settings().llm_enabled,
            "running": llm_running(),
            "note": {"status": note.status, "reason": note.reason, "at": note.created_at.isoformat()} if note else None,
        }
    }


def _week_report(session: Session) -> dict[str, Any] | None:
    """Отчёт тренера: в понедельник — за прошлую неделю (итог), в остальные дни — текущая неделя на сегодня."""
    from app.planner.report import week_report
    from app.planner.service import today as plan_today

    t = plan_today()
    return week_report(session, t - timedelta(days=7) if t.weekday() == 0 else t)


def _today_coach(session: Session) -> dict[str, Any] | None:
    """Тренер активного плана и его порог боли — для подписи к утреннему опросу."""
    from app.planner import coaches

    plan = planner.active_plan(session)
    if plan is None:
        return None
    c = coaches.get((plan.inputs or {}).get("coach"))
    return {"key": c.key, "name": c.name, "pain_threshold": c.pain_threshold, "readiness_floor": c.readiness_floor}


def garmin_today(session: Session, today: date, acts: list[Activity]) -> dict[str, Any]:
    """Календарь Garmin на сегодня (чужие тренировки, например план Garmin Coach) и ближайший забег."""
    by_workout = {a.garmin_workout_id: a for a in acts if a.garmin_workout_id}
    items = calendar.foreign_items(session, today, today + timedelta(days=365))
    todays = [
        calendar.item_view(i, queries.activity_brief(by_workout[i.workout_id]) if i.workout_id in by_workout else None)
        for i in items
        if i.date == today and i.item_type == "workout"
    ]
    race = next((i for i in items if i.item_type == "event" and i.is_race), None)
    return {
        "garmin_workouts": todays,
        "next_race": {**calendar.item_view(race), "days_left": (race.date - today).days} if race else None,
    }


@app.get("/api/alcohol")
def alcohol_page(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Ночи, похожие на алкоголь (по первым 3 ч сна), отметки атлета и статистика за всё время."""
    from app.analytics.alcohol import analysis
    from app.garmin import nights

    return {**analysis(session), "coverage": nights.coverage(session), "backfill": nights.state()}


class AlcoholMark(BaseModel):
    drinks: float | None = None  # порций по 12 г; None — убрать отметку
    note: str | None = None


@app.put("/api/alcohol/log/{day}")
def alcohol_mark(day: date, body: AlcoholMark, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Отметить, сколько выпито вечером перед ночью `day` (дата пробуждения)."""
    from app.models import AlcoholLog

    if body.drinks is not None and not 0 <= body.drinks <= 30:
        raise HTTPException(400, "Порций — от 0 до 30")
    row = session.get(AlcoholLog, day)
    if body.drinks is None:
        if row:
            session.delete(row)
        session.commit()
        return {"date": day.isoformat(), "drinks": None}
    if row is None:
        row = AlcoholLog(date=day, drinks=body.drinks)
    row.drinks, row.note, row.updated_at = body.drinks, body.note, utcnow()
    session.add(row)
    session.commit()
    return {"date": day.isoformat(), "drinks": row.drinks}


def _nights_job() -> None:
    from app.garmin.nights import backfill

    backfill()


@app.post("/api/alcohol/backfill", status_code=202)
def alcohol_backfill() -> dict[str, str]:
    """Загрузить из Garmin профили всех прошлых ночей (в фоне, порциями между синками)."""
    if not has_tokens():
        raise HTTPException(409, "Нет входа в Garmin: выполните `uv run python -m app.garmin.login`")
    if any(t.name == "garmin-nights" and t.is_alive() for t in threading.enumerate()):
        raise HTTPException(409, "Загрузка ночей уже идёт")
    threading.Thread(target=_nights_job, name="garmin-nights", daemon=True).start()
    return {"status": "started"}


@app.get("/api/form")
def form(days: int = Query(180), session: Session = Depends(get_session)) -> dict[str, Any]:
    return _query_errors(lambda: queries.form_page(session, days))


_form_review_error: str | None = None


def _form_review_job(force: bool) -> None:
    """Разбор формы моделью ИИ — в фоне: ответ идёт дольше, чем ждёт прокси облака."""
    import anthropic

    from app.analytics import form_review
    from app.db import get_engine

    global _form_review_error
    try:
        with Session(get_engine()) as session:
            form_review.refresh(session, force=force)
        _form_review_error = None
    except form_review.Rejected as e:
        _form_review_error = f"Ответ ИИ отброшен: {e}"
    except anthropic.APIError as e:
        log.warning("разбор формы: %s", e)
        _form_review_error = f"Ошибка API: {type(e).__name__}"
    except Exception:  # noqa: BLE001 — фоновый поток: ошибку показываем на странице
        log.exception("разбор формы упал")
        _form_review_error = "Разбор не получился, подробности в логе сервера"


def _form_review_running() -> bool:
    return any(t.name == "form-review" and t.is_alive() for t in threading.enumerate())


@app.get("/api/form/review")
def form_review_get(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Сохранённый разбор формы; stale — разбора нет или ему неделя и больше."""
    from app.analytics import form_review

    return form_review.view(session, _form_review_running(), _form_review_error)


@app.post("/api/form/review", status_code=202)
def form_review_start(force: bool = Query(False)) -> dict[str, str]:
    """Пересчитать разбор формы (в фоне). Итог — в GET /api/form/review."""
    from app.planner import llm

    if not llm.enabled():
        raise HTTPException(409, "Разбор ИИ выключен: не задан GC_ANTHROPIC_API_KEY")
    if not _form_review_running():
        threading.Thread(target=_form_review_job, args=(force,), name="form-review", daemon=True).start()
    return {"status": "started"}


class Decision(BaseModel):
    decision: Literal["accept", "reject"]


def _repush_if_needed(session: Session, changed: list[PlannedWorkout]) -> str | None:
    """После корректировки: изменённые тренировки, уже стоящие на часах (или при автоотправке), — перезалить в фоне."""
    on_watch = any(w.garmin_workout_id for w in changed)
    if not changed or not has_tokens() or not (on_watch or planner.settings_view(session)["watch_push"] == "auto"):
        return None
    if any(t.name in ("garmin-sync", "garmin-watch") and t.is_alive() for t in threading.enumerate()):
        return "busy"  # идёт обмен с Garmin — перезальётся следующей отправкой
    threading.Thread(target=_watch_job, name="garmin-watch", daemon=True).start()
    return "started"


@app.post("/api/adjustments/{adjustment_id}/decision")
def decide(adjustment_id: int, body: Decision, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Принять — применить к плану (если в предложении точные изменения тренировок) и перезалить часы; отклонить — только отметить."""
    from app.planner.review import ApplyError, apply_adjustment

    adj = session.get(Adjustment, adjustment_id)
    if adj is None:
        raise HTTPException(404, "Предложение не найдено")
    if adj.status != "proposed":
        raise HTTPException(409, f"Уже решено: {adj.status}")
    watch = None
    applicable = bool(adj.changes) and all(ch.get("workout_id") for ch in adj.changes)
    if body.decision == "accept" and applicable:
        try:
            changed = apply_adjustment(session, adj)
        except ApplyError as e:
            raise HTTPException(409, str(e)) from e
        watch = _repush_if_needed(session, changed)
    else:
        # отклонено, или предложение Claude свободным текстом — его можно только принять к сведению
        adj.status = "accepted" if body.decision == "accept" else "rejected"
        adj.decided_at = utcnow()
        session.add(adj)
        session.commit()
    session.refresh(adj)  # после commit атрибуты сброшены — без refresh model_dump пустой
    return {**adj.model_dump(mode="json"), "watch": watch}


@app.post("/api/adjustments/{adjustment_id}/undo")
def undo(adjustment_id: int, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Вернуть тренировки, как были до применённой корректировки."""
    from app.planner.review import ApplyError, undo_adjustment

    adj = session.get(Adjustment, adjustment_id)
    if adj is None:
        raise HTTPException(404, "Предложение не найдено")
    try:
        changed = undo_adjustment(session, adj)
    except ApplyError as e:
        raise HTTPException(409, str(e)) from e
    watch = _repush_if_needed(session, changed)
    session.refresh(adj)
    return {**adj.model_dump(mode="json"), "watch": watch}


@app.get("/api/adjustments")
def adjustments_log(limit: int = Query(30, ge=1, le=200), session: Session = Depends(get_session)) -> list[dict[str, Any]]:
    """Журнал корректировок: что предложено, кем, что решено."""
    rows = session.exec(select(Adjustment).order_by(col(Adjustment.created_at).desc()).limit(limit)).all()
    return [a.model_dump(mode="json", exclude={"readiness_snapshot"}) for a in rows]


class WellnessBody(BaseModel):
    pain: int
    location: str | None = None
    note: str | None = None


@app.put("/api/wellness")
def wellness_today(body: WellnessBody, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Утренний опрос: боль 0–10 и где. Сразу после ответа — разбор дня (боль может поменять сегодняшнюю тренировку)."""
    from app.planner.review import daily_review, save_wellness

    day = datetime.now(get_settings().tz).date()
    try:
        row = save_wellness(session, day, body.pain, body.location, body.note)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    saved = row.model_dump(mode="json")  # до разбора: его commit сбрасывает атрибуты строки
    review = _review_and_push(session, day, daily_review)
    return {"wellness": saved, "review": review}


def _push_if_on_watch(review: dict[str, Any]) -> str | None:
    if review.get("on_watch") and has_tokens() and not any(t.name in ("garmin-sync", "garmin-watch") and t.is_alive() for t in threading.enumerate()):
        threading.Thread(target=_watch_job, name="garmin-watch", daemon=True).start()  # автоматически применённое — на часы
        return "started"
    return None


def _review_and_push(session: Session, day: date, daily_review) -> dict[str, Any]:  # noqa: ANN001
    """Правила — сразу (ответ интерфейсу), LLM — в фоне: запрос к модели идёт до минуты."""
    from app.planner.review import llm_review_in_background

    review = daily_review(session, day, llm=False)
    review["watch"] = _push_if_on_watch(review)
    review["llm"] = "started" if llm_review_in_background(day, on_done=_push_if_on_watch) else None
    return review


def _tg(fn):  # noqa: ANN001, ANN202
    from app.notify.telegram import TelegramError

    try:
        return fn()
    except TelegramError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/telegram")
def telegram_status(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Тренер в Telegram: включён ли (есть токен), привязан ли чат, код привязки, последняя ошибка."""
    from app.notify import telegram

    return telegram.status(session)


@app.post("/api/telegram/pair")
def telegram_pair(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Новый одноразовый код: атлет отправляет боту /start КОД (15 минут)."""
    from app.notify import telegram

    return _tg(lambda: telegram.new_pair_code(session))


@app.delete("/api/telegram")
def telegram_unlink(session: Session = Depends(get_session)) -> dict[str, Any]:
    from app.notify import telegram

    return telegram.unlink(session)


@app.post("/api/telegram/test")
def telegram_test(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Прислать сводку на сегодня сейчас — проверить, что бот пишет."""
    from app.notify import telegram

    def run() -> dict[str, Any]:
        st = telegram.status(session)
        if not st["linked"]:
            raise telegram.TelegramError("Чат не привязан")
        text, ask = telegram.summary_text(session, datetime.now(get_settings().tz).date())
        telegram.send(telegram._state(session)["chat_id"], text, telegram.PAIN_BUTTONS if ask else None)
        return {"sent": True}

    return _tg(run)


@app.post("/api/review")
def review_now(session: Session = Depends(get_session)) -> dict[str, Any]:
    """Разобрать сегодняшний день по правилам сейчас (обычно — сам после утреннего синка)."""
    from app.planner.review import daily_review

    return _review_and_push(session, datetime.now(get_settings().tz).date(), daily_review)


# ---------------------------------------------------------------- настройки и план (M4)


def _plan_errors(fn):  # noqa: ANN001, ANN202
    try:
        return fn()
    except planner.PlanError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/settings")
def get_settings_page(session: Session = Depends(get_session)) -> dict[str, Any]:
    return {"settings": planner.settings_view(session), "form": planner.current_form(session), "garmin_logged_in": has_tokens()}


@app.put("/api/settings")
def put_settings(body: dict[str, Any], session: Session = Depends(get_session)) -> dict[str, Any]:
    return _plan_errors(lambda: planner.update_settings(session, body))


def _generated_view(i, gp, auto_target: str | None = None, start_note: str | None = None) -> dict[str, Any]:  # noqa: ANN001
    return {
        "start": i.start.isoformat(),
        "start_note": start_note,
        "race_date": i.race_date.isoformat(),
        "goal_time_s": i.goal_time_s,
        "auto_target": auto_target,
        "distance": i.distance,
        "coach": planner._coach_brief(i.coach),
        "run_days": i.run_days,
        "long_run_day": i.long_run_day,
        "warnings": gp.warnings,
        "paces": gp.paces,
        "peak_km": gp.peak_km,
        "reached_km": gp.reached_km,
        "weeks": [
            {
                "n": w.n, "start": w.start.isoformat(), "phase": w.phase, "deload": w.deload, "target_km": w.target_km,
                "planned_km": w.run_km, "long_km": w.long_km,
                "workouts": [{"date": x.date.isoformat(), "type": x.type, "title": x.title, "km": x.distance_km, "hard": x.hard} for x in w.workouts],
            }
            for w in gp.weeks
        ],
    }


@app.get("/api/plan/options")
def plan_options(
    distance: str = Query("m"),
    race_date: date | None = Query(None),
    start: date | None = Query(None),
    goal_time_s: int | None = Query(None, ge=600, le=8 * 3600),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    """Шаг мастера: прогноз часов и варианты цели для дистанции (и даты, если она есть)."""
    return _plan_errors(lambda: planner.goal_options(session, distance, race_date, start, goal_time_s))


def _spec(body: dict[str, Any] | None):  # noqa: ANN202
    return planner.parse_spec(body) if body else None


@app.post("/api/plan/coaches")
def plan_coaches(body: dict[str, Any], session: Session = Depends(get_session)) -> dict[str, Any]:
    """Шаг мастера «Тренер»: для выбранной цели — карточка каждого тренера с итогом плана и примером недели."""
    return _plan_errors(lambda: planner.coach_options(session, planner.parse_spec(body)))


@app.post("/api/plan/preview")
def plan_preview(body: dict[str, Any] | None = None, session: Session = Depends(get_session)) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        spec = _spec(body)
        i, gp = planner.generate_plan(session, spec)
        return _generated_view(i, gp, planner.resolve(session, spec)[1], planner.start_note(session))

    return _plan_errors(run)


@app.post("/api/plan")
def plan_create(body: dict[str, Any] | None = None, session: Session = Depends(get_session)) -> dict[str, Any]:
    _plan_errors(lambda: planner.save_plan(session, _spec(body)))
    return planner.plan_view(session)


class CoachBody(BaseModel):
    coach: str


@app.get("/api/coaches")
def coaches_list() -> list[dict[str, Any]]:
    """Тренеры: имя, одна строка о методе, метки — для смены тренера (без расчёта планов, как в мастере)."""
    from app.planner import coaches

    return [{"key": c.key, "name": c.name, "tagline": c.tagline, "tags": list(c.tags), "fits": c.fits} for c in coaches.COACHES.values()]


@app.post("/api/plan/coach")
def plan_change_coach(body: CoachBody, session: Session = Depends(get_session)) -> dict[str, Any]:
    """Сменить тренера посреди плана: прошлое без изменений, будущее пересобрано; часы перезаливаются в фоне."""
    plan, on_watch = _plan_errors(lambda: planner.change_coach(session, body.coach))
    watch = None
    if has_tokens() and (on_watch or planner.settings_view(session)["watch_push"] == "auto"):
        if not any(t.name in ("garmin-sync", "garmin-watch") and t.is_alive() for t in threading.enumerate()):
            threading.Thread(target=_watch_job, name="garmin-watch", daemon=True).start()
            watch = "started"
        else:
            watch = "busy"
    return {"plan": planner.plan_view(session), "watch": watch, "was_on_watch": len(on_watch)}


@app.get("/api/plan/report")
def plan_report(start: date | None = Query(None), session: Session = Depends(get_session)) -> dict[str, Any]:
    """Отчёт тренера за неделю (понедельник start; по умолчанию — текущая неделя)."""
    from app.planner.report import week_report

    return {"report": week_report(session, start)}


@app.get("/api/plan")
def plan_get(session: Session = Depends(get_session)) -> dict[str, Any]:
    planner.match_plan(session)
    return {"plan": planner.plan_view(session)}


class MoveBody(BaseModel):
    date: date


@app.patch("/api/plan/workouts/{workout_id}")
def plan_move(workout_id: int, body: MoveBody, session: Session = Depends(get_session)) -> dict[str, Any]:
    w, problems = _plan_errors(lambda: planner.move_workout(session, workout_id, body.date))
    if problems:
        raise HTTPException(409, {"message": "Перенос нарушает правила", "problems": problems})
    return {"id": w.id, "date": w.date.isoformat(), "status": w.status}


def _watch_job() -> None:
    from app.garmin.sync import push_watch

    try:
        push_watch()
    except Exception:  # noqa: BLE001 — статус записан в sync_runs, кроме «замок занят»
        log.exception("отправка на часы упала")


@app.post("/api/plan/push", status_code=202)
def plan_push() -> dict[str, str]:
    """Отправить тренировки ближайших 7 дней в календарь Garmin (в фоне, итог — в /api/sync/runs?kind=watch)."""
    if not has_tokens():
        raise HTTPException(409, "Нет входа в Garmin: выполните `uv run python -m app.garmin.login`")
    if any(t.name in ("garmin-sync", "garmin-watch") and t.is_alive() for t in threading.enumerate()):
        raise HTTPException(409, "Идёт обмен с Garmin, повторите через минуту")
    threading.Thread(target=_watch_job, name="garmin-watch", daemon=True).start()
    return {"status": "started"}


@app.get("/api/plan/workouts/{workout_id}/fit")
def plan_workout_fit(workout_id: int) -> Response:
    """Запасной путь: FIT-файл тренировки, чтобы скопировать на часы по USB в папку GARMIN/NewFiles."""
    from app.garmin.client import GarminAuthRequired, GarminError
    from app.garmin.sync import export_workout_fit
    from app.watch.workout_json import WorkoutBuildError

    if not has_tokens():
        raise HTTPException(409, "Нет входа в Garmin: выполните `uv run python -m app.garmin.login`")
    try:
        data, name = export_workout_fit(workout_id)
    except WorkoutBuildError as e:
        raise HTTPException(400, str(e)) from e
    except GarminAuthRequired as e:
        raise HTTPException(409, f"Нужно заново войти в Garmin ({e})") from e
    except (GarminError, RuntimeError) as e:
        raise HTTPException(502 if isinstance(e, GarminError) else 409, str(e)) from e
    return Response(data, media_type="application/vnd.ant.fit", headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _import_job(path) -> None:  # noqa: ANN001
    from app.importers.garmin_export import import_export

    try:
        import_export(path, progress=lambda m: log.info("импорт: %s", m))
    except Exception:  # noqa: BLE001 — статус уже записан в sync_runs
        log.exception("импорт архива упал")


@app.post("/api/import", status_code=202)
def upload_export(file: UploadFile) -> dict[str, str]:
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(400, "Нужен zip-архив из Garmin «Export Your Data»")
    if any(t.name == "garmin-import" and t.is_alive() for t in threading.enumerate()):
        raise HTTPException(409, "Импорт уже идёт")
    uploads = get_settings().data_dir / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    target = uploads / "garmin-export.zip"
    with target.open("wb") as out:
        shutil.copyfileobj(file.file, out, length=1024 * 1024)
    threading.Thread(target=_import_job, args=(target,), name="garmin-import", daemon=True).start()
    return {"status": "started"}
