"""Тренер в Telegram: сам пишет атлету — утренняя сводка, вопрос о боли, предложения корректировок с кнопками.

Работает через Telegram Bot API (https://core.telegram.org/bots/api) долгим опросом getUpdates: публичный адрес
не нужен, ПК может быть за роутером. Бот личный: отвечает одному чату, привязанному одноразовым кодом
со страницы «Настройки» (`/start КОД`). Состояние (чат, код, что уже отправлено) — в AthleteSettings.preferences["telegram"].

Токен — GC_TELEGRAM_BOT_TOKEN (app.config). Без токена модуль ничего не делает.
"""

from __future__ import annotations

import html
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from sqlmodel import Session, col, select

from app.config import get_settings
from app.db import get_engine
from app.models import Adjustment, Plan, PlannedWorkout, SyncRun, utcnow

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"
POLL_TIMEOUT_S = 30  # долгий опрос: Telegram держит запрос до 30 с, пока нет новых сообщений
PAIR_TTL_MIN = 15
SENT_KEEP = 200
THREAD_NAME = "telegram-bot"
SOURCE_RU = {"rule": "Правило тренера", "llm": "ИИ", "mcp": "Claude", "manual": "Вручную"}


class TelegramError(RuntimeError):
    pass


# ---------------------------------------------------------------- Bot API


def enabled() -> bool:
    return get_settings().telegram_bot_token is not None


def call(method: str, payload: dict[str, Any] | None = None, timeout: float = 15) -> Any:
    """Один запрос к Bot API (JSON). Ответ {"ok", "result", "description"} → result или TelegramError. Тесты подменяют."""
    token = get_settings().telegram_bot_token
    if token is None:
        raise TelegramError("GC_TELEGRAM_BOT_TOKEN не задан")
    req = urllib.request.Request(
        API.format(token=token.get_secret_value(), method=method),
        data=json.dumps(payload or {}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
        except (ValueError, OSError):
            raise TelegramError(f"{method}: HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TelegramError(f"{method}: нет связи ({e})") from e
    if not body.get("ok"):
        raise TelegramError(f"{method}: {body.get('description')}")
    return body.get("result")


def send(chat_id: int, text: str, buttons: list[list[dict[str, str]]] | None = None, silent: bool = False) -> int:
    payload: dict[str, Any] = {"chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML",
                               "link_preview_options": {"is_disabled": True}, "disable_notification": silent}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    return call("sendMessage", payload)["message_id"]


def edit(chat_id: int, message_id: int, text: str) -> None:
    """Заменить текст сообщения и убрать кнопки (решение принято)."""
    try:
        call("editMessageText", {"chat_id": chat_id, "message_id": message_id, "text": text[:4096], "parse_mode": "HTML",
                                 "reply_markup": {"inline_keyboard": []}})
    except TelegramError as e:
        log.info("telegram edit: %s", e)


def esc(s: object) -> str:
    return html.escape(str(s), quote=False)


# ---------------------------------------------------------------- состояние (preferences["telegram"])


def _state(session: Session) -> dict[str, Any]:
    from app.planner.service import get_athlete

    return dict((get_athlete(session).preferences or {}).get("telegram") or {})


def _save(session: Session, st: dict[str, Any]) -> None:
    from app.planner.service import get_athlete

    a = get_athlete(session)
    prefs = dict(a.preferences or {})
    if prefs.get("telegram") == st:
        return  # ничего не изменилось — не пишем в базу
    prefs["telegram"] = st  # новый dict — иначе SQLAlchemy не заметит изменения JSON
    a.preferences = prefs
    session.add(a)
    session.commit()


def status(session: Session) -> dict[str, Any]:
    st = _state(session)
    code_ok = st.get("pair_code") and st.get("pair_until", "") > utcnow().isoformat()
    return {
        "enabled": enabled(),
        "linked": bool(st.get("chat_id")),
        "chat_name": st.get("chat_name"),
        "bot_username": st.get("bot_username"),
        "pair_code": st.get("pair_code") if code_ok else None,
        "running": running(),
        "last_error": st.get("last_error"),
    }


def new_pair_code(session: Session) -> dict[str, Any]:
    """Одноразовый код привязки: атлет отправляет боту `/start КОД` в течение 15 минут."""
    if not enabled():
        raise TelegramError("Сначала впишите GC_TELEGRAM_BOT_TOKEN в .env и перезапустите API")
    st = _state(session)
    if not st.get("bot_username"):
        try:
            st["bot_username"] = call("getMe")["username"]
        except TelegramError as e:
            raise TelegramError(f"Telegram не принял токен: {e}") from e
    st["pair_code"] = f"{secrets.randbelow(10**6):06d}"
    st["pair_until"] = (utcnow() + timedelta(minutes=PAIR_TTL_MIN)).isoformat()
    _save(session, st)
    return status(session)


def unlink(session: Session) -> dict[str, Any]:
    st = _state(session)
    for k in ("chat_id", "chat_name", "pair_code", "pair_until"):
        st.pop(k, None)
    _save(session, st)
    return status(session)


# ---------------------------------------------------------------- тексты


def _plan_today(session: Session, day) -> list[PlannedWorkout]:  # noqa: ANN001
    return list(session.exec(
        select(PlannedWorkout).join(Plan, col(Plan.id) == col(PlannedWorkout.plan_id))
        .where(Plan.active == True, PlannedWorkout.date == day)  # noqa: E712
    ).all())


PAIN_BUTTONS = [[{"text": str(n), "callback_data": f"p:{n}"} for n in range(0, 6)],
                [{"text": str(n), "callback_data": f"p:{n}"} for n in range(6, 11)]]


def greeting(hour: int) -> str:
    """Приветствие по местному времени: сводка приходит утром, но по /today и при привязке — в любое время."""
    if 5 <= hour < 12:
        return "Доброе утро"
    if 12 <= hour < 18:
        return "Добрый день"
    if 18 <= hour < 23:
        return "Добрый вечер"
    return "Доброй ночи"


def summary_text(session: Session, day) -> tuple[str, bool]:  # noqa: ANN001
    """Утренняя сводка; второе — спросить ли про боль (ещё не отвечал, а план есть)."""
    from app.analytics.readiness import readiness
    from app.models import Wellness

    r = readiness(session, day)
    lines = [f"<b>{greeting(datetime.now(get_settings().tz).hour)}.</b> {day:%d.%m}"]
    if r.index is not None:
        lines.append(f"Готовность <b>{r.index}</b> — {esc(r.level)}. {esc(r.advice)}")
    else:
        lines.append("Готовности пока нет: Garmin ещё не отдал сон и HRV.")
    flags = [f.label for f in r.flags if f.active]
    if flags:
        lines.append("Флаги: " + esc("; ".join(flags)) + ".")
    todays = _plan_today(session, day)
    if todays:
        lines.append("")
        lines.append("<b>Сегодня по плану:</b>")
        for w in todays:
            lines.append(f"• {esc(w.title)}" + (f" — {esc(w.description)}" if w.description else ""))
    elif any(True for _ in session.exec(select(Plan).where(Plan.active == True)).all()):  # noqa: E712
        lines.append("Сегодня по плану отдых.")
    ask = bool(todays) and session.get(Wellness, day) is None
    if ask:
        lines.append("")
        lines.append("Есть ли боль сегодня? 0 — нет, 10 — очень сильная.")
    return "\n".join(lines), ask


def week_text(r: dict[str, Any]) -> str:
    """Отчёт тренера за неделю (app.planner.report.week_report) — текстом для Telegram."""
    start = datetime.fromisoformat(r["start"])
    end = datetime.fromisoformat(r["end"])
    title = "Итоги недели" if r["finished"] else "Неделя на сегодня"
    lines = [f"<b>{title} {start:%d.%m}–{end:%d.%m}</b> · тренер «{esc(r['coach']['name'])}»", ""]
    lines += [esc(x) for x in r["lines"]]
    if r["coach_lines"]:
        lines.append("")
        lines += [esc(x) for x in r["coach_lines"]]
    if r.get("next"):
        lines += ["", esc(r["next"])]
    return "\n".join(lines)


def proposal_text(a: Adjustment) -> str:
    lines = [f"<b>{esc(SOURCE_RU.get(a.source, a.source))}: предлагаю изменить план</b>", esc(a.reason), ""]
    for ch in a.changes or []:
        if ch.get("from") and ch.get("to"):
            day = ch.get("date", "")
            lines.append(f"• {esc(day[8:10] + '.' + day[5:7] if len(day) == 10 else day)} {esc(ch['from'])} → <b>{esc(ch['to'])}</b>")
    return "\n".join(lines)


def _proposal_buttons(a: Adjustment) -> list[list[dict[str, str]]]:
    exact = bool(a.changes) and all(ch.get("workout_id") for ch in a.changes)
    return [[{"text": "Принять" if exact else "Принять к сведению", "callback_data": f"a:{a.id}"},
             {"text": "Отклонить", "callback_data": f"r:{a.id}"}]]


# ---------------------------------------------------------------- отправка по расписанию


def push_pending(session: Session, day) -> dict[str, int]:  # noqa: ANN001
    """Что пора отправить: утренняя сводка (раз в день, после утреннего синка) и новые предложения."""
    st = _state(session)
    chat = st.get("chat_id")
    out = {"summary": 0, "proposals": 0}
    if not chat:
        return out
    s_ = get_settings()
    now = datetime.now(s_.tz)
    if st.get("summary_day") != day.isoformat() and now.hour >= s_.telegram_summary_after_hour:
        start = datetime(day.year, day.month, day.day, s_.telegram_summary_after_hour, tzinfo=s_.tz)
        synced = session.exec(
            select(SyncRun).where(SyncRun.kind == "api", col(SyncRun.status).in_(["ok", "partial"]), col(SyncRun.finished_at) >= start)
        ).first()
        if synced:
            text, ask = summary_text(session, day)
            send(chat, text, PAIN_BUTTONS if ask else None)
            st["summary_day"] = day.isoformat()
            out["summary"] = 1
    # отчёт после тренировки: сопоставленные с фактом за последние 2 дня (старые — не засыпаем историей)
    from app.planner.report import monday, week_report, workout_report

    reported: list[int] = list(st.get("reported") or [])
    out["workouts"] = 0
    recent = session.exec(
        select(PlannedWorkout).join(Plan, col(Plan.id) == col(PlannedWorkout.plan_id))
        .where(Plan.active == True, col(PlannedWorkout.status).in_(["done", "changed"]),  # noqa: E712
               PlannedWorkout.date >= day - timedelta(days=1), PlannedWorkout.date <= day)
        .order_by(PlannedWorkout.date)
    ).all()
    for w in recent:
        if w.id in reported:
            continue
        text = workout_report(session, w)
        if text:
            send(chat, "<b>Тренировка засчитана.</b> " + esc(text), silent=True)
            out["workouts"] += 1
        reported.append(w.id)
    st["reported"] = reported[-SENT_KEEP:]
    # итоги недели: в воскресенье с 18:00; если ПК в воскресенье был выключен — в понедельник за прошлую
    week = monday(day) if (day.weekday() == 6 and now.hour >= 18) else (monday(day) - timedelta(days=7) if day.weekday() == 0 else None)
    out["week"] = 0
    if week and st.get("report_week") != week.isoformat():
        r = week_report(session, week, day)
        if r:
            send(chat, week_text(r))
            out["week"] = 1
        st["report_week"] = week.isoformat()

    sent: list[int] = list(st.get("sent") or [])
    for a in session.exec(select(Adjustment).where(Adjustment.status == "proposed").order_by(Adjustment.id)).all():
        if a.id in sent:
            continue
        send(chat, proposal_text(a), _proposal_buttons(a))
        sent.append(a.id)
        out["proposals"] += 1
    st["sent"] = sent[-SENT_KEEP:]
    st.pop("last_error", None)
    _save(session, st)
    return out


# ---------------------------------------------------------------- входящие


def handle_update(session: Session, u: dict[str, Any]) -> None:
    st = _state(session)
    chat = st.get("chat_id")
    if "message" in u:
        m = u["message"]
        cid, text = m["chat"]["id"], (m.get("text") or "").strip()
        if text.startswith("/start"):
            code = text.split(maxsplit=1)[1].strip() if " " in text else ""
            valid = st.get("pair_code") and code == st["pair_code"] and st.get("pair_until", "") > utcnow().isoformat()
            if m["chat"].get("type") == "private" and valid:
                st.update(chat_id=cid, chat_name=m["chat"].get("first_name") or m["chat"].get("username"))
                st.pop("pair_code", None)
                st.pop("pair_until", None)
                _save(session, st)
                send(cid, "Готово: я ваш тренер в Telegram. Утром пришлю сводку и спрошу про боль, "
                          "а предложения изменить план — с кнопками «Принять» и «Отклонить».")
            elif cid != chat:
                send(cid, "Этот бот личный. Чтобы подключить его, возьмите код на странице «Настройки» и отправьте /start КОД.")
            return
        if cid != chat:
            send(cid, "Этот бот личный.")
            return
        if text in ("/today", "/summary"):
            from app.planner.service import today

            txt, ask = summary_text(session, today())
            send(cid, txt, PAIN_BUTTONS if ask else None)
        elif text == "/week":
            from app.planner.report import week_report

            r = week_report(session)
            send(cid, week_text(r) if r else "Плана нет — отчёт строится по активному плану.")
        else:
            send(cid, "Команды: /today — сводка на сегодня, /week — неделя на сегодня. Предложения и отчёты тренера приходят сами.")
        return
    q = u.get("callback_query")
    if not q:
        return
    msg = q.get("message") or {}
    cid = (msg.get("chat") or {}).get("id")
    if not chat or cid != chat:
        call("answerCallbackQuery", {"callback_query_id": q["id"], "text": "Этот бот личный.", "show_alert": True})
        return
    kind, _, arg = (q.get("data") or "").partition(":")
    try:
        note = _on_button(session, kind, arg, cid, msg.get("message_id"))
    except Exception as e:  # noqa: BLE001 — ответ на кнопку обязателен, иначе у атлета «крутится»
        log.exception("telegram button")
        note = f"Ошибка: {e}"[:200]
    call("answerCallbackQuery", {"callback_query_id": q["id"], "text": note[:200]})


def _on_button(session: Session, kind: str, arg: str, chat: int, message_id: int | None) -> str:
    from app.planner.review import ApplyError, apply_adjustment, daily_review, llm_review_in_background, save_wellness
    from app.planner.service import today

    if kind == "p":
        day = today()
        pain = int(arg)
        save_wellness(session, day, pain, None, None)
        res = daily_review(session, day, llm=False)
        llm_review_in_background(day)
        if message_id:
            edit(chat, message_id, summary_text(session, day)[0] + f"\n\nОтвет: боль <b>{pain}</b>/10.")
        return "Записал." + (" Есть предложение — пришлю следующим сообщением." if res.get("proposed") else "")
    a = session.get(Adjustment, int(arg))
    if a is None:
        return "Предложение не найдено"
    if a.status != "proposed":
        return f"Уже решено: {a.status}"
    if kind == "a":
        applicable = bool(a.changes) and all(ch.get("workout_id") for ch in a.changes)
        if applicable:
            try:
                changed = apply_adjustment(session, a)
            except ApplyError as e:
                return str(e)
            from app.main import _repush_if_needed

            _repush_if_needed(session, changed)
            verdict = "✅ Принято: план изменён."
        else:
            a.status, a.decided_at = "accepted", utcnow()
            session.add(a)
            session.commit()
            verdict = "✅ Принято к сведению."
    else:
        a.status, a.decided_at = "rejected", utcnow()
        session.add(a)
        session.commit()
        verdict = "Отклонено, план без изменений."
    if message_id:
        edit(chat, message_id, proposal_text(a) + f"\n\n{verdict}")
    return verdict


# ---------------------------------------------------------------- фоновый поток


_stop = threading.Event()
_nudge = threading.Event()
IDLE_PUSH_S = 3600  # без сообщений и сигналов — проверять «что пора отправить» раз в час (страховка)


def nudge() -> None:
    """Появилось, что отправить (закончился синк или разбор дня): бот проверит при ближайшем опросе, до 30 с."""
    _nudge.set()


def running() -> bool:
    return any(t.name == THREAD_NAME and t.is_alive() for t in threading.enumerate())


def _loop() -> None:
    from app.planner.service import today

    offset: int | None = None
    last_push = float("-inf")  # первый проход — сразу
    try:
        call("setMyCommands", {"commands": [{"command": "today", "description": "Сводка на сегодня"},
                                            {"command": "week", "description": "Неделя: план и факт, отчёт тренера"}]})
    except TelegramError as e:
        log.warning("telegram: %s", e)
    while not _stop.is_set():
        try:
            payload: dict[str, Any] = {"timeout": POLL_TIMEOUT_S, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                payload["offset"] = offset  # подтверждает всё, что уже обработано
            updates = call("getUpdates", payload, timeout=POLL_TIMEOUT_S + 10)
            # в базу — только когда есть повод: сообщение, сигнал nudge() или раз в IDLE_PUSH_S.
            # Раньше обращение шло после каждого опроса (≤30 с), и облачная база никогда не засыпала.
            if not updates and not _nudge.is_set() and time.monotonic() - last_push < IDLE_PUSH_S:
                continue
            _nudge.clear()
            with Session(get_engine()) as s:
                for u in updates:
                    offset = u["update_id"] + 1
                    try:
                        handle_update(s, u)
                    except Exception:  # noqa: BLE001
                        log.exception("telegram update")
                push_pending(s, today())
            last_push = time.monotonic()
        except TelegramError as e:
            log.warning("telegram: %s", e)
            try:
                with Session(get_engine()) as s:
                    st = _state(s)
                    st["last_error"] = str(e)[:300]
                    _save(s, st)
            except Exception:  # noqa: BLE001
                pass
            _stop.wait(30)  # нет связи или неверный токен — не долбим API
        except Exception:  # noqa: BLE001
            log.exception("telegram loop")
            _stop.wait(30)


def start() -> bool:
    """Запустить бота в фоне (из lifespan API), если задан токен."""
    if not enabled() or running():
        return False
    _stop.clear()
    threading.Thread(target=_loop, name=THREAD_NAME, daemon=True).start()
    return True


def stop() -> None:
    _stop.set()


def poll_once_for_tests(session: Session, updates: list[dict[str, Any]], day) -> dict[str, int]:  # noqa: ANN001
    """Один шаг цикла без сети и потоков — для тестов."""
    for u in updates:
        handle_update(session, u)
    return push_pending(session, day)
